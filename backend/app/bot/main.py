import asyncio
from html import escape
import json
import hashlib
import logging
from math import ceil
import secrets
import re
from html import unescape
from io import BytesIO
from decimal import Decimal, InvalidOperation
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BufferedInputFile, BotCommand, CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, KeyboardButton
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.bot_ui import load_bot_ui
from app.core.db import SessionLocal
from app.models.entities import Admin, AdminRole, AuditLog, Broadcast, BroadcastDelivery, Category, DeliveryMode, DepositInvoice, InventoryItem, InventoryStatus, InvoiceStatus, Order, OrderEvent, OrderItem, OrderStatus, Product, ResellerCredential, Setting, User, Wallet, WalletTransaction
from app.services.orders import purchase_product, quote_purchase
from app.services.customers import find_credit_customer, sync_customer_identity
from app.bot.membership import CustomerAccessMiddleware, channel_username
from app.services.telegram_orders import delivered_order_message
from app.services.payments.invoices import create_bep20_invoice, format_payment_amount
from app.services.payments.addresses import get_or_create_bsc_deposit_address, register_bsc_webhook_address
from app.services.inventory import add_inventory_item, decrypt_inventory, encrypt_inventory, inventory_fingerprint
from app.services.catalog import custom_emoji_markup, format_warranty, product_added_notice, stock_added_notice, render_product_text, button_emoji_parts
from app.services.wallet import post_wallet_transaction
from app.services.maintenance import load_maintenance, set_maintenance

logging.basicConfig(level=logging.INFO)
dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
dp.message.outer_middleware(CustomerAccessMiddleware())
dp.callback_query.outer_middleware(CustomerAccessMiddleware())
invoice_timer_tasks: set[asyncio.Task] = set()
REFERRAL_REWARD = Decimal("0.20")
REFERRAL_CAP = Decimal("3.00")
REFERRAL_LIMIT = 150


def _markup_has_custom_emoji(markup) -> bool:
    if not markup:
        return False
    for field in ("inline_keyboard", "keyboard"):
        rows = getattr(markup, field, None)
        if rows and any(getattr(button, "icon_custom_emoji_id", None) for row in rows for button in row):
            return True
    return False


def _markup_without_custom_emoji(markup):
    if not markup:
        return markup
    for field in ("inline_keyboard", "keyboard"):
        rows = getattr(markup, field, None)
        if rows:
            clean_rows = [[button.model_copy(update={"icon_custom_emoji_id": None})
                           if getattr(button, "icon_custom_emoji_id", None) else button
                           for button in row] for row in rows]
            return markup.model_copy(update={field: clean_rows})
    return markup


async def _call_with_custom_emoji_fallback(call, text: str, kwargs: dict):
    try:
        return await call(text, **kwargs)
    except TelegramBadRequest as exc:
        # Unchanged edits and unrelated API errors must never strip valid icons.
        error = str(exc).lower()
        if not any(reason in error for reason in ("emoji", "document_invalid", "button_icon_invalid", "can't parse entities")):
            raise
        markup = kwargs.get("reply_markup")
        if not ("<tg-emoji" in text or _markup_has_custom_emoji(markup)):
            raise
        retry_kwargs = {**kwargs, "reply_markup": _markup_without_custom_emoji(markup)}
        fallback_text = re.sub(r'<tg-emoji\s+emoji-id="\d+"[^>]*>(.*?)</tg-emoji>', r"\1", text, flags=re.DOTALL)
        return await call(fallback_text, **retry_kwargs)


async def _edit_if_changed(message: Message, text: str, **kwargs) -> None:
    try:
        await _call_with_custom_emoji_fallback(message.edit_text, text, kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


class DepositAmount(StatesGroup):
    waiting_custom = State()


class ProductQuantity(StatesGroup):
    waiting_custom = State()


class ProductCheckout(StatesGroup):
    coupon_choice = State()
    coupon_code = State()
    review = State()


class ProductCreate(StatesGroup):
    name = State()
    price = State()
    delivery_mode = State()
    warranty_days = State()
    description = State()
    instructions = State()
    category = State()
    product_emoji = State()
    restock_emoji = State()
    stock = State()


class ProductEdit(StatesGroup):
    field = State()


class StockEdit(StatesGroup):
    value = State()


class StockAdd(StatesGroup):
    items = State()


def quick_menu(ui: dict) -> ReplyKeyboardMarkup:
    buttons = [item for item in ui["buttons"] if item.get("enabled") and item.get("action") != "url"]
    width = ui["buttons_per_row"]
    keyboard = []
    for start in range(0, min(len(buttons), 6), width):
        keyboard.append([KeyboardButton(
            text=item["quick_label"],
            style=item.get("style") or None)
                         for item in buttons[start:start + width]])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose a menu below",
    )


def icon_button(text: str, key: str, *, callback_data: str | None = None,
                url: str | None = None, style: str | None = None,
                emoji_id: str | None = None, fallback_emoji: str = "") -> InlineKeyboardButton:
    kwargs = button_emoji_parts(text, emoji_id, fallback_emoji)
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def format_wallet_balance(value: Decimal | int | str) -> str:
    amount = Decimal(value)
    rendered = format(amount.normalize(), "f")
    if "." not in rendered:
        return rendered + ".00"
    decimals = len(rendered.partition(".")[2])
    return rendered + ("0" if decimals == 1 else "")


def inline_menu(ui: dict) -> InlineKeyboardMarkup:
    visible = [button for button in ui["buttons"] if button.get("enabled")]
    width = ui["buttons_per_row"]
    rows = []
    for start in range(0, len(visible), width):
        row = []
        for button in visible[start:start + width]:
            action = button["action"]
            kwargs = {"url": button.get("url")} if action == "url" else {"callback_data": action}
            row.append(icon_button(button["label"], button["id"], **kwargs,
                                   style=button.get("style") or None,
                                   emoji_id=button.get("emoji_id") or None,
                                   fallback_emoji=button.get("emoji", "")))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu_icon_id(ui: dict, key: str) -> str | None:
    return next((button.get("emoji_id") for button in ui["buttons"]
                 if button.get("id") == key and str(button.get("emoji_id", "")).isdigit()), None)


def menu_icon_emoji(ui: dict, key: str) -> str:
    return next((button.get("emoji", "") for button in ui["buttons"] if button.get("id") == key), "")


def _product_item_rows(products: list[Product], stock_counts: dict, ui: dict, scope: str) -> list[list[InlineKeyboardButton]]:
    rows = []
    for product in products:
        stock_label = str(stock_counts.get(product.id, 0)) if product.delivery_mode.value == "AUTO" else "∞"
        name = product.name if len(product.name) <= 36 else product.name[:33].rstrip() + "…"
        label = f"{name} · ${product.price:.2f} · 📦 {stock_label}"[:64]
        available = stock_counts.get(product.id, 0)
        style = "success" if product.delivery_mode.value != "AUTO" or available else "danger"
        rows.append([icon_button(label, "shop", callback_data=f"product:{product.id}:{scope}", style=style,
                                 emoji_id=product.emoji_id or menu_icon_id(ui, "shop"),
                                 fallback_emoji=product.emoji or menu_icon_emoji(ui, "shop"))])
    return rows


