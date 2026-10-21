from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Wallet, WalletTransaction


class InsufficientBalance(ValueError):
    pass


async def post_wallet_transaction(
    session: AsyncSession, wallet_id: UUID, *, amount: Decimal, kind: str,
    reference: str, idempotency_key: str,
) -> WalletTransaction:
    """Post an exact signed amount; caller owns transaction commit/rollback."""
    if not amount.is_finite() or amount == 0:
        raise ValueError("wallet amount must be finite and nonzero")
    prior = await session.scalar(select(WalletTransaction).where(
        WalletTransaction.idempotency_key == idempotency_key
    ))
    if prior:
        if prior.wallet_id != wallet_id or prior.amount != amount or prior.kind != kind or prior.reference != reference:
            raise ValueError("idempotency key was already used for a different wallet operation")
        return prior
    wallet = await session.scalar(select(Wallet).where(Wallet.id == wallet_id).with_for_update())
    if wallet is None:
        raise ValueError("wallet not found")
    # Recheck after acquiring the wallet lock to serialize concurrent retries using the
    # same idempotency key.
    prior = await session.scalar(select(WalletTransaction).where(
        WalletTransaction.idempotency_key == idempotency_key
    ))
    if prior:
        if prior.wallet_id != wallet_id or prior.amount != amount or prior.kind != kind or prior.reference != reference:
            raise ValueError("idempotency key was already used for a different wallet operation")
        return prior
    with localcontext() as context:
        context.prec = 60
        new_balance = wallet.balance + amount
    if new_balance < 0:
        raise InsufficientBalance("wallet balance is insufficient")
    if new_balance > Decimal("999999999999.999999999999999999"):
        raise ValueError("wallet balance exceeds the supported limit")
    wallet.balance = new_balance
    wallet.version += 1
    entry = WalletTransaction(
        wallet_id=wallet.id, kind=kind, amount=amount, balance_after=new_balance,
        reference=reference, idempotency_key=idempotency_key,
    )
    session.add(entry)
    await session.flush()
    return entry
