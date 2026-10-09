import asyncio
from html import escape
import logging
from math import ceil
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
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BufferedInputFile, BotCommand, CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, KeyboardButton
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.bot_ui import load_bot_ui
from app.core.db import SessionLocal
from app.models.entities import Admin, AdminRole, AuditLog, Category, DepositInvoice, InventoryItem, InventoryStatus, InvoiceStatus, Order, OrderEvent, OrderItem, OrderStatus, Product, User, Wallet
from app.services.orders import purchase_product
from app.services.telegram_orders import delivered_order_message
from app.services.payments.invoices import create_bep20_invoice, format_payment_amount
from app.services.payments.addresses import get_or_create_bsc_deposit_address, register_bsc_webhook_address
from app.services.inventory import decrypt_inventory, encrypt_inventory
from app.services.catalog import format_warranty
from app.services.wallet import post_wallet_transaction

logging.basicConfig(level=logging.INFO)
dp = Dispatcher(storage=MemoryStorage())
invoice_timer_tasks: set[asyncio.Task] = set()
REFERRAL_REWARD = Decimal("0.20")
REFERRAL_CAP = Decimal("3.00")
REFERRAL_LIMIT = 150


async def _edit_if_changed(message: Message, text: str, **kwargs) -> None:
    try:
        await message.edit_text(text, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


class DepositAmount(StatesGroup):
    waiting_custom = State()


def quick_menu(ui: dict) -> ReplyKeyboardMarkup:
    buttons = [item for item in ui["buttons"] if item.get("enabled") and item.get("action") != "url"]
    width = ui["buttons_per_row"]
    keyboard = []
    for start in range(0, min(len(buttons), 6), width):
        keyboard.append([KeyboardButton(text=(item["quick_label"] if item.get("emoji_id") else f"{item.get('emoji', '')} {item['quick_label']}").strip(), icon_custom_emoji_id=item.get("emoji_id") or None,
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
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    emoji_id = emoji_id or get_settings().custom_emoji_ids.get(key)
    if emoji_id:
        kwargs["icon_custom_emoji_id"] = emoji_id
    elif fallback_emoji:
        kwargs["text"] = f"{fallback_emoji} {text}"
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
    return next((button.get("emoji_id") for button in ui["buttons"] if button.get("id") == key and button.get("emoji_id")), None)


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
                                 emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop"))])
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
        mappings = sorted(
            (item for item in ui.get("text_emojis", [])
             if item.get("emoji") and str(item.get("emoji_id", "")).isdigit()),
            key=lambda item: len(item["emoji"]), reverse=True,
        )
        for item in mappings:
            emoji = escape(item["emoji"])
            rendered = rendered.replace(emoji, f'<tg-emoji emoji-id="{item["emoji_id"]}">{emoji}</tg-emoji>')
        return rendered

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
    name = message.from_user.first_name if message.from_user else "there"
    if message.from_user:
        referral_telegram_id = None
        args = command.args or ""
        if args.startswith("ref_") and args[4:].isdigit():
            referral_telegram_id = int(args[4:])
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id).with_for_update())
            if not user:
                user = User(telegram_id=message.from_user.id, username=message.from_user.username,
                            first_name=message.from_user.first_name or "Customer")
                session.add(user)
                await session.flush()
                session.add(Wallet(user_id=user.id))
                if referral_telegram_id and referral_telegram_id != message.from_user.id:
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
            elif not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                session.add(Wallet(user_id=user.id))
    async with SessionLocal() as session:
        ui = await load_bot_ui(session)
    await message.answer(welcome_text(name, ui), reply_markup=inline_menu(ui), parse_mode="HTML")
    if ui["quick_menu_enabled"]:
        await message.answer("Quick menu", reply_markup=quick_menu(ui))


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
                                 emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop")) for c in categories[start:start + width]])
    rows.extend(_product_item_rows(uncategorized_products, stock_counts, ui, "u"))
    if uncategorized_total > 10:
        pages = (uncategorized_total + 9) // 10
        rows.append([InlineKeyboardButton(text=f"1/{pages}", callback_data="page:noop"),
                     icon_button("Next ›", "shop", callback_data="products:uncategorized:1")])
    rows.append([icon_button("↻ Refresh", "shop", callback_data="shop:home"), icon_button("Home", "home", callback_data="home", emoji_id=menu_icon_id(ui, "home"))])
    await message.answer("<b>Shop</b>\n\nChoose a category or product:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")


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
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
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
    await query.message.edit_text(f"💰 Wallet balance: ${format_wallet_balance(balance)}", reply_markup=keyboard)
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
    await query.message.edit_text(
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
    await query.message.edit_text(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)
    await query.answer()


@dp.callback_query(F.data == "menu:api")
async def api_menu_callback(query: CallbackQuery) -> None:
    await query.answer("API access is not enabled yet. Contact support.", show_alert=True)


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
                text += "\n/credit @username amount [reason] · Credit a wallet"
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
                                 emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop")) for c in categories[start:start + width]])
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
                                 emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop"))])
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
        await target.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    else:
        await _edit_if_changed(target.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
        await target.answer()


@dp.callback_query(F.data == "page:noop")
async def noop_page(query: CallbackQuery) -> None:
    await query.answer()


@dp.callback_query(F.data.startswith("product:"))
async def product_callback(query: CallbackQuery) -> None:
    _, product_id, *scope = query.data.split(":")
    try:
        product_uuid = UUID(product_id)
    except ValueError:
        await query.answer("Invalid product", show_alert=True)
        return
    async with SessionLocal() as session:
        product = await session.get(Product, product_uuid)
        stock = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.AVAILABLE))
        sold_count = await session.scalar(select(func.count()).select_from(InventoryItem).where(
            InventoryItem.product_id == product_uuid, InventoryItem.status == InventoryStatus.SOLD))
        ui = await load_bot_ui(session)
    if not product:
        await query.answer("Product not found", show_alert=True)
        return
    automatic = product.delivery_mode.value == "AUTO"
    available = stock or 0
    status = f"In stock: {available}" if automatic and available else ("Sold out" if automatic else "Delivered by an admin")
    buy_button = icon_button("Buy Now" if not automatic or available else "Sold out", "buy" if not automatic or available else "sold_out",
                             callback_data=f"buy:{product.id}:1", style="success" if not automatic or available else "danger",
                             emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop"))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [buy_button],
        [icon_button("Back", "back", callback_data=(f"category:{product.category_id}:0" if product.category_id else f"products:{'uncategorized' if scope and scope[0] == 'u' else 'all'}:0"), emoji_id=menu_icon_id(ui, "shop"), fallback_emoji=menu_icon_emoji(ui, "shop")),
         icon_button("Home", "home", callback_data="home", emoji_id=menu_icon_id(ui, "home"), fallback_emoji=menu_icon_emoji(ui, "home"))],
    ])
    detail_text = (
        f"<b>{escape(product.name)}</b>\n\n"
        "<blockquote>"
        f"<b>Price:</b> ${product.price:.2f}\n"
        f"<b>Warranty:</b> {escape(format_warranty(product.warranty_days))}\n"
        f"<b>Stock:</b> {available if automatic else 'Admin delivery'}\n"
        f"<b>Type:</b> {'Automatic' if automatic else 'Manual delivery'}\n"
        f"<b>Sold:</b> {sold_count or 0} items"
        "</blockquote>\n\n"
        f"<b>Description</b>\n<blockquote>{escape(product.description or 'No description provided.')}</blockquote>\n\n"
        f"<i>{'Automatic delivery after payment.' if automatic else 'An admin will deliver this product after payment.'}</i>\n\n{status}"
    )
    if product.delivery_instructions.strip():
        detail_text += (
            "\n\n<b>How To Redeem</b>\n"
            "<i>Follow these steps carefully:</i>\n"
            f"<blockquote>{escape(product.delivery_instructions.strip())}</blockquote>"
        )
    await query.message.edit_text(detail_text, reply_markup=markup, parse_mode="HTML")
    await query.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy_callback(query: CallbackQuery) -> None:
    if not query.from_user:
        return
    _, product_id, quantity = query.data.split(":")
    try:
        product_uuid = UUID(product_id)
        qty = int(quantity)
        async with SessionLocal() as session:
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first.")
            product = await session.get(Product, product_uuid)
            wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
            ui = await load_bot_ui(session)
        if not product or not product.is_active:
            raise ValueError("This product is no longer available.")
        if qty < 1 or qty > 100:
            raise ValueError("Invalid quantity.")
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    total = product.price * qty
    balance = wallet.balance if wallet else Decimal("0.00")
    choices = []
    if balance >= total:
        choices.append([icon_button(f"Pay from wallet · ${total:.2f}", "wallet", callback_data=f"checkout:wallet:{product.id}:{qty}", style="success", emoji_id=menu_icon_id(ui, "wallet"), fallback_emoji=menu_icon_emoji(ui, "wallet"))])
    else:
        choices.append([InlineKeyboardButton(text=f"Wallet ${format_wallet_balance(balance)} · ${format_wallet_balance(total - balance)} more needed", callback_data="page:noop")])
    if total >= Decimal("0.10"):
        choices.append([icon_button(f"Pay with USDT · ${total:.2f}", "buy", callback_data=f"checkout:usdt:{product.id}:{qty}", style="primary", emoji_id=menu_icon_id(ui, "buy"), fallback_emoji=menu_icon_emoji(ui, "buy"))])
    else:
        choices.append([InlineKeyboardButton(text="USDT invoices start at $0.10", callback_data="page:noop")])
    choices.append([icon_button("‹ Back to product", "back", callback_data=f"product:{product.id}:a"), icon_button("⌂ Home", "home", callback_data="home")])
    await query.message.edit_text(f"<b>Checkout</b>\n\n{escape(product.name)} × {qty}\nTotal: <b>${total:.2f}</b>\nWallet balance: ${format_wallet_balance(balance)}\n\nChoose how you want to pay:",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=choices), parse_mode="HTML")
    await query.answer()