async def _uncategorized_products(session, offset: int = 0):
    total = await session.scalar(select(func.count()).select_from(Product).where(
        Product.is_active.is_(True), Product.category_id.is_(None))) or 0
    products = (await session.scalars(select(Product).where(
        Product.is_active.is_(True), Product.category_id.is_(None)).order_by(Product.name).offset(offset).limit(10))).all()
    counts = {product.id: await session.scalar(select(func.count()).select_from(InventoryItem).where(
        InventoryItem.product_id == product.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0 for product in products}
    return products, counts, total


def welcome_text(name: str, ui: dict) -> str:
    style = ui.get("text_style", "standard")

    def render_emojis(value: str) -> str:
        rendered = escape(value)
        for item in sorted(ui.get("text_emojis", []), key=lambda entry: len(entry.get("emoji", "")), reverse=True):
            emoji, emoji_id = item.get("emoji", ""), str(item.get("emoji_id", ""))
            if emoji and emoji_id.isdigit():
                rendered = rendered.replace(escape(emoji), f'<tg-emoji emoji-id="{emoji_id}">{escape(emoji)}</tg-emoji>')
        return re.sub(r":([0-9]{1,32}):",
                      lambda match: custom_emoji_markup("✨", match.group(1)), rendered)

    def format_text(value: str) -> str:
        safe = render_emojis(value)
        if style == "bold":
            return f"<b>{safe}</b>"
        if style == "italic":
            return f"<i>{safe}</i>"
        if style == "blockquote":
            return f"<blockquote>{safe}</blockquote>"
        return safe

    content = {
        "title": f"<b>{render_emojis(ui['welcome_title'].replace('{brand}', ui['brand_name']))}</b>",
        "greeting": format_text(ui["greeting"].replace("{name}", name)),
        "intro": format_text(ui["intro"]),
        "features": "<blockquote>" + "\n".join(render_emojis(line) for line in ui["feature_lines"]) + "</blockquote>",
        "prompt": format_text(ui["prompt"]),
    }
    return "\n\n".join(content[key] for key in ui["text_order"] if content.get(key))


def _invoice_caption(code: str, invoice_amount: Decimal, credit_amount: Decimal, receiver: str,
                     expires: datetime, timer_text: str, product_payment: bool = False) -> str:
    return (f"💰 Deposit invoice `{code}`\n\nSend exactly `{format_payment_amount(invoice_amount)}` USDT on BNB Smart Chain (BEP20)"
            f"\nAddress: `{receiver}`\n{'Product payment' if product_payment else 'Wallet credit'}: `${credit_amount:.2f}`\nExpires: {expires:%Y-%m-%d %H:%M UTC}"
            f"\n⏳ {timer_text}\n\n{'Your purchase is placed after network confirmations.' if product_payment else 'Credit appears after network confirmations.'}")


async def _update_invoice_timer(bot: Bot, chat_id: int, message_id: int, invoice_id: UUID) -> None:
    while True:
        async with SessionLocal() as session:
            invoice = await session.get(DepositInvoice, invoice_id)
            if not invoice:
                return
            code = invoice.public_code
            invoice_amount = invoice.expected_amount
            credit_amount = invoice.credit_amount
            receiver = invoice.receiver
            expires = invoice.expires_at
            status = invoice.status
            product_payment = bool(invoice.checkout_product_id)
            checkout_order_id = invoice.checkout_order_id

        now = datetime.now(UTC)
        seconds_left = max(0, ceil((expires - now).total_seconds()))
        if status == InvoiceStatus.CREDITED:
            timer_text = (f"Payment confirmed · purchase completed" if checkout_order_id else
                          ("Payment confirmed · order payment added to your wallet" if product_payment else
                           f"Payment confirmed · ${credit_amount:.2f} credited to your wallet"))
            finished = True
        elif status == InvoiceStatus.CONFIRMING:
            timer_text = "Payment detected · waiting for network confirmations"
            finished = False
        elif status == InvoiceStatus.UNDERPAID:
            timer_text = "Payment amount needs review · contact support"
            finished = True
        elif status == InvoiceStatus.EXPIRED or seconds_left == 0:
            timer_text = "Invoice expired · do not send funds"
            finished = True
        else:
            hours, remainder = divmod(seconds_left, 3600)
            minutes, seconds = divmod(remainder, 60)
            timer_text = f"Time remaining: {hours:02}:{minutes:02}:{seconds:02}"
            finished = False

        caption = _invoice_caption(code, invoice_amount, credit_amount, receiver, expires, timer_text, product_payment)
        try:
            await bot.edit_message_caption(chat_id=chat_id, message_id=message_id,
                                           caption=caption, parse_mode="Markdown")
        except TelegramBadRequest as exc:
            logging.info("Invoice timer stopped for %s (%s)", code, type(exc).__name__)
            return
        if finished:
            return
        await asyncio.sleep(30 if status == InvoiceStatus.CONFIRMING else min(30, seconds_left))


def _start_invoice_timer(bot: Bot, chat_id: int, message_id: int, invoice_id: UUID) -> None:
    task = asyncio.create_task(_update_invoice_timer(bot, chat_id, message_id, invoice_id))
    invoice_timer_tasks.add(task)
    task.add_done_callback(invoice_timer_tasks.discard)


async def _send_deposit_invoice(message: Message, invoice_id: UUID, invoice_amount: Decimal,
                                receiver: str, code: str, expires: datetime, credit_amount: Decimal,
                                product_payment: bool = False) -> None:
    import qrcode

    raw_amount = int(invoice_amount * Decimal(10**18))
    qr = qrcode.make(f"ethereum:{get_settings().usdt_bep20_contract}@{get_settings().bsc_chain_id}/transfer?address={receiver}&uint256={raw_amount}")
    output = BytesIO()
    qr.save(output, format="PNG")
    photo = BufferedInputFile(output.getvalue(), filename="deposit-qr.png")
    seconds_left = max(0, ceil((expires - datetime.now(UTC)).total_seconds()))
    hours, remainder = divmod(seconds_left, 3600)
    minutes, seconds = divmod(remainder, 60)
    timer_text = f"Time remaining: {hours:02}:{minutes:02}:{seconds:02}"
    sent = await message.answer_photo(photo, caption=_invoice_caption(
        code, invoice_amount, credit_amount, receiver, expires, timer_text, product_payment), parse_mode="Markdown")
    async with SessionLocal() as session, session.begin():
        invoice = await session.get(DepositInvoice, invoice_id)
        if invoice:
            invoice.telegram_chat_id = sent.chat.id
            invoice.telegram_message_id = sent.message_id
    _start_invoice_timer(sent.bot, sent.chat.id, sent.message_id, invoice_id)


async def _resume_invoice_timers(bot: Bot) -> None:
    recent_cutoff = datetime.now(UTC) - timedelta(days=1)
    async with SessionLocal() as session:
        invoices = (await session.scalars(select(DepositInvoice).where(
            DepositInvoice.telegram_chat_id.is_not(None),
            DepositInvoice.telegram_message_id.is_not(None),
            DepositInvoice.created_at >= recent_cutoff,
        ))).all()
        invoice_refs = [(invoice.telegram_chat_id, invoice.telegram_message_id, invoice.id) for invoice in invoices]
    for chat_id, message_id, invoice_id in invoice_refs:
        _start_invoice_timer(bot, chat_id, message_id, invoice_id)
    if invoice_refs:
        logging.info("Resumed %s recent invoice timer(s)", len(invoice_refs))


@dp.message(CommandStart())
async def start(message: Message, command: CommandObject) -> None:
    await _open_start(message, message.from_user, command.args or "")


@dp.callback_query(F.data == "membership:verify")
async def verify_membership(query: CallbackQuery, state: FSMContext) -> None:
    # CustomerAccessMiddleware has checked live membership for this update.
    data = await state.get_data()
    await state.clear()
    await _open_start(query.message, query.from_user, data.get("pending_start_args", ""), verified=True)
    await query.answer("Membership verified. Welcome!")


async def _open_start(message: Message, sender, start_args: str, *, verified: bool = False) -> None:
    name = sender.first_name if sender else "there"
    if sender:
        referral_telegram_id = None
        args = start_args or ""
        if args.startswith("ref_") and args[4:].isdigit():
            referral_telegram_id = int(args[4:])
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == sender.id).with_for_update())
            if not user:
                user = User(telegram_id=sender.id, username=sender.username,
                            first_name=sender.first_name or "Customer")
                session.add(user)
                await session.flush()
                session.add(Wallet(user_id=user.id))
                if referral_telegram_id and referral_telegram_id != sender.id:
                    referrer = await session.scalar(select(User).where(
                        User.telegram_id == referral_telegram_id).with_for_update())
                    if referrer and referrer.referral_count < REFERRAL_LIMIT and referrer.referral_credits < REFERRAL_CAP:
                        user.referred_by_id = referrer.id
                        referrer.referral_count += 1
                        if referrer.referral_count % 10 == 0:
                            reward = min(REFERRAL_REWARD, REFERRAL_CAP - referrer.referral_credits)
                            wallet = await session.scalar(select(Wallet).where(Wallet.user_id == referrer.id).with_for_update())
                            if not wallet:
                                wallet = Wallet(user_id=referrer.id)
                                session.add(wallet)
                                await session.flush()
                            await post_wallet_transaction(
                                session, wallet.id, amount=reward, kind="REFERRAL_REWARD",
                                reference=f"Referral reward · {referrer.referral_count} signups",
                                idempotency_key=f"referral:{referrer.id}:{referrer.referral_count}",
                            )
                            referrer.referral_credits += reward
            else:
                await sync_customer_identity(session, sender)
                if not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                    session.add(Wallet(user_id=user.id))
            if verified:
                user.channel_verified_at = datetime.now(UTC)
                user.verified_channel = channel_username()
    async with SessionLocal() as session:
        ui = await load_bot_ui(session)
    await _call_with_custom_emoji_fallback(
        message.answer, welcome_text(name, ui),
        {"reply_markup": inline_menu(ui), "parse_mode": "HTML"},
    )
    if ui["quick_menu_enabled"]:
        await _call_with_custom_emoji_fallback(
            message.answer, "Quick menu", {"reply_markup": quick_menu(ui)},
        )


@dp.message(Command("shop"))
async def shop(message: Message) -> None:
    async with SessionLocal() as session:
        categories = (await session.scalars(select(Category).where(Category.is_active.is_(True)).order_by(Category.sort_order, Category.name))).all()
        uncategorized_products, stock_counts, uncategorized_total = await _uncategorized_products(session)
        ui = await load_bot_ui(session)
    if not categories:
        await _show_all_product_page(message, page=0)
        return
    rows = []
    width = ui["buttons_per_row"]
    for start in range(0, len(categories), width):
        rows.append([icon_button(c.name, "category", callback_data=f"category:{c.id}:0",
                                 emoji_id=c.emoji.strip(":") if c.emoji.strip(":").isdigit() else None,
                                 fallback_emoji=c.emoji if not c.emoji.strip(":").isdigit() else "🛍") for c in categories[start:start + width]])
    rows.extend(_product_item_rows(uncategorized_products, stock_counts, ui, "u"))
    if uncategorized_total > 10:
        pages = (uncategorized_total + 9) // 10
        rows.append([InlineKeyboardButton(text=f"1/{pages}", callback_data="page:noop"),
                     icon_button("Next ›", "shop", callback_data="products:uncategorized:1")])
    rows.append([icon_button("↻ Refresh", "shop", callback_data="shop:home"), icon_button("Home", "home", callback_data="home", emoji_id=menu_icon_id(ui, "home"))])
    await _call_with_custom_emoji_fallback(
        message.answer, "<b>Shop</b>\n\nChoose a category or product:",
        {"reply_markup": InlineKeyboardMarkup(inline_keyboard=rows), "parse_mode": "HTML"})


async def _show_product_page(target, *, page: int, category_id: UUID | None, title: str | None = None) -> None:
    page = max(0, page)
    async with SessionLocal() as session:
        condition = Product.category_id == category_id if category_id else Product.category_id.is_(None)
        query = select(Product).where(Product.is_active.is_(True), condition).order_by(Product.name)
        total = await session.scalar(select(func.count()).select_from(Product).where(Product.is_active.is_(True), condition)) or 0
        products = (await session.scalars(query.offset(page * 10).limit(10))).all()
        stock_counts = {}
        for product in products:
            stock_counts[product.id] = await session.scalar(select(func.count()).select_from(InventoryItem).where(
                InventoryItem.product_id == product.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
        category = await session.get(Category, category_id) if category_id else None
        has_categories = bool(await session.scalar(select(func.count()).select_from(Category).where(Category.is_active.is_(True))))
        ui = await load_bot_ui(session)
    rows = _product_item_rows(products, stock_counts, ui, "c" if category_id else "u")
    pages = max(1, (total + 9) // 10)
    if pages > 1:
        nav = []
        if page > 0:
            route = f"category:{category_id}:{page - 1}" if category_id else f"products:uncategorized:{page - 1}"
            nav.append(icon_button("‹ Previous", "back", callback_data=route))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="page:noop"))
        if page + 1 < pages:
            route = f"category:{category_id}:{page + 1}" if category_id else f"products:uncategorized:{page + 1}"
            nav.append(icon_button("Next ›", "shop", callback_data=route))
        rows.append(nav)
    if category_id:
        rows.append([icon_button("‹ Categories", "back", callback_data="shop:home"),
                     icon_button("↻ Refresh", "shop", callback_data=f"category:{category_id}:{page}"),
                     icon_button("⌂ Home", "home", callback_data="home")])
    elif has_categories:
        rows.append([icon_button("‹ Categories", "back", callback_data="shop:home"),
                     icon_button("↻ Refresh", "shop", callback_data=f"products:uncategorized:{page}"),
                     icon_button("⌂ Home", "home", callback_data="home")])
    else:
        rows.append([icon_button("↻ Refresh", "shop", callback_data=f"products:uncategorized:{page}"), icon_button("⌂ Home", "home", callback_data="home")])
    heading = title or (category.name if category else "Products")
    text = f"<b>{escape(heading)}</b>\n\n<i>{total} products · page {page + 1} of {pages}. Tap one to see details.</i>" if total else f"<b>{escape(heading)}</b>\n\nNo products are available yet."
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if isinstance(target, Message):
        await _call_with_custom_emoji_fallback(
            target.answer, text, {"reply_markup": markup, "parse_mode": "HTML"})
    else:
        await _edit_if_changed(target.message, text, reply_markup=markup, parse_mode="HTML")
        await target.answer()


@dp.message(Command("wallet"))
async def wallet_command(message: Message) -> None:
    if not message.from_user:
        return
    async with SessionLocal() as session:
        wallet = await session.scalar(select(Wallet).join(User).where(User.telegram_id == message.from_user.id))
        balance = wallet.balance if wallet else 0
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Add funds · USDT BEP20", callback_data="wallet:funds")],
        [InlineKeyboardButton(text="🏠 Home", callback_data="home")],
    ])
    await message.answer(f"💰 Wallet balance: ${format_wallet_balance(balance)}", reply_markup=keyboard)


@dp.callback_query(F.data == "wallet:home")
async def wallet_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        wallet = await session.scalar(select(Wallet).join(User).where(User.telegram_id == query.from_user.id))
        balance = wallet.balance if wallet else 0
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Add funds · USDT BEP20", callback_data="wallet:funds")],
        [InlineKeyboardButton(text="🏠 Home", callback_data="home")],
    ])
    await _edit_if_changed(query.message, f"💰 Wallet balance: ${format_wallet_balance(balance)}", reply_markup=keyboard)
    await query.answer()


