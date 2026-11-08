from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
import hmac
import json
from uuid import UUID, uuid4
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import case, cast, delete, func, literal, Numeric, or_, select, String, text, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import SessionLocal, get_session
from app.core.config import get_settings
from app.models.entities import Admin, AdminRole, AuditLog, BlockchainTransaction, Broadcast, BroadcastDelivery, Category, Coupon, CouponClaim, CouponRedemption, CustomerTier, DeliveryMode, DepositAddress, DepositInvoice, DepositSweep, InventoryItem, InventoryStatus, InvoiceStatus, Order, OrderEvent, OrderItem, OrderStatus, Product, ProductBulkPrice, ReplacementRequest, ResellerCredential, Setting, User, Wallet, WalletTransaction
from app.services.inventory import add_inventory_item, decrypt_inventory, encrypt_inventory, inventory_fingerprint
from app.services.catalog import product_added_notice, stock_added_notice
from app.services.payments.alchemy import is_bsc_address_activity, verify_webhook_signature
from app.services.orders import deliver_manual_order, purchase_product, quote_purchase
from app.services.payments.sweeper import queue_bnb_recovery
from app.services.payments.deposit_policy import deposit_status, unresolved_deposit
from app.services.wallet import InsufficientBalance, post_wallet_transaction
from app.services.customers import find_credit_customer
from app.core.bot_ui import default_bot_ui, load_bot_ui
from app.services.maintenance import DEFAULT_MESSAGE, load_maintenance, set_maintenance

router = APIRouter(prefix="/api/v1")


async def reseller_enabled(session: AsyncSession) -> bool:
    return (await session.scalar(select(Setting.value).where(Setting.key == "reseller_api_enabled"))) == "true"


@router.get("/reseller/products")
async def reseller_products(x_api_key: str | None = Header(default=None)):
    async with SessionLocal() as session:
        credential = await _reseller_auth(session, x_api_key)
        rows = (await session.execute(select(Product, func.count(InventoryItem.id)).outerjoin(
            InventoryItem, (InventoryItem.product_id == Product.id) & (InventoryItem.status == InventoryStatus.AVAILABLE)
        ).where(Product.is_active.is_(True), Product.reseller_enabled.is_(True)).group_by(Product.id).order_by(Product.name))).all()
        wallet = await session.scalar(select(Wallet).where(Wallet.user_id == credential.user_id))
        return {"balance": str(wallet.balance if wallet else 0), "products": [
            {"id": str(product.id), "name": product.name, "price": str(product.price), "currency": product.currency,
             "stock": int(stock), "delivery_mode": product.delivery_mode.value}
            for product, stock in rows]}


async def _reseller_auth(session: AsyncSession, key: str | None) -> ResellerCredential:
    if not await reseller_enabled(session):
        raise HTTPException(status_code=503, detail="Reseller API is currently disabled")
    if not key or len(key) > 256:
        raise HTTPException(status_code=401, detail="Provide your reseller key in X-API-Key")
    import hashlib
    credential = await session.scalar(select(ResellerCredential).where(
        ResellerCredential.key_hash == hashlib.sha256(key.encode()).hexdigest(), ResellerCredential.is_active.is_(True)))
    if not credential:
        raise HTTPException(status_code=401, detail="Invalid reseller key")
    return credential


class ResellerPurchaseWrite(BaseModel):
    product_id: UUID
    quantity: int = Field(ge=1, le=100)
    request_id: str = Field(min_length=8, max_length=14, pattern=r"^[a-zA-Z0-9_-]+$")


@router.post("/reseller/purchases", status_code=201)
async def reseller_purchase(payload: ResellerPurchaseWrite, x_api_key: str | None = Header(default=None),
                            session: AsyncSession = Depends(get_session)):
    credential = await _reseller_auth(session, x_api_key)
    # Request IDs make client retries safe: never charge twice for the same request.
    # Serialize a reseller's purchases before checking the idempotency code.
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == credential.user_id).with_for_update())
    if not wallet:
        raise HTTPException(status_code=409, detail="Reseller wallet is not available")
    public_code = "R-" + payload.request_id
    existing = await session.scalar(select(Order).where(Order.user_id == credential.user_id,
        Order.public_code == public_code))
    if existing:
        delivered = None
        if existing.delivery_content:
            delivered = decrypt_inventory(existing.delivery_content) if existing.delivery_content.startswith("gAAAA") else existing.delivery_content
        return {"order_id": str(existing.id), "order_code": existing.public_code, "status": existing.status.value,
                "amount": str(existing.total), "delivery": delivered.splitlines() if delivered else None}
    try:
        product = await session.get(Product, payload.product_id)
        if not product or not product.is_active or not product.reseller_enabled:
            raise ValueError("The product is not available")
        quote = await quote_purchase(session, credential.user_id, product, payload.quantity)
        if quote["total"] <= 0:
            raise ValueError("Reseller purchases must have a positive price")
        order, delivered = await purchase_product(
            session, credential.user_id, payload.product_id, payload.quantity,
            expected_total=quote["total"],
        )
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Store the client request ID as the idempotent public order reference.
    order.public_code = public_code
    await session.commit()
    return {"order_id": str(order.id), "order_code": order.public_code, "status": order.status.value,
            "amount": str(order.total), "delivery": delivered or None}


@router.post("/webhooks/alchemy/bsc", include_in_schema=False)
async def alchemy_bsc_webhook(request: Request, background_tasks: BackgroundTasks,
                              signature: str | None = Header(default=None, alias="X-Alchemy-Signature")):
    """Authenticate Alchemy's notification and wake the independently verifying scanner."""
    signing_key = get_settings().alchemy_bsc_webhook_signing_key
    if not signing_key:
        raise HTTPException(status_code=503, detail="Alchemy webhook signing key is not configured")
    raw_body = await request.body()
    if not verify_webhook_signature(raw_body, signature, signing_key):
        raise HTTPException(status_code=401, detail="Invalid Alchemy webhook signature")
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook JSON") from exc
    if not is_bsc_address_activity(payload):
        return {"accepted": True, "processed": False}
    # Webhook content is only a wake-up signal. The worker independently queries the
    # configured BSC RPC, checks chain ID/token contract/log data, and waits for depth.
    from app.workers.payment_monitor import scan_personal_deposits
    background_tasks.add_task(scan_personal_deposits)
    return {"accepted": True, "processed": True}


class BulkPriceWrite(BaseModel):
    min_quantity: int = Field(ge=2, le=10000)
    unit_price: Decimal = Field(ge=0, max_digits=16, decimal_places=2)


class ProductStatusWrite(BaseModel):
    is_active: bool


class BnbRecoveryWrite(BaseModel):
    tx_hash: str = Field(min_length=66, max_length=66)

    @field_validator("tx_hash")
    @classmethod
    def validate_tx_hash(cls, value: str) -> str:
        value = value.strip().lower()
        if len(value) != 66 or not value.startswith("0x") or any(char not in "0123456789abcdef" for char in value[2:]):
            raise ValueError("Enter a valid BNB Smart Chain transaction hash")
        return value


class ProductWrite(BaseModel):
    category_id: UUID | None = None
    name: str = Field(min_length=1, max_length=180)
    emoji: str = Field(default="✨", min_length=1, max_length=16)
    emoji_id: str = Field(default="", max_length=32)
    restock_emoji: str = Field(default="✅", min_length=1, max_length=16)
    restock_emoji_id: str = Field(default="", max_length=32)
    description: str = Field(default="", max_length=10000)
    announcement_message: str = Field(default="", max_length=2800)
    restock_message: str = Field(default="", max_length=2800)
    delivery_instructions: str = Field(default="", max_length=2800)
    price: Decimal = Field(ge=0, max_digits=16, decimal_places=2)
    delivery_mode: DeliveryMode = DeliveryMode.MANUAL_ADMIN
    warranty_days: int = Field(default=7, ge=0, le=3650)
    reseller_enabled: bool = False
    bulk_prices: list[BulkPriceWrite] | None = Field(default=None, max_length=30)

    @field_validator("bulk_prices")
    @classmethod
    def unique_bulk_quantities(cls, value: list[BulkPriceWrite] | None):
        if value is not None and len({tier.min_quantity for tier in value}) != len(value):
            raise ValueError("Each bulk price must have a unique minimum quantity")
        return value

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Product name is required")
        return value

    @field_validator("emoji_id", "restock_emoji_id")
    @classmethod
    def valid_product_emoji_id(cls, value: str) -> str:
        value = value.strip()
        if value and not value.isdigit():
            raise ValueError("Custom emoji IDs must contain digits only")
        return value


class StockImport(BaseModel):
    items: list[str] = Field(min_length=1, max_length=500)

    @field_validator("items")
    @classmethod
    def clean_items(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values if value.strip()]
        if not cleaned:
            raise ValueError("Enter at least one stock item")
        if any(len(value) > 10000 for value in cleaned):
            raise ValueError("Each stock item must be 10,000 characters or fewer")
        return cleaned


