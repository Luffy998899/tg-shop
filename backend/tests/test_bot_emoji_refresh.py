from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import InlineKeyboardMarkup

from app.bot.main import _edit_if_changed, icon_button, menu_icon_id


@pytest.mark.asyncio
async def test_unchanged_refresh_preserves_custom_icons():
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        icon_button("Product", "shop", callback_data="product:1", emoji_id="123")]])
    edit = AsyncMock(side_effect=TelegramBadRequest(
        method=EditMessageText(chat_id=1, message_id=1, text="Shop"),
        message="Bad Request: message is not modified"))
    from types import SimpleNamespace
    await _edit_if_changed(SimpleNamespace(edit_text=edit), "Shop", reply_markup=markup)
    assert edit.await_count == 1
    assert markup.inline_keyboard[0][0].icon_custom_emoji_id == "123"
    assert menu_icon_id({"buttons": [{"id": "shop", "emoji_id": "456"}]}, "shop") == "456"


@pytest.mark.asyncio
async def test_unrelated_error_does_not_remove_icons():
    edit = AsyncMock(side_effect=TelegramBadRequest(
        method=EditMessageText(chat_id=1, message_id=1, text="Shop"),
        message="Bad Request: message to edit not found"))
    from types import SimpleNamespace
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        icon_button("Product", "shop", callback_data="product:1", emoji_id="123")]])
    with pytest.raises(TelegramBadRequest):
        await _edit_if_changed(SimpleNamespace(edit_text=edit), "Shop", reply_markup=markup)
    assert edit.await_count == 1


@pytest.mark.parametrize("icon", ["6131856574353776928", ":6131856574353776928:"])
def test_category_accepts_full_custom_emoji_id(icon):
    from app.api.routes import CategoryWrite
    assert CategoryWrite(name="Category", emoji=icon).emoji == icon


def test_welcome_renders_default_custom_emojis():
    from app.bot.main import welcome_text
    from app.core.bot_ui import default_bot_ui
    result = welcome_text("Customer", default_bot_ui())
    assert "Hey Customer!" in result
    assert '<tg-emoji emoji-id="5373303394976929925">' in result


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    "Bad Request: BUTTON_ICON_INVALID",
    "Bad Request: DOCUMENT_INVALID",
    "Bad Request: can't parse entities: invalid custom emoji identifier specified",
])
async def test_rejected_emoji_retries_only_current_request(error):
    from app.bot.main import _call_with_custom_emoji_fallback
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        icon_button("Product", "shop", callback_data="product:1", emoji_id="123")]])
    call = AsyncMock(side_effect=[TelegramBadRequest(
        method=EditMessageText(chat_id=1, message_id=1, text="Shop"), message=error), None])
    await _call_with_custom_emoji_fallback(
        call, '<tg-emoji emoji-id="123">✨</tg-emoji> Product',
        {"reply_markup": markup, "parse_mode": "HTML"})
    assert call.await_count == 2
    assert call.await_args.args[0] == "✨ Product"
    assert call.await_args.kwargs["reply_markup"].inline_keyboard[0][0].icon_custom_emoji_id is None
    assert markup.inline_keyboard[0][0].icon_custom_emoji_id == "123"
    assert menu_icon_id({"buttons": [{"id": "shop", "emoji_id": "456"}]}, "shop") == "456"