@dp.callback_query(F.data == "wallet:funds")
async def choose_deposit(query: CallbackQuery) -> None:
    if not query.from_user:
        return
    try:
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first to create your wallet.")
            if not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                session.add(Wallet(user_id=user.id))
                await session.flush()
            address = await get_or_create_bsc_deposit_address(session, user.id)
            deposit_address = address.address
    except (ValueError, RuntimeError) as exc:
        await query.answer(str(exc), show_alert=True)
        return
    try:
        await register_bsc_webhook_address(deposit_address)
    except Exception as exc:
        logging.warning("Could not sync BSC deposit address to Alchemy webhook (%s)", type(exc).__name__)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Copy Address", copy_text=CopyTextButton(text=deposit_address))],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="wallet:home"), InlineKeyboardButton(text="🏠 Home", callback_data="home")],
    ])
    await _edit_if_changed(query.message,
        "💰 <b>Deposit via USDT (BEP20)</b>\n\n"
        "Min deposit: 0.01 USDT\nMax per transfer: 10,000 USDT\n\n"
        "Send USDT on BNB Smart Chain to your personal deposit address:\n\n"
        f"<code>{deposit_address}</code>\n\n"
        "✅ Any valid USDT transfer to this address is detected automatically and credited after network confirmations.\n"
        "⚠️ Send USDT (BEP20) only. Do not send BNB or tokens on another network.\n"
        "Other deposit networks are not enabled yet.",
        reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True,
    )
    await query.answer()


@dp.callback_query(F.data == "payment:more")
async def more_payment_methods(query: CallbackQuery) -> None:
    owner_id = get_settings().telegram_owner_id
    if not owner_id:
        await query.answer("Admin contact is not configured yet.", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Contact admin", url=f"tg://user?id={owner_id}")],
        [InlineKeyboardButton(text="⬅️ Back to payment methods", callback_data="wallet:funds")],
    ])
    await query.message.answer("For other payment methods, contact the admin.", reply_markup=keyboard)
    await query.answer()


@dp.callback_query(F.data == "menu:support")
async def support_menu_callback(query: CallbackQuery) -> None:
    await query.answer("Support: @" + get_settings().support_username, show_alert=True)


@dp.callback_query(F.data == "referrals:home")
async def referrals_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
        if not user:
            await query.answer("Send /start first to open your referral account.", show_alert=True)
            return
        referral_count = user.referral_count
        referral_credits = user.referral_credits
    bot_user = await query.bot.get_me()
    if referral_count >= REFERRAL_LIMIT or referral_credits >= REFERRAL_CAP:
        text = (
            "<b>🎁 Refer &amp; Earn</b>\n\n"
            "Your referral reward limit of $3 has been reached. New signups will no longer count.\n\n"
            f"Referrals: {referral_count}\n"
            f"Wallet credit earned: ${referral_credits:.2f}"
        )
    else:
        link = f"https://t.me/{bot_user.username}?start=ref_{query.from_user.id}"
        text = (
            "<b>🎁 Refer &amp; Earn</b>\n\n"
            f"Refer Link - {escape(link)}\n\n"
            "$0.20 Wallet Credit / 10 refers\n"
            f"Your referrals: {referral_count}\n"
            f"Wallet credit earned: ${referral_credits:.2f}\n\n"
            "Only new customers who open the bot with your link count."
        )
    markup = InlineKeyboardMarkup(inline_keyboard=[[icon_button("⌂ Home", "home", callback_data="home")]])
    await _edit_if_changed(query.message, text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)
    await query.answer()


@dp.callback_query(F.data == "menu:api")
async def api_menu_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        enabled = await session.scalar(select(Setting.value).where(Setting.key == "reseller_api_enabled")) == "true"
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
        credential = await session.scalar(select(ResellerCredential).where(ResellerCredential.user_id == user.id)) if user else None
        balance = await session.scalar(select(Wallet.balance).where(Wallet.user_id == user.id)) if user else None
    if not enabled:
        await query.answer("Reseller API is temporarily unavailable.", show_alert=True)
        return
    if not user:
        await query.answer("Send /start first to create your account.", show_alert=True)
        return
    key_markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔐 Create / rotate API key", callback_data="reseller:key")],
        [InlineKeyboardButton(text="⌂ Home", callback_data="home")],
    ])
    await query.message.answer(
        "<b>🤝 Reseller API</b>\n\n"
        "Connect your shop bot to list our active products and stock, then buy stock using your Nova Keys wallet. "
        "Set your own retail prices in your bot. Your wallet is charged at our listed price.\n\n"
        f"Wallet balance: <b>${format_wallet_balance(balance or 0)}</b>\n"
        "Create a private API key below. The key is shown once; rotating it immediately disables the previous key. "
        "Never share it with customers. The integration guide is attached.",
        reply_markup=key_markup, parse_mode="HTML")
    try:
        from pathlib import Path
        # Keep a packaged copy under app/docs because the bot Docker build
        # context is backend/ and only includes backend/app.
        guide = Path(__file__).resolve().parents[1] / "docs" / "reseller-api.md"
        await query.message.answer_document(BufferedInputFile(guide.read_bytes(), filename="Nova-Keys-Reseller-API.md"),
                                            caption="Reseller API integration guide")
    except OSError:
        pass
    await query.answer()


@dp.callback_query(F.data == "reseller:key")
async def reseller_key_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session, session.begin():
        enabled = await session.scalar(select(Setting.value).where(Setting.key == "reseller_api_enabled")) == "true"
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id).with_for_update())
        if not enabled or not user:
            await query.answer("Reseller access is unavailable.", show_alert=True)
            return
        raw_key = "nova_" + secrets.token_urlsafe(32)
        credential = await session.scalar(select(ResellerCredential).where(ResellerCredential.user_id == user.id).with_for_update())
        if credential:
            credential.key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
            credential.is_active = True
        else:
            session.add(ResellerCredential(user_id=user.id, key_hash=hashlib.sha256(raw_key.encode()).hexdigest()))
    await query.message.answer(f"<b>Your new reseller API key</b>\n\n<code>{escape(raw_key)}</code>\n\nSave it securely now. It cannot be displayed again.", parse_mode="HTML")
    await query.answer("New key created")


@dp.callback_query(F.data == "menu:warranty")
async def warranty_menu_callback(query: CallbackQuery) -> None:
    await query.answer("Warranty duration is listed on each product page. Contact support with your order code.", show_alert=True)


@dp.callback_query(F.data == "menu:language")
async def language_menu_callback(query: CallbackQuery) -> None:
    await query.answer("English is currently the only available language.", show_alert=True)


@dp.callback_query(F.data.startswith("deposit:"))
async def create_deposit(query: CallbackQuery, state: FSMContext) -> None:
    raw_amount = query.data.split(":", 1)[1]
    if raw_amount == "custom":
        await state.set_state(DepositAmount.waiting_custom)
        await query.message.answer("Enter a deposit amount in USD from $0.10 to $10,000. Use up to 2 decimal places. Send /cancel to go back.")
        await query.answer()
        return
    try:
        amount = Decimal(raw_amount)
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first")
            invoice = await create_bep20_invoice(session, user.id, amount)
            invoice_id = invoice.id
            invoice_amount, receiver, code, expires = invoice.expected_amount, invoice.receiver, invoice.public_code, invoice.expires_at
    except (ValueError, InvalidOperation, RuntimeError) as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await _send_deposit_invoice(query.message, invoice_id, invoice_amount, receiver, code, expires, amount)
    await query.answer("Invoice created")


@dp.message(Command("cancel"), DepositAmount.waiting_custom)
async def cancel_custom_deposit(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Custom deposit canceled. Use /wallet to try again.")


@dp.message(DepositAmount.waiting_custom)
async def custom_deposit_amount(message: Message, state: FSMContext) -> None:
    if not message.from_user or not message.text:
        return
    raw_amount = message.text.strip().removeprefix("$").strip()
    try:
        amount = Decimal(raw_amount)
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
            if not user:
                raise ValueError("Please send /start first")
            invoice = await create_bep20_invoice(session, user.id, amount)
            invoice_id = invoice.id
            invoice_amount, receiver, code, expires = invoice.expected_amount, invoice.receiver, invoice.public_code, invoice.expires_at
    except (ValueError, InvalidOperation, RuntimeError) as exc:
        await message.answer(f"{exc}. Enter an amount from $0.10 to $10,000, or send /cancel.")
        return
    await state.clear()
    await _send_deposit_invoice(message, invoice_id, invoice_amount, receiver, code, expires, amount)


@dp.message(Command("orders"))
async def orders_command(message: Message) -> None:
    if not message.from_user:
        return
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        rows = (await session.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc()).limit(10))).all() if user else []
    await _send_order_history(message, rows)


async def _send_order_history(message: Message, rows: list[Order]) -> None:
    if not rows:
        await message.answer("🧾 Purchase history\n\nNo orders yet.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{order.public_code} · {order.status.value.replace('_', ' ')} · ${order.total:.2f}",
                              callback_data=f"orders:show:{order.id}")]
        for order in rows
    ])
    await message.answer("🧾 <b>Purchase history</b>\nChoose an order to view its details and delivery again:",
                         reply_markup=keyboard, parse_mode="HTML")


@dp.message(Command("profile"))
async def profile_command(message: Message) -> None:
    if not message.from_user:
        return
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        count = await session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user.id)) if user else 0
    await message.answer(f"👤 {message.from_user.full_name}\nOrders: {count}\nLifetime spend: ${user.lifetime_spend:.2f}" if user else "Send /start to create your profile.")