class StockItemWrite(BaseModel):
    value: str = Field(min_length=1, max_length=10000)

    @field_validator("value")
    @classmethod
    def clean_value(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Stock item cannot be blank")
        return value


class CategoryWrite(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    emoji: str = Field(default="🛍", min_length=1, max_length=34)

    @field_validator("name")
    @classmethod
    def clean_category_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Category name is required")
        return value


class CategoryStatusWrite(BaseModel):
    is_active: bool


class DeliveryWrite(BaseModel):
    content: str = Field(min_length=1, max_length=20000)

    @field_validator("content")
    @classmethod
    def clean_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Delivery information is required")
        return value.strip()


class WalletAdjustment(BaseModel):
    amount: Decimal = Field(max_digits=14, decimal_places=2)
    reason: str = Field(min_length=3, max_length=120)
    mode: Literal["adjust", "set"] = "adjust"
    expected_balance: Decimal | None = Field(default=None, ge=0, max_digits=30, decimal_places=18)
    request_id: UUID | None = None

    @model_validator(mode="after")
    def validate_amount(self):
        if not self.amount.is_finite() or (self.mode == "adjust" and self.amount == 0):
            raise ValueError("Enter a non-zero adjustment")
        if self.mode == "set" and self.amount < 0:
            raise ValueError("The target balance cannot be negative")
        return self

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        if len(value.strip()) < 3:
            raise ValueError("A reason of at least 3 characters is required")
        return value.strip()


class WalletCreditByUsername(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    amount: Decimal = Field(gt=0, max_digits=16, decimal_places=2)
    reason: str = Field(default="Admin wallet credit", min_length=3, max_length=100)

    @field_validator("username")
    @classmethod
    def clean_username(cls, value: str) -> str:
        value = value.strip().removeprefix("@").strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("Enter a Telegram username without spaces")
        return value

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A reason is required")
        return value.strip()


class CouponWrite(BaseModel):
    code: str = Field(min_length=2, max_length=48)
    discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100, max_digits=5, decimal_places=2)
    max_uses: int | None = Field(default=None, ge=1, le=2147483647)
    product_id: UUID | None = None
    discounted_price: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)
    uses_per_user: int = Field(default=1, ge=1, le=100)
    max_users: int | None = Field(default=None, ge=1, le=2147483647)
    min_quantity: int = Field(default=1, ge=1, le=100)
    expires_at: datetime | None = None
    is_active: bool = True
    is_archived: bool = False

    @model_validator(mode="after")
    def validate_pricing(self):
        if self.product_id:
            if self.discounted_price is None or self.discount_percent != 0:
                raise ValueError("Product coupons require a discounted unit price and no percentage discount")
        elif self.discounted_price is not None or self.discount_percent <= 0:
            raise ValueError("Choose a product and discounted price, or a percentage discount")
        if self.is_archived:
            self.is_active = False
        return self

    @field_validator("expires_at")
    @classmethod
    def expiry_timezone(cls, value):
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value

    @field_validator("code")
    @classmethod
    def clean_coupon_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not value.replace("_", "").replace("-", "").isalnum():
            raise ValueError("Coupon codes can use letters, numbers, hyphens, and underscores")
        return value


class CouponClaimWrite(BaseModel):
    uses_limit: int | None = Field(default=None, ge=0, le=100)
    is_active: bool = True


class TierWrite(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    threshold: Decimal = Field(ge=0, max_digits=16, decimal_places=2)
    discount_percent: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)


class BroadcastWrite(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    audience_tier_id: UUID | None = None

    @field_validator("message")
    @classmethod
    def clean_broadcast(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Broadcast message cannot be blank")
        return value.strip()


class ReplacementResolution(BaseModel):
    status: str = Field(pattern="^(APPROVED|REJECTED|RESOLVED)$")
    resolution: str = Field(min_length=1, max_length=2000)


class RoleWrite(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    permissions: list[str] = Field(default_factory=list, max_length=80)


class AdminWrite(BaseModel):
    telegram_id: int = Field(gt=0)
    role_id: UUID
    is_active: bool = True


class BotMenuButton(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=64)
    quick_label: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=40)
    emoji: str = Field(default="", max_length=16)
    emoji_id: str = Field(default="", max_length=32)
    style: str = Field(default="primary", max_length=16)
    enabled: bool = True
    url: str | None = Field(default=None, max_length=512)

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Button label is required")
        return value.strip()

    @field_validator("quick_label")
    @classmethod
    def clean_quick_label(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Quick-menu label is required")
        return value.strip()

    @field_validator("emoji_id")
    @classmethod
    def valid_emoji_id(cls, value: str) -> str:
        if value and not value.isdigit():
            raise ValueError("Custom emoji IDs must contain digits only")
        return value

    @field_validator("style")
    @classmethod
    def valid_button_style(cls, value: str) -> str:
        if value not in {"", "primary", "success", "danger"}:
            raise ValueError("Choose a Telegram button color")
        return value

    @model_validator(mode="after")
    def valid_action(self):
        actions = {"shop:home", "wallet:funds", "wallet:home", "profile:home", "orders:list", "referrals:home",
                   "menu:support", "menu:warranty", "menu:api", "home", "url"}
        if self.action not in actions:
            raise ValueError("Choose a supported bot action")
        if self.action == "url" and (not self.url or not self.url.startswith(("https://", "http://"))):
            raise ValueError("Link buttons need an http or https URL")
        return self


class BotUIWrite(BaseModel):
    brand_name: str = Field(min_length=1, max_length=48)
    welcome_title: str = Field(min_length=1, max_length=120)
    greeting: str = Field(default="Hey {name}!", max_length=180)
    intro: str = Field(default="", max_length=600)
    feature_lines: list[str] = Field(default_factory=list, max_length=10)
    prompt: str = Field(default="", max_length=180)
    text_order: list[str] = Field(default_factory=list, max_length=5)
    text_style: str = Field(default="standard", max_length=16)
    buttons_per_row: int = Field(default=1, ge=1, le=3)
    buttons: list[BotMenuButton] = Field(min_length=1, max_length=13)
    quick_menu_enabled: bool = True

    @field_validator("feature_lines")
    @classmethod
    def clean_feature_lines(cls, values: list[str]) -> list[str]:
        return [value.strip()[:180] for value in values if value.strip()]

    @model_validator(mode="after")
    def validate_layout(self):
        blocks = {"title", "greeting", "intro", "features", "prompt"}
        if any(item not in blocks for item in self.text_order) or len(set(self.text_order)) != len(self.text_order):
            raise ValueError("Text placement must use unique welcome sections")
        if self.text_style not in {"standard", "bold", "italic", "blockquote"}:
            raise ValueError("Choose a supported Telegram text style")
        if not any(button.enabled for button in self.buttons):
            raise ValueError("Enable at least one menu button")
        if any(button.enabled and not button.emoji_id for button in self.buttons):
            raise ValueError("Choose a Telegram custom emoji for every visible button")
        if self.quick_menu_enabled and not any(button.enabled and button.action != "url" for button in self.buttons):
            raise ValueError("Keep at least one reply-menu button enabled")
        return self


async def require_admin_token(authorization: str | None = Header(default=None)) -> None:
    expected = get_settings().admin_api_token
    if not expected:
        raise HTTPException(status_code=503, detail="Admin API token is not configured")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Admin authentication required", headers={"WWW-Authenticate": "Bearer"})


@router.get("/health")
async def health(session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}


@router.get("/catalog/categories")
async def categories(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(Category).where(Category.is_active.is_(True)).order_by(Category.sort_order, Category.name))).all()
    return [{"id": str(row.id), "name": row.name, "emoji": row.emoji} for row in rows]


@router.get("/catalog/products")
async def products(category_id: UUID | None = None, session: AsyncSession = Depends(get_session)):
    query = select(Product).where(Product.is_active.is_(True)).order_by(Product.name)
    if category_id:
        query = query.where(Product.category_id == category_id)
    rows = (await session.scalars(query)).all()
    return [{"id": str(p.id), "category_id": str(p.category_id) if p.category_id else None, "name": p.name,
             "emoji": p.emoji, "emoji_id": p.emoji_id,
             "description": p.description, "delivery_instructions": p.delivery_instructions, "price": str(p.price), "currency": p.currency,
             "delivery_mode": p.delivery_mode.value} for p in rows]


@router.get("/admin/overview", dependencies=[Depends(require_admin_token)])
async def admin_overview(session: AsyncSession = Depends(get_session)):
    """Read-only aggregate protected by the configured bearer token."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    gross = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(
        Order.created_at >= today, Order.status.in_([OrderStatus.FULFILLED, OrderStatus.PAID_AWAITING_ADMIN])))
    orders = await session.scalar(select(func.count()).select_from(Order).where(Order.created_at >= today))
    pending = await session.scalar(select(func.count()).select_from(Order).where(Order.status == OrderStatus.PAID_AWAITING_ADMIN))
    deposits = await session.scalar(select(func.count()).select_from(DepositInvoice).where(
        DepositInvoice.status.in_([InvoiceStatus.OPEN, InvoiceStatus.CONFIRMING])))
    credited_deposits = await session.scalar(select(func.count()).select_from(DepositInvoice).where(
        DepositInvoice.status == InvoiceStatus.CREDITED))
    customers = await session.scalar(select(func.count()).select_from(User))
    week_start = today - timedelta(days=6)
    month_start = today.replace(day=1)
    paid_statuses = [OrderStatus.FULFILLED, OrderStatus.PAID_AWAITING_ADMIN]
    revenue_week = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.created_at >= week_start, Order.status.in_(paid_statuses))) or 0
    revenue_month = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.created_at >= month_start, Order.status.in_(paid_statuses))) or 0
    revenue_total = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.status.in_(paid_statuses))) or 0
    orders_month = await session.scalar(select(func.count()).select_from(Order).where(Order.created_at >= month_start)) or 0
    paid_order_count = await session.scalar(select(func.count()).select_from(Order).where(Order.created_at >= week_start, Order.status.in_(paid_statuses))) or 0
    new_customers_today = await session.scalar(select(func.count()).select_from(User).where(User.created_at >= today)) or 0
    low_stock_threshold = get_settings().low_stock_threshold
    low_stock_query = (select(Product.id).outerjoin(
        InventoryItem, (InventoryItem.product_id == Product.id) & (InventoryItem.status == InventoryStatus.AVAILABLE)
    ).where(Product.is_active.is_(True), Product.delivery_mode == DeliveryMode.AUTO)
        .group_by(Product.id).having(func.count(InventoryItem.id) < low_stock_threshold).subquery())
    low_stock = await session.scalar(select(func.count()).select_from(low_stock_query)) or 0
    open_replacements = await session.scalar(select(func.count()).select_from(ReplacementRequest).where(ReplacementRequest.status == "PENDING")) or 0
    daily_revenue = (await session.execute(select(func.date(Order.created_at), func.coalesce(func.sum(Order.total), 0))
        .where(Order.created_at >= week_start, Order.status.in_(paid_statuses)).group_by(func.date(Order.created_at)).order_by(func.date(Order.created_at)))).all()
    daily_orders = (await session.execute(select(func.date(Order.created_at), func.count())
        .where(Order.created_at >= week_start).group_by(func.date(Order.created_at)).order_by(func.date(Order.created_at)))).all()
    daily_deposits = (await session.execute(select(func.date(DepositInvoice.created_at), func.count())
        .where(DepositInvoice.created_at >= week_start).group_by(func.date(DepositInvoice.created_at)).order_by(func.date(DepositInvoice.created_at)))).all()
    daily_customers = (await session.execute(select(func.date(User.created_at), func.count())
        .where(User.created_at >= week_start).group_by(func.date(User.created_at)).order_by(func.date(User.created_at)))).all()
    category_sales = (await session.execute(select(func.coalesce(Category.name, "Uncategorized"), func.sum(OrderItem.quantity * OrderItem.unit_price))
        .join(Order, Order.id == OrderItem.order_id).join(Product, Product.id == OrderItem.product_id).outerjoin(Category, Category.id == Product.category_id)
        .where(Order.created_at >= week_start, Order.status.in_(paid_statuses)).group_by(Category.name).order_by(func.sum(OrderItem.quantity * OrderItem.unit_price).desc()).limit(8))).all()
    product_sales = (await session.execute(select(OrderItem.product_name, func.sum(OrderItem.quantity), func.sum(OrderItem.quantity * OrderItem.unit_price))
        .join(Order, Order.id == OrderItem.order_id).where(Order.created_at >= week_start, Order.status.in_(paid_statuses))
        .group_by(OrderItem.product_name).order_by(func.sum(OrderItem.quantity).desc()).limit(8))).all()
    delivery_sales = (await session.execute(select(OrderItem.delivery_mode, func.sum(OrderItem.quantity))
        .join(Order, Order.id == OrderItem.order_id).where(Order.created_at >= week_start, Order.status.in_(paid_statuses)).group_by(OrderItem.delivery_mode))).all()
    payment_split = (await session.execute(select(DepositInvoice.asset, func.count()).where(DepositInvoice.created_at >= week_start).group_by(DepositInvoice.asset))).all()
    tier_distribution = (await session.execute(select(func.coalesce(CustomerTier.name, "No tier"), func.count())
        .select_from(User).outerjoin(CustomerTier, CustomerTier.id == User.tier_id).group_by(CustomerTier.name))).all()
    chart_days = [(week_start + timedelta(days=offset)).date() for offset in range(7)]
    revenue_by_day = {day: amount for day, amount in daily_revenue}
    orders_by_day = {day: count for day, count in daily_orders}
    deposits_by_day = {day: count for day, count in daily_deposits}
    customers_by_day = {day: count for day, count in daily_customers}
    return {"gross_sales_today": str(Decimal(gross)), "orders_today": orders,
            "pending_delivery": pending, "open_deposits": deposits,
            "credited_deposits": credited_deposits, "customers": customers,
            "gross_sales_7d": str(Decimal(revenue_week)), "gross_sales_month": str(Decimal(revenue_month)),
            "gross_sales_total": str(Decimal(revenue_total)), "orders_month": orders_month,
            "average_order_value": str(Decimal(revenue_week) / paid_order_count if paid_order_count else Decimal("0")),
            "new_customers_today": new_customers_today, "low_stock_products": int(low_stock or 0),
            "open_replacements": open_replacements,
            "revenue_chart": [{"date": str(day), "revenue": str(revenue_by_day.get(day, 0))} for day in chart_days],
            "orders_chart": [{"date": str(day), "orders": int(orders_by_day.get(day, 0))} for day in chart_days],
            "deposits_chart": [{"date": str(day), "deposits": int(deposits_by_day.get(day, 0))} for day in chart_days],
            "customers_chart": [{"date": str(day), "customers": int(customers_by_day.get(day, 0))} for day in chart_days],
            "category_sales": [{"category": name, "revenue": str(amount or 0)} for name, amount in category_sales],
            "product_sales": [{"product": name, "quantity": int(quantity or 0), "revenue": str(revenue or 0)} for name, quantity, revenue in product_sales],
            "delivery_split": [{"method": mode.value, "quantity": int(count or 0)} for mode, count in delivery_sales],
            "payment_split": [{"asset": asset, "count": count} for asset, count in payment_split],
            "tier_distribution": [{"tier": name, "customers": count} for name, count in tier_distribution]}


@router.get("/admin/payments", dependencies=[Depends(require_admin_token)])
async def admin_payments(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default="", max_length=120),
    session: AsyncSession = Depends(get_session),
):
    await _expire_open_invoices(session)
    query = select(DepositInvoice, User).join(User, User.id == DepositInvoice.user_id)
    count_query = select(func.count()).select_from(DepositInvoice).join(User, User.id == DepositInvoice.user_id)
    term = search.strip()
    if term:
        invoice_match = DepositInvoice.public_code.ilike(f"%{term}%")
        customer_match = or_(User.first_name.ilike(f"%{term}%"), User.username.ilike(f"%{term}%"),
                             cast(User.telegram_id, String).ilike(f"%{term}%"))
        tx_match = DepositInvoice.id.in_(select(BlockchainTransaction.invoice_id).where(BlockchainTransaction.tx_hash.ilike(f"%{term}%")))
        query = query.where(or_(invoice_match, customer_match, tx_match))
        count_query = count_query.where(or_(invoice_match, customer_match, tx_match))
    invoice_total = await session.scalar(count_query) or 0
    invoice_rows = (await session.execute(query.order_by(DepositInvoice.created_at.desc()).limit(offset + limit))).all()
    invoice_ids = [invoice.id for invoice, _ in invoice_rows]
    invoice_transactions = (await session.scalars(
        select(BlockchainTransaction)
        .where(BlockchainTransaction.invoice_id.in_(invoice_ids))
        .order_by(BlockchainTransaction.block_timestamp.desc())
    )).all() if invoice_ids else []
    by_invoice: dict[UUID, list[dict]] = {}
    for tx in invoice_transactions:
        by_invoice.setdefault(tx.invoice_id, []).append({
            "hash": tx.tx_hash, "amount": f"{tx.amount:.6f}",
            "confirmations": tx.confirmations, "block_number": tx.block_number,
            "block_timestamp": tx.block_timestamp.isoformat(), "receiver": tx.receiver,
        })
    items = [{
        "id": str(invoice.id),
        "code": invoice.public_code,
        "customer": {
            "telegram_id": user.telegram_id,
            "username": user.username,
            "name": user.first_name,
        },
        "network": invoice.network,
        "asset": invoice.asset,
        "expected_amount": f"{invoice.expected_amount:.6f}",
        "credit_amount": f"{invoice.credit_amount:.2f}",
        "receiver": invoice.receiver,
        "status": invoice.status.value,
        "expires_at": invoice.expires_at.isoformat(),
        "created_at": invoice.created_at.isoformat(),
        "transactions": by_invoice.get(invoice.id, []),
        "kind": "invoice",
    } for invoice, user in invoice_rows]

    deposit_query = select(BlockchainTransaction, User).join(
        User, User.id == BlockchainTransaction.user_id
    ).where(BlockchainTransaction.deposit_address_id.is_not(None))
    deposit_count_query = select(func.count()).select_from(BlockchainTransaction).where(
        BlockchainTransaction.deposit_address_id.is_not(None))
    if term:
        term_filter = or_(
            BlockchainTransaction.tx_hash.ilike(f"%{term}%"),
            User.first_name.ilike(f"%{term}%"), User.username.ilike(f"%{term}%"),
            cast(User.telegram_id, String).ilike(f"%{term}%"),
        )
        deposit_query = deposit_query.where(term_filter)
        deposit_count_query = deposit_count_query.join(User, User.id == BlockchainTransaction.user_id).where(term_filter)
    deposit_total = await session.scalar(deposit_count_query) or 0
    deposit_rows = (await session.execute(deposit_query.order_by(
        BlockchainTransaction.block_timestamp.desc()).limit(offset + limit))).all()
    address_ids = list({tx.deposit_address_id for tx, _ in deposit_rows if tx.deposit_address_id})
    sweep_rows = (await session.scalars(select(DepositSweep).where(
        DepositSweep.deposit_address_id.in_(address_ids)
    ).order_by(DepositSweep.created_at.desc()))).all() if address_ids else []
    latest_sweep = {}
    for sweep in sweep_rows:
        latest_sweep.setdefault(sweep.deposit_address_id, {
            "asset": sweep.asset, "status": sweep.status, "amount": str(sweep.amount),
            "funding_tx_hash": sweep.funding_tx_hash, "transfer_tx_hash": sweep.transfer_tx_hash,
            "gas_return_tx_hash": sweep.gas_return_tx_hash,
            "gas_returned_amount": str(sweep.gas_returned_amount),
            "error": sweep.error, "force": sweep.force,
        })
    for tx, user in deposit_rows:
        created = tx.block_timestamp.isoformat()
        code = f"DEP-{tx.tx_hash.removeprefix('0x')[:8].upper()}"
        items.append({
            "id": str(tx.id), "code": code,
            "customer": {"telegram_id": user.telegram_id, "username": user.username, "name": user.first_name},
            "network": tx.network, "asset": "USDT", "expected_amount": str(tx.amount),
            "credit_amount": str(tx.amount), "receiver": tx.receiver,
            "status": deposit_status(tx, get_settings().bsc_confirmations),
            "expires_at": created, "created_at": created,
            "transactions": [{"hash": tx.tx_hash, "amount": str(tx.amount),
                "confirmations": tx.confirmations, "block_number": tx.block_number,
                "block_timestamp": created, "receiver": tx.receiver}],
            "deposit_address_id": str(tx.deposit_address_id), "sweep": latest_sweep.get(tx.deposit_address_id),
            "kind": "deposit",
        })
    items.sort(key=lambda item: item["created_at"], reverse=True)
    total = invoice_total + deposit_total
    return {"items": items[offset:offset + limit], "total": total, "limit": limit, "offset": offset}


@router.post("/admin/deposit-sweeps", dependencies=[Depends(require_admin_token)])
async def admin_queue_all_deposit_sweeps(session: AsyncSession = Depends(get_session)):
    """Queue one manual sweep per eligible customer deposit address."""
    settings = get_settings()
    if not settings.bsc_sweep_enabled:
        raise HTTPException(status_code=503, detail="Deposit sweeps are disabled. Set BSC_SWEEP_ENABLED=true and restart the payment worker.")

    treasury = (settings.bsc_treasury_address or "").strip().lower()
    address_ids = list((await session.scalars(
        select(DepositAddress.id).join(
            BlockchainTransaction,
            BlockchainTransaction.deposit_address_id == DepositAddress.id,
        ).where(
            DepositAddress.network == "BEP20",
            DepositAddress.derivation_index > 0,
            BlockchainTransaction.credited_at.is_not(None),
        ).distinct()
    )).all())
    if not address_ids:
        return {"queued": 0, "already_active": 0, "awaiting_credit": 0, "already_swept": 0,
                "eligible_wallets": 0}

    # Lock addresses so two admins clicking the batch action concurrently cannot
    # create duplicate jobs for the same wallet.
    addresses = (await session.scalars(select(DepositAddress).where(
        DepositAddress.id.in_(address_ids)
    ).order_by(DepositAddress.id).with_for_update())).all()
    active_ids = set((await session.scalars(select(DepositSweep.deposit_address_id).where(
        DepositSweep.deposit_address_id.in_(address_ids),
        DepositSweep.status.in_(["QUEUED", "NEEDS_GAS", "WAITING_CONFIRMATIONS", "FUNDING", "SWEEPING", "RETURNING_GAS"]),
    ).distinct())).all())
    pending_ids = set((await session.scalars(select(BlockchainTransaction.deposit_address_id).where(
        BlockchainTransaction.deposit_address_id.in_(address_ids),
        unresolved_deposit(settings.bsc_confirmations),
    ).distinct())).all())
    credit_times = dict((await session.execute(select(
        BlockchainTransaction.deposit_address_id,
        func.max(BlockchainTransaction.credited_at),
    ).where(
        BlockchainTransaction.deposit_address_id.in_(address_ids),
        BlockchainTransaction.credited_at.is_not(None),
    ).group_by(BlockchainTransaction.deposit_address_id))).all())
    latest_sweeps = {}
    for item in (await session.scalars(select(DepositSweep).where(
        DepositSweep.deposit_address_id.in_(address_ids), DepositSweep.asset == "USDT"
    ).order_by(DepositSweep.created_at.desc()))).all():
        latest_sweeps.setdefault(item.deposit_address_id, item)

    queued = already_active = awaiting_credit = already_swept = 0
    for address in addresses:
        if address.address.lower() == treasury:
            continue
        if address.id in active_ids:
            already_active += 1
            continue
        if address.id in pending_ids:
            awaiting_credit += 1
            continue
        latest = latest_sweeps.get(address.id)
        if (latest and latest.status == "CONFIRMED" and latest.confirmed_at
                and credit_times.get(address.id) <= latest.confirmed_at):
            already_swept += 1
            continue
        session.add(DepositSweep(deposit_address_id=address.id, status="QUEUED", force=True))
        queued += 1

    if queued:
        admin = await _admin_identity(session)
        session.add(AuditLog(admin_id=admin.id, action="deposit.sweep.request_all",
                             entity_type="deposit_sweep_batch",
                             entity_id="all",
                             details={"queued": queued, "threshold_bypassed": True}))
    await session.commit()
    return {"queued": queued, "already_active": already_active,
            "awaiting_credit": awaiting_credit, "already_swept": already_swept,
            "eligible_wallets": len(addresses)}


@router.post("/admin/deposit-bnb-recoveries", dependencies=[Depends(require_admin_token)])
async def admin_queue_bnb_recovery(payload: BnbRecoveryWrite, session: AsyncSession = Depends(get_session)):
    """Queue a confirmed native BNB transfer from a registered customer deposit address."""
    try:
        sweep, address, existing, detected_amount = await queue_bnb_recovery(session, payload.tx_hash)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if address is None:
        raise HTTPException(status_code=409, detail="Recovery job has no registered deposit address")
    if not existing:
        admin = await _admin_identity(session)
        session.add(AuditLog(admin_id=admin.id, action="deposit.sweep.bnb_recovery",
                             entity_type="deposit_sweep", entity_id=str(sweep.id),
                             details={"source_tx_hash": payload.tx_hash, "address": address.address,
                                      "detected_amount_bnb": str(detected_amount)}))
        await session.commit()
    return {"id": str(sweep.id), "status": sweep.status, "already_queued": existing,
            "source_tx_hash": sweep.source_tx_hash, "receiver": address.address,
            "detected_amount_bnb": str(detected_amount)}


@router.get("/admin/deposit-bnb-recoveries", dependencies=[Depends(require_admin_token)])
async def admin_list_bnb_recoveries(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(
        select(DepositSweep, DepositAddress, User)
        .join(DepositAddress, DepositAddress.id == DepositSweep.deposit_address_id)
        .outerjoin(User, User.id == DepositAddress.user_id)
        .where(DepositSweep.asset == "BNB", DepositSweep.source_tx_hash.is_not(None))
        .order_by(DepositSweep.created_at.desc()).limit(20)
    )).all()
    return {"items": [{
        "id": str(sweep.id), "status": sweep.status, "amount_bnb": str(sweep.amount),
        "address": address.address, "source_tx_hash": sweep.source_tx_hash,
        "transfer_tx_hash": sweep.transfer_tx_hash, "error": sweep.error,
        "created_at": sweep.created_at.isoformat(),
        "customer": (user.username or user.first_name) if user else "Unknown customer",
    } for sweep, address, user in rows]}


@router.get("/admin/payments/{invoice_id}", dependencies=[Depends(require_admin_token)])
async def admin_payment_detail(invoice_id: UUID, session: AsyncSession = Depends(get_session)):
    await _expire_open_invoices(session)
    invoice = await session.get(DepositInvoice, invoice_id)
    if not invoice:
        tx = await session.get(BlockchainTransaction, invoice_id)
        if not tx or not tx.deposit_address_id or not tx.user_id:
            raise HTTPException(status_code=404, detail="Deposit record not found")
        user = await session.get(User, tx.user_id)
        wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
        credit = await session.scalar(select(WalletTransaction).where(
            WalletTransaction.idempotency_key == f"chain:BEP20:{tx.tx_hash}:{tx.event_index}"))
        created = tx.block_timestamp.isoformat()
        return {"id": str(tx.id), "code": f"DEP-{tx.tx_hash.removeprefix('0x')[:8].upper()}",
            "kind": "deposit", "status": deposit_status(tx, get_settings().bsc_confirmations),
            "network": tx.network, "asset": "USDT", "expected_amount": str(tx.amount),
            "credit_amount": str(tx.amount), "receiver": tx.receiver, "created_at": created,
            "expires_at": created,
            "customer": {"id": str(user.id), "name": user.first_name, "username": user.username, "telegram_id": user.telegram_id},
            "wallet_balance": str(wallet.balance) if wallet else "0",
            "transactions": [{"hash": tx.tx_hash, "amount": str(tx.amount), "confirmations": tx.confirmations,
                "block_number": tx.block_number, "block_timestamp": created, "receiver": tx.receiver}],
            "timeline": [{"type": "TRANSFER_OBSERVED", "created_at": created, "tx_hash": tx.tx_hash,
                          "confirmations": tx.confirmations, "block_number": tx.block_number},
                         *([{"type": "WALLET_CREDITED", "created_at": tx.credited_at.isoformat(),
                             "balance_after": str(credit.balance_after)}] if credit else [])]}
    user = await session.get(User, invoice.user_id)
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
    transactions = (await session.scalars(select(BlockchainTransaction).where(BlockchainTransaction.invoice_id == invoice.id).order_by(BlockchainTransaction.block_timestamp))).all()
    credit = await session.scalar(select(WalletTransaction).where(WalletTransaction.reference == invoice.public_code, WalletTransaction.kind == "DEPOSIT"))
    timeline = [{"type": "INVOICE_CREATED", "created_at": invoice.created_at.isoformat()}]
    timeline.extend({"type": "TRANSFER_OBSERVED", "created_at": tx.block_timestamp.isoformat(), "tx_hash": tx.tx_hash,
                     "confirmations": tx.confirmations, "block_number": tx.block_number} for tx in transactions)
    if credit: timeline.append({"type": "WALLET_CREDITED", "created_at": credit.created_at.isoformat(), "balance_after": str(credit.balance_after)})
    return {"id": str(invoice.id), "code": invoice.public_code, "status": invoice.status.value,
            "network": invoice.network, "asset": invoice.asset, "expected_amount": str(invoice.expected_amount),
            "credit_amount": str(invoice.credit_amount), "receiver": invoice.receiver,
            "created_at": invoice.created_at.isoformat(), "expires_at": invoice.expires_at.isoformat(),
            "customer": {"id": str(user.id), "name": user.first_name, "username": user.username, "telegram_id": user.telegram_id},
            "wallet_balance": str(wallet.balance) if wallet else "0", "transactions": [{"hash": tx.tx_hash,
              "amount": str(tx.amount), "confirmations": tx.confirmations, "block_number": tx.block_number,
              "block_timestamp": tx.block_timestamp.isoformat(), "receiver": tx.receiver} for tx in transactions],
            "timeline": timeline}


async def _expire_open_invoices(session: AsyncSession) -> None:
    await session.execute(update(DepositInvoice).where(
        DepositInvoice.status.in_([InvoiceStatus.OPEN, InvoiceStatus.EXPIRED]),
        DepositInvoice.expires_at <= datetime.now(UTC),
    ).values(status=InvoiceStatus.VOIDED))
    await session.commit()


async def _admin_identity(session: AsyncSession) -> Admin:
    owner_id = get_settings().telegram_owner_id
    admin = await session.scalar(select(Admin).where(Admin.telegram_id == owner_id, Admin.is_active.is_(True))) if owner_id else None
    if not admin:
        raise HTTPException(status_code=503, detail="No active owner admin is configured. Seed the configured Telegram owner before using admin actions.")
    return admin


def _order_summary(order: Order, user: User, items: list[OrderItem]) -> dict:
    return {
        "id": str(order.id), "code": order.public_code, "status": order.status.value,
        "subtotal": str(order.subtotal), "discount": str(order.discount_total), "total": str(order.total),
        "currency": order.currency, "created_at": order.created_at.isoformat(),
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "customer": {"id": str(user.id), "telegram_id": user.telegram_id, "username": user.username,
                     "name": user.first_name, "lifetime_spend": str(user.lifetime_spend)},
        "items": [{"product_id": str(item.product_id), "name": item.product_name,
                   "quantity": item.quantity, "unit_price": str(item.unit_price),
                   "delivery_mode": item.delivery_mode.value} for item in items],
    }


def _search_pattern(value: str) -> str:
    # Treat user input literally; SQL wildcards should not expand a username search.
    term = value.strip().removeprefix("@")
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _customer_search(value: str):
    pattern = _search_pattern(value)
    return or_(User.first_name.ilike(pattern, escape="\\"),
               User.username.ilike(pattern, escape="\\"),
               cast(User.telegram_id, String).ilike(pattern, escape="\\"), _uuid_match(User.id, value))


def _uuid_match(column, value: str):
    try:
        return column == UUID(value.strip())
    except ValueError:
        return False


@router.get("/admin/orders", dependencies=[Depends(require_admin_token)])
async def admin_orders(status: str | None = None, search: str = Query(default="", max_length=120),
                       limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                       pending: bool = False, customer_id: UUID | None = None,
                       session: AsyncSession = Depends(get_session)):
    query = select(Order, User).join(User, User.id == Order.user_id)
    filters = []
    if customer_id:
        filters.append(Order.user_id == customer_id)
    if pending:
        filters.append(Order.status == OrderStatus.PAID_AWAITING_ADMIN)
    elif status:
        try:
            filters.append(Order.status == OrderStatus(status))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unknown order status") from exc
    term = search.strip()
    if term:
        pattern = _search_pattern(term)
        filters.append(or_(Order.public_code.ilike(pattern, escape="\\"),
                           _uuid_match(Order.id, term), _customer_search(term),
                           Order.id.in_(select(OrderItem.order_id).where(OrderItem.product_name.ilike(pattern, escape="\\")))))
    if filters:
        query = query.where(*filters)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.execute(query.order_by(Order.created_at.desc()).offset(offset).limit(limit))).all()
    ids = [row.id for row, _ in rows]
    item_rows = (await session.scalars(select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.id))).all() if ids else []
    by_order: dict[UUID, list[OrderItem]] = {}
    for item in item_rows:
        by_order.setdefault(item.order_id, []).append(item)
    return {"items": [_order_summary(order, user, by_order.get(order.id, [])) for order, user in rows],
            "total": total, "limit": limit, "offset": offset}


@router.get("/admin/orders/{order_id}", dependencies=[Depends(require_admin_token)])
async def admin_order_detail(order_id: UUID, session: AsyncSession = Depends(get_session)):
    order = await session.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    user = await session.get(User, order.user_id)
    items = (await session.scalars(select(OrderItem).where(OrderItem.order_id == order.id))).all()
    events = (await session.scalars(select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.created_at))).all()
    delivery_content = None
    if order.delivery_content:
        delivery_content = decrypt_inventory(order.delivery_content) if order.delivery_content.startswith("gAAAA") else order.delivery_content
    return {**_order_summary(order, user, items), "delivery_content": delivery_content,
            "events": [{"type": event.event_type, "actor": event.actor, "details": event.details,
                        "created_at": event.created_at.isoformat()} for event in events]}


@router.post("/admin/orders/{order_id}/deliver", dependencies=[Depends(require_admin_token)])
async def admin_deliver_order(order_id: UUID, payload: DeliveryWrite, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if not order or order.status != OrderStatus.PAID_AWAITING_ADMIN:
        raise HTTPException(status_code=409, detail="Order is no longer awaiting admin delivery")
    user = await session.get(User, order.user_id)
    try:
        await deliver_manual_order(session, order.id, admin.id, payload.content)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.add(AuditLog(admin_id=admin.id, action="order.manual_delivery", entity_type="order",
                         entity_id=str(order.id), details={"order_code": order.public_code}))
    token = get_settings().telegram_bot_token
    if not token:
        await session.rollback()
        raise HTTPException(status_code=503, detail="Telegram bot is not configured; order was not delivered")
    bot = Bot(token)
    try:
        await bot.send_message(user.telegram_id, f"📦 Your order has been delivered!\n\nOrder: {order.public_code}\n\nDelivery:\n{payload.content}")
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(status_code=502, detail="Telegram delivery failed; order remains in the pending queue") from exc
    finally:
        await bot.session.close()
    return {"ok": True, "id": str(order.id), "status": order.status.value}


@router.get("/admin/customers", dependencies=[Depends(require_admin_token)])
async def admin_customers(search: str = Query(default="", max_length=120),
                          limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                          sort: Literal["newest", "most_transactions", "most_orders", "highest_spend", "highest_balance", "recent_activity"] = "newest",
                          activity: Literal["all", "buyers", "no_orders", "with_transactions", "funded"] = "all",
                          status: Literal["all", "active", "blocked"] = "all",
                          session: AsyncSession = Depends(get_session)):
    orders = select(Order.user_id, func.count().label("count"), func.max(Order.created_at).label("last_at")).group_by(Order.user_id).subquery()
    transactions = select(WalletTransaction.wallet_id, func.count().label("count"), func.max(WalletTransaction.created_at).label("last_at")).group_by(WalletTransaction.wallet_id).subquery()
    order_count = func.coalesce(orders.c.count, 0)
    transaction_count = func.coalesce(transactions.c.count, 0)
    # CASE works on PostgreSQL and in the isolated SQLite test database.
    last_order = func.coalesce(orders.c.last_at, User.created_at)
    last_transaction = func.coalesce(transactions.c.last_at, User.created_at)
    last_activity = case((last_order > last_transaction, last_order), else_=last_transaction)
    query = (select(User, Wallet, CustomerTier, order_count, transaction_count, last_activity)
             .outerjoin(Wallet, Wallet.user_id == User.id).outerjoin(CustomerTier, CustomerTier.id == User.tier_id)
             .outerjoin(orders, orders.c.user_id == User.id).outerjoin(transactions, transactions.c.wallet_id == Wallet.id))
    if search.strip():
        pattern = _search_pattern(search)
        query = query.where(or_(_customer_search(search), User.id.in_(
            select(Order.user_id).where(or_(Order.public_code.ilike(pattern, escape="\\"), _uuid_match(Order.id, search))))))
    if status != "all":
        query = query.where(User.is_blocked == (status == "blocked"))
    activity_filters = {"buyers": order_count > 0, "no_orders": order_count == 0,
                        "with_transactions": transaction_count > 0, "funded": Wallet.balance > 0}
    if activity != "all":
        query = query.where(activity_filters[activity])
    count = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    sorts = {"newest": User.created_at, "most_transactions": transaction_count, "most_orders": order_count,
             "highest_spend": User.lifetime_spend, "highest_balance": func.coalesce(Wallet.balance, 0), "recent_activity": last_activity}
    rows = (await session.execute(query.order_by(sorts[sort].desc(), User.id).offset(offset).limit(limit))).all()
    return {"items": [{"id": str(user.id), "telegram_id": user.telegram_id, "username": user.username,
                        "name": user.first_name, "lifetime_spend": str(user.lifetime_spend),
                        "balance": str(wallet.balance) if wallet else "0", "tier": tier.name if tier else "—",
                        "is_blocked": user.is_blocked, "order_count": orders_total, "transaction_count": tx_total,
                        "last_activity_at": last_at.isoformat(),
                        "created_at": user.created_at.isoformat()} for user, wallet, tier, orders_total, tx_total, last_at in rows],
            "total": count, "limit": limit, "offset": offset}


@router.get("/admin/customers/{customer_id}", dependencies=[Depends(require_admin_token)])
async def admin_customer_detail(customer_id: UUID, session: AsyncSession = Depends(get_session), include_history: bool = True):
    user = await session.get(User, customer_id)
    if not user: raise HTTPException(status_code=404, detail="Customer not found")
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
    tier = await session.get(CustomerTier, user.tier_id) if user.tier_id else None
    order_rows = (await session.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc()).limit(50))).all() if include_history else []
    invoices = (await session.scalars(select(DepositInvoice).where(DepositInvoice.user_id == user.id).order_by(DepositInvoice.created_at.desc()).limit(50))).all() if include_history else []
    ledger = (await session.scalars(select(WalletTransaction).where(WalletTransaction.wallet_id == wallet.id).order_by(WalletTransaction.created_at.desc()).limit(50))).all() if wallet and include_history else []
    order_count = await session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user.id)) or 0
    transaction_count = await session.scalar(select(func.count()).select_from(WalletTransaction).where(WalletTransaction.wallet_id == wallet.id)) if wallet else 0
    return {"id": str(user.id), "name": user.first_name, "username": user.username, "telegram_id": user.telegram_id, "created_at": user.created_at.isoformat(),
            "is_blocked": user.is_blocked, "order_count": order_count, "transaction_count": transaction_count,
            "lifetime_spend": str(user.lifetime_spend), "tier": tier.name if tier else "—", "balance": str(wallet.balance) if wallet else "0",
            "orders": [{"id": str(row.id), "code": row.public_code, "status": row.status.value, "total": str(row.total), "created_at": row.created_at.isoformat()} for row in order_rows],
            "deposits": [{"id": str(row.id), "code": row.public_code, "status": row.status.value, "amount": str(row.credit_amount), "created_at": row.created_at.isoformat()} for row in invoices],
            "wallet_transactions": [{"id": str(row.id), "kind": row.kind, "amount": str(row.amount), "reference": row.reference, "created_at": row.created_at.isoformat()} for row in ledger]}


@router.get("/admin/customers/{customer_id}/activity", dependencies=[Depends(require_admin_token)])
async def admin_customer_activity(customer_id: UUID,
                                  kind: Literal["orders", "wallet", "deposits", "audit"] = "orders",
                                  search: str = Query(default="", max_length=120),
                                  limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0),
                                  session: AsyncSession = Depends(get_session)):
    user = await session.get(User, customer_id)
    if not user:
        raise HTTPException(status_code=404, detail="Customer not found")
    pattern = _search_pattern(search)
    if kind == "orders":
        query = select(Order).where(Order.user_id == customer_id)
        if search.strip():
            query = query.where(or_(Order.public_code.ilike(pattern, escape="\\"), _uuid_match(Order.id, search),
                cast(Order.status, String).ilike(pattern, escape="\\"), Order.id.in_(select(OrderItem.order_id).where(OrderItem.product_name.ilike(pattern, escape="\\")))))
        total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = (await session.scalars(query.order_by(Order.created_at.desc(), Order.id).offset(offset).limit(limit))).all()
        ids = [row.id for row in rows]
        items = (await session.scalars(select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.id))).all() if ids else []
        data = [_order_summary(row, user, [item for item in items if item.order_id == row.id]) for row in rows]
    elif kind == "wallet":
        query = select(WalletTransaction).join(Wallet, Wallet.id == WalletTransaction.wallet_id).where(Wallet.user_id == customer_id)
        if search.strip():
            query = query.where(or_(WalletTransaction.kind.ilike(pattern, escape="\\"), WalletTransaction.reference.ilike(pattern, escape="\\"), _uuid_match(WalletTransaction.id, search)))
        total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = (await session.scalars(query.order_by(WalletTransaction.created_at.desc(), WalletTransaction.id).offset(offset).limit(limit))).all()
        data = [{"id": str(row.id), "kind": row.kind, "amount": str(row.amount), "balance_after": str(row.balance_after),
                 "reference": row.reference, "created_at": row.created_at.isoformat()} for row in rows]
    elif kind == "deposits":
        # Personal-address deposits have no invoice. Include both payment paths exactly once.
        invoices = select(DepositInvoice.id, DepositInvoice.public_code.label("reference"), cast(DepositInvoice.status, String).label("status"),
                          cast(DepositInvoice.credit_amount, Numeric(30, 18)).label("amount"), DepositInvoice.created_at, literal("invoice").label("source")).where(DepositInvoice.user_id == customer_id)
        transfers = select(BlockchainTransaction.id, BlockchainTransaction.tx_hash.label("reference"), BlockchainTransaction.credit_status.label("status"),
                           BlockchainTransaction.amount, BlockchainTransaction.observed_at.label("created_at"), literal("transfer").label("source")).where(
                               BlockchainTransaction.user_id == customer_id, BlockchainTransaction.invoice_id.is_(None))
        deposits = union_all(invoices, transfers).subquery()
        query = select(deposits)
        if search.strip():
            query = query.where(or_(deposits.c.reference.ilike(pattern, escape="\\"), deposits.c.status.ilike(pattern, escape="\\")))
        total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = (await session.execute(query.order_by(deposits.c.created_at.desc(), deposits.c.id).offset(offset).limit(limit))).mappings().all()
        data = [{**dict(row), "id": str(row["id"]), "amount": str(row["amount"]), "created_at": row["created_at"].isoformat()} for row in rows]
    else:
        query = select(AuditLog, Admin.telegram_id.label("admin_telegram_id")).outerjoin(Admin, Admin.id == AuditLog.admin_id).where(or_(
            (AuditLog.entity_type == "customer") & (AuditLog.entity_id == str(customer_id)),
            (AuditLog.entity_type == "order") & func.replace(AuditLog.entity_id, "-", "").in_(
                select(func.replace(cast(Order.id, String), "-", "")).where(Order.user_id == customer_id))))
        if search.strip():
            query = query.where(or_(AuditLog.action.ilike(pattern, escape="\\"), cast(AuditLog.details, String).ilike(pattern, escape="\\")))
        total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = (await session.execute(query.order_by(AuditLog.created_at.desc(), AuditLog.id).offset(offset).limit(limit))).all()
        data = [{"id": str(row.id), "action": row.action, "entity_type": row.entity_type, "entity_id": row.entity_id,
                 "admin_telegram_id": admin_id, "details": row.details, "created_at": row.created_at.isoformat()} for row, admin_id in rows]
    return {"items": data, "total": total, "limit": limit, "offset": offset}


@router.get("/admin/wallet-transactions", dependencies=[Depends(require_admin_token)])
async def admin_wallet_transactions(search: str = Query(default="", max_length=120),
                                    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                                    session: AsyncSession = Depends(get_session)):
    query = select(WalletTransaction, User).join(Wallet, Wallet.id == WalletTransaction.wallet_id).join(User, User.id == Wallet.user_id)
    if search.strip():
        pattern = _search_pattern(search)
        query = query.where(or_(WalletTransaction.reference.ilike(pattern, escape="\\"), WalletTransaction.kind.ilike(pattern, escape="\\"), _customer_search(search)))
    count = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.execute(query.order_by(WalletTransaction.created_at.desc()).offset(offset).limit(limit))).all()
    return {"items": [{"id": str(tx.id), "kind": tx.kind, "amount": str(tx.amount),
                        "balance_after": str(tx.balance_after), "reference": tx.reference,
                        "created_at": tx.created_at.isoformat(), "customer": user.username or user.first_name,
                        "telegram_id": user.telegram_id} for tx, user in rows],
            "total": count, "limit": limit, "offset": offset}


@router.post("/admin/customers/{customer_id}/wallet-adjust", dependencies=[Depends(require_admin_token)])
async def admin_adjust_wallet(customer_id: UUID, payload: WalletAdjustment, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    user = await session.get(User, customer_id)
    if not user:
        raise HTTPException(status_code=404, detail="Customer not found")
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if not wallet:
        raise HTTPException(status_code=409, detail="Customer wallet does not exist")
    key = f"admin-adjust:{customer_id}:{payload.request_id or uuid4()}"
    prior = await session.scalar(select(WalletTransaction).where(WalletTransaction.idempotency_key == key))
    if prior:
        audit = await session.scalar(select(AuditLog).where(AuditLog.entity_type == "customer", AuditLog.entity_id == str(user.id),
            AuditLog.action == "wallet.adjust", AuditLog.details["transaction_id"].as_string() == str(prior.id)))
        if not audit or any(audit.details.get(name) != value for name, value in {
            "mode": payload.mode, "requested_amount": str(payload.amount), "reason": payload.reason,
            "expected_balance": str(payload.expected_balance) if payload.expected_balance is not None else None,
        }.items()):
            raise HTTPException(status_code=409, detail="This request ID was already used for a different adjustment")
        return {"id": str(prior.id), "amount": format(prior.amount, ".18f"), "balance_after": format(prior.balance_after, ".18f")}
    if payload.expected_balance is not None and wallet.balance != payload.expected_balance:
        raise HTTPException(status_code=409, detail="The balance has changed. Refresh the customer and review the adjustment again")
    before = wallet.balance
    with localcontext() as context:
        context.prec = 60
        amount = payload.amount - before if payload.mode == "set" else payload.amount
        if before + amount > Decimal("999999999999.999999999999999999"):
            raise HTTPException(status_code=422, detail="The resulting balance exceeds the wallet limit")
    if amount == 0:
        raise HTTPException(status_code=409, detail="The wallet already has this balance")
    try:
        tx = await post_wallet_transaction(session, wallet.id, amount=amount, kind="ADMIN_ADJUSTMENT",
                                           reference=payload.reason, idempotency_key=key)
    except InsufficientBalance as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Adjustment would make the wallet balance negative") from exc
    session.add(AuditLog(admin_id=admin.id, action="wallet.adjust", entity_type="customer", entity_id=str(user.id),
                         details={"amount": str(tx.amount), "reason": payload.reason, "mode": payload.mode,
                                  "requested_amount": str(payload.amount), "balance_before": str(before), "balance_after": str(tx.balance_after),
                                  "transaction_id": str(tx.id), "expected_balance": str(payload.expected_balance) if payload.expected_balance is not None else None}))
    await session.commit()
    return {"id": str(tx.id), "amount": format(tx.amount, ".18f"), "balance_after": format(tx.balance_after, ".18f")}


@router.post("/admin/wallet-credit-by-username", dependencies=[Depends(require_admin_token)])
async def admin_credit_wallet_by_username(payload: WalletCreditByUsername, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    try:
        user = await find_credit_customer(session, payload.username)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if not wallet:
        wallet = Wallet(user_id=user.id)
        session.add(wallet)
        await session.flush()
    tx = await post_wallet_transaction(session, wallet.id, amount=payload.amount, kind="ADMIN_CREDIT",
                                       reference=payload.reason, idempotency_key=f"admin-credit:{uuid4()}")
    session.add(AuditLog(admin_id=admin.id, action="wallet.credit_by_username", entity_type="customer",
                         entity_id=str(user.id), details={"username": user.username, "amount": str(payload.amount), "reason": payload.reason}))
    await session.commit()
    return {"id": str(tx.id), "customer": user.username or user.first_name,
            "amount": str(tx.amount), "balance_after": str(tx.balance_after)}


def _coupon_row(row: Coupon, product: Product | None = None, claimed_users: int = 0) -> dict:
    return {"id": str(row.id), "code": row.code, "discount_percent": str(row.discount_percent),
            "max_uses": row.max_uses, "uses": row.uses, "uses_per_user": row.uses_per_user,
            "max_users": row.max_users, "claimed_users": claimed_users, "min_quantity": row.min_quantity,
            "condition": "bulk" if row.min_quantity > 1 else "single",
            "product_id": str(row.product_id) if row.product_id else None,
            "product_name": product.name if product else None, "product_price": str(product.price) if product else None,
            "discounted_price": str(row.discounted_price) if row.discounted_price is not None else None,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "is_active": row.is_active, "is_archived": row.is_archived, "created_at": row.created_at.isoformat()}


async def _coupon_product(session, payload: CouponWrite):
    product = await session.get(Product, payload.product_id) if payload.product_id else None
    if payload.product_id and not product:
        raise HTTPException(status_code=422, detail="Product not found")
    if product and payload.discounted_price >= product.price:
        raise HTTPException(status_code=422, detail="The discounted unit price must be lower than the product price")
    return product


async def _coupon_claimed_count(session, coupon_id):
    return await session.scalar(select(func.count()).select_from(CouponClaim).where(CouponClaim.coupon_id == coupon_id, CouponClaim.is_active.is_(True))) or 0


@router.get("/admin/coupons", dependencies=[Depends(require_admin_token)])
async def admin_coupons(search: str = Query(default="", max_length=80), include_archived: bool = False, session: AsyncSession = Depends(get_session)):
    claims = select(CouponClaim.coupon_id, func.count().label("count")).where(CouponClaim.is_active.is_(True)).group_by(CouponClaim.coupon_id).subquery()
    query = select(Coupon, Product, func.coalesce(claims.c.count, 0)).outerjoin(Product, Product.id == Coupon.product_id).outerjoin(claims, claims.c.coupon_id == Coupon.id)
    if not include_archived:
        query = query.where(Coupon.is_archived.is_(False))
    if search.strip():
        pattern = _search_pattern(search)
        query = query.where(or_(Coupon.code.ilike(pattern, escape="\\"), Product.name.ilike(pattern, escape="\\")))
    rows = (await session.execute(query.order_by(Coupon.created_at.desc(), Coupon.id))).all()
    return [_coupon_row(row, product, claimed) for row, product, claimed in rows]


@router.get("/admin/coupons/{coupon_id}", dependencies=[Depends(require_admin_token)])
async def admin_coupon_detail(coupon_id: UUID, session: AsyncSession = Depends(get_session)):
    row = await session.get(Coupon, coupon_id)
    if not row: raise HTTPException(status_code=404, detail="Coupon not found")
    product = await session.get(Product, row.product_id) if row.product_id else None
    return _coupon_row(row, product, await _coupon_claimed_count(session, row.id))


@router.post("/admin/coupons", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_coupon(payload: CouponWrite, session: AsyncSession = Depends(get_session)):
    if await session.scalar(select(Coupon.id).where(Coupon.code == payload.code)):
        raise HTTPException(status_code=409, detail="Coupon code already exists")
    product = await _coupon_product(session, payload)
    admin = await _admin_identity(session)
    row = Coupon(**payload.model_dump())
    session.add(row); await session.flush()
    session.add(AuditLog(admin_id=admin.id, action="coupon.create", entity_type="coupon", entity_id=str(row.id), details=payload.model_dump(mode="json")))
    await session.commit(); await session.refresh(row)
    return _coupon_row(row, product)


@router.patch("/admin/coupons/{coupon_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_coupon(coupon_id: UUID, payload: CouponWrite, session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(Coupon).where(Coupon.id == coupon_id).with_for_update())
    if not row: raise HTTPException(status_code=404, detail="Coupon not found")
    duplicate = await session.scalar(select(Coupon.id).where(Coupon.code == payload.code, Coupon.id != row.id))
    if duplicate: raise HTTPException(status_code=409, detail="Coupon code already exists")
    product = await _coupon_product(session, payload)
    claimed = await _coupon_claimed_count(session, row.id)
    if payload.max_users is not None and payload.max_users < claimed:
        raise HTTPException(status_code=409, detail="Disable extra customer claims before lowering the customer limit below the claimed count")
    admin = await _admin_identity(session)
    before = _coupon_row(row)
    for key, value in payload.model_dump().items(): setattr(row, key, value)
    session.add(AuditLog(admin_id=admin.id, action="coupon.update", entity_type="coupon", entity_id=str(row.id), details={"before": before, "after": payload.model_dump(mode="json")}))
    await session.commit(); await session.refresh(row)
    return _coupon_row(row, product, claimed)


@router.delete("/admin/coupons/{coupon_id}", dependencies=[Depends(require_admin_token)])
async def archive_admin_coupon(coupon_id: UUID, session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(Coupon).where(Coupon.id == coupon_id).with_for_update())
    if not row: raise HTTPException(status_code=404, detail="Coupon not found")
    admin = await _admin_identity(session)
    row.is_archived = True
    row.is_active = False
    session.add(AuditLog(admin_id=admin.id, action="coupon.archive", entity_type="coupon", entity_id=str(row.id), details={"code": row.code}))
    await session.commit()
    return {"ok": True}


@router.get("/admin/coupons/{coupon_id}/customers", dependencies=[Depends(require_admin_token)])
async def admin_coupon_customers(coupon_id: UUID, limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session)):
    coupon = await session.get(Coupon, coupon_id)
    if not coupon: raise HTTPException(status_code=404, detail="Coupon not found")
    counts = select(CouponRedemption.user_id, func.count().label("count")).where(CouponRedemption.coupon_id == coupon_id).group_by(CouponRedemption.user_id).subquery()
    query = select(CouponClaim, User, func.coalesce(counts.c.count, 0)).join(User, User.id == CouponClaim.user_id).outerjoin(counts, counts.c.user_id == CouponClaim.user_id).where(CouponClaim.coupon_id == coupon_id)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.execute(query.order_by(CouponClaim.created_at.desc(), CouponClaim.id).offset(offset).limit(limit))).all()
    return {"total": total, "items": [{"id": str(claim.id), "user_id": str(user.id), "telegram_id": user.telegram_id, "username": user.username, "name": user.first_name,
        "uses": count, "uses_limit": claim.uses_limit, "effective_limit": claim.uses_limit if claim.uses_limit is not None else coupon.uses_per_user,
        "remaining": max(0, (claim.uses_limit if claim.uses_limit is not None else coupon.uses_per_user) - count),
        "is_active": claim.is_active, "claimed_at": claim.created_at.isoformat()} for claim, user, count in rows]}


@router.patch("/admin/coupons/{coupon_id}/customers/{claim_id}", dependencies=[Depends(require_admin_token)])
async def update_coupon_customer(coupon_id: UUID, claim_id: UUID, payload: CouponClaimWrite, session: AsyncSession = Depends(get_session)):
    coupon = await session.scalar(select(Coupon).where(Coupon.id == coupon_id).with_for_update())
    claim = await session.get(CouponClaim, claim_id)
    if not coupon or not claim or claim.coupon_id != coupon.id:
        raise HTTPException(status_code=404, detail="Coupon customer not found")
    if payload.is_active and not claim.is_active and coupon.max_users is not None and await _coupon_claimed_count(session, coupon.id) >= coupon.max_users:
        raise HTTPException(status_code=409, detail="The coupon already has the maximum number of active customers")
    admin = await _admin_identity(session)
    before = {"uses_limit": claim.uses_limit, "is_active": claim.is_active}
    claim.uses_limit, claim.is_active = payload.uses_limit, payload.is_active
    session.add(AuditLog(admin_id=admin.id, action="coupon.customer_update", entity_type="customer", entity_id=str(claim.user_id),
        details={"coupon_id": str(coupon.id), "code": coupon.code, "before": before, "after": payload.model_dump()}))
    await session.commit()
    return {"ok": True}


@router.get("/admin/coupons/{coupon_id}/redemptions", dependencies=[Depends(require_admin_token)])
async def admin_coupon_redemptions(coupon_id: UUID, limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session)):
    if not await session.get(Coupon, coupon_id): raise HTTPException(status_code=404, detail="Coupon not found")
    query = select(CouponRedemption, User, Order).join(User, User.id == CouponRedemption.user_id).join(Order, Order.id == CouponRedemption.order_id).where(CouponRedemption.coupon_id == coupon_id)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.execute(query.order_by(CouponRedemption.created_at.desc(), CouponRedemption.id).offset(offset).limit(limit))).all()
    return {"total": total, "items": [{"id": str(redemption.id), "user_id": str(user.id), "username": user.username, "telegram_id": user.telegram_id,
        "order_id": str(order.id), "order_code": order.public_code, "total": str(order.total), "discount": str(order.discount_total), "created_at": redemption.created_at.isoformat()} for redemption, user, order in rows]}


@router.get("/admin/tiers", dependencies=[Depends(require_admin_token)])
async def admin_tiers(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(CustomerTier).order_by(CustomerTier.threshold))).all()
    return [{"id": str(row.id), "name": row.name, "threshold": str(row.threshold), "discount_percent": str(row.discount_percent)} for row in rows]


@router.post("/admin/tiers", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_tier(payload: TierWrite, session: AsyncSession = Depends(get_session)):
    if await session.scalar(select(CustomerTier.id).where(func.lower(CustomerTier.name) == payload.name.lower())):
        raise HTTPException(status_code=409, detail="Tier name already exists")
    admin = await _admin_identity(session)
    row = CustomerTier(**payload.model_dump()); session.add(row); await session.flush()
    session.add(AuditLog(admin_id=admin.id, action="tier.create", entity_type="customer_tier", entity_id=str(row.id), details=payload.model_dump(mode="json")))
    await session.commit()
    return {"id": str(row.id), "name": row.name, "threshold": str(row.threshold), "discount_percent": str(row.discount_percent)}


@router.put("/admin/tiers/{tier_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_tier(tier_id: UUID, payload: TierWrite, session: AsyncSession = Depends(get_session)):
    row = await session.get(CustomerTier, tier_id)
    if not row: raise HTTPException(status_code=404, detail="Tier not found")
    if await session.scalar(select(CustomerTier.id).where(func.lower(CustomerTier.name) == payload.name.lower(), CustomerTier.id != row.id)):
        raise HTTPException(status_code=409, detail="Tier name already exists")
    admin = await _admin_identity(session)
    for key, value in payload.model_dump().items(): setattr(row, key, value)
    session.add(AuditLog(admin_id=admin.id, action="tier.update", entity_type="customer_tier", entity_id=str(row.id), details=payload.model_dump(mode="json")))
    await session.commit()
    return {"id": str(row.id), "name": row.name, "threshold": str(row.threshold), "discount_percent": str(row.discount_percent)}


@router.get("/admin/broadcasts", dependencies=[Depends(require_admin_token)])
async def admin_broadcasts(limit: int = Query(default=50, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(Broadcast).order_by(Broadcast.created_at.desc()).limit(limit))).all()
    result = []
    for row in rows:
        counts = (await session.execute(select(BroadcastDelivery.status, func.count()).where(BroadcastDelivery.broadcast_id == row.id).group_by(BroadcastDelivery.status))).all()
        result.append({"id": str(row.id), "message": row.message, "status": row.status, "created_at": row.created_at.isoformat(),
                       "counts": {status: count for status, count in counts}, "recipients": sum(count for _, count in counts)})
    return result


@router.get("/admin/broadcasts/audience", dependencies=[Depends(require_admin_token)])
async def admin_broadcast_audience(tier_id: UUID | None = None, session: AsyncSession = Depends(get_session)):
    query = select(func.count()).select_from(User).where(User.is_blocked.is_(False))
    if tier_id:
        if not await session.get(CustomerTier, tier_id): raise HTTPException(status_code=404, detail="Customer tier not found")
        query = query.where(User.tier_id == tier_id)
    return {"recipients": await session.scalar(query) or 0}


@router.get("/admin/broadcasts/{broadcast_id}", dependencies=[Depends(require_admin_token)])
async def admin_broadcast_detail(broadcast_id: UUID, session: AsyncSession = Depends(get_session)):
    row = await session.get(Broadcast, broadcast_id)
    if not row: raise HTTPException(status_code=404, detail="Broadcast not found")
    counts = (await session.execute(select(BroadcastDelivery.status, func.count()).where(BroadcastDelivery.broadcast_id == row.id).group_by(BroadcastDelivery.status))).all()
    return {"id": str(row.id), "message": row.message, "status": row.status, "created_at": row.created_at.isoformat(),
            "counts": {status: count for status, count in counts}, "recipients": sum(count for _, count in counts)}


@router.post("/admin/broadcasts", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_broadcast(payload: BroadcastWrite, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    users_query = select(User).where(User.is_blocked.is_(False))
    if payload.audience_tier_id:
        if not await session.get(CustomerTier, payload.audience_tier_id): raise HTTPException(status_code=404, detail="Customer tier not found")
        users_query = users_query.where(User.tier_id == payload.audience_tier_id)
    users = (await session.scalars(users_query)).all()
    row = Broadcast(message=payload.message, status="QUEUED" if users else "COMPLETED", created_by=admin.id)
    session.add(row); await session.flush()
    session.add_all([BroadcastDelivery(broadcast_id=row.id, user_id=user.id, status="PENDING") for user in users])
    session.add(AuditLog(admin_id=admin.id, action="broadcast.create", entity_type="broadcast", entity_id=str(row.id), details={"recipients": len(users)}))
    await session.commit()
    return {"id": str(row.id), "status": row.status, "recipients": len(users)}


@router.get("/admin/replacements", dependencies=[Depends(require_admin_token)])
async def admin_replacements(status: str | None = None, limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session)):
    query = select(ReplacementRequest, User, OrderItem).join(User, User.id == ReplacementRequest.user_id).join(OrderItem, OrderItem.id == ReplacementRequest.order_item_id)
    if status: query = query.where(ReplacementRequest.status == status.upper())
    rows = (await session.execute(query.order_by(ReplacementRequest.created_at.desc()).offset(offset).limit(limit))).all()
    return [{"id": str(row.id), "status": row.status, "reason": row.reason, "resolution": row.resolution,
             "created_at": row.created_at.isoformat(), "customer": user.username or user.first_name,
             "telegram_id": user.telegram_id, "product": item.product_name, "quantity": item.quantity,
             "order_id": str(item.order_id)} for row, user, item in rows]


@router.get("/admin/replacements/{request_id}", dependencies=[Depends(require_admin_token)])
async def admin_replacement_detail(request_id: UUID, session: AsyncSession = Depends(get_session)):
    result = (await session.execute(select(ReplacementRequest, User, OrderItem).join(User, User.id == ReplacementRequest.user_id)
        .join(OrderItem, OrderItem.id == ReplacementRequest.order_item_id).where(ReplacementRequest.id == request_id))).first()
    if not result: raise HTTPException(status_code=404, detail="Replacement request not found")
    row, user, item = result
    return {"id": str(row.id), "status": row.status, "reason": row.reason, "resolution": row.resolution,
            "created_at": row.created_at.isoformat(), "customer": user.username or user.first_name,
            "telegram_id": user.telegram_id, "product": item.product_name, "quantity": item.quantity,
            "order_id": str(item.order_id)}


@router.patch("/admin/replacements/{request_id}", dependencies=[Depends(require_admin_token)])
async def resolve_admin_replacement(request_id: UUID, payload: ReplacementResolution, session: AsyncSession = Depends(get_session)):
    row = await session.get(ReplacementRequest, request_id)
    if not row: raise HTTPException(status_code=404, detail="Replacement request not found")
    admin = await _admin_identity(session)
    row.status, row.resolution = payload.status, payload.resolution.strip()
    session.add(AuditLog(admin_id=admin.id, action="replacement.resolve", entity_type="replacement", entity_id=str(row.id), details={"status": row.status}))
    await session.commit()
    return {"id": str(row.id), "status": row.status, "resolution": row.resolution}


@router.get("/admin/audit-logs", dependencies=[Depends(require_admin_token)])
async def admin_audit_logs(limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).offset(offset).limit(limit))).all()
    return [{"id": str(row.id), "admin_id": str(row.admin_id) if row.admin_id else None, "action": row.action,
             "entity_type": row.entity_type, "entity_id": row.entity_id, "details": row.details,
             "created_at": row.created_at.isoformat()} for row in rows]


@router.get("/admin/roles", dependencies=[Depends(require_admin_token)])
async def admin_roles(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(AdminRole).order_by(AdminRole.name))).all()
    return [{"id": str(row.id), "name": row.name, "permissions": row.permissions} for row in rows]


@router.post("/admin/roles", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_role(payload: RoleWrite, session: AsyncSession = Depends(get_session)):
    if await session.scalar(select(AdminRole.id).where(func.lower(AdminRole.name) == payload.name.strip().lower())):
        raise HTTPException(status_code=409, detail="Role name already exists")
    admin = await _admin_identity(session)
    role = AdminRole(name=payload.name.strip(), permissions=sorted(set(payload.permissions)))
    session.add(role); await session.flush()
    session.add(AuditLog(admin_id=admin.id, action="role.create", entity_type="role", entity_id=str(role.id), details={"name": role.name}))
    await session.commit()
    return {"id": str(role.id), "name": role.name, "permissions": role.permissions}


@router.put("/admin/roles/{role_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_role(role_id: UUID, payload: RoleWrite, session: AsyncSession = Depends(get_session)):
    role = await session.get(AdminRole, role_id)
    if not role: raise HTTPException(status_code=404, detail="Role not found")
    if role.name == "OWNER": raise HTTPException(status_code=409, detail="The owner role is protected")
    admin = await _admin_identity(session)
    role.name, role.permissions = payload.name.strip(), sorted(set(payload.permissions))
    session.add(AuditLog(admin_id=admin.id, action="role.update", entity_type="role", entity_id=str(role.id), details={"name": role.name}))
    await session.commit()
    return {"id": str(role.id), "name": role.name, "permissions": role.permissions}


@router.get("/admin/admins", dependencies=[Depends(require_admin_token)])
async def admin_list(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(Admin, AdminRole).join(AdminRole, AdminRole.id == Admin.role_id).order_by(Admin.telegram_id))).all()
    return [{"id": str(admin.id), "telegram_id": admin.telegram_id, "role_id": str(role.id),
             "role": role.name, "is_active": admin.is_active} for admin, role in rows]


@router.post("/admin/admins", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin(payload: AdminWrite, session: AsyncSession = Depends(get_session)):
    if not await session.get(AdminRole, payload.role_id): raise HTTPException(status_code=404, detail="Role not found")
    if await session.scalar(select(Admin.id).where(Admin.telegram_id == payload.telegram_id)):
        raise HTTPException(status_code=409, detail="That Telegram account is already an admin")
    actor = await _admin_identity(session)
    row = Admin(**payload.model_dump()); session.add(row); await session.flush()
    session.add(AuditLog(admin_id=actor.id, action="admin.create", entity_type="admin", entity_id=str(row.id), details={"telegram_id": row.telegram_id}))
    await session.commit()
    return {"id": str(row.id), "telegram_id": row.telegram_id, "role_id": str(row.role_id), "is_active": row.is_active}


@router.patch("/admin/admins/{admin_id}", dependencies=[Depends(require_admin_token)])
async def update_admin(admin_id: UUID, payload: AdminWrite, session: AsyncSession = Depends(get_session)):
    row = await session.get(Admin, admin_id)
    if not row: raise HTTPException(status_code=404, detail="Admin not found")
    if not await session.get(AdminRole, payload.role_id): raise HTTPException(status_code=404, detail="Role not found")
    if row.telegram_id == get_settings().telegram_owner_id and not payload.is_active:
        raise HTTPException(status_code=409, detail="The configured owner cannot be disabled")
    actor = await _admin_identity(session)
    row.telegram_id, row.role_id, row.is_active = payload.telegram_id, payload.role_id, payload.is_active
    session.add(AuditLog(admin_id=actor.id, action="admin.update", entity_type="admin", entity_id=str(row.id), details={"active": row.is_active, "role_id": str(row.role_id)}))
    await session.commit()
    return {"id": str(row.id), "telegram_id": row.telegram_id, "role_id": str(row.role_id), "is_active": row.is_active}


@router.get("/admin/reports", dependencies=[Depends(require_admin_token)])
async def admin_reports(days: int = Query(default=30, ge=1, le=365), session: AsyncSession = Depends(get_session)):
    start = datetime.now(UTC) - timedelta(days=days)
    paid = [OrderStatus.FULFILLED, OrderStatus.PAID_AWAITING_ADMIN]
    total_revenue = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.created_at >= start, Order.status.in_(paid))) or 0
    order_count = await session.scalar(select(func.count()).select_from(Order).where(Order.created_at >= start)) or 0
    customers = await session.scalar(select(func.count()).select_from(User).where(User.created_at >= start)) or 0
    product_rows = (await session.execute(select(OrderItem.product_name, func.sum(OrderItem.quantity), func.sum(OrderItem.unit_price * OrderItem.quantity))
        .join(Order, Order.id == OrderItem.order_id).where(Order.created_at >= start, Order.status.in_(paid))
        .group_by(OrderItem.product_name).order_by(func.sum(OrderItem.quantity).desc()).limit(20))).all()
    daily_rows = (await session.execute(select(func.date(Order.created_at), func.count(), func.coalesce(func.sum(Order.total), 0))
        .where(Order.created_at >= start, Order.status.in_(paid)).group_by(func.date(Order.created_at)).order_by(func.date(Order.created_at)))).all()
    return {"period_days": days, "revenue": str(total_revenue), "orders": order_count, "new_customers": customers,
            "average_order_value": str(Decimal(total_revenue) / order_count if order_count else Decimal("0")),
            "daily": [{"date": str(day), "orders": count, "revenue": str(revenue)} for day, count, revenue in daily_rows],
            "top_products": [{"name": name, "quantity": int(quantity or 0), "revenue": str(revenue or 0)} for name, quantity, revenue in product_rows]}


class MaintenanceWrite(BaseModel):
    enabled: bool
    message: str = Field(default=DEFAULT_MESSAGE, min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def clean_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Maintenance message is required")
        return value.strip()


@router.get("/admin/maintenance", dependencies=[Depends(require_admin_token)])
async def admin_maintenance(session: AsyncSession = Depends(get_session)):
    return await load_maintenance(session)


@router.put("/admin/maintenance", dependencies=[Depends(require_admin_token)])
async def update_admin_maintenance(payload: MaintenanceWrite, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    result = await set_maintenance(session, admin.id, enabled=payload.enabled, message=payload.message)
    await session.commit()
    return result


@router.get("/admin/settings", dependencies=[Depends(require_admin_token)])
async def admin_settings(session: AsyncSession = Depends(get_session)):
    cfg = get_settings()
    stored = (await session.scalars(select(Setting).where(Setting.secret.is_(False)).order_by(Setting.key))).all()
    return {"runtime": {"app_env": cfg.app_env, "bsc_chain_id": cfg.bsc_chain_id, "bsc_rpc_configured": bool(cfg.bsc_endpoints),
                         "usdt_contract_configured": bool(cfg.usdt_bep20_contract), "usdt_receiver_configured": bool(cfg.usdt_bep20_receiver_address),
                         "ltc_provider": cfg.ltc_provider, "ltc_provider_configured": bool(cfg.ltc_rpc_url or cfg.ltc_xpub),
                         "telegram_bot_configured": bool(cfg.telegram_bot_token), "required_channel": cfg.required_channel_username,
                         "channel_membership_required": True, "payment_poll_interval": cfg.payment_poll_interval},
            "stored": [{"key": row.key, "value": row.value} for row in stored]}


class ResellerApiSwitch(BaseModel):
    enabled: bool


@router.get("/admin/reseller-api", dependencies=[Depends(require_admin_token)])
async def get_reseller_api_setting(session: AsyncSession = Depends(get_session)):
    return {"enabled": await reseller_enabled(session)}


@router.put("/admin/reseller-api", dependencies=[Depends(require_admin_token)])
async def set_reseller_api_setting(payload: ResellerApiSwitch, session: AsyncSession = Depends(get_session)):
    admin = await _admin_identity(session)
    setting = await session.scalar(select(Setting).where(Setting.key == "reseller_api_enabled").with_for_update())
    if setting:
        setting.value = "true" if payload.enabled else "false"
    else:
        session.add(Setting(key="reseller_api_enabled", value="true" if payload.enabled else "false", secret=False))
    session.add(AuditLog(admin_id=admin.id, action="reseller_api.toggle", entity_type="setting",
                         entity_id="reseller_api_enabled", details={"enabled": payload.enabled}))
    await session.commit()
    return {"enabled": payload.enabled}


@router.get("/admin/health", dependencies=[Depends(require_admin_token)])
async def admin_health(session: AsyncSession = Depends(get_session)):
    cfg = get_settings()
    await session.execute(text("SELECT 1"))
    services = {"api": "healthy", "database": "healthy", "telegram_bot": "not_configured" if not cfg.telegram_bot_token else "checking",
                "required_channel": "not_configured" if not cfg.telegram_bot_token else "checking",
                "payment_worker": "unknown", "broadcast_worker": "unknown", "redis": "unknown",
                "bsc_rpc": "not_configured" if not cfg.bsc_endpoints else "checking",
                "ltc_provider": "not_configured" if not (cfg.ltc_rpc_url or cfg.ltc_xpub) else "configured_unverified"}
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(cfg.redis_url, socket_connect_timeout=1, socket_timeout=1)
        await redis.ping(); await redis.aclose(); services["redis"] = "healthy"
    except Exception:
        services["redis"] = "unavailable"
    details: dict[str, object] = {}
    if cfg.bsc_endpoints:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=4) as client:
                chain_response = await client.post(cfg.bsc_endpoints[0], json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []})
                block_response = await client.post(cfg.bsc_endpoints[0], json={"jsonrpc": "2.0", "id": 2, "method": "eth_blockNumber", "params": []})
                chain_data, block_data = chain_response.json(), block_response.json()
            if chain_response.is_success and block_response.is_success and "result" in chain_data and "result" in block_data:
                connected_chain = int(chain_data["result"], 16)
                services["bsc_rpc"] = "healthy" if connected_chain == cfg.bsc_chain_id else "incorrect_chain"
                details["bsc_rpc"] = {"chain_id": connected_chain, "expected_chain_id": cfg.bsc_chain_id,
                                       "latest_block": int(block_data["result"], 16)}
            else: services["bsc_rpc"] = "unavailable"
        except Exception: services["bsc_rpc"] = "unavailable"
    if cfg.telegram_bot_token:
        bot = Bot(cfg.telegram_bot_token)
        try:
            identity = await bot.get_me()
            services["telegram_bot"] = "healthy"
            details["telegram_bot"] = {"username": identity.username}
            try:
                membership = await bot.get_chat_member(cfg.required_channel_username, identity.id)
                services["required_channel"] = "healthy" if membership.status in {"administrator", "creator"} else "admin_permission_required"
                details["required_channel"] = {"channel": cfg.required_channel_username, "bot_status": membership.status}
            except Exception:
                services["required_channel"] = "unavailable"
                details["required_channel"] = {"channel": cfg.required_channel_username, "action": "Add the bot as a channel administrator"}
        except Exception:
            services["telegram_bot"] = "unavailable"
            services["required_channel"] = "unavailable"
        finally: await bot.session.close()
    return {"services": services, "details": details, "checked_at": datetime.now(UTC).isoformat()}


@router.get("/admin/search", dependencies=[Depends(require_admin_token)])
async def admin_global_search(q: str = Query(min_length=2, max_length=100), session: AsyncSession = Depends(get_session)):
    term = _search_pattern(q)
    orders = (await session.scalars(select(Order).join(User, User.id == Order.user_id).where(or_(
        Order.public_code.ilike(term, escape="\\"), _uuid_match(Order.id, q), _customer_search(q)
    )).order_by(Order.created_at.desc(), Order.id).limit(8))).all()
    customers = (await session.scalars(select(User).where(_customer_search(q)).order_by(User.created_at.desc(), User.id).limit(8))).all()
    products = (await session.scalars(select(Product).where(Product.name.ilike(term, escape="\\")).order_by(Product.id).limit(8))).all()
    return {"orders": [{"id": str(row.id), "label": row.public_code, "status": row.status.value} for row in orders],
            "customers": [{"id": str(row.id), "label": row.username or row.first_name, "telegram_id": row.telegram_id} for row in customers],
            "products": [{"id": str(row.id), "label": row.name, "price": str(row.price)} for row in products]}


def _admin_product_data(product: Product, inventory_count: int = 0) -> dict:
    return {"id": str(product.id), "category_id": str(product.category_id) if product.category_id else None, "name": product.name,
            "emoji": product.emoji, "emoji_id": product.emoji_id,
            "restock_emoji": product.restock_emoji, "restock_emoji_id": product.restock_emoji_id,
            "description": product.description, "announcement_message": product.announcement_message,
            "restock_message": product.restock_message,
            "delivery_instructions": product.delivery_instructions, "price": str(product.price), "currency": product.currency,
            "delivery_mode": product.delivery_mode.value, "warranty_days": product.warranty_days,
            "is_active": product.is_active, "reseller_enabled": product.reseller_enabled,
            "inventory_count": inventory_count}


async def _admin_product_data_with_stock(session: AsyncSession, products: list[Product]) -> list[dict]:
    if not products:
        return []
    counts = (await session.execute(
        select(InventoryItem.product_id, func.count())
        .where(InventoryItem.product_id.in_([product.id for product in products]),
               InventoryItem.status == InventoryStatus.AVAILABLE)
        .group_by(InventoryItem.product_id)
    )).all()
    stock = {product_id: count for product_id, count in counts}
    tiers = (await session.scalars(select(ProductBulkPrice).where(ProductBulkPrice.product_id.in_([product.id for product in products])).order_by(ProductBulkPrice.min_quantity))).all()
    by_product: dict[UUID, list[dict]] = {}
    for tier in tiers:
        by_product.setdefault(tier.product_id, []).append({"min_quantity": tier.min_quantity, "unit_price": str(tier.unit_price)})
    return [{**_admin_product_data(product, stock.get(product.id, 0)), "bulk_prices": by_product.get(product.id, [])} for product in products]


async def _queue_product_notice(session: AsyncSession, admin: Admin, product: Product, message: str, action: str) -> int:
    recipients = (await session.scalars(select(User.id).where(User.is_blocked.is_(False)))).all()
    if not recipients:
        return 0
    broadcast = Broadcast(message=message, status="QUEUED", created_by=admin.id,
                          product_id=product.id, product_action=action)
    session.add(broadcast)
    await session.flush()
    session.add_all([BroadcastDelivery(broadcast_id=broadcast.id, user_id=user_id, status="PENDING")
                     for user_id in recipients])
    return len(recipients)


@router.get("/admin/categories", dependencies=[Depends(require_admin_token)])
async def admin_categories(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(Category).order_by(Category.sort_order, Category.name))).all()
    return [{"id": str(row.id), "name": row.name, "emoji": row.emoji, "is_active": row.is_active} for row in rows]


@router.post("/admin/categories", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_category(payload: CategoryWrite, session: AsyncSession = Depends(get_session)):
    if await session.scalar(select(Category.id).where(func.lower(Category.name) == payload.name.lower())):
        raise HTTPException(status_code=409, detail="A category with that name already exists")
    admin = await _admin_identity(session)
    category = Category(name=payload.name, emoji=payload.emoji)
    session.add(category)
    await session.flush()
    session.add(AuditLog(admin_id=admin.id, action="category.create", entity_type="category", entity_id=str(category.id), details={"name": category.name}))
    await session.commit()
    await session.refresh(category)
    return {"id": str(category.id), "name": category.name, "emoji": category.emoji}


@router.patch("/admin/categories/{category_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_category(category_id: UUID, payload: CategoryWrite, session: AsyncSession = Depends(get_session)):
    category = await session.get(Category, category_id)
    if not category: raise HTTPException(status_code=404, detail="Category not found")
    duplicate = await session.scalar(select(Category.id).where(func.lower(Category.name) == payload.name.lower(), Category.id != category.id))
    if duplicate: raise HTTPException(status_code=409, detail="A category with that name already exists")
    admin = await _admin_identity(session)
    category.name, category.emoji = payload.name, payload.emoji
    session.add(AuditLog(admin_id=admin.id, action="category.update", entity_type="category", entity_id=str(category.id), details={"name": category.name}))
    await session.commit()
    return {"id": str(category.id), "name": category.name, "emoji": category.emoji}


@router.patch("/admin/categories/{category_id}/status", dependencies=[Depends(require_admin_token)])
async def set_admin_category_status(category_id: UUID, payload: CategoryStatusWrite, session: AsyncSession = Depends(get_session)):
    category = await session.get(Category, category_id)
    if not category: raise HTTPException(status_code=404, detail="Category not found")
    admin = await _admin_identity(session)
    category.is_active = payload.is_active
    session.add(AuditLog(admin_id=admin.id, action="category.status", entity_type="category", entity_id=str(category.id), details={"is_active": category.is_active}))
    await session.commit()
    return {"id": str(category.id), "is_active": category.is_active}


@router.delete("/admin/categories/{category_id}", dependencies=[Depends(require_admin_token)])
async def delete_admin_category(category_id: UUID, session: AsyncSession = Depends(get_session)):
    category = await session.scalar(select(Category).where(Category.id == category_id).with_for_update())
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    product_count = await session.scalar(select(func.count()).select_from(Product).where(Product.category_id == category.id)) or 0
    if product_count:
        raise HTTPException(status_code=409, detail="This category still contains products. Move or delete them before deleting the category.")
    admin = await _admin_identity(session)
    session.add(AuditLog(admin_id=admin.id, action="category.delete", entity_type="category",
                         entity_id=str(category.id), details={"name": category.name}))
    await session.delete(category)
    await session.commit()
    return {"id": str(category_id), "deleted": True}


@router.get("/admin/bot-ui", dependencies=[Depends(require_admin_token)])
async def get_admin_bot_ui(session: AsyncSession = Depends(get_session)):
    return await load_bot_ui(session)


@router.get("/admin/bot-ui/emojis", dependencies=[Depends(require_admin_token)])
async def get_admin_emoji_pack(pack: str = Query(min_length=1, max_length=96)):
    allowed_packs = {
        "RestrictedEmoji", "FinanceEmoji", "AkundingBrandLogos_by_Akunding_store_bot", "ADROITPACKE",
        "IconsPack3", "tgiosicons", "foxford_edu_emoji", "SberCX_emoji", "TONEmoji",
    }
    if pack not in allowed_packs:
        raise HTTPException(status_code=400, detail="Choose one of the configured public emoji packs")
    token = get_settings().telegram_bot_token
    if not token:
        raise HTTPException(status_code=503, detail="Telegram bot token is not configured")
    bot = Bot(token)
    try:
        sticker_set = await bot.get_sticker_set(name=pack)
    except TelegramBadRequest as exc:
        raise HTTPException(status_code=502, detail="Telegram could not load that emoji pack") from exc
    finally:
        await bot.session.close()
    return {
        "name": sticker_set.name,
        "title": sticker_set.title,
        "count": len(sticker_set.stickers),
        "stickers": [{"id": sticker.custom_emoji_id or sticker.file_unique_id,
                      "emoji": sticker.emoji or "◉", "animated": sticker.is_animated,
                      "video": sticker.is_video} for sticker in sticker_set.stickers],
    }


@router.patch("/admin/bot-ui", dependencies=[Depends(require_admin_token)])
async def update_admin_bot_ui(payload: BotUIWrite, session: AsyncSession = Depends(get_session)):
    button_ids = [button.id for button in payload.buttons]
    if len(set(button_ids)) != len(button_ids):
        raise HTTPException(status_code=422, detail="Each menu button needs a unique ID")
    setting = await session.scalar(select(Setting).where(Setting.key == "bot_ui"))
    admin = await _admin_identity(session)
    value = json.dumps(payload.model_dump(), ensure_ascii=False)
    if setting:
        setting.value = value
    else:
        session.add(Setting(key="bot_ui", value=value, secret=False))
    session.add(AuditLog(admin_id=admin.id, action="bot_ui.update", entity_type="setting", entity_id="bot_ui", details={"button_count": len(payload.buttons)}))
    await session.commit()
    return await load_bot_ui(session)


@router.get("/admin/products", dependencies=[Depends(require_admin_token)])
async def admin_products(session: AsyncSession = Depends(get_session)):
    products = (await session.scalars(select(Product).order_by(Product.name))).all()
    return await _admin_product_data_with_stock(session, products)


@router.delete("/admin/products/{product_id}", dependencies=[Depends(require_admin_token)])
async def delete_admin_product(product_id: UUID, session: AsyncSession = Depends(get_session)):
    product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update())
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    order_count = await session.scalar(select(func.count()).select_from(OrderItem).where(OrderItem.product_id == product.id)) or 0
    if order_count:
        raise HTTPException(status_code=409, detail="This product is part of order history and cannot be deleted. Disable it to remove it from the shop.")
    assigned_stock_count = await session.scalar(select(func.count()).select_from(InventoryItem).where(
        InventoryItem.product_id == product.id, InventoryItem.order_id.is_not(None))) or 0
    if assigned_stock_count:
        raise HTTPException(status_code=409, detail="This product has inventory linked to an order and cannot be deleted.")
    admin = await _admin_identity(session)
    await session.execute(delete(InventoryItem).where(InventoryItem.product_id == product.id))
    session.add(AuditLog(admin_id=admin.id, action="product.delete", entity_type="product",
                         entity_id=str(product.id), details={"name": product.name}))
    await session.delete(product)
    await session.commit()
    return {"id": str(product_id), "deleted": True}


@router.post("/admin/products", status_code=201, dependencies=[Depends(require_admin_token)])
async def create_admin_product(payload: ProductWrite, session: AsyncSession = Depends(get_session)):
    category = await session.get(Category, payload.category_id) if payload.category_id else None
    if payload.category_id and (not category or not category.is_active):
        raise HTTPException(status_code=422, detail="Choose an active category")
    values = payload.model_dump(exclude={"bulk_prices"})
    admin = await _admin_identity(session)
    product = Product(**values, currency="USD", is_active=True)
    session.add(product)
    await session.flush()
    if payload.bulk_prices:
        session.add_all([ProductBulkPrice(product_id=product.id, **tier.model_dump()) for tier in payload.bulk_prices])
    session.add(AuditLog(admin_id=admin.id, action="product.create", entity_type="product", entity_id=str(product.id), details={"name": product.name}))
    await _queue_product_notice(
        session, admin, product,
        product_added_notice(product, 0),
        "details",
    )
    await session.commit()
    await session.refresh(product)
    return {**_admin_product_data(product), "bulk_prices": [{"min_quantity": tier.min_quantity, "unit_price": str(tier.unit_price)} for tier in payload.bulk_prices or []]}


@router.patch("/admin/products/{product_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_product(product_id: UUID, payload: ProductWrite, session: AsyncSession = Depends(get_session)):
    product = await session.scalar(select(Product).where(Product.id == product_id)
                                   .options(selectinload(Product.bulk_prices)).with_for_update())
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    category = await session.get(Category, payload.category_id) if payload.category_id else None
    if payload.category_id and (not category or not category.is_active):
        raise HTTPException(status_code=422, detail="Choose an active category")
    admin = await _admin_identity(session)
    for key, value in payload.model_dump(exclude={"bulk_prices"}).items():
        setattr(product, key, value)
    if payload.bulk_prices is not None:
        # Reuse rows with the same quantity: INSERTs are flushed before orphan
        # DELETEs, so replacing every row violates (product_id, min_quantity).
        existing = {tier.min_quantity: tier for tier in product.bulk_prices}
        tiers = []
        for tier in payload.bulk_prices:
            row = existing.get(tier.min_quantity)
            if row is None:
                row = ProductBulkPrice(product_id=product.id, **tier.model_dump())
            else:
                row.unit_price = tier.unit_price
            tiers.append(row)
        product.bulk_prices = tiers
    session.add(AuditLog(admin_id=admin.id, action="product.update", entity_type="product", entity_id=str(product.id), details={"name": product.name}))
    await session.commit()
    await session.refresh(product)
    return (await _admin_product_data_with_stock(session, [product]))[0]


@router.patch("/admin/products/{product_id}/status", dependencies=[Depends(require_admin_token)])
async def set_admin_product_status(product_id: UUID, payload: ProductStatusWrite, session: AsyncSession = Depends(get_session)):
    product = await session.get(Product, product_id)
    if not product: raise HTTPException(status_code=404, detail="Product not found")
    admin = await _admin_identity(session)
    product.is_active = payload.is_active
    session.add(AuditLog(admin_id=admin.id, action="product.status", entity_type="product", entity_id=str(product.id), details={"is_active": product.is_active}))
    await session.commit()
    return {"id": str(product.id), "is_active": product.is_active}


@router.post("/admin/products/{product_id}/stock", dependencies=[Depends(require_admin_token)])
async def add_admin_product_stock(product_id: UUID, payload: StockImport, session: AsyncSession = Depends(get_session)):
    product = await session.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    admin = await _admin_identity(session)
    fingerprints = [inventory_fingerprint(value) for value in payload.items]
    existing = set((await session.scalars(
        select(InventoryItem.payload_fingerprint).where(InventoryItem.payload_fingerprint.in_(fingerprints))
    )).all()) if fingerprints else set()
    added = 0
    seen = set(existing)
    for value, fingerprint in zip(payload.items, fingerprints):
        if fingerprint in seen:
            continue
        await add_inventory_item(session, product.id, value)
        seen.add(fingerprint)
        added += 1
    session.add(AuditLog(admin_id=admin.id, action="inventory.import", entity_type="product", entity_id=str(product.id), details={"added": added, "duplicates": len(payload.items) - added}))
    available = await session.scalar(select(func.count()).select_from(InventoryItem).where(
        InventoryItem.product_id == product.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
    if added and product.is_active:
        await _queue_product_notice(
            session, admin, product,
            stock_added_notice(product, added, available),
            "buy",
        )
    await session.commit()
    return {"added": added, "skipped_duplicates": len(payload.items) - added, "available_stock": available}


@router.get("/admin/products/{product_id}/stock", dependencies=[Depends(require_admin_token)])
async def admin_product_stock(product_id: UUID, limit: int = Query(default=100, ge=1, le=500),
                              offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session)):
    if not await session.get(Product, product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    rows = (await session.scalars(select(InventoryItem).where(
        InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE
    ).order_by(InventoryItem.created_at.desc()).offset(offset).limit(limit))).all()
    total = await session.scalar(select(func.count()).select_from(InventoryItem).where(
        InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
    return {"items": [{"id": str(row.id), "value": decrypt_inventory(row.encrypted_payload),
                       "created_at": row.created_at.isoformat()} for row in rows],
            "total": total, "limit": limit, "offset": offset}


@router.patch("/admin/products/{product_id}/stock/{item_id}", dependencies=[Depends(require_admin_token)])
async def update_admin_stock_item(product_id: UUID, item_id: UUID, payload: StockItemWrite,
                                  session: AsyncSession = Depends(get_session)):
    item = await session.scalar(select(InventoryItem).where(
        InventoryItem.id == item_id, InventoryItem.product_id == product_id
    ).with_for_update())
    if not item:
        raise HTTPException(status_code=404, detail="Stock item not found")
    if item.status != InventoryStatus.AVAILABLE:
        raise HTTPException(status_code=409, detail="Only available stock can be edited")
    fingerprint = inventory_fingerprint(payload.value)
    duplicate = await session.scalar(select(InventoryItem.id).where(
        InventoryItem.payload_fingerprint == fingerprint, InventoryItem.id != item.id))
    if duplicate:
        raise HTTPException(status_code=409, detail="That stock item already exists")
    admin = await _admin_identity(session)
    item.encrypted_payload = encrypt_inventory(payload.value)
    item.payload_fingerprint = fingerprint
    session.add(AuditLog(admin_id=admin.id, action="inventory.update", entity_type="inventory_item",
                         entity_id=str(item.id), details={"product_id": str(product_id)}))
    await session.commit()
    return {"id": str(item.id), "updated": True}


@router.delete("/admin/products/{product_id}/stock/{item_id}", dependencies=[Depends(require_admin_token)])
async def delete_admin_stock_item(product_id: UUID, item_id: UUID, session: AsyncSession = Depends(get_session)):
    item = await session.scalar(select(InventoryItem).where(
        InventoryItem.id == item_id, InventoryItem.product_id == product_id
    ).with_for_update())
    if not item:
        raise HTTPException(status_code=404, detail="Stock item not found")
    if item.status != InventoryStatus.AVAILABLE:
        raise HTTPException(status_code=409, detail="Only available stock can be deleted")
    admin = await _admin_identity(session)
    session.add(AuditLog(admin_id=admin.id, action="inventory.delete", entity_type="inventory_item",
                         entity_id=str(item.id), details={"product_id": str(product_id)}))
    await session.delete(item)
    available = await session.scalar(select(func.count()).select_from(InventoryItem).where(
        InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
    await session.commit()
    return {"id": str(item_id), "deleted": True, "available_stock": available}


@router.delete("/admin/products/{product_id}/stock", dependencies=[Depends(require_admin_token)])
async def delete_all_admin_stock(product_id: UUID, session: AsyncSession = Depends(get_session)):
    product = await session.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    admin = await _admin_identity(session)
    result = await session.execute(delete(InventoryItem).where(
        InventoryItem.product_id == product_id,
        InventoryItem.status == InventoryStatus.AVAILABLE,
    ))
    deleted = result.rowcount or 0
    session.add(AuditLog(admin_id=admin.id, action="inventory.delete_all", entity_type="product",
                         entity_id=str(product_id), details={"deleted": deleted}))
    await session.commit()
    return {"deleted": deleted, "available_stock": 0}