async def _finish_purchase(query: CallbackQuery, product_id: str, quantity: int) -> None:
    try:
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            if not user:
                raise ValueError("Please send /start first.")
            if not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                session.add(Wallet(user_id=user.id))
                await session.flush()
            order, delivered = await purchase_product(session, user.id, UUID(product_id), quantity)
            name = order.items[0].product_name if order.items else "Product"
            product = await session.get(Product, UUID(product_id))
            code, status, total, created_at = order.public_code, order.status.value, order.total, order.created_at
            instructions = product.delivery_instructions if product else ""
            customer_id = user.telegram_id
            admin_ids = (await session.scalars(select(Admin.telegram_id).where(Admin.is_active.is_(True)))).all() if status == "PAID_AWAITING_ADMIN" else []
    except ValueError as exc:
        await query.answer(str(exc), show_alert=True)
        return
    if delivered:
        receipt = delivered_order_message(code=code, product_name=name, quantity=quantity, amount=total,
                                          created_at=created_at, delivered_content="\n".join(delivered),
                                          instructions=instructions)
        await query.message.answer(receipt, parse_mode="HTML")
    elif status == "PAID_AWAITING_ADMIN":
        await query.message.answer(f"✅ Payment complete · {code}\n\n📦 {name} × {quantity}\nAmount: ${total:.2f}\n\nAn admin will deliver this product shortly.")
        for admin_id in admin_ids:
            try:
                await query.bot.send_message(admin_id, f"🚚 Pending delivery\n{code}\nCustomer: {customer_id}\nProduct: {name} × {quantity}\nAmount: ${total:.2f}\nUse /deliver {code} <delivery content> after verifying fulfillment.")
            except Exception as exc:
                logging.warning("Could not notify admin %s (%s)", admin_id, type(exc).__name__)
    await query.answer("Purchase complete")


