from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import GetChatMember
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import main, membership
from app.models.entities import AdminRole, AuditLog, User, Wallet, WalletTransaction
from app.services.customers import find_credit_customer, sync_customer_identity
from test_admin_customers import session, add_customer  # noqa: F401


class Message:
    def __init__(self, sender, text="/shop", bot=None, message_id=1):
        self.from_user = sender
        self.text = text
        self.chat = SimpleNamespace(id=sender.id, type="private")
        self.bot = bot
        self.message_id = message_id
        self.answer = AsyncMock()
        self.edit_text = AsyncMock()


class Callback:
    def __init__(self, message, data="shop:home"):
        self.message = message
        self.from_user = message.from_user
        self.data = data
        self.answer = AsyncMock()
        self.bot = message.bot


def context(user_id=1):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def setup_middleware(monkeypatch, session, member=True):
    factory = async_sessionmaker(session.bind, expire_on_commit=False)
    monkeypatch.setattr(membership, "SessionLocal", factory)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(membership, "Message", Message)
    monkeypatch.setattr(membership, "CallbackQuery", Callback)
    check = AsyncMock(return_value=member)
    monkeypatch.setattr(membership, "is_channel_member", check)
    return membership.CustomerAccessMiddleware(), check


@pytest.mark.asyncio
async def test_username_updates_even_while_channel_access_is_blocked(session, monkeypatch):
    user, _ = await add_customer(session, username=None)
    gate, _ = setup_middleware(monkeypatch, session, member=False)
    sender = SimpleNamespace(id=1, username="new_username", first_name="Updated name")
    event = Message(sender)
    handler = AsyncMock()
    await gate(handler, event, {"bot": AsyncMock(), "state": context()})
    handler.assert_not_awaited()
    await session.refresh(user)
    assert user.username == "new_username"
    assert user.first_name == "Updated name"
    assert (await find_credit_customer(session, "@NEW_USERNAME")).id == user.id
    assert (await find_credit_customer(session, "1")).id == user.id
    assert "Verify membership" in str(event.answer.await_args.kwargs["reply_markup"])


@pytest.mark.asyncio
async def test_existing_member_must_click_verify_before_features(session, monkeypatch):
    await add_customer(session)
    gate, check = setup_middleware(monkeypatch, session)
    event = Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice"))
    handler = AsyncMock()
    state = context()
    await gate(handler, event, {"bot": AsyncMock(), "state": state})
    handler.assert_not_awaited()
    callback = Callback(event, "membership:verify")

    async def verify(event, data):
        await main.verify_membership(event, data["state"])

    await gate(verify, callback, {"bot": AsyncMock(), "state": state})
    user = await session.scalar(select(User).where(User.telegram_id == 1).execution_options(populate_existing=True))
    assert user.channel_verified_at
    assert user.verified_channel == "@e_bundle_tools_Shopee"
    await session.commit()
    await gate(handler, event, {"bot": AsyncMock(), "state": state})
    handler.assert_awaited_once()
    assert check.await_count == 3  # Every action checks Telegram again.


