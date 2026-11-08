from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class DeliveryMode(str, enum.Enum):
    AUTO = "AUTO"
    MANUAL_ADMIN = "MANUAL_ADMIN"


class InventoryStatus(str, enum.Enum):
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    SOLD = "SOLD"
    DISABLED = "DISABLED"


class OrderStatus(str, enum.Enum):
    PAID_AWAITING_ADMIN = "PAID_AWAITING_ADMIN"
    FULFILLED = "FULFILLED"
    CANCELLED = "CANCELLED"
    REFUNDED = "REFUNDED"


class InvoiceStatus(str, enum.Enum):
    OPEN = "OPEN"
    CONFIRMING = "CONFIRMING"
    CREDITED = "CREDITED"
    EXPIRED = "EXPIRED"
    VOIDED = "VOIDED"
    UNDERPAID = "UNDERPAID"


class IDMixin:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class User(Base, IDMixin, TimestampMixin):
    __tablename__ = "users"
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str] = mapped_column(String(128), default="Customer")
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    lifetime_spend: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"), nullable=False)
    tier_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer_tiers.id", ondelete="SET NULL"))
    referred_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    referral_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referral_credits: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"), nullable=False)
    channel_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_channel: Mapped[str | None] = mapped_column(String(128))
    wallet: Mapped[Wallet | None] = relationship(back_populates="user", uselist=False)


class AdminRole(Base, IDMixin, TimestampMixin):
    __tablename__ = "admin_roles"
    name: Mapped[str] = mapped_column(String(64), unique=True)
    permissions: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)


class Admin(Base, IDMixin, TimestampMixin):
    __tablename__ = "admins"
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admin_roles.id", ondelete="RESTRICT"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Category(Base, IDMixin, TimestampMixin):
    __tablename__ = "categories"
    name: Mapped[str] = mapped_column(String(120), unique=True)
    emoji: Mapped[str] = mapped_column(String(34), default="🛍")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Product(Base, IDMixin, TimestampMixin):
    __tablename__ = "products"
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(180))
    emoji: Mapped[str] = mapped_column(String(16), default="✨", nullable=False)
    emoji_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    restock_emoji: Mapped[str] = mapped_column(String(16), default="✅", nullable=False)
    restock_emoji_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    announcement_message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    restock_message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    delivery_instructions: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    delivery_mode: Mapped[DeliveryMode] = mapped_column(Enum(DeliveryMode), default=DeliveryMode.AUTO)
    warranty_days: Mapped[int] = mapped_column(Integer, default=7)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    reseller_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bulk_prices: Mapped[list[ProductBulkPrice]] = relationship(cascade="all, delete-orphan")
    __table_args__ = (CheckConstraint("price >= 0", name="ck_product_price_nonnegative"),)


class ProductBulkPrice(Base, IDMixin):
    __tablename__ = "product_bulk_prices"
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    min_quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    __table_args__ = (UniqueConstraint("product_id", "min_quantity"), CheckConstraint("min_quantity > 1 AND unit_price >= 0"))


class InventoryItem(Base, IDMixin, TimestampMixin):
    __tablename__ = "inventory_items"
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"), index=True)
    encrypted_payload: Mapped[str] = mapped_column(Text)
    payload_fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[InventoryStatus] = mapped_column(Enum(InventoryStatus), default=InventoryStatus.AVAILABLE, index=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    __table_args__ = (Index("ix_inventory_available", "product_id", "status"),)


class Wallet(Base, IDMixin, TimestampMixin):
    __tablename__ = "wallets"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), unique=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(30, 18), default=Decimal("0"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    user: Mapped[User] = relationship(back_populates="wallet")
    __table_args__ = (CheckConstraint("balance >= 0", name="ck_wallet_nonnegative"),)


class WalletTransaction(Base, IDMixin):
    __tablename__ = "wallet_transactions"
    wallet_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("wallets.id", ondelete="RESTRICT"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    amount: Mapped[Decimal] = mapped_column(Numeric(30, 18))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(30, 18))
    reference: Mapped[str] = mapped_column(String(120))
    idempotency_key: Mapped[str] = mapped_column(String(180), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerCredential(Base, IDMixin, TimestampMixin):
    __tablename__ = "reseller_credentials"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Order(Base, IDMixin, TimestampMixin):
    __tablename__ = "orders"
    public_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=True)
    status: Mapped[OrderStatus] = mapped_column(Enum(OrderStatus), index=True)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    discount_total: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    total: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_content: Mapped[str | None] = mapped_column(Text)
    items: Mapped[list[OrderItem]] = relationship(cascade="all, delete-orphan")


class OrderItem(Base, IDMixin):
    __tablename__ = "order_items"
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    product_name: Mapped[str] = mapped_column(String(180))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    delivery_mode: Mapped[DeliveryMode] = mapped_column(Enum(DeliveryMode))


class OrderEvent(Base, IDMixin):
    __tablename__ = "order_events"
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(48))
    actor: Mapped[str] = mapped_column(String(80))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DepositInvoice(Base, IDMixin, TimestampMixin):
    __tablename__ = "deposit_invoices"
    public_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    network: Mapped[str] = mapped_column(String(16), index=True)
    asset: Mapped[str] = mapped_column(String(16))
    expected_amount: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    credit_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    receiver: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[InvoiceStatus] = mapped_column(Enum(InvoiceStatus), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)
    credit_notice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkout_product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"))
    checkout_quantity: Mapped[int | None] = mapped_column(Integer)
    checkout_order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    __table_args__ = (UniqueConstraint("network", "receiver", "expected_amount", name="uq_invoice_payment_amount"),)


