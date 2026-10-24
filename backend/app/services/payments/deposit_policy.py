"""Shared credit limits and sweep eligibility for personal USDT deposits."""
from decimal import Decimal

from sqlalchemy import and_, not_

from app.models.entities import BlockchainTransaction

MIN_CREDIT_USDT = Decimal("0.01")
MAX_CREDIT_USDT = Decimal("10000")


def unresolved_deposit(confirmation_threshold: int):
    """Keep unresolved credits blocking, except verified below-minimum transfers.

    FAILED is included only for legacy small transfers rejected by the old worker.
    Check depth and amount too, so an unconfirmed or oversized transfer still blocks.
    """
    tx = BlockchainTransaction
    below_minimum = and_(
        tx.amount >= 0, tx.amount < MIN_CREDIT_USDT,
        tx.confirmations >= confirmation_threshold,
        tx.credit_status.in_(("BELOW_MINIMUM", "FAILED")),
    )
    return and_(tx.credited_at.is_(None), not_(below_minimum))


def deposit_status(tx: BlockchainTransaction, confirmation_threshold: int) -> str:
    if tx.credited_at:
        return "CREDITED"
    if (tx.credit_status in ("BELOW_MINIMUM", "FAILED")
            and Decimal("0") <= tx.amount < MIN_CREDIT_USDT
            and tx.confirmations >= confirmation_threshold):
        return "BELOW_MINIMUM"
    if tx.credit_status == "IGNORED_TREASURY":
        return "IGNORED"
    return "FAILED" if tx.credit_status == "FAILED" else "CONFIRMING"
