from datetime import UTC, datetime, timedelta
from decimal import Decimal
from secrets import choice, randbelow
from string import ascii_uppercase, digits
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import DepositInvoice, InvoiceStatus, User


def _invoice_code() -> str:
    return "DEP-" + "".join(choice(ascii_uppercase + digits) for _ in range(8))


def validate_credit_amount(credit_amount: Decimal) -> Decimal:
    if not credit_amount.is_finite() or credit_amount < Decimal("0.10") or credit_amount > Decimal("10000.00"):
        raise ValueError("deposit must be between 0.10 and 10000 USD")
    if credit_amount != credit_amount.quantize(Decimal("0.01")):
        raise ValueError("deposit amount must use no more than 2 decimal places")
    return credit_amount.quantize(Decimal("0.01"))


def random_invoice_expiry_seconds(minimum: int, maximum: int) -> int:
    if minimum < 3600 or maximum > 7200 or minimum > maximum:
        raise ValueError("invoice expiry must be configured between 3600 and 7200 seconds")
    return minimum + randbelow(maximum - minimum + 1)


def format_payment_amount(amount: Decimal) -> str:
    """BEP20 token has 18 decimals; invoices use six tidy decimals for copying."""
    return f"{amount:.6f}"


async def create_bep20_invoice(session: AsyncSession, user_id: UUID, credit_amount: Decimal) -> DepositInvoice:
    credit_amount = validate_credit_amount(credit_amount)
    settings = get_settings()
    if not settings.usdt_bep20_contract or not settings.usdt_bep20_receiver_address:
        raise RuntimeError("BEP20 contract and receiver must be configured")
    expiry_seconds = random_invoice_expiry_seconds(
        settings.payment_invoice_min_expiry, settings.payment_invoice_max_expiry)
    if not await session.scalar(select(User.id).where(User.id == user_id)):
        raise ValueError("user not found")
    # Keep the unique suffix below $0.000100 while staying exactly representable at
    # six decimals. Retry on collisions with existing invoices for this receiver.
    base = credit_amount
    for _ in range(99):
        suffix = choice(range(1, 100))
        amount = base + Decimal(suffix).scaleb(-6)
        exists = await session.scalar(select(DepositInvoice.id).where(
            DepositInvoice.network == "BEP20", DepositInvoice.receiver == settings.usdt_bep20_receiver_address,
            DepositInvoice.expected_amount == amount,
        ))
        if not exists:
            invoice = DepositInvoice(
                public_code=_invoice_code(), user_id=user_id, network="BEP20", asset="USDT",
                expected_amount=amount, credit_amount=base, receiver=settings.usdt_bep20_receiver_address,
                status=InvoiceStatus.OPEN,
                expires_at=datetime.now(UTC) + timedelta(seconds=expiry_seconds),
            )
            try:
                async with session.begin_nested():
                    session.add(invoice)
                    await session.flush()
                return invoice
            except IntegrityError:
                continue
    raise RuntimeError("could not allocate a unique USDT invoice amount")
