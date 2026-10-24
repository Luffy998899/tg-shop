from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.api import routes
from app.models.entities import Base, BlockchainTransaction, DepositAddress, DepositSweep, User, Wallet, WalletTransaction
from app.services.payments import sweeper
from app.workers.payment_monitor import _credit_user_deposit_if_confirmed


@compiles(JSONB, "sqlite")
def compile_jsonb_for_test(type_, compiler, **kw):
    return "JSON"


@pytest_asyncio.fixture
async def deposits(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = SimpleNamespace(bsc_sweep_enabled=True, bsc_confirmations=15,
        bsc_treasury_address="0x" + "2" * 40, bsc_sweep_min_usdt=Decimal("10"))
    monkeypatch.setattr(routes, "get_settings", lambda: settings)
    monkeypatch.setattr(sweeper, "get_settings", lambda: settings)
    monkeypatch.setattr(sweeper, "SessionLocal", factory)
    async with factory() as session:
        user = User(telegram_id=123, first_name="Test")
        session.add(user)
        await session.flush()
        address = DepositAddress(user_id=user.id, network="BEP20", asset="USDT",
            address="0x" + "1" * 40, derivation_index=1)
        wallet = Wallet(user_id=user.id, balance=Decimal("8"))
        session.add_all([address, wallet])
        await session.flush()
        now = datetime.now(UTC)
        credited = BlockchainTransaction(network="BEP20", tx_hash="0x" + "a" * 64,
            receiver=address.address, amount=Decimal("8"), confirmations=58,
            block_number=100, block_hash="hash", block_timestamp=now,
            deposit_address_id=address.id, user_id=user.id,
            credited_at=now, credit_status="CREDITED")
        small = BlockchainTransaction(network="BEP20", tx_hash="0x" + "b" * 64,
            receiver=address.address, amount=Decimal("0.0008"), confirmations=79,
            block_number=110, block_hash="hash", block_timestamp=now,
            deposit_address_id=address.id, user_id=user.id, credit_status="FAILED")
        session.add_all([credited, small])
        await session.commit()

        async def identity(_session):
            return SimpleNamespace(id=None)

        monkeypatch.setattr(routes, "_admin_identity", identity)
        yield session, address, small, settings
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["FAILED", "BELOW_MINIMUM"])
async def test_confirmed_small_transfer_allows_manual_sweep_of_eight_dollars(deposits, status):
    session, address, small, _ = deposits
    small.credit_status = status
    # The earlier sweep displayed on the wallet must not hide this new deposit.
    session.add(DepositSweep(deposit_address_id=address.id, status="CONFIRMED",
        confirmed_at=datetime.now(UTC) - timedelta(days=1), amount=Decimal("10")))
    await session.commit()
    assert not await sweeper._has_uncredited_transfers(address.id)
    result = await routes.admin_queue_all_deposit_sweeps(session)
    assert result["queued"] == 1
    assert result["awaiting_credit"] == result["already_swept"] == 0
    queued = await session.scalar(select(DepositSweep).where(DepositSweep.status == "QUEUED"))
    assert queued.force is True
    repeated = await routes.admin_queue_all_deposit_sweeps(session)
    assert repeated["queued"] == 0
    assert repeated["already_active"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("amount,confirmations,status", [
    ("0.0008", 14, "FAILED"),
    ("0.0008", 14, "BELOW_MINIMUM"),
    ("0.0008", 79, "PENDING"),
    ("8", 79, "PENDING"),
    ("0.01", 79, "FAILED"),
    ("10001", 79, "FAILED"),
])
async def test_unresolved_deposits_still_block_sweeps(deposits, amount, confirmations, status):
    session, address, small, _ = deposits
    small.amount, small.confirmations, small.credit_status = Decimal(amount), confirmations, status
    await session.commit()
    assert await sweeper._has_uncredited_transfers(address.id)
    result = await routes.admin_queue_all_deposit_sweeps(session)
    assert result["queued"] == 0
    assert result["awaiting_credit"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("balance,confirmations,expected", [
    ("8.0008", 79, 0), ("10.0008", 79, 1), ("10.0008", 14, 0),
])
async def test_automatic_sweeps_preserve_threshold_and_confirmation_checks(deposits, monkeypatch, balance, confirmations, expected):
    session, _, small, settings = deposits
    small.confirmations = confirmations
    await session.commit()
    contract = SimpleNamespace(functions=SimpleNamespace(balanceOf=lambda _: SimpleNamespace(
        call=lambda: int(Decimal(balance) * 10**18))))
    monkeypatch.setattr(sweeper, "_token_contract", lambda *_: contract)
    monkeypatch.setattr(sweeper, "_accounts", lambda _: object())
    await sweeper._queue_threshold_sweeps(None, settings)
    assert await session.scalar(select(func.count()).select_from(DepositSweep)) == expected


@pytest.mark.asyncio
async def test_small_transfer_is_classified_without_credit_and_legacy_status_is_explained(deposits):
    session, _, small, settings = deposits
    page = await routes.admin_payments(search="", limit=20, offset=0, session=session)
    assert next(item for item in page["items"] if item["id"] == str(small.id))["status"] == "BELOW_MINIMUM"
    detail = await routes.admin_payment_detail(small.id, session)
    assert detail["status"] == "BELOW_MINIMUM"
    await _credit_user_deposit_if_confirmed(session, small, 79, settings.bsc_confirmations)
    await session.commit()
    assert small.credit_status == "BELOW_MINIMUM"
    assert small.credited_at is None
    assert await session.scalar(select(func.count()).select_from(WalletTransaction)) == 0
    assert await session.scalar(select(Wallet.balance)) == Decimal("8")