@pytest.mark.asyncio
async def test_leaving_channel_clears_verification_and_pending_checkout(session, monkeypatch):
    user, _ = await add_customer(session)
    user.channel_verified_at = datetime.now(UTC)
    user.verified_channel = "@e_bundle_tools_Shopee"
    await session.commit()
    gate, _ = setup_middleware(monkeypatch, session, member=False)
    state = context()
    await state.set_state(main.ProductCheckout.review)
    await state.update_data(checkout_token="old", product_id="old")
    event = Callback(Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice")), "checkout:pay:old")
    handler = AsyncMock()
    await gate(handler, event, {"bot": AsyncMock(), "state": state})
    handler.assert_not_awaited()
    await session.refresh(user)
    assert user.channel_verified_at is None
    assert "checkout_token" not in await state.get_data()
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_verification_failure_cannot_unlock_features(session, monkeypatch):
    user, _ = await add_customer(session)
    user.channel_verified_at = datetime.now(UTC)
    user.verified_channel = "@e_bundle_tools_Shopee"
    await session.commit()
    gate, _ = setup_middleware(monkeypatch, session, member=None)
    event = Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice"))
    handler = AsyncMock()
    await gate(handler, event, {"bot": AsyncMock(), "state": context()})
    handler.assert_not_awaited()
    assert "temporarily unavailable" in event.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_new_customer_keeps_referral_until_successful_verification(session, monkeypatch):
    referrer, _ = await add_customer(session, telegram_id=10)
    gate, check = setup_middleware(monkeypatch, session, member=False)
    sender = SimpleNamespace(id=11, username=None, first_name="New customer")
    event = Message(sender, text="/start ref_10")
    state = context(11)
    await gate(AsyncMock(), event, {"bot": AsyncMock(), "state": state})
    assert (await state.get_data())["pending_start_args"] == "ref_10"
    check.return_value = True
    callback = Callback(event, "membership:verify")

    async def verify(event, data):
        await main.verify_membership(event, data["state"])

    await gate(verify, callback, {"bot": AsyncMock(), "state": state})
    user = await session.scalar(select(User).where(User.telegram_id == 11))
    assert user.referred_by_id == referrer.id
    assert user.username is None
    assert user.channel_verified_at is not None
    assert await session.scalar(select(Wallet.id).where(Wallet.user_id == user.id))


@pytest.mark.asyncio
async def test_operator_commands_remain_available_without_channel_service(session, monkeypatch):
    gate, check = setup_middleware(monkeypatch, session, member=None)
    event = Message(SimpleNamespace(id=99, username=None, first_name="Owner"), "/credit 1 5")
    handler = AsyncMock()
    await gate(handler, event, {"bot": AsyncMock(), "state": context(99)})
    handler.assert_awaited_once()
    check.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,is_member,expected", [("member", False, True), ("administrator", False, True), ("creator", False, True), ("left", False, False), ("kicked", False, False), ("restricted", True, True), ("restricted", False, False)])
async def test_membership_statuses(status, is_member, expected):
    async def get_member(channel, user_id):
        return SimpleNamespace(status="administrator" if user_id == 9 else status, is_member=is_member)
    bot = SimpleNamespace(id=9, get_chat_member=AsyncMock(side_effect=get_member))
    assert await membership.is_channel_member(bot, 1) is expected


@pytest.mark.asyncio
async def test_telegram_permission_error_is_unavailable_not_verified():
    bot = SimpleNamespace(id=9, get_chat_member=AsyncMock(side_effect=TelegramBadRequest(method=GetChatMember(chat_id="@channel", user_id=1), message="chat not found")))
    assert await membership.is_channel_member(bot, 1) is None


@pytest.mark.asyncio
async def test_bot_without_channel_admin_permission_cannot_verify_customers():
    bot = SimpleNamespace(id=9, get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")))
    assert await membership.is_channel_member(bot, 1) is None


@pytest.mark.asyncio
async def test_credit_by_numeric_id_handles_missing_username_and_retries_once(session, monkeypatch):
    user, wallet = await add_customer(session, username=None)
    await session.execute(update(AdminRole).values(permissions=["*"]))
    await session.commit()
    setup_middleware(monkeypatch, session)
    sender = SimpleNamespace(id=99, username=None, first_name="Owner")
    event = Message(sender, "/credit 1 5.25 Support correction", bot=AsyncMock(), message_id=42)
    await main.admin_credit_wallet(event)
    await main.admin_credit_wallet(event)
    await session.refresh(wallet)
    assert wallet.balance == Decimal("30.25")
    assert await session.scalar(select(func.count()).select_from(WalletTransaction)) == 1
    assert await session.scalar(select(func.count()).select_from(AuditLog)) == 1
    assert "Telegram 1" in event.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_stale_username_never_credits_wrong_customer(session, monkeypatch):
    _, wallet = await add_customer(session, username="old_name")
    await session.execute(update(AdminRole).values(permissions=["*"]))
    await session.commit()
    setup_middleware(monkeypatch, session)
    bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(username="new_name")))
    event = Message(SimpleNamespace(id=99, username=None, first_name="Owner"), "/credit @old_name 5", bot=bot)
    await main.admin_credit_wallet(event)
    await session.refresh(wallet)
    assert wallet.balance == Decimal("25")
    assert "outdated" in event.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_removed_or_reassigned_username_is_synced_using_immutable_id(session):
    old_owner, _ = await add_customer(session, "new_name")
    customer, _ = await add_customer(session, "old_name", 2)
    await sync_customer_identity(session, SimpleNamespace(id=2, username="new_name", first_name="Customer"))
    await session.commit()
    await session.refresh(old_owner)
    assert old_owner.username is None
    assert (await find_credit_customer(session, "@new_name")).id == customer.id
    await sync_customer_identity(session, SimpleNamespace(id=2, username=None, first_name="Customer"))
    await session.commit()
    assert (await find_credit_customer(session, "2")).id == customer.id