@dp.message(Command("help"))
async def help_command(message: Message) -> None:
    text = "Nova Keys help\n/shop · Browse products\n/wallet · View balance and add funds\n/orders · Order history\n/profile · Your account"
    if message.from_user:
        async with SessionLocal() as session:
            admin = await session.scalar(select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
            role = await session.get(AdminRole, admin.role_id) if admin else None
        permissions = set(role.permissions or []) if role else set()
        if "*" in permissions or permissions:
            text += "\n\nAdmin commands\n/admin · Admin tools and pending deliveries"
            if "*" in permissions or "orders:deliver" in permissions:
                text += "\n/deliver ORDER_CODE delivery text · Deliver an order"
            if "*" in permissions or "wallet:adjust" in permissions:
                text += "\n/credit @username-or-TELEGRAM_ID amount [reason] · Credit a wallet"
            if "*" in permissions or "products:manage" in permissions:
                text += "\n/products · Manage products and stock\n/product_add · Create a product"
    await message.answer(text + "\n\nSupport: @" + get_settings().support_username)


@dp.callback_query(F.data == "shop:home")
async def shop_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        categories = (await session.scalars(select(Category).where(Category.is_active.is_(True)).order_by(Category.sort_order, Category.name))).all()
        uncategorized_products, stock_counts, uncategorized_total = await _uncategorized_products(session)
        ui = await load_bot_ui(session)
    if not categories:
        await _show_all_product_page(query, page=0)
        return
    rows = []
    width = ui["buttons_per_row"]
    for start in range(0, len(categories), width):
        rows.append([icon_button(c.name, "category", callback_data=f"category:{c.id}:0", style="primary",
                                 emoji_id=c.emoji.strip(":") if c.emoji.strip(":").isdigit() else None,
                                 fallback_emoji=c.emoji if not c.emoji.strip(":").isdigit() else "🛍") for c in categories[start:start + width]])
    rows.extend(_product_item_rows(uncategorized_products, stock_counts, ui, "u"))
    if uncategorized_total > 10:
        pages = (uncategorized_total + 9) // 10
        rows.append([InlineKeyboardButton(text=f"1/{pages}", callback_data="page:noop"),
                     icon_button("Next ›", "shop", callback_data="products:uncategorized:1")])
    rows.append([icon_button("↻ Refresh", "shop", callback_data="shop:home"), icon_button("Home", "home", callback_data="home", emoji_id=menu_icon_id(ui, "home"), fallback_emoji=menu_icon_emoji(ui, "home"))])
    await _edit_if_changed(query.message, "<b>Shop</b>\n\n<i>Choose a category or product:</i>",
                           reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("category:"))
async def category_callback(query: CallbackQuery) -> None:
    _, category_id, *raw_page = query.data.split(":")
    try:
        category_uuid = UUID(category_id)
    except ValueError:
        await query.answer("Invalid category", show_alert=True)
        return
    try:
        page = max(0, int(raw_page[0])) if raw_page else 0
    except ValueError:
        page = 0
    async with SessionLocal() as session:
        category = await session.get(Category, category_uuid)
    if not category:
        await query.answer("Category not found", show_alert=True)
        return
    await _show_product_page(query, page=page, category_id=category_uuid)


@dp.callback_query(F.data.startswith("products:"))
async def all_products_callback(query: CallbackQuery) -> None:
    try:
        _, scope, raw_page = query.data.split(":", 2)
        page = max(0, int(raw_page))
    except ValueError:
        await query.answer("Invalid product page", show_alert=True)
        return
    if scope not in {"all", "uncategorized"}:
        await query.answer("Invalid product list", show_alert=True)
        return
    if scope == "all":
        await _show_all_product_page(query, page=page)
        return
    await _show_product_page(query, page=page, category_id=None, title="Products")


async def _show_all_product_page(target, *, page: int) -> None:
    page = max(0, page)
    async with SessionLocal() as session:
        total = await session.scalar(select(func.count()).select_from(Product).where(Product.is_active.is_(True))) or 0
        products = (await session.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name).offset(page * 10).limit(10))).all()
        ui = await load_bot_ui(session)
        counts = {p.id: await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == p.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0 for p in products}
    rows = []
    for product in products:
        stock = counts[product.id] if product.delivery_mode.value == "AUTO" else "∞"
        name = product.name if len(product.name) <= 36 else product.name[:33].rstrip() + "…"
        style = "success" if product.delivery_mode.value != "AUTO" or counts[product.id] else "danger"
        rows.append([icon_button(f"{name} · ${product.price:.2f} · 📦 {stock}", "shop",
                                 callback_data=f"product:{product.id}:a", style=style,
                                 emoji_id=product.emoji_id or menu_icon_id(ui, "shop"),
                                 fallback_emoji=product.emoji or menu_icon_emoji(ui, "shop"))])
    pages = max(1, (total + 9) // 10)
    if pages > 1:
        nav = []
        if page:
            nav.append(icon_button("‹ Previous", "back", callback_data=f"products:all:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="page:noop"))
        if page + 1 < pages:
            nav.append(icon_button("Next ›", "shop", callback_data=f"products:all:{page + 1}"))
        rows.append(nav)
    rows.append([icon_button("↻ Refresh", "shop", callback_data=f"products:all:{page}"), icon_button("⌂ Home", "home", callback_data="home")])
    text = f"<b>Shop</b>\n\n<i>{total} products · page {page + 1} of {pages}. Tap one to see details.</i>" if total else "<b>Shop</b>\n\nNo products are available yet."
    if isinstance(target, Message):
        await _call_with_custom_emoji_fallback(
            target.answer, text,
            {"reply_markup": InlineKeyboardMarkup(inline_keyboard=rows), "parse_mode": "HTML"})
    else:
        await _edit_if_changed(target.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
        await target.answer()


@dp.callback_query(F.data == "page:noop")
async def noop_page(query: CallbackQuery) -> None:
    await query.answer()


@dp.callback_query(F.data.startswith("wallet:short:"))
async def wallet_shortfall_notice(query: CallbackQuery) -> None:
    raw_amount = query.data.split(":", 2)[2]
    try:
        shortfall = format_wallet_balance(Decimal(raw_amount))
    except (InvalidOperation, ValueError):
        await query.answer("Please deposit funds into your wallet before checking out.", show_alert=True)
        return
    await query.answer(
        f"Your wallet is short by ${shortfall}. Deposit at least ${shortfall} from Wallet → Deposit, then return here to complete your purchase.",
        show_alert=True,
    )


@dp.callback_query(F.data.startswith("product:"))
async def product_callback(query: CallbackQuery) -> None:
    _, product_id, *scope = query.data.split(":")
    try:
        product_uuid = UUID(product_id)
    except ValueError:
        await query.answer("Invalid product", show_alert=True)
        return
    async with SessionLocal() as session:
        product = await session.scalar(select(Product).where(Product.id == product_uuid).options(selectinload(Product.bulk_prices)))
        stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.AVAILABLE))
        sold_count = await session.scalar(
            select(func.coalesce(func.sum(OrderItem.quantity), 0))
            .join(Order, Order.id == OrderItem.order_id)
            .where(OrderItem.product_id == product_uuid, Order.status == OrderStatus.FULFILLED))
        ui = await load_bot_ui(session)
    if not product:
        await query.answer("Product not found", show_alert=True)
        return
    automatic = product.delivery_mode.value == "AUTO"
    available = stock or 0
    status = f"In stock: {available}" if automatic and available else ("Sold out" if automatic else "Delivered by an admin")
    buy_button = icon_button("Choose quantity" if not automatic or available else "Sold out", "buy" if not automatic or available else "sold_out",
                             callback_data=f"quantity:{product.id}" if not automatic or available else f"buy:{product.id}:1", style="success" if not automatic or available else "danger",
                             emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop"))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [buy_button],
        [icon_button("Back", "back", callback_data=(f"category:{product.category_id}:0" if product.category_id else f"products:{'uncategorized' if scope and scope[0] == 'u' else 'all'}:0"), emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop")),
         icon_button("Home", "home", callback_data="home", emoji_id=menu_icon_id(ui, "home"), fallback_emoji=menu_icon_emoji(ui, "home"))],
    ])
    bulk_pricing = ("<b>Bulk pricing:</b> " + ", ".join(
        f"{tier.min_quantity}+ × ${tier.unit_price:.2f} each"
        for tier in sorted(product.bulk_prices, key=lambda item: item.min_quantity)) + "\n") if product.bulk_prices else ""
    detail_text = (
        f"<b>{custom_emoji_markup(product.emoji, product.emoji_id)} {escape(product.name)}</b>\n\n"
        "<blockquote>"
        f"<b>Price:</b> ${product.price:.2f} each\n"
        f"{bulk_pricing}"
        f"<b>Warranty:</b> {escape(format_warranty(product.warranty_days))}\n"
        f"<b>Stock:</b> {available if automatic else 'Admin delivery'}\n"
        f"<b>Type:</b> {'Automatic' if automatic else 'Manual delivery'}\n"
        f"<b>Sold:</b> {sold_count or 0} items"
        "</blockquote>\n\n"
        f"<b>Description</b>\n<blockquote>{render_product_text(product.description or 'No description provided.')}</blockquote>\n\n"
        f"<i>{'Automatic delivery after payment.' if automatic else 'An admin will deliver this product after payment.'}</i>\n\n{status}"
    )
    await _edit_if_changed(query.message, detail_text, reply_markup=markup, parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("quantity:"))
async def quantity_callback(query: CallbackQuery, state: FSMContext) -> None:
    if not query.from_user:
        return
    try:
        product_uuid = UUID(query.data.split(":", 1)[1])
    except ValueError:
        await query.answer("Invalid product", show_alert=True)
        return
    async with SessionLocal() as session:
        product = await session.scalar(select(Product).where(Product.id == product_uuid).options(selectinload(Product.bulk_prices)))
        stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.AVAILABLE))
        ui = await load_bot_ui(session)
    if not product or not product.is_active:
        await query.answer("This product is no longer available.", show_alert=True)
        return
    automatic = product.delivery_mode.value == "AUTO"
    available = stock or 0
    if automatic and not available:
        await query.answer("This product is sold out.", show_alert=True)
        return
    quantities = [1] + [tier.min_quantity for tier in sorted(product.bulk_prices, key=lambda item: item.min_quantity)
                        if tier.min_quantity <= 100 and (not automatic or tier.min_quantity <= available)]
    rows = []
    for quantity in quantities:
        tiers = [tier for tier in product.bulk_prices if tier.min_quantity <= quantity]
        unit_price = max(tiers, key=lambda tier: tier.min_quantity).unit_price if tiers else product.price
        rows.append([icon_button(f"{quantity} · ${unit_price:.2f} each", "buy",
                                 callback_data=f"buy:{product.id}:{quantity}", style="success",
                                 emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop"))])
    rows.append([icon_button("Custom quantity", "edit", callback_data=f"quantity-custom:{product.id}")])
    rows.append([icon_button("‹ Back to product", "back", callback_data=f"product:{product.id}:a"), icon_button("⌂ Home", "home", callback_data="home")])
    await state.clear()
    await _edit_if_changed(query.message,
                           f"<b>{escape(product.name)}</b>\n\nChoose how many to buy. Bulk prices apply to every item once you reach that quantity.\n\nMaximum: 100" + (f" · In stock: {available}" if automatic else ""),
                           reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("quantity-custom:"))
async def custom_quantity_start(query: CallbackQuery, state: FSMContext) -> None:
    product_id = query.data.split(":", 1)[1]
    try:
        UUID(product_id)
    except ValueError:
        await query.answer("Invalid product", show_alert=True)
        return
    await state.clear()
    await state.update_data(product_id=product_id)
    await state.set_state(ProductQuantity.waiting_custom)
    await query.message.answer("Enter the quantity you want to buy (1–100). Bulk pricing will be applied automatically. Send /cancel to go back.")
    await query.answer()


@dp.message(ProductQuantity.waiting_custom, F.text, ~F.text.startswith("/"))
async def custom_quantity_input(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isdecimal() or not 1 <= int(raw) <= 100:
        await message.answer("Enter a whole number from 1 to 100, or send /cancel.")
        return
    data = await state.get_data()
    try:
        product_uuid = UUID(data.get("product_id", ""))
    except ValueError:
        await state.clear()
        await message.answer("That product is no longer available. Open the shop and try again.")
        return
    quantity = int(raw)
    async with SessionLocal() as session:
        product = await session.scalar(select(Product).where(Product.id == product_uuid).options(selectinload(Product.bulk_prices)))
        stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.AVAILABLE))
    if not product or not product.is_active:
        await state.clear()
        await message.answer("This product is no longer available.")
        return
    if product.delivery_mode.value == "AUTO" and quantity > (stock or 0):
        await message.answer(f"Only {stock or 0} are in stock. Enter a quantity from 1 to {min(stock or 0, 100)}, or /cancel.")
        return
    await _ask_coupon(message, state, str(product.id), quantity)


@dp.callback_query(F.data.startswith("buy:"))
async def buy_callback(query: CallbackQuery, state: FSMContext) -> None:
    if not query.from_user:
        return
    try:
        _, product_id, quantity = query.data.split(":")
        product_uuid = UUID(product_id)
        qty = int(quantity)
        async with SessionLocal() as session:
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first.")
            product = await session.scalar(select(Product).where(Product.id == product_uuid).options(selectinload(Product.bulk_prices)))
            stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(
                InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.AVAILABLE))
        if not product or not product.is_active:
            raise ValueError("This product is no longer available.")
        if qty < 1 or qty > 100:
            raise ValueError("Invalid quantity.")
        if product.delivery_mode.value == "AUTO" and qty > (stock or 0):
            await query.answer(f"Only {stock or 0} are in stock.", show_alert=True)
            return
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await _ask_coupon(query.message, state, str(product.id), qty, edit=True)
    await query.answer()


async def _ask_coupon(message: Message, state: FSMContext, product_id: str, quantity: int, *, edit: bool = False):
    await state.clear()
    token = uuid4().hex[:16]
    await state.update_data(product_id=product_id, quantity=quantity, checkout_token=token)
    await state.set_state(ProductCheckout.coupon_choice)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Yes, I have a coupon", callback_data=f"coupon:yes:{token}"),
         InlineKeyboardButton(text="No, continue", callback_data=f"coupon:no:{token}")],
        [InlineKeyboardButton(text="Cancel", callback_data="home")],
    ])
    text = "Do you have a coupon code?"
    if edit:
        await _edit_if_changed(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


@dp.callback_query(F.data.startswith("coupon:"))
async def coupon_choice(query: CallbackQuery, state: FSMContext):
    parts = query.data.split(":")
    data = await state.get_data()
    if len(parts) != 3 or parts[2] != data.get("checkout_token") or await state.get_state() not in {ProductCheckout.coupon_choice.state, ProductCheckout.coupon_code.state}:
        await query.answer("This checkout has expired. Choose the product again.", show_alert=True)
        return
    if parts[1] == "yes":
        await state.set_state(ProductCheckout.coupon_code)
        await _edit_if_changed(query.message, "Enter your coupon code, or send /cancel.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Continue without a coupon", callback_data=f"coupon:no:{parts[2]}")]]))
    elif parts[1] == "no":
        await _show_checkout(query.message, query.from_user.id, state, edit=True)
    await query.answer()


