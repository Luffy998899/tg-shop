"""Shared, persistent maintenance switch and transactional announcement queue."""
import json

from sqlalchemy import select, text

from app.models.entities import AuditLog, Broadcast, BroadcastDelivery, Setting, User

MAINTENANCE_KEY = "bot_maintenance"
DEFAULT_MESSAGE = (
    "🛠 The bot is temporarily under maintenance. All shop features are paused. "
    "Please do not send deposits to previously displayed addresses. "
    "We will be back once maintenance is complete."
)


async def load_maintenance(session) -> dict:
    value = await session.scalar(select(Setting.value).where(Setting.key == MAINTENANCE_KEY))
    if value is None:
        return {"enabled": False, "message": DEFAULT_MESSAGE}
    # Invalid stored state must never accidentally reopen the shop.
    try:
        state = json.loads(value)
        if not isinstance(state.get("enabled"), bool) or not isinstance(state.get("message"), str):
            raise ValueError("Invalid maintenance state")
        return {"enabled": state["enabled"], "message": state["message"] or DEFAULT_MESSAGE}
    except (ValueError, TypeError, AttributeError):
        return {"enabled": True, "message": DEFAULT_MESSAGE}


async def set_maintenance(session, admin_id, *, enabled: bool, message: str) -> dict:
    # Also serialize the first write when the setting row does not exist yet.
    if session.bind.dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(726193512)"))
    row = await session.scalar(select(Setting).where(Setting.key == MAINTENANCE_KEY).with_for_update())
    previous = await load_maintenance(session)
    state = {"enabled": enabled, "message": message.strip() or DEFAULT_MESSAGE}
    if row is None:
        session.add(Setting(key=MAINTENANCE_KEY, value=json.dumps(state), secret=False))
    else:
        row.value = json.dumps(state)
    broadcast_id = None
    recipients = 0
    if enabled and not previous["enabled"]:
        users = (await session.scalars(select(User.id).where(User.is_blocked.is_(False)))).all()
        broadcast = Broadcast(message=state["message"], created_by=admin_id,
                              status="QUEUED" if users else "COMPLETED")
        session.add(broadcast)
        await session.flush()
        session.add_all([BroadcastDelivery(broadcast_id=broadcast.id, user_id=user_id, status="PENDING")
                         for user_id in users])
        broadcast_id, recipients = str(broadcast.id), len(users)
    session.add(AuditLog(admin_id=admin_id, action="maintenance.update", entity_type="setting",
                         entity_id=MAINTENANCE_KEY,
                         details={"enabled": enabled, "previous_enabled": previous["enabled"],
                                  "broadcast_id": broadcast_id, "recipients": recipients}))
    await session.flush()
    return {**state, "broadcast_id": broadcast_id, "recipients": recipients}
