from sqlalchemy import func, select, update

from app.models.entities import User


async def sync_customer_identity(session, sender):
    """Telegram's numeric ID is stable; usernames and names may change."""
    user = await session.scalar(select(User).where(User.telegram_id == sender.id))
    if user:
        if sender.username:
            await session.execute(update(User).where(
                func.lower(User.username) == sender.username.lower(), User.telegram_id != sender.id
            ).values(username=None))
        user.username = sender.username
        user.first_name = sender.first_name or "Customer"
    return user


async def find_credit_customer(session, target: str):
    target = target.strip().removeprefix("@")
    if target.isdecimal() and not 1 <= int(target) <= 9223372036854775807:
        raise LookupError("Enter a valid positive Telegram user ID.")
    condition = User.telegram_id == int(target) if target.isdecimal() else func.lower(User.username) == target.lower()
    matches = (await session.scalars(select(User).where(condition).with_for_update())).all()
    if len(matches) > 1:
        raise LookupError("More than one stored account matches this username. Use the customer's numeric Telegram ID.")
    if not matches:
        raise LookupError("Customer not found. Use their numeric Telegram ID, or ask them to send /start to refresh their username.")
    return matches[0]