class DepositAddress(Base, IDMixin, TimestampMixin):
    __tablename__ = "deposit_addresses"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    network: Mapped[str] = mapped_column(String(16))
    asset: Mapped[str] = mapped_column(String(16))
    address: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    derivation_index: Mapped[int] = mapped_column(Integer, unique=True)
    __table_args__ = (UniqueConstraint("user_id", "network", name="uq_deposit_address_user_network"),)


class DepositSweep(Base, IDMixin, TimestampMixin):
    __tablename__ = "deposit_sweeps"
    deposit_address_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deposit_addresses.id", ondelete="RESTRICT"), index=True)
    asset: Mapped[str] = mapped_column(String(16), default="USDT", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", index=True)
    source_tx_hash: Mapped[str | None] = mapped_column(String(128), unique=True)
    force: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(30, 18), default=Decimal("0"), nullable=False)
    funding_tx_hash: Mapped[str | None] = mapped_column(String(128))
    funding_raw_transaction: Mapped[str | None] = mapped_column(Text)
    transfer_tx_hash: Mapped[str | None] = mapped_column(String(128))
    transfer_raw_transaction: Mapped[str | None] = mapped_column(Text)
    gas_return_tx_hash: Mapped[str | None] = mapped_column(String(128))
    gas_return_raw_transaction: Mapped[str | None] = mapped_column(Text)
    gas_returned_amount: Mapped[Decimal] = mapped_column(Numeric(30, 18), default=Decimal("0"), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BlockchainTransaction(Base, IDMixin):
    __tablename__ = "blockchain_transactions"
    network: Mapped[str] = mapped_column(String(16))
    tx_hash: Mapped[str] = mapped_column(String(128))
    event_index: Mapped[int] = mapped_column(Integer, default=0)
    receiver: Mapped[str] = mapped_column(String(128), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(30, 18))
    confirmations: Mapped[int] = mapped_column(Integer, default=0)
    block_number: Mapped[int] = mapped_column(Integer, nullable=False)
    block_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    block_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deposit_invoices.id", ondelete="SET NULL"), index=True)
    deposit_address_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deposit_addresses.id", ondelete="SET NULL"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credit_notice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credit_status: Mapped[str] = mapped_column(String(24), default="PENDING", nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("network", "tx_hash", "event_index", name="uq_chain_event"),)


class Coupon(Base, IDMixin, TimestampMixin):
    __tablename__ = "coupons"
    code: Mapped[str] = mapped_column(String(48), unique=True)
    discount_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    max_uses: Mapped[int | None] = mapped_column(Integer)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"), index=True)
    discounted_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    uses_per_user: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    max_users: Mapped[int | None] = mapped_column(Integer)
    min_quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    __table_args__ = (
        CheckConstraint("discount_percent >= 0 AND discount_percent <= 100", name="ck_coupon_percent"),
        CheckConstraint("uses_per_user BETWEEN 1 AND 100 AND min_quantity BETWEEN 1 AND 100", name="ck_coupon_limits"),
        CheckConstraint("max_users IS NULL OR max_users > 0", name="ck_coupon_users"),
        CheckConstraint("discounted_price IS NULL OR (discounted_price >= 0 AND product_id IS NOT NULL)", name="ck_coupon_price"),
    )


class CouponClaim(Base, IDMixin, TimestampMixin):
    __tablename__ = "coupon_claims"
    coupon_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("coupons.id", ondelete="RESTRICT"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    uses_limit: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("coupon_id", "user_id", name="uq_coupon_claim_user"),
                      CheckConstraint("uses_limit IS NULL OR uses_limit BETWEEN 0 AND 100", name="ck_coupon_claim_uses"))


class CouponRedemption(Base, IDMixin):
    __tablename__ = "coupon_redemptions"
    coupon_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("coupons.id", ondelete="RESTRICT"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint("coupon_id", "order_id", name="uq_coupon_redemption_order"),
                      Index("ix_coupon_redemption_user", "coupon_id", "user_id"))


class CustomerTier(Base, IDMixin, TimestampMixin):
    __tablename__ = "customer_tiers"
    name: Mapped[str] = mapped_column(String(48), unique=True)
    threshold: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    discount_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))


class Broadcast(Base, IDMixin, TimestampMixin):
    __tablename__ = "broadcasts"
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", index=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("admins.id", ondelete="RESTRICT"))
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    product_action: Mapped[str] = mapped_column(String(16), default="buy", nullable=False)


class BroadcastDelivery(Base, IDMixin):
    __tablename__ = "broadcast_deliveries"
    broadcast_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("broadcasts.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("broadcast_id", "user_id"),)


class ReplacementRequest(Base, IDMixin, TimestampMixin):
    __tablename__ = "replacement_requests"
    order_item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("order_items.id", ondelete="RESTRICT"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="PENDING", index=True)
    resolution: Mapped[str | None] = mapped_column(Text)


class Setting(Base, IDMixin, TimestampMixin):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(96), unique=True)
    value: Mapped[str] = mapped_column(Text)
    secret: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLog(Base, IDMixin):
    __tablename__ = "audit_logs"
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(96), index=True)
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
