import asyncio
import logging

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.entities import Admin
from app.services.customers import sync_customer_identity
from app.services.maintenance import load_maintenance


def channel_username() -> str:
    return "@" + get_settings().required_channel_username.strip().removeprefix("@")


def join_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Join channel", url=f"https://t.me/{channel_username()[1:]}")],
        [InlineKeyboardButton(text="Verify membership", callback_data="membership:verify")],
    ])


async def is_channel_member(bot, telegram_id: int) -> bool | None:
    try:
        member, bot_member = await asyncio.wait_for(asyncio.gather(
            bot.get_chat_member(channel_username(), telegram_id),
            bot.get_chat_member(channel_username(), bot.id),
        ), timeout=10)
    except (TelegramAPIError, TimeoutError):
        logging.warning("Required channel membership check unavailable")
        return None
    if bot_member.status not in {"creator", "administrator"}:
        logging.warning("The shop bot must be an administrator of the required channel")
        return None
    return member.status in {"creator", "administrator", "member"} or (
        member.status == "restricted" and member.is_member)


class CustomerAccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not isinstance(event, (Message, CallbackQuery)) or not event.from_user:
            return
        message = event if isinstance(event, Message) else event.message
        if not message or message.chat.type != "private":
            if isinstance(event, CallbackQuery):
                await event.answer("Open the bot in a private chat.", show_alert=True)
            return
        actor = event.from_user
        async with SessionLocal() as session, session.begin():
            user = await sync_customer_identity(session, actor)
            admin = await session.scalar(select(Admin.id).where(Admin.telegram_id == actor.id, Admin.is_active.is_(True)))
            verified = bool(user and user.channel_verified_at and user.verified_channel == channel_username())
            maintenance = await load_maintenance(session)
        # Keep operator tools available even when Telegram cannot check the channel.
        if admin:
            return await handler(event, data)
        if maintenance["enabled"]:
            if data.get("state"):
                await data["state"].clear()
            if isinstance(event, CallbackQuery):
                await event.answer("The bot is under maintenance. Please try again later.", show_alert=True)
            await message.answer(maintenance["message"], parse_mode=None)
            return
        member = await is_channel_member(data["bot"], actor.id)
        if member is True and isinstance(event, CallbackQuery) and event.data == "membership:verify":
            return await handler(event, data)
        if member is True and verified:
            return await handler(event, data)
        state = data.get("state")
        if member is False:
            async with SessionLocal() as session, session.begin():
                user = await sync_customer_identity(session, actor)
                if user:
                    user.channel_verified_at = None
                    user.verified_channel = None
            if state:
                pending = (await state.get_data()).get("pending_start_args", "")
                await state.clear()
                await state.update_data(pending_start_args=pending)
        if isinstance(event, Message) and event.text and event.text.split()[0].split("@")[0] == "/start" and state:
            parts = event.text.split(maxsplit=1)
            await state.update_data(pending_start_args=parts[1] if len(parts) > 1 else "")
        if isinstance(event, CallbackQuery):
            await event.answer("Join the channel and verify to continue." if member is not None else "Verification is temporarily unavailable. Please try again.", show_alert=True)
        text = ("Channel verification is temporarily unavailable. Please try Verify again shortly."
                if member is None else f"Join {channel_username()} and tap Verify membership to use the shop. Membership is required whenever you use the bot.")
        await message.answer(f"{text}\n\nYour Telegram ID: {actor.id}", reply_markup=join_keyboard())