@dp.message(ProductCheckout.coupon_code, F.text, ~F.text.startswith("/"))
async def coupon_code_input(message: Message, state: FSMContext):
    code = (message.text or "").strip().upper()
    if not 2 <= len(code) <= 48:
        await message.answer("Enter a coupon code of 2–48 characters, or send /cancel.")
        return
    await _show_checkout(message, message.from_user.id, state, coupon_code=code)


async def _show_checkout(message: Message, telegram_id: int, state: FSMContext, *, coupon_code: str | None = None, edit: bool = False):
    data = await state.get_data()
    try:
        product_id, qty = UUID(data.get("product_id", "")), int(data.get("quantity", 0))
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
            product = await session.scalar(select(Product).where(Product.id == product_id))
            if not user or not product:
                raise ValueError("Please open the product again from the shop.")
            stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE))
            if product.delivery_mode == DeliveryMode.AUTO and qty > (stock or 0):
                raise ValueError(f"Only {stock or 0} items are currently in stock.")
            quote = await quote_purchase(session, user.id, product, qty, coupon_code, claim_slot=bool(coupon_code))
            wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
            balance = wallet.balance if wallet else Decimal("0")
            name, total, subtotal = product.name, quote["total"], quote["subtotal"]
    except (ValueError, TypeError) as exc:
        token = data.get("checkout_token", "")
        await message.answer(str(exc), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Continue without coupon", callback_data=f"coupon:no:{token}")],
            [InlineKeyboardButton(text="Home", callback_data="home")],
        ]))
        return False
    token = uuid4().hex[:16]
    await state.update_data(coupon_code=coupon_code, quoted_total=str(total), checkout_token=token)
    await state.set_state(ProductCheckout.review)
    choices = []
    if balance >= total:
        choices.append([InlineKeyboardButton(text=f"Pay from wallet · ${total:.2f}", callback_data=f"checkout:pay:{token}")])
    else:
        choices.append([InlineKeyboardButton(text="Deposit funds", callback_data="wallet:funds")])
    choices.append([InlineKeyboardButton(text="Change quantity / coupon", callback_data=f"quantity:{product_id}"), InlineKeyboardButton(text="Home", callback_data="home")])
    text = (f"<b>Checkout</b>\n\n{escape(name)} × {qty}\nSubtotal: ${subtotal:.2f}\n"
            + (f"Coupon: {escape(coupon_code)}\nSavings: ${quote['discount']:.2f}\n" if coupon_code else f"Savings: ${quote['discount']:.2f}\n")
            + f"Total: <b>${total:.2f}</b>\nWallet balance: ${format_wallet_balance(balance)}"
            + ("" if balance >= total else "\n\nAdd funds, then open the product to review checkout again."))
    markup = InlineKeyboardMarkup(inline_keyboard=choices)
    if edit:
        await _edit_if_changed(message, text, reply_markup=markup, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
    return True


async def _finish_purchase(query: CallbackQuery, product_id: str, quantity: int, *, coupon_code: str | None = None, expected_total: Decimal | None = None, state: FSMContext | None = None) -> bool:
    try:
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first.")
            if not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                session.add(Wallet(user_id=user.id))
                await session.flush()
            order, delivered = await purchase_product(session, user.id, UUID(product_id), quantity, coupon_code, expected_total=expected_total)
            name = order.items[0].product_name if order.items else "Product"
            product = await session.get(Product, UUID(product_id))
            code, status, total, created_at = order.public_code, order.status.value, order.total, order.created_at
            instructions = product.delivery_instructions if product else ""
            customer_id = user.telegram_id
            admin_ids = (await session.scalars(select(Admin.telegram_id).where(Admin.is_active.is_(True)))).all() if status == "PAID_AWAITING_ADMIN" else []
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return False
    # Consume the checkout before Telegram delivery: a failed edit must not allow
    # the same payment button to create another paid order.
    if state:
        await state.clear()
    if delivered:
        receipt = delivered_order_message(code=code, product_name=name, quantity=quantity, amount=total,
                                          created_at=created_at, delivered_content="\n".join(delivered),
                                          instructions=instructions)
        await _edit_if_changed(query.message, receipt, parse_mode="HTML",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=[]))
    elif status == "PAID_AWAITING_ADMIN":
        await _edit_if_changed(
            query.message,
            f"✅ Payment complete · {code}\n\n📦 {name} × {quantity}\nAmount: ${total:.2f}\n\nAn admin will deliver this product shortly.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[]),
        )
        for admin_id in admin_ids:
            try:
                await query.bot.send_message(admin_id, f"🚚 Pending delivery\n{code}\nCustomer: {customer_id}\nProduct: {name} × {quantity}\nAmount: ${total:.2f}\nUse /deliver {code} <delivery content> after verifying fulfillment.")
            except Exception as exc:
                logging.warning("Could not notify admin %s (%s)", admin_id, type(exc).__name__)
    await query.answer("Purchase complete")
    return True