@dp.callback_query(F.data.startswith("checkout:wallet:"))
async def checkout_wallet(query: CallbackQuery) -> None:
    _, _, product_id, quantity = query.data.split(":")
    await _finish_purchase(query, product_id, int(quantity))


@dp.callback_query(F.data.startswith("checkout:usdt:"))
async def checkout_usdt(query: CallbackQuery) -> None:
    if not query.from_user:
        return
    _, _, product_id, raw_quantity = query.data.split(":")
    try:
        product_uuid, quantity = UUID(product_id), int(raw_quantity)
        async with SessionLocal() as session, session.begin():
            user = await session.scalar(select(User).where(User.telegram_id == query.from_user.id))
            product = await session.get(Product, product_uuid)
            if not user or not product or not product.is_active:
                raise ValueError("Product or customer not found.")
            if quantity < 1 or quantity > 100:
                raise ValueError("Invalid product quantity.")
            if not await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id)):
                session.add(Wallet(user_id=user.id))
                await session.flush()
            if product.delivery_mode.value == "AUTO":
                available = await session.scalar(select(func.count()).select_from(InventoryItem).where(
                    InventoryItem.product_id == product.id, InventoryItem.status == InventoryStatus.AVAILABLE)) or 0
                if available < quantity:
                    raise ValueError("There is not enough stock for this purchase.")
            amount = max(Decimal("0.10"), product.price * quantity)
            invoice = await create_bep20_invoice(session, user.id, amount)
            invoice.checkout_product_id = product.id
            invoice.checkout_quantity = quantity
            invoice_id = invoice.id
            invoice_amount, receiver, code, expires = invoice.expected_amount, invoice.receiver, invoice.public_code, invoice.expires_at
    except (ValueError, InvalidOperation, RuntimeError) as exc:
        await query.answer(str(exc), show_alert=True)
        return
    await _send_deposit_invoice(query.message, invoice_id, invoice_amount, receiver, code, expires, amount,
                                product_payment=True)
    await query.answer("Product payment invoice created")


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
        orders = (await session.scalars(select(Order).where(Order.status == OrderStatus.PAID_AWAITING_ADMIN).order_by(Order.created_at))).all() if can_deliver else []
    lines = ["🛠 <b>Admin tools</b>"]
    lines.append("/admin · Show this menu")
    if can_deliver:
        lines.append("/deliver ORDER_CODE delivery text · Fulfill a pending order")
        lines.append("\n🚚 <b>Pending deliveries</b>")
        lines.extend(f"{o.public_code} · ${o.total:.2f}" for o in orders)
        if not orders:
            lines.append("No pending deliveries.")
    if can_credit:
        lines.append("\n/credit @username amount [reason] · Admin-only wallet credit")
    if not can_deliver and not can_credit:
        lines.append("Your role has no Telegram admin actions assigned. Use the web panel for your permitted tasks.")
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("credit"))
async def admin_credit_wallet(message: Message) -> None:
    """Hidden owner/admin command: /credit @username amount [reason]."""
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
        await message.answer("Usage: /credit @username amount [reason]")
        return
    username = parts[1].strip().removeprefix("@").lower()
    reason = parts[3].strip() if len(parts) > 3 and parts[3].strip() else "Admin wallet credit"
    try:
        amount = Decimal(parts[2])
        if not amount.is_finite() or amount <= 0 or amount >= Decimal("10000000000000000") or amount.as_tuple().exponent < -2 or len(reason) > 100:
            raise ValueError
        async with SessionLocal() as session, session.begin():
            admin = await session.scalar(select(Admin).where(
                Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True)))
            role = await session.get(AdminRole, admin.role_id) if admin else None
            if not admin or not role or not ("*" in role.permissions or "wallet:adjust" in role.permissions):
                raise PermissionError("Access denied.")
            customer = await session.scalar(select(User).where(func.lower(User.username) == username).with_for_update())
            if not customer:
                raise LookupError(f"No customer found with username @{username}.")
            wallet = await session.scalar(select(Wallet).where(Wallet.user_id == customer.id).with_for_update())
            if not wallet:
                wallet = Wallet(user_id=customer.id)
                session.add(wallet)
                await session.flush()
            transaction = await post_wallet_transaction(
                session, wallet.id, amount=amount, kind="ADMIN_CREDIT", reference=reason,
                idempotency_key=f"admin-credit:{uuid4()}",
            )
            session.add(AuditLog(admin_id=admin.id, action="wallet.credit_by_username", entity_type="customer",
                                 entity_id=str(customer.id), details={"username": customer.username,
                                                                      "amount": str(amount), "reason": reason}))
            balance = transaction.balance_after
    except (InvalidOperation, ValueError):
        await message.answer("Enter a positive amount with up to 2 decimal places. Usage: /credit @username amount [reason]")
        return
    except PermissionError:
        await message.answer("Access denied.")
        return
    except LookupError as exc:
        await message.answer(str(exc))
        return
    await message.answer(f"Credited ${amount:.2f} to @{username}. New balance: ${balance:.2f}.")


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
async def home_callback(query: CallbackQuery) -> None:
    name = query.from_user.first_name if query.from_user else "there"
    async with SessionLocal() as session:
        ui = await load_bot_ui(session)
    await query.message.edit_text(welcome_text(name, ui), reply_markup=inline_menu(ui), parse_mode="HTML")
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
    if product and product.delivery_instructions.strip():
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
                   message.text in {item["label"], item["quick_label"]}), None)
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
        await message.answer(welcome_text(message.from_user.first_name if message.from_user else "there", ui),
                             reply_markup=inline_menu(ui), parse_mode="HTML")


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
