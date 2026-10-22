from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select

from app.api import routes
from app.core.db import get_session
from app.models.entities import Admin, AdminRole, AuditLog, Broadcast, BroadcastDelivery, Setting
from app.services.maintenance import DEFAULT_MESSAGE, MAINTENANCE_KEY, load_maintenance
from test_admin_customers import session, add_customer  # noqa: F401
from test_membership_and_customer_identity import Callback, Message, context, setup_middleware


@pytest.mark.asyncio
async def test_switch_is_persistent_and_broadcasts_only_on_transition(session):
    user, _ = await add_customer(session)
    await add_customer(session, username="blocked", telegram_id=2, blocked=True)
    assert (await load_maintenance(session))["enabled"] is False
    result = await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=True), session)
    assert result["recipients"] == 1
    assert result["broadcast_id"]
    assert (await load_maintenance(session)) == {"enabled": True, "message": DEFAULT_MESSAGE}
    delivery = await session.scalar(select(BroadcastDelivery))
    assert delivery.user_id == user.id
    result = await routes.update_admin_maintenance(
        routes.MaintenanceWrite(enabled=True, message="Fixing the shop"), session)
    assert result["broadcast_id"] is None
    assert await session.scalar(select(func.count()).select_from(Broadcast)) == 1
    await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=False), session)
    assert (await load_maintenance(session))["enabled"] is False
    await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=True), session)
    assert await session.scalar(select(func.count()).select_from(Broadcast)) == 2
    assert await session.scalar(select(func.count()).select_from(AuditLog)) == 4


@pytest.mark.asyncio
async def test_empty_audience_completes_without_later_broadcast_to_new_users(session):
    result = await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=True), session)
    assert result["recipients"] == 0
    assert (await session.scalar(select(Broadcast))).status == "COMPLETED"


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", [False, True])
async def test_maintenance_blocks_messages_and_old_checkout_buttons(session, monkeypatch, callback):
    await add_customer(session)
    await routes.update_admin_maintenance(
        routes.MaintenanceWrite(enabled=True, message="Maintenance <notice>"), session)
    gate, check = setup_middleware(monkeypatch, session)
    message = Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice"))
    event = Callback(message, "checkout:pay:old") if callback else message
    state = context()
    await state.set_state("checkout")
    await state.update_data(checkout_token="old")
    handler = AsyncMock()
    await gate(handler, event, {"bot": AsyncMock(), "state": state})
    handler.assert_not_awaited()
    check.assert_not_awaited()
    assert await state.get_state() is None
    assert await state.get_data() == {}
    message.answer.assert_awaited_once_with("Maintenance <notice>", parse_mode=None)
    if callback:
        assert event.answer.await_args.kwargs["show_alert"]


@pytest.mark.asyncio
async def test_admin_tools_stay_available_and_customers_can_return_after_off(session, monkeypatch):
    user, _ = await add_customer(session)
    from datetime import UTC, datetime
    from app.bot.membership import channel_username
    user.channel_verified_at = datetime.now(UTC)
    user.verified_channel = channel_username()
    await session.commit()
    await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=True), session)
    gate, check = setup_middleware(monkeypatch, session)
    handler = AsyncMock()
    owner = Message(SimpleNamespace(id=99, username=None, first_name="Owner"), "/maintenance off")
    await gate(handler, owner, {"bot": AsyncMock(), "state": context(99)})
    handler.assert_awaited_once()
    check.assert_not_awaited()
    await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=False), session)
    customer = Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice"))
    await gate(handler, customer, {"bot": AsyncMock(), "state": context()})
    assert handler.await_count == 2


@pytest.mark.asyncio
async def test_corrupt_setting_fails_closed(session):
    session.add(Setting(key=MAINTENANCE_KEY, value="not json"))
    await session.commit()
    assert (await load_maintenance(session))["enabled"] is True


@pytest.mark.asyncio
async def test_api_rejects_unauthenticated_changes(session, monkeypatch):
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(admin_api_token="new-secret"))
    app = FastAPI()
    app.include_router(routes.router)
    async def db():
        yield session
    app.dependency_overrides[get_session] = db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/admin/maintenance")).status_code == 401
        assert (await client.put("/api/v1/admin/maintenance", json={"enabled": True})).status_code == 401
        response = await client.put("/api/v1/admin/maintenance", json={"enabled": True},
                                    headers={"Authorization": "Bearer new-secret"})
        assert response.status_code == 200
    assert (await load_maintenance(session))["enabled"] is True


@pytest.mark.asyncio
async def test_telegram_switch_requires_settings_permission(session, monkeypatch):
    from app.bot import main
    from aiogram.filters.command import CommandObject
    setup_middleware(monkeypatch, session)
    message = Message(SimpleNamespace(id=99, username=None, first_name="Owner"))
    await main.admin_maintenance_command(message, CommandObject(command="maintenance", args="on"))
    assert (await load_maintenance(session))["enabled"] is False
    message.answer.assert_awaited_once_with("Access denied.")
    role = await session.scalar(select(AdminRole))
    role.permissions = ["settings:manage"]
    await session.commit()
    await main.admin_maintenance_command(message, CommandObject(command="maintenance", args="on Emergency maintenance"))
    assert (await load_maintenance(session)) == {"enabled": True, "message": "Emergency maintenance"}
    await main.admin_maintenance_command(message, CommandObject(command="maintenance", args="off"))
    assert (await load_maintenance(session))["enabled"] is False


@pytest.mark.asyncio
async def test_maintenance_prevents_automatic_sweep_rpc_calls(session, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.services.payments import sweeper
    await routes.update_admin_maintenance(routes.MaintenanceWrite(enabled=True), session)
    monkeypatch.setattr(sweeper, "get_settings", lambda: SimpleNamespace(bsc_sweep_enabled=True))
    monkeypatch.setattr(sweeper, "SessionLocal", async_sessionmaker(session.bind, expire_on_commit=False))
    clients = AsyncMock()
    monkeypatch.setattr(sweeper, "_clients", clients)
    await sweeper.process_bsc_sweeps()
    clients.assert_not_called()


@pytest.mark.parametrize("message", [" ", "x" * 4001])
def test_invalid_maintenance_messages_are_rejected(message):
    with pytest.raises(ValidationError):
        routes.MaintenanceWrite(enabled=True, message=message)