@dp.callback_query(F.data.startswith("checkout:pay:"))
async def checkout_pay(query: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if await state.get_state() != ProductCheckout.review.state or query.data.split(":")[-1] != data.get("checkout_token"):
        await query.answer("This checkout has expired. Choose the product again.", show_alert=True)
        return
    await _finish_purchase(query, data["product_id"], data["quantity"], coupon_code=data.get("coupon_code"), expected_total=Decimal(data["quoted_total"]), state=state)


@dp.callback_query(F.data.startswith("checkout:wallet:"))
async def checkout_wallet(query: CallbackQuery) -> None:
    await query.answer("Please reopen this product to review its latest price and coupon options.", show_alert=True)


@dp.callback_query(F.data.startswith("checkout:usdt:"))
async def checkout_usdt(query: CallbackQuery) -> None:
    # Older checkout messages may still contain this callback. Purchases must be
    # funded through the user's wallet deposit flow so chain gas fees cannot make
    # a product payment short or mismatched.
    await query.answer("Top up your wallet from Deposit, then check out with Wallet.", show_alert=True)


@dp.message(Command("maintenance"))
async def admin_maintenance_command(message: Message, command: CommandObject) -> None:
    if not message.from_user:
        return
    async with SessionLocal() as session, session.begin():
        admin = await session.scalar(select(Admin).where(
            Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
        role = await session.get(AdminRole, admin.role_id) if admin else None
        permissions = set(role.permissions or []) if role else set()
        if not admin or not ({"*", "settings:manage"} & permissions):
            await message.answer("Access denied.")
            return
        current = await load_maintenance(session)
        args = (command.args or "").split(maxsplit=1)
        if not args:
            await message.answer(f"Maintenance is {'ON' if current['enabled'] else 'OFF'}.\n"
                                 "/maintenance on [message] · Pause the bot and broadcast\n"
                                 "/maintenance off · Reopen the bot")
            return
        if args[0].lower() not in {"on", "off"}:
            await message.answer("Use /maintenance on [message] or /maintenance off.")
            return
        text = args[1].strip() if len(args) > 1 else current["message"]
        if not text or len(text) > 4000:
            await message.answer("Enter a maintenance message of 1–4000 characters.")
            return
        result = await set_maintenance(session, admin.id, enabled=args[0].lower() == "on", message=text)
    await message.answer(
        f"Maintenance is {'ON' if result['enabled'] else 'OFF'}."
        + (f" Announcement queued for {result['recipients']} customers." if result["broadcast_id"] else ""))


@dp.message(Command("admin"))
async def admin_pending(message: Message) -> None:
    if not message.from_user:
        return
    async with SessionLocal() as session:
        admin = await session.scalar(select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
        role = await session.get(AdminRole, admin.role_id) if admin else None
        if not admin or not role:
            await message.answer("Access denied.")
            return
        permissions = set(role.permissions or [])
        can_deliver = "*" in permissions or "orders:deliver" in permissions
        can_credit = "*" in permissions or "wallet:adjust" in permissions
        can_manage_products = "*" in permissions or "products:manage" in permissions
        orders = (await session.scalars(select(Order).where(Order.status == OrderStatus.PAID_AWAITING_ADMIN).order_by(Order.created_at))).all() if can_deliver else []
    lines = ["🛠 <b>Admin tools</b>"]
    lines.append("/admin · Show this menu")
    if {"*", "settings:manage"} & permissions:
        lines.append("/maintenance on [message] · Pause the bot and broadcast\n/maintenance off · Reopen the bot")
    if can_deliver:
        lines.append("/deliver ORDER_CODE delivery text · Fulfill a pending order")
        lines.append("\n🚚 <b>Pending deliveries</b>")
        lines.extend(f"{o.public_code} · ${o.total:.2f}" for o in orders)
        if not orders:
            lines.append("No pending deliveries.")
    if can_credit:
        lines.append("\n/credit @username-or-TELEGRAM_ID amount [reason] · Admin-only wallet credit")
    if can_manage_products:
        lines.append("\n/products · List and manage products\n/product_add · Create a product")
    if not can_deliver and not can_credit and not can_manage_products:
        lines.append("Your role has no Telegram admin actions assigned. Use the web panel for your permitted tasks.")
    await message.answer("\n".join(lines), parse_mode="HTML")


async def _product_admin(telegram_id: int):
    async with SessionLocal() as session:
        admin = await session.scalar(select(Admin).where(Admin.telegram_id == telegram_id, Admin.is_active.is_(True)))
        role = await session.get(AdminRole, admin.role_id) if admin else None
        permissions = set(role.permissions or []) if role else set()
        if admin and ("*" in permissions or "products:manage" in permissions):
            return admin.id
    return None


async def _queue_bot_product_notice(session, admin_id, product: Product, message_text: str, action: str) -> None:
    recipients = (await session.scalars(select(User.id).where(User.is_blocked.is_(False)))).all()
    if not recipients:
        return
    broadcast = Broadcast(message=message_text, status="QUEUED", created_by=admin_id,
                          product_id=product.id, product_action=action)
    session.add(broadcast)
    await session.flush()
    session.add_all([BroadcastDelivery(broadcast_id=broadcast.id, user_id=user_id, status="PENDING")
                     for user_id in recipients])


@dp.message(Command("cancel"))
async def cancel_admin_flow(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state:
        await state.clear()
        await message.answer("Checkout canceled. Open the product again to choose a quantity." if current_state in {ProductQuantity.waiting_custom.state, ProductCheckout.coupon_choice.state, ProductCheckout.coupon_code.state, ProductCheckout.review.state} else "Admin action cancelled.")
    else:
        await message.answer("There is no active action to cancel.")


@dp.message(Command("set_product_format"))
async def set_product_format_start(message: Message) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await message.answer("Access denied.")
        return
    await message.answer("Open Products in the admin panel, edit a product, and add its announcement text under Customer announcements. Price, warranty, description, and stock are added automatically.")


@dp.message(Command("set_restock_format"))
async def set_restock_format_start(message: Message) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await message.answer("Access denied.")
        return
    await message.answer("Open Products in the admin panel, edit a product, and add its restock text under Customer announcements. Added quantity, total stock, warranty, and price are added automatically.")


def _admin_product_keyboard(products: list[Product]) -> InlineKeyboardMarkup:
    rows = []
    for product in products:
        state = "🟢" if product.is_active else "⚫"
        rows.append([InlineKeyboardButton(text=f"{state} {product.name}"[:64], callback_data=f"product-admin:open:{product.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("products"))
async def admin_products_command(message: Message) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await message.answer("Access denied.")
        return
    async with SessionLocal() as session:
        products = (await session.scalars(select(Product).order_by(Product.name).limit(50))).all()
    if not products:
        await message.answer("No products yet. Use /product_add to create one.")
        return
    await message.answer("🛠 <b>Products</b> · Tap one to manage it", reply_markup=_admin_product_keyboard(products), parse_mode="HTML")


@dp.message(Command("product_add"))
async def product_add_start(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await message.answer("Access denied.")
        return
    await state.clear()
    await state.set_state(ProductCreate.name)
    await message.answer("Enter the product name (up to 180 characters). Send /cancel to stop.")


@dp.message(ProductCreate.name)
async def product_add_name(message: Message, state: FSMContext) -> None:
    value = (message.text or "").strip()
    if not value or len(value) > 180:
        await message.answer("Name must be 1–180 characters. Try again, or /cancel.")
        return
    await state.update_data(name=value)
    await state.set_state(ProductCreate.price)
    await message.answer("Enter the USD price (example: 4.99).")


@dp.message(ProductCreate.price)
async def product_add_price(message: Message, state: FSMContext) -> None:
    try:
        value = Decimal((message.text or "").strip())
        if not value.is_finite() or value < 0 or value >= Decimal("10000000000000000") or value.as_tuple().exponent < -2:
            raise ValueError
    except (InvalidOperation, ValueError):
        await message.answer("Enter a valid non-negative price with up to 2 decimal places.")
        return
    await state.update_data(price=value)
    await state.set_state(ProductCreate.delivery_mode)
    await message.answer("Delivery type? Reply AUTO for automatic stock delivery or MANUAL for admin delivery.")


@dp.message(ProductCreate.delivery_mode)
async def product_add_mode(message: Message, state: FSMContext) -> None:
    mode = (message.text or "").strip().upper()
    if mode not in {"AUTO", "MANUAL"}:
        await message.answer("Reply AUTO or MANUAL.")
        return
    await state.update_data(delivery_mode=DeliveryMode.AUTO if mode == "AUTO" else DeliveryMode.MANUAL_ADMIN)
    await state.set_state(ProductCreate.warranty_days)
    await message.answer("Warranty duration in days (0 means no warranty; maximum 3650).")


@dp.message(ProductCreate.warranty_days)
async def product_add_warranty(message: Message, state: FSMContext) -> None:
    try:
        days = int((message.text or "").strip())
        if days < 0 or days > 3650:
            raise ValueError
    except ValueError:
        await message.answer("Enter a whole number from 0 to 3650 days.")
        return
    await state.update_data(warranty_days=days)
    await state.set_state(ProductCreate.description)
    await message.answer("Send the product description, or '-' for none.")


@dp.message(ProductCreate.description)
async def product_add_description(message: Message, state: FSMContext) -> None:
    value = (message.text or "").strip()
    if len(value) > 10000:
        await message.answer("Description must be 10,000 characters or fewer.")
        return
    await state.update_data(description="" if value == "-" else value)
    await state.set_state(ProductCreate.instructions)
    await message.answer("Send delivery/redeem instructions, or '-' for none.")


@dp.message(ProductCreate.instructions)
async def product_add_instructions(message: Message, state: FSMContext) -> None:
    value = (message.text or "").strip()
    if len(value) > 2800:
        await message.answer("Instructions must be 2,800 characters or fewer.")
        return
    await state.update_data(instructions="" if value == "-" else value)
    await state.set_state(ProductCreate.category)
    await message.answer("Enter an existing category name, or '-' to leave it uncategorized.")


@dp.message(ProductCreate.category)
async def product_add_category(message: Message, state: FSMContext) -> None:
    category_name = (message.text or "").strip()
    category_id = None
    if category_name != "-":
        async with SessionLocal() as session:
            category = await session.scalar(select(Category).where(
                func.lower(Category.name) == category_name.lower(), Category.is_active.is_(True)))
            if not category:
                await message.answer("No active category with that name. Enter an existing name or '-' to skip.")
                return
            category_id = category.id
    await state.update_data(category_id=category_id)
    await state.set_state(ProductCreate.product_emoji)
    await message.answer("Send the product emoji (standard or custom), or '-' for ✨.")


def _read_product_emoji(message: Message, default: str) -> tuple[str, str]:
    formatted = message.html_text or ""
    match = re.search(r'<tg-emoji\s+emoji-id="(\d+)"[^>]*>(.*?)</tg-emoji>', formatted, flags=re.DOTALL)
    if match:
        fallback = unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
        return (fallback or default)[:16], match.group(1)
    value = (message.text or "").strip()
    if value in {"", "-"}:
        return default, ""
    if len(value) > 16:
        raise ValueError("Send one emoji (up to 16 characters) or '-'.")
    return value, ""


@dp.message(ProductCreate.product_emoji)
async def product_add_product_emoji(message: Message, state: FSMContext) -> None:
    try:
        emoji, emoji_id = _read_product_emoji(message, "✨")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(emoji=emoji, emoji_id=emoji_id)
    await state.set_state(ProductCreate.restock_emoji)
    await message.answer("Send this product's restock emoji (standard or custom), or '-' for ✅.")


@dp.message(ProductCreate.restock_emoji)
async def product_add_restock_emoji(message: Message, state: FSMContext) -> None:
    try:
        emoji, emoji_id = _read_product_emoji(message, "✅")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(restock_emoji=emoji, restock_emoji_id=emoji_id)
    await state.set_state(ProductCreate.stock)
    await message.answer("For AUTO products, paste initial stock one item per line. For MANUAL products or no stock, send '-'.")


@dp.message(ProductCreate.stock)
async def product_add_stock(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    stock_text = (message.text or "").strip()
    stock = [] if stock_text == "-" else [line.strip() for line in stock_text.splitlines() if line.strip()]
    if data["delivery_mode"] == DeliveryMode.AUTO and not stock:
        # Empty stock is valid; the product will appear as out of stock until stocked.
        pass
    elif data["delivery_mode"] == DeliveryMode.MANUAL_ADMIN and stock:
        await message.answer("Manual products do not use automatic stock. Send '-' to finish, then you can add a product description/instructions.")
        return
    if len(stock) > 500 or any(len(item) > 10000 for item in stock):
        await message.answer("Stock is limited to 500 lines, 10,000 characters per item.")
        return
    if not message.from_user:
        await state.clear()
        return
    admin_id = await _product_admin(message.from_user.id)
    if not admin_id:
        await state.clear()
        await message.answer("Access denied.")
        return
    try:
        async with SessionLocal() as session, session.begin():
            product = Product(category_id=data["category_id"], name=data["name"], description=data["description"],
                              delivery_instructions=data["instructions"], price=data["price"], currency="USD",
                              delivery_mode=data["delivery_mode"], warranty_days=data["warranty_days"], is_active=True,
                              emoji=data.get("emoji", "✨"), emoji_id=data.get("emoji_id", ""),
                              restock_emoji=data.get("restock_emoji", "✅"),
                              restock_emoji_id=data.get("restock_emoji_id", ""))
            session.add(product)
            await session.flush()
            added, seen = 0, set()
            for item in stock:
                fingerprint = inventory_fingerprint(item)
                if fingerprint in seen or await session.scalar(select(InventoryItem.id).where(InventoryItem.payload_fingerprint == fingerprint)):
                    continue
                await add_inventory_item(session, product.id, item)
                seen.add(fingerprint)
                added += 1
            session.add(AuditLog(admin_id=admin_id, action="product.create.telegram", entity_type="product",
                                 entity_id=str(product.id), details={"name": product.name, "stock_added": added}))
            await _queue_bot_product_notice(session, admin_id, product,
                product_added_notice(product, added), "details")
            product_name, product_id = product.name, product.id
    except (RuntimeError, ValueError) as exc:
        await message.answer(f"Could not create product: {escape(str(exc))}")
        return
    await state.clear()
    await message.answer(f"✅ Created <b>{escape(product_name)}</b>\nID: <code>{product_id}</code>\nStock added: {added}", parse_mode="HTML")


@dp.callback_query(F.data.startswith("product-admin:open:"))
async def product_admin_open(query: CallbackQuery) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    try:
        product_id = UUID(query.data.rsplit(":", 1)[1])
    except ValueError:
        await query.answer("Invalid product", show_alert=True)
        return
    async with SessionLocal() as session:
        product = await session.get(Product, product_id)
        available = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
    if not product:
        await query.answer("Product not found", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Edit details", callback_data=f"product-admin:edit:{product.id}"),
         InlineKeyboardButton(text="📦 Manage stock", callback_data=f"product-admin:stock:{product.id}")],
        [InlineKeyboardButton(text="Disable product" if product.is_active else "Enable product", callback_data=f"product-admin:toggle:{product.id}")],
        [InlineKeyboardButton(text="‹ Products", callback_data="product-admin:list")],
    ])
    await query.message.answer(
        f"<b>{escape(product.name)}</b>\nPrice: ${product.price:.2f}\nMode: {product.delivery_mode.value}\n"
        f"Warranty: {format_warranty(product.warranty_days)}\nStock: {available}\nStatus: {'Active' if product.is_active else 'Disabled'}\n\n"
        f"ID: <code>{product.id}</code>", reply_markup=keyboard, parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data == "product-admin:list")
async def product_admin_list(query: CallbackQuery) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    async with SessionLocal() as session:
        products = (await session.scalars(select(Product).order_by(Product.name).limit(50))).all()
    await query.message.answer("🛠 <b>Products</b> · Tap one to manage it", reply_markup=_admin_product_keyboard(products), parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("product-admin:toggle:"))
async def product_admin_toggle(query: CallbackQuery) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    product_id = UUID(query.data.rsplit(":", 1)[1])
    async with SessionLocal() as session, session.begin():
        product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update())
        if product:
            product.is_active = not product.is_active
            admin_id = await _product_admin(query.from_user.id)
            session.add(AuditLog(admin_id=admin_id, action="product.status.telegram", entity_type="product",
                                 entity_id=str(product.id), details={"is_active": product.is_active}))
            name, active = product.name, product.is_active
        else:
            name, active = None, False
    if name is None:
        await query.answer("Product not found", show_alert=True)
    else:
        await query.answer("Product enabled" if active else "Product disabled")
        await query.message.answer(f"{escape(name)} is now {'active' if active else 'disabled'}.")


@dp.callback_query(F.data.startswith("product-admin:edit:"))
async def product_admin_edit_start(query: CallbackQuery, state: FSMContext) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    product_id = UUID(query.data.rsplit(":", 1)[1])
    async with SessionLocal() as session:
        product = await session.get(Product, product_id)
    if not product:
        await query.answer("Product not found", show_alert=True)
        return
    await state.clear()
    await state.update_data(product_id=str(product.id), edits={}, fields=["name", "price", "delivery_mode", "warranty_days", "description", "delivery_instructions"])
    await state.set_state(ProductEdit.field)
    await query.message.answer(
        "Edit product fields one at a time. Send '-' to keep the current value.\n\n"
        f"Current name: {product.name}\nCurrent price: {product.price}\nMode: {product.delivery_mode.value}\n"
        f"Warranty days: {product.warranty_days}\nDescription: {product.description or '(empty)'}\n"
        f"Instructions: {product.delivery_instructions or '(empty)'}\n\nEnter the new name, or '-'.")
    await query.answer()


@dp.message(ProductEdit.field)
async def product_admin_edit_field(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    fields = data["fields"]
    index = len(data.get("edits", {}))
    # Keep a separate cursor so skipped values also advance.
    index = data.get("field_index", 0)
    field = fields[index]
    value = (message.text or "").strip()
    edits = data.get("edits", {})
    if value != "-":
        if field == "name":
            if not value or len(value) > 180:
                await message.answer("Name must be 1–180 characters.")
                return
            edits[field] = value
        elif field == "price":
            try:
                price = Decimal(value)
                if not price.is_finite() or price < 0 or price.as_tuple().exponent < -2:
                    raise ValueError
                edits[field] = price
            except (InvalidOperation, ValueError):
                await message.answer("Enter a non-negative price with up to 2 decimal places.")
                return
        elif field == "delivery_mode":
            mode = value.upper()
            if mode not in {"AUTO", "MANUAL"}:
                await message.answer("Reply AUTO or MANUAL.")
                return
            edits[field] = DeliveryMode.AUTO if mode == "AUTO" else DeliveryMode.MANUAL_ADMIN
        elif field == "warranty_days":
            try:
                days = int(value)
                if days < 0 or days > 3650:
                    raise ValueError
                edits[field] = days
            except ValueError:
                await message.answer("Enter a whole number from 0 to 3650.")
                return
        else:
            limit = 10000 if field == "description" else 2800
            if len(value) > limit:
                await message.answer(f"This field is limited to {limit} characters.")
                return
            edits[field] = "" if value == "(empty)" else value
    index += 1
    if index < len(fields):
        await state.update_data(edits=edits, field_index=index)
        await message.answer(f"Enter the new {fields[index].replace('_', ' ')}, or '-' to keep it.")
        return
    admin_id = await _product_admin(message.from_user.id) if message.from_user else None
    if not admin_id:
        await state.clear()
        await message.answer("Access denied.")
        return
    product_id = UUID(data["product_id"])
    async with SessionLocal() as session, session.begin():
        product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update())
        if not product:
            await state.clear()
            await message.answer("Product not found.")
            return
        for key, new_value in edits.items():
            setattr(product, key, new_value)
        session.add(AuditLog(admin_id=admin_id, action="product.update.telegram", entity_type="product",
                             entity_id=str(product.id), details={"fields": list(edits)}))
        product_name = product.name
    await state.clear()
    await message.answer(f"✅ Updated <b>{escape(product_name)}</b>.", parse_mode="HTML")


@dp.callback_query(F.data.startswith("product-admin:stock:"))
async def product_admin_stock(query: CallbackQuery) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    parts = query.data.split(":")
    product_id = UUID(parts[2])
    page = max(0, int(parts[3])) if len(parts) > 3 else 0
    async with SessionLocal() as session:
        product = await session.get(Product, product_id)
        rows = (await session.scalars(select(InventoryItem).where(
            InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE
        ).order_by(InventoryItem.created_at.desc()).offset(page * 10).limit(10))).all()
        total = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
        values = [(row.id, decrypt_inventory(row.encrypted_payload)) for row in rows]
    if not product:
        await query.answer("Product not found", show_alert=True)
        return
    keyboard_rows = [[InlineKeyboardButton(text=f"Edit stock #{i+1}", callback_data=f"pa:se:{item_id.hex}"),
                       InlineKeyboardButton(text="Delete", callback_data=f"pa:sd:{item_id.hex}")]
                      for i, (item_id, _) in enumerate(values)]
    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton(text="‹ Previous", callback_data=f"product-admin:stock:{product_id}:{page-1}"))
    if (page + 1) * 10 < total:
        navigation.append(InlineKeyboardButton(text="Next ›", callback_data=f"product-admin:stock:{product_id}:{page+1}"))
    if navigation:
        keyboard_rows.append(navigation)
    keyboard_rows.append([InlineKeyboardButton(text="➕ Add stock", callback_data=f"product-admin:stock-add:{product_id}")])
    await query.message.answer(f"📦 <b>{escape(product.name)}</b> · available stock {total} · page {page+1}\n\n"+
        ("\n".join(f"{i}. <code>{escape(value[:80])}{'…' if len(value)>80 else ''}</code>" for i, (_, value) in enumerate(values,1)) or "No available stock."),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_rows), parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("product-admin:stock-add:"))
async def product_admin_stock_add_start(query: CallbackQuery, state: FSMContext) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    product_id = query.data.rsplit(":", 1)[1]
    async with SessionLocal() as session:
        product = await session.get(Product, UUID(product_id))
    if not product or product.delivery_mode != DeliveryMode.AUTO:
        await query.answer("Automatic stock is only for AUTO products", show_alert=True)
        return
    await state.clear()
    await state.update_data(product_id=product_id)
    await state.set_state(StockAdd.items)
    await query.message.answer("Paste stock items, one per line (up to 500). Duplicates are skipped. Send /cancel to stop.")
    await query.answer()


@dp.message(StockAdd.items)
async def product_admin_stock_add_finish(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await state.clear()
        await message.answer("Access denied.")
        return
    items = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if not items or len(items) > 500 or any(len(item) > 10000 for item in items):
        await message.answer("Paste 1–500 non-empty lines (maximum 10,000 characters each).")
        return
    data = await state.get_data()
    admin_id = await _product_admin(message.from_user.id)
    added, available = 0, 0
    async with SessionLocal() as session, session.begin():
        product = await session.scalar(select(Product).where(Product.id == UUID(data["product_id"])).with_for_update())
        if not product or product.delivery_mode != DeliveryMode.AUTO:
            await state.clear()
            await message.answer("Product not found or it is not an AUTO product.")
            return
        seen = set()
        for value in items:
            fingerprint = inventory_fingerprint(value)
            if fingerprint in seen or await session.scalar(select(InventoryItem.id).where(InventoryItem.payload_fingerprint == fingerprint)):
                continue
            await add_inventory_item(session, product.id, value)
            seen.add(fingerprint)
            added += 1
        available = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
        session.add(AuditLog(admin_id=admin_id, action="inventory.import.telegram", entity_type="product",
                             entity_id=str(product.id), details={"added": added, "submitted": len(items)}))
        if added and product.is_active:
            await _queue_bot_product_notice(session, admin_id, product,
                stock_added_notice(product, added, available), "buy")
    await state.clear()
    await message.answer(f"✅ Added {added} item(s); skipped {len(items)-added} duplicate(s). Available stock: {available}.")


@dp.callback_query(F.data.startswith("pa:se:"))
async def product_admin_stock_edit_start(query: CallbackQuery, state: FSMContext) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    item_id = UUID(hex=query.data.split(":", 2)[2])
    async with SessionLocal() as session:
        item = await session.scalar(select(InventoryItem).where(
            InventoryItem.id == item_id, InventoryItem.status == InventoryStatus.AVAILABLE))
        product_id = item.product_id if item else None
        current = decrypt_inventory(item.encrypted_payload) if item else None
    if current is None:
        await query.answer("Available stock item not found", show_alert=True)
        return
    await state.clear()
    await state.update_data(product_id=str(product_id), item_id=str(item_id))
    await state.set_state(StockEdit.value)
    await query.message.answer(f"Send the corrected stock value:\n\n<code>{escape(current[:150])}</code>", parse_mode="HTML")
    await query.answer()


@dp.message(StockEdit.value)
async def product_admin_stock_edit_finish(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _product_admin(message.from_user.id):
        await state.clear()
        await message.answer("Access denied.")
        return
    value = (message.text or "").strip()
    if not value or len(value) > 10000:
        await message.answer("Stock value must be 1–10,000 characters.")
        return
    data = await state.get_data()
    admin_id = await _product_admin(message.from_user.id)
    async with SessionLocal() as session, session.begin():
        item = await session.scalar(select(InventoryItem).where(
            InventoryItem.id == UUID(data["item_id"]), InventoryItem.product_id == UUID(data["product_id"])
        ).with_for_update())
        if not item or item.status != InventoryStatus.AVAILABLE:
            await state.clear()
            await message.answer("Only available stock can be edited.")
            return
        fingerprint = inventory_fingerprint(value)
        duplicate = await session.scalar(select(InventoryItem.id).where(
            InventoryItem.payload_fingerprint == fingerprint, InventoryItem.id != item.id))
        if duplicate:
            await message.answer("That stock value already exists. Send a different value.")
            return
        item.encrypted_payload, item.payload_fingerprint = encrypt_inventory(value), fingerprint
        session.add(AuditLog(admin_id=admin_id, action="inventory.update.telegram", entity_type="inventory_item",
                             entity_id=str(item.id), details={"product_id": data["product_id"]}))
    await state.clear()
    await message.answer("✅ Stock item updated.")


@dp.callback_query(F.data.startswith("pa:sd:"))
async def product_admin_stock_delete(query: CallbackQuery) -> None:
    if not await _product_admin(query.from_user.id):
        await query.answer("Access denied", show_alert=True)
        return
    item_id = UUID(hex=query.data.split(":", 2)[2])
    admin_id = await _product_admin(query.from_user.id)
    async with SessionLocal() as session, session.begin():
        item = await session.scalar(select(InventoryItem).where(InventoryItem.id == item_id).with_for_update())
        if not item or item.status != InventoryStatus.AVAILABLE:
            await query.answer("Only available stock can be deleted", show_alert=True)
            return
        product_id = str(item.product_id)
        session.add(AuditLog(admin_id=admin_id, action="inventory.delete.telegram", entity_type="inventory_item",
                             entity_id=str(item.id), details={"product_id": product_id}))
        await session.delete(item)
    await query.answer("Stock item deleted")
    await query.message.answer("✅ Available stock item deleted.")


@dp.message(Command("credit"))
async def admin_credit_wallet(message: Message) -> None:
    """Hidden owner/admin command: /credit @username-or-telegram-id amount [reason]."""
    if not message.from_user or not message.text:
        return
    async with SessionLocal() as session:
        current_admin = await session.scalar(select(Admin).where(
            Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
        current_role = await session.get(AdminRole, current_admin.role_id) if current_admin else None
        if not current_admin or not current_role or not ("*" in current_role.permissions or "wallet:adjust" in current_role.permissions):
            return
    parts = message.text.split(maxsplit=3)
    if len(parts) < 3:
        await message.answer("Usage: /credit @username amount [reason] or /credit TELEGRAM_ID amount [reason]")
        return
    target = parts[1].strip()
    reason = parts[3].strip() if len(parts) > 3 and parts[3].strip() else "Admin wallet credit"
    try:
        amount = Decimal(parts[2])
        if not amount.is_finite() or amount <= 0 or amount >= Decimal("1000000000000") or amount.as_tuple().exponent < -2 or len(reason) > 100:
            raise ValueError
        async with SessionLocal() as session, session.begin():
            admin = await session.scalar(select(Admin).where(
                Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
            role = await session.get(AdminRole, admin.role_id) if admin else None
            if not admin or not role or not ("*" in role.permissions or "wallet:adjust" in role.permissions):
                raise PermissionError("Access denied.")
            customer = await find_credit_customer(session, target)
            if not target.removeprefix("@").isdecimal():
                # A stored handle may have been transferred to another Telegram user.
                try:
                    current = await message.bot.get_chat(customer.telegram_id)
                except Exception as exc:
                    logging.warning("Credit username verification unavailable (%s)", type(exc).__name__)
                    raise LookupError("Could not verify that username. Use the customer's numeric Telegram ID instead.") from exc
                if (current.username or "").lower() != target.removeprefix("@").lower():
                    raise LookupError("That stored username is outdated. Use the customer's numeric Telegram ID, or ask them to send /start.")
            wallet = await session.scalar(select(Wallet).where(Wallet.user_id == customer.id).with_for_update())
            if not wallet:
                wallet = Wallet(user_id=customer.id)
                session.add(wallet)
                await session.flush()
            key = f"telegram-credit:{message.from_user.id}:{message.chat.id}:{message.message_id}"
            prior = await session.scalar(select(WalletTransaction.id).where(WalletTransaction.idempotency_key == key))
            transaction = await post_wallet_transaction(
                session, wallet.id, amount=amount, kind="ADMIN_CREDIT", reference=reason,
                idempotency_key=key,
            )
            if not prior:
                session.add(AuditLog(admin_id=admin.id, action="wallet.credit_by_username", entity_type="customer",
                                 entity_id=str(customer.id), details={"username": customer.username,
                                                                      "telegram_id": customer.telegram_id, "amount": str(amount), "reason": reason}))
            balance = transaction.balance_after
            customer_label = f"@{customer.username}" if customer.username else f"Telegram {customer.telegram_id}"
    except (InvalidOperation, ValueError):
        await message.answer("Enter a positive amount within the wallet limit, with up to 2 decimal places. Usage: /credit @username-or-TELEGRAM_ID amount [reason]")
        return
    except PermissionError:
        await message.answer("Access denied.")
        return
    except LookupError as exc:
        await message.answer(str(exc))
        return
    await message.answer(f"Credited ${amount:.2f} to {customer_label}. New balance: ${format_wallet_balance(balance)}.")


@dp.message(Command("deliver"))
async def deliver_command(message: Message) -> None:
    if not message.from_user or not message.text:
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) != 3:
        await message.answer("Usage: /deliver ORDER_CODE delivery content")
        return
    code, content = parts[1], parts[2]
    try:
        async with SessionLocal() as session, session.begin():
            admin = await session.scalar(select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)).with_for_update())
            if not admin:
                raise ValueError("Access denied")
            role = await session.get(AdminRole, admin.role_id)
            if not role or not ("*" in role.permissions or "orders:deliver" in role.permissions):
                raise ValueError("Your role cannot deliver orders")
            order = await session.scalar(select(Order).where(Order.public_code == code).with_for_update())
            if not order or order.status != OrderStatus.PAID_AWAITING_ADMIN:
                raise ValueError("Order not found or it has already been delivered")
            order.status = OrderStatus.FULFILLED
            order.admin_id = admin.id
            order.delivery_content = encrypt_inventory(content)
            order.delivered_at = datetime.now(UTC)
            order_item = await session.scalar(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id).limit(1))
            product = await session.get(Product, order_item.product_id) if order_item else None
            receipt_values = {
                "code": order.public_code,
                "product_name": order_item.product_name if order_item else "Product",
                "quantity": order_item.quantity if order_item else 1,
                "amount": order.total,
                "created_at": order.created_at,
                "delivered_content": content,
                "instructions": product.delivery_instructions if product else "",
            }
            session.add(OrderEvent(
                order_id=order.id, event_type="MANUAL_DELIVERED", actor=f"admin:{admin.id}",
                details={"content_length": len(content)}))
            session.add(AuditLog(admin_id=admin.id, action="order.deliver", entity_type="order",
                                 entity_id=str(order.id), details={"order_code": order.public_code}))
            customer = await session.get(User, order.user_id)
            customer_tg_id = customer.telegram_id
        await message.bot.send_message(customer_tg_id, delivered_order_message(**receipt_values), parse_mode="HTML")
        await message.answer(f"Order {code} marked delivered.")
    except ValueError as exc:
        await message.answer(str(exc))


@dp.callback_query(F.data == "home")
async def home_callback(query: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    name = query.from_user.first_name if query.from_user else "there"
    async with SessionLocal() as session:
        ui = await load_bot_ui(session)
    await _edit_if_changed(query.message, welcome_text(name, ui), reply_markup=inline_menu(ui), parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data == "orders:list")
async def orders_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
        rows = (await session.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc()).limit(10))).all() if user else []
    await _send_order_history(query.message, rows)
    await query.answer()


@dp.callback_query(F.data.startswith("orders:show:"))
async def order_history_detail(query: CallbackQuery) -> None:
    if not query.from_user or not query.message:
        await query.answer()
        return
    try:
        order_id = UUID(query.data.split(":", 2)[2])
    except (ValueError, IndexError):
        await query.answer("Invalid order", show_alert=True)
        return
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
        order = await session.scalar(select(Order).options(selectinload(Order.items)).where(
            Order.id == order_id, Order.user_id == user.id if user else False)) if user else None
        item = order.items[0] if order and order.items else None
        product = await session.get(Product, item.product_id) if item else None
        delivery = None
        if order and order.delivery_content:
            if order.delivery_content.startswith("gAAAA"):
                try:
                    delivery = decrypt_inventory(order.delivery_content)
                except RuntimeError:
                    delivery = "Delivery is on record, but this item cannot be displayed here. Please contact support."
            else:
                delivery = order.delivery_content
        elif order and order.status == OrderStatus.FULFILLED:
            sold = (await session.scalars(select(InventoryItem).where(
                InventoryItem.order_id == order.id, InventoryItem.status == InventoryStatus.SOLD
            ).order_by(InventoryItem.created_at))).all()
            if sold:
                delivery = "\n".join(decrypt_inventory(row.encrypted_payload) for row in sold)
    if not order:
        await query.answer("Order not found", show_alert=True)
        return
    detail = (
        f"🧾 <b>Order {escape(order.public_code)}</b>\n\n"
        f"Product: {escape(item.product_name if item else 'Product')}\n"
        f"Quantity: {item.quantity if item else 1}\n"
        f"Amount: ${order.total:.2f}\n"
        f"Status: {escape(order.status.value.replace('_', ' ').title())}\n"
        f"Date: {escape(order.created_at.strftime('%b %d, %Y %H:%M'))}"
    )
    if delivery:
        codes = [line.strip() for line in delivery.splitlines() if line.strip()]
        detail += "\n\n<b>Your delivery:</b>\n" + "\n".join(f"{i}. <code>{escape(line)}</code>" for i, line in enumerate(codes, 1))
    elif order.status == OrderStatus.PAID_AWAITING_ADMIN:
        detail += "\n\nYour order is waiting for admin delivery."
    if delivery and product and product.delivery_instructions.strip():
        detail += "\n\n<b>How To Redeem</b>\n<i>Follow these steps carefully:</i>\n<blockquote>" + escape(product.delivery_instructions.strip()) + "</blockquote>"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="‹ Purchase history", callback_data="orders:list")],
        [InlineKeyboardButton(text="⌂ Home", callback_data="home")],
    ])
    await query.message.answer(detail, reply_markup=keyboard, parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data == "profile:home")
async def profile_callback(query: CallbackQuery) -> None:
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
        balance = await session.scalar(select(Wallet.balance).join(User).where(User.telegram_id == query.from_user.id)) if user else 0
        order_count = await session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user.id)) if user else 0
    if not user:
        await query.answer("Send /start first", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [icon_button("Wallet", "wallet", callback_data="wallet:home"), icon_button("Purchase history", "orders", callback_data="orders:list")],
        [icon_button("Home", "home", callback_data="home")],
    ])
    await query.message.answer(
        f"👤 <b>My Profile</b>\n\nName: {escape(query.from_user.full_name)}\n"
        f"Wallet: ${format_wallet_balance(balance or 0)}\nOrders: {order_count}\nLifetime spend: ${user.lifetime_spend:.2f}",
        reply_markup=keyboard, parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data == "replacements:list")
