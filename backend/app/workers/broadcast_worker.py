import asyncio
import re
import logging
from datetime import UTC, datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.entities import Broadcast, BroadcastDelivery, Product, User
from app.services.catalog import render_product_text

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("nova.broadcast")


async def prepare_one() -> bool:
    async with SessionLocal() as session, session.begin():
        broadcast = await session.scalar(select(Broadcast).where(Broadcast.status == "QUEUED")
                                         .order_by(Broadcast.created_at).with_for_update(skip_locked=True).limit(1))
        if not broadcast:
            return False
        broadcast.status = "SENDING"
        # Admin-created broadcasts may already carry an explicitly calculated audience.
        # Preserve it; only legacy/Telegram-created broadcasts with no recipients default
        # to every unblocked customer.
        has_audience = await session.scalar(select(BroadcastDelivery.id).where(
            BroadcastDelivery.broadcast_id == broadcast.id).limit(1))
        if not has_audience:
            user_ids = (await session.scalars(select(User.id).where(User.is_blocked.is_(False)))).all()
            for user_id in user_ids:
                session.add(BroadcastDelivery(broadcast_id=broadcast.id, user_id=user_id, status="PENDING"))
        await session.flush()
    return True


async def deliver_pending(bot: Bot) -> None:
    for _ in range(50):
        async with SessionLocal() as session, session.begin():
            row = await session.scalar(select(BroadcastDelivery).where(BroadcastDelivery.status == "PENDING")
                                       .order_by(BroadcastDelivery.id).with_for_update(skip_locked=True).limit(1))
            if not row:
                break
            user = await session.get(User, row.user_id)
            broadcast = await session.get(Broadcast, row.broadcast_id)
            if not user or not broadcast:
                row.status = "FAILED"
                continue
            row.status = "SENDING"
            row.claimed_at = datetime.now(UTC)
            telegram_id, message, delivery_id = user.telegram_id, broadcast.message, row.id
            product_id, product_action = broadcast.product_id, broadcast.product_action
            product = await session.get(Product, product_id) if product_id else None
        try:
            # The Telegram request runs outside the transaction. SENDING is recovered
            # on restart; this gives at-least-once delivery if the process dies mid-send.
            markup = None
            if product:
                callback = f"product:{product.id}:a" if product_action == "details" else f"buy:{product.id}:1"
                label = "View product" if product_action == "details" else "🛒 Buy now"
                custom_id = product.emoji_id if product_action == "details" else product.restock_emoji_id
                fallback = product.emoji if product_action == "details" else product.restock_emoji
                button_kwargs = {"text": label, "callback_data": callback}
                if custom_id and str(custom_id).isdigit():
                    button_kwargs["icon_custom_emoji_id"] = custom_id
                elif fallback:
                    button_kwargs["text"] = f"{fallback} {label}"
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(**button_kwargs)]])
            try:
                # Native Unicode emoji pass through unchanged. :<emoji-id>: is
                # the admin UI's portable notation for Telegram custom emoji.
                outbound = render_product_text(message) if not product else message
                await bot.send_message(
                    telegram_id, outbound, reply_markup=markup,
                    parse_mode="HTML",
                )
            except TelegramBadRequest:
                if not product:
                    # If Telegram rejects a custom emoji entity (for example the
                    # bot account cannot use it), preserve Unicode emoji and retry
                    # as plain text after removing the custom markup.
                    plain = re.sub(r'<tg-emoji\s+emoji-id="\d+"[^>]*>(.*?)</tg-emoji>', r"\1", outbound, flags=re.DOTALL)
                    await bot.send_message(telegram_id, plain, reply_markup=markup)
                    result = "SENT"
                else:
                    result = None
                if not product:
                    pass
                else:
                # Custom emoji require Telegram Premium on the bot owner's account.
                # If unavailable, retry using each emoji's visible fallback text.
                    fallback_message = re.sub(r'<tg-emoji\s+emoji-id="\d+"[^>]*>(.*?)</tg-emoji>', r"\1", message, flags=re.DOTALL)
                    callback = f"product:{product.id}:a" if product_action == "details" else f"buy:{product.id}:1"
                    fallback = product.emoji if product_action == "details" else product.restock_emoji
                    label = "View product" if product_action == "details" else "🛒 Buy now"
                    fallback_markup = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text=f"{fallback} {label}" if fallback else label, callback_data=callback)
                    ]])
                    await bot.send_message(telegram_id, fallback_message, reply_markup=fallback_markup, parse_mode="HTML")
            result = "SENT"
        except Exception as exc:
            log.warning("Broadcast delivery failed (%s)", type(exc).__name__)
            result = "FAILED"
        async with SessionLocal() as session, session.begin():
            row = await session.scalar(select(BroadcastDelivery).where(BroadcastDelivery.id == delivery_id).with_for_update())
            if row and row.status == "SENDING":
                row.status = result
        await asyncio.sleep(0.05)
    async with SessionLocal() as session, session.begin():
        active = (await session.scalars(select(Broadcast).where(Broadcast.status == "SENDING").with_for_update(skip_locked=True))).all()
        for broadcast in active:
            pending = await session.scalar(select(BroadcastDelivery.id).where(
                BroadcastDelivery.broadcast_id == broadcast.id, BroadcastDelivery.status.in_(["PENDING", "SENDING"])).limit(1))
            if not pending:
                broadcast.status = "COMPLETED"


async def main() -> None:
    token = get_settings().telegram_bot_token
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required to run the broadcast worker")
    async with Bot(token) as bot:
        async with SessionLocal() as session, session.begin():
            abandoned = (await session.scalars(select(BroadcastDelivery).where(
                BroadcastDelivery.status == "SENDING",
                BroadcastDelivery.claimed_at < datetime.now(UTC) - timedelta(minutes=5),
            ).with_for_update(skip_locked=True))).all()
            for row in abandoned:
                row.status = "PENDING"
        while True:
            # Stale SENDING rows are recovered on process start. A crash after Telegram
            # accepts a message but before SENT commits can cause one duplicate send.
            await prepare_one()
            await deliver_pending(bot)
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