async def replacements_callback(query: CallbackQuery) -> None:
    await query.answer("Contact support with your order code to request a replacement.", show_alert=True)


@dp.message(F.text)
async def configured_quick_menu(message: Message) -> None:
    if not message.text:
        return
    async with SessionLocal() as session:
        ui = await load_bot_ui(session)
    button = next((item for item in ui["buttons"] if item.get("enabled") and
                   message.text in {
                       item["label"], item["quick_label"],
                       f"{item.get('emoji', '')} {item['label']}".strip(),
                       f"{item.get('emoji', '')} {item['quick_label']}".strip(),
                   }), None)
    if not button:
        return
    action = button["action"]
    if action == "shop:home":
        await shop(message)
    elif action in {"wallet:funds", "wallet:home"}:
        await wallet_command(message)
    elif action == "profile:home":
        await profile_command(message)
    elif action == "orders:list":
        await orders_command(message)
    elif action == "referrals:home":
        async with SessionLocal() as session:
            user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id)) if message.from_user else None
            referral_count = user.referral_count if user else 0
            referral_credits = user.referral_credits if user else Decimal("0.00")
        bot_user = await message.bot.get_me()
        if not user:
            await message.answer("Send /start first to open your referral account.")
            return
        if referral_count >= REFERRAL_LIMIT or referral_credits >= REFERRAL_CAP:
            text = ("<b>🎁 Refer &amp; Earn</b>\n\nYour referral reward limit of $3 has been reached.\n\n"
                    f"Referrals: {referral_count}\nWallet credit earned: ${referral_credits:.2f}")
        else:
            link = f"https://t.me/{bot_user.username}?start=ref_{message.from_user.id}"
            text = ("<b>🎁 Refer &amp; Earn</b>\n\n"
                    f"Refer Link - {escape(link)}\n\n$0.20 Wallet Credit / 10 refers\n\n"
                    f"Your referrals: {referral_count}\nWallet credit earned: ${referral_credits:.2f}\n\n"
                    "Only new customers who open the bot with your link count.")
        await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)
    elif action == "menu:support":
        await message.answer("Support: @" + get_settings().support_username)
    elif action == "menu:warranty":
        await message.answer("Warranty terms are shown on each product page. For order help, contact @" + get_settings().support_username)
    elif action == "menu:api":
        await message.answer("API access is not enabled yet. Contact @" + get_settings().support_username)
    elif action == "home":
        await _call_with_custom_emoji_fallback(
            message.answer, welcome_text(message.from_user.first_name if message.from_user else "there", ui),
            {"reply_markup": inline_menu(ui), "parse_mode": "HTML"})


async def main() -> None:
    token = get_settings().telegram_bot_token
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required to run the bot")
    bot = Bot(token)
    await bot.set_my_commands([
        BotCommand(command="start", description="Open Nova Keys"),
        BotCommand(command="shop", description="Browse products"),
        BotCommand(command="wallet", description="View balance"),
        BotCommand(command="orders", description="Order history"),
        BotCommand(command="profile", description="View your profile"),
        BotCommand(command="help", description="Get help"),
    ])
    await _resume_invoice_timers(bot)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
