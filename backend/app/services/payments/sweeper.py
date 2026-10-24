"""Threshold-based BSC USDT consolidation with a durable sweep queue."""
import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal

import rlp
from sqlalchemy import func, select, text
from web3 import Account, HTTPProvider, Web3
from web3.middleware import ExtraDataToPOAMiddleware

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.entities import BlockchainTransaction, DepositAddress, DepositSweep
from app.services.inventory import decrypt_inventory, encrypt_inventory
from app.services.payments.addresses import derive_bsc_deposit_address
from app.services.payments.deposit_policy import unresolved_deposit
from app.services.maintenance import load_maintenance

log = logging.getLogger("nova.payment-sweeper")
ACTIVE_SWEEP_STATES = ("QUEUED", "NEEDS_GAS", "WAITING_CONFIRMATIONS", "FUNDING", "SWEEPING", "RETURNING_GAS")
TERMINAL_SWEEP_STATES = ("CONFIRMED", "FAILED", "ALREADY_TREASURY")
SWEEPER_LOCK_ID = 726193511
USDT_ABI = [
    {"type": "function", "name": "balanceOf", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}],
     "outputs": [{"name": "balance", "type": "uint256"}]},
    {"type": "function", "name": "transfer", "stateMutability": "nonpayable",
     "inputs": [{"name": "to", "type": "address"}, {"name": "value", "type": "uint256"}],
     "outputs": [{"name": "success", "type": "bool"}]},
]


def _clients() -> list[Web3]:
    settings = get_settings()
    endpoints = settings.bsc_endpoints
    clients: list[Web3] = []
    for endpoint in endpoints:
        client = Web3(HTTPProvider(endpoint, request_kwargs={"timeout": 15}))
        client.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        try:
            if client.is_connected() and int(client.eth.chain_id) == settings.bsc_chain_id:
                clients.append(client)
        except Exception as exc:
            log.warning("BSC RPC unavailable for sweeps (%s)", type(exc).__name__)
    return clients


def _accounts(settings):
    if not settings.bsc_deposit_mnemonic:
        raise RuntimeError("BSC_DEPOSIT_MNEMONIC is not configured")
    Account.enable_unaudited_hdwallet_features()
    payer = Account.from_mnemonic(settings.bsc_deposit_mnemonic, account_path="m/44'/60'/0'/0/0")
    return payer


def _treasury_address(settings, payer=None) -> str:
    target = settings.bsc_treasury_address.strip()
    if not target:
        if payer is None:
            raise RuntimeError("BSC_TREASURY_ADDRESS must be configured when no signer is available")
        target = payer.address
    try:
        return Web3.to_checksum_address(target)
    except ValueError as exc:
        raise RuntimeError("BSC_TREASURY_ADDRESS is not a valid EVM address") from exc


def _token_contract(client: Web3, settings):
    if not settings.usdt_bep20_contract:
        raise RuntimeError("USDT_BEP20_CONTRACT is not configured")
    return client.eth.contract(address=Web3.to_checksum_address(settings.usdt_bep20_contract), abi=USDT_ABI)


def _raw_hex(signed) -> str:
    return Web3.to_hex(signed.raw_transaction)


def _raw_transaction_nonce(raw_hex: str) -> int:
    """Read the nonce from the legacy transactions signed by this sweeper."""
    fields = rlp.decode(bytes.fromhex(raw_hex.removeprefix("0x")))
    if not isinstance(fields, list) or len(fields) != 9:
        raise ValueError("Unexpected signed sweep transaction format")
    return int.from_bytes(fields[0], "big")


def _broadcast(client: Web3, raw_hex: str) -> None:
    raw = bytes.fromhex(raw_hex.removeprefix("0x"))
    try:
        client.eth.send_raw_transaction(raw)
    except Exception as exc:
        message = str(exc).lower()
        if any(word in message for word in ("already known", "known transaction", "already imported")):
            return
        if "nonce too low" in message:
            # The transaction may already be mined while this RPC's receipt index
            # is lagging. Keep its exact signed bytes queued and reconcile its hash
            # against every configured RPC on the next pass.
            tx_hash = Web3.to_hex(Web3.keccak(raw))
            log.warning("BSC RPC reports nonce consumed for sweep tx %s; reconciling receipt across RPCs", tx_hash)
            return
        # Keep the exact signed bytes queued. A timeout does not prove that the
        # node failed to accept the transaction; retrying identical bytes is safe.
        raise


def _sign_raw_transaction(client: Web3, account, transaction: dict) -> tuple[str, str]:
    transaction.setdefault("chainId", int(client.eth.chain_id))
    signed = account.sign_transaction(transaction)
    raw_hex = _raw_hex(signed)
    tx_hash = Web3.to_hex(Web3.keccak(signed.raw_transaction))
    return raw_hex, tx_hash


class _PendingNonceAllocator:
    """Reserve unique payer nonces when an RPC lags after a broadcast."""

    def __init__(self, client: Web3, address: str) -> None:
        self.client = client
        self.address = address
        self.next_nonce: int | None = None

    def reserve(self) -> int:
        rpc_pending = int(self.client.eth.get_transaction_count(self.address, "pending"))
        if self.next_nonce is None:
            self.next_nonce = rpc_pending
        else:
            self.next_nonce = max(self.next_nonce, rpc_pending)
        nonce = self.next_nonce
        self.next_nonce += 1
        return nonce


async def _queue_threshold_sweeps(client: Web3, settings) -> None:
    contract = _token_contract(client, settings)
    payer = _accounts(settings)
    treasury = _treasury_address(settings, payer)
    raw_threshold = int(settings.bsc_sweep_min_usdt * Decimal(10**18))
    async with SessionLocal() as session:
        addresses = (await session.scalars(select(DepositAddress).where(
            DepositAddress.network == "BEP20", DepositAddress.derivation_index > 0
        ))).all()
    for address in addresses:
        if address.address.lower() == treasury.lower():
            continue
        async with SessionLocal() as session, session.begin():
            active = await session.scalar(select(DepositSweep.id).where(
                DepositSweep.deposit_address_id == address.id,
                DepositSweep.status.in_(ACTIVE_SWEEP_STATES),
            ).limit(1))
            if active:
                continue
            uncredited = await session.scalar(select(func.count()).select_from(BlockchainTransaction).where(
                BlockchainTransaction.deposit_address_id == address.id,
                unresolved_deposit(settings.bsc_confirmations),
            ))
            if uncredited:
                continue
            try:
                balance = int(contract.functions.balanceOf(Web3.to_checksum_address(address.address)).call())
            except Exception as exc:
                log.warning("Could not read BSC deposit balance (%s)", type(exc).__name__)
                continue
            if balance >= raw_threshold:
                session.add(DepositSweep(deposit_address_id=address.id, status="QUEUED", force=False))


async def queue_bnb_recovery(session, tx_hash: str):
    """Queue a confirmed native BNB transfer from a registered customer address."""
    settings = get_settings()
    if not settings.bsc_sweep_enabled:
        raise RuntimeError("Deposit sweeps are disabled")
    if not settings.bsc_deposit_mnemonic:
        raise RuntimeError("BSC deposit wallet is not configured")

    existing = await session.scalar(select(DepositSweep).where(DepositSweep.source_tx_hash == tx_hash))
    if existing:
        address = await session.get(DepositAddress, existing.deposit_address_id)
        return existing, address, True, existing.amount

    clients = _clients()
    if not clients:
        raise RuntimeError("No BNB Smart Chain RPC endpoint is available")
    transfer = receipt = None
    active_client = None
    for candidate in clients:
        try:
            transfer = candidate.eth.get_transaction(tx_hash)
            receipt = candidate.eth.get_transaction_receipt(tx_hash)
            active_client = candidate
            break
        except Exception:
            continue
    if transfer is None or receipt is None:
        raise ValueError("Transaction was not found or is not confirmed on BNB Smart Chain")
    if int(receipt.status) != 1:
        raise ValueError("The transaction failed on-chain")
    confirmations = _confirmations(active_client, receipt)
    if confirmations < settings.bsc_confirmations:
        raise ValueError(f"Transaction needs {settings.bsc_confirmations} confirmations before recovery")
    destination = transfer.get("to")
    input_data = transfer.get("input", b"")
    input_data = bytes.fromhex(input_data.removeprefix("0x")) if isinstance(input_data, str) else bytes(input_data)
    if not destination or int(transfer.get("value", 0)) <= 0 or input_data:
        raise ValueError("Transaction is not a plain native BNB transfer")

    address = await session.scalar(select(DepositAddress).where(
        DepositAddress.address.ilike(destination), DepositAddress.network == "BEP20",
        DepositAddress.derivation_index > 0, DepositAddress.user_id.is_not(None),
    ).with_for_update())
    if not address:
        raise ValueError("Transaction recipient is not a registered customer deposit address")

    treasury = _treasury_address(settings)
    if destination.lower() == treasury.lower():
        raise ValueError("Transaction recipient is already the configured treasury wallet")
    active = await session.scalar(select(DepositSweep.id).where(
        DepositSweep.deposit_address_id == address.id,
        DepositSweep.status.in_(ACTIVE_SWEEP_STATES),
    ).limit(1))
    if active:
        raise ValueError("A sweep is already active for this deposit address; retry after it finishes")
    uncredited = await session.scalar(select(func.count()).select_from(BlockchainTransaction).where(
        BlockchainTransaction.deposit_address_id == address.id,
        unresolved_deposit(settings.bsc_confirmations),
    ))
    if uncredited:
        raise ValueError("This address has an uncredited USDT transfer; resolve it before sweeping")

    amount = Decimal(int(transfer["value"])) / Decimal(10**18)
    sweep = DepositSweep(deposit_address_id=address.id, asset="BNB", source_tx_hash=tx_hash,
                         status="QUEUED", force=True, amount=amount)
    session.add(sweep)
    await session.flush()
    return sweep, address, False, amount


async def process_bsc_sweeps() -> None:
    """Queue and progress eligible sweeps; never sweeps below threshold automatically."""
    settings = get_settings()
    if not settings.bsc_sweep_enabled:
        return
    async with SessionLocal() as session:
        if (await load_maintenance(session))["enabled"]:
            return
    clients = _clients()
    if not clients:
        return
    client = clients[0]
    # A database advisory lock protects nonce allocation and prevents duplicate
    # sweeps if Railway briefly runs two payment-worker replicas during a deploy.
    async with SessionLocal() as lock_session:
        locked = await lock_session.scalar(text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": SWEEPER_LOCK_ID})
        if not locked:
            return
        try:
            await _queue_threshold_sweeps(client, settings)
            async with SessionLocal() as session:
                jobs = (await session.scalars(select(DepositSweep).where(
                    DepositSweep.status.in_(ACTIVE_SWEEP_STATES)
                ).order_by(DepositSweep.created_at).limit(25))).all()
                job_ids = [job.id for job in jobs]
            payer = _accounts(settings)
            nonce_allocator = _PendingNonceAllocator(client, payer.address)
            for job_id in job_ids:
                async with SessionLocal() as session:
                    if (await load_maintenance(session))["enabled"]:
                        break
                try:
                    await _progress_sweep(client, job_id, settings, receipt_clients=clients,
                                          nonce_allocator=nonce_allocator)
                except Exception as exc:
                    log.exception("Deposit sweep %s deferred after %s", job_id, type(exc).__name__)
        finally:
            await lock_session.execute(text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": SWEEPER_LOCK_ID})
            await lock_session.commit()


async def _progress_sweep(client: Web3, sweep_id, settings, receipt_clients: list[Web3] | None = None,
                          nonce_allocator: _PendingNonceAllocator | None = None) -> None:
    async with SessionLocal() as session:
        sweep = await session.get(DepositSweep, sweep_id)
        address = await session.get(DepositAddress, sweep.deposit_address_id) if sweep else None
        if not sweep or not address or sweep.status not in ACTIVE_SWEEP_STATES:
            return
        status = sweep.status
        asset = sweep.asset
        force = sweep.force
        funding_hash = sweep.funding_tx_hash
        funding_raw = decrypt_inventory(sweep.funding_raw_transaction) if sweep.funding_raw_transaction else None
        transfer_hash = sweep.transfer_tx_hash
        transfer_raw = decrypt_inventory(sweep.transfer_raw_transaction) if sweep.transfer_raw_transaction else None
        gas_return_hash = sweep.gas_return_tx_hash
        gas_return_raw = decrypt_inventory(sweep.gas_return_raw_transaction) if sweep.gas_return_raw_transaction else None
        saved_amount = sweep.amount
        address_index = address.derivation_index
        address_value = address.address

    receipt_clients = receipt_clients or [client]
    if asset == "BNB":
        await _progress_bnb_recovery(client, sweep_id, status, address, address_index,
                                     address_value, saved_amount, transfer_hash,
                                     transfer_raw, settings, receipt_clients)
        return
    contract = _token_contract(client, settings)
    payer = _accounts(settings)
    treasury = _treasury_address(settings, payer)
    if status == "FUNDING":
        if not funding_hash or not funding_raw:
            raise RuntimeError("sweep funding transaction is missing its durable signed payload")
        receipt = _receipt_from_clients(receipt_clients, funding_hash)
        if receipt is None:
            funding_nonce = _raw_transaction_nonce(funding_raw)
            if _nonce_was_consumed(receipt_clients, payer.address, funding_nonce):
                # A confirmed higher nonce means this signed tx can never be
                # included. Requeue so the next pass checks the target's actual
                # BNB balance and only funds it again if gas is still needed.
                async with SessionLocal() as session, session.begin():
                    sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
                    if sweep and sweep.status == "FUNDING":
                        sweep.status = "QUEUED"
                        sweep.funding_tx_hash = None
                        sweep.funding_raw_transaction = None
                        sweep.error = "Funding nonce was consumed; checking wallet balance and retrying"
                log.warning("Funding transaction %s used a consumed nonce; requeued sweep %s for balance reconciliation",
                            funding_hash, sweep_id)
                return
            _broadcast(client, funding_raw)
            return
        if int(receipt.status) != 1:
            await _set_sweep_state(sweep_id, "FAILED", "BNB gas-funding transaction reverted")
            return
        if _confirmations(client, receipt) < settings.bsc_sweep_confirmations:
            return
        token_balance = int(contract.functions.balanceOf(Web3.to_checksum_address(address_value)).call())
        if token_balance <= 0:
            await _set_sweep_state(sweep_id, "RETURNING_GAS", "Returning unused gas", Decimal("0"))
            return
        try:
            estimated = int(contract.functions.transfer(treasury, token_balance).estimate_gas({"from": address_value}))
            required = max(65_000, estimated * 120 // 100) * int(client.eth.gas_price)
        except Exception:
            required = 65_000 * int(client.eth.gas_price)
        if int(client.eth.get_balance(address_value)) < required:
            await _set_sweep_state(sweep_id, "QUEUED", "Gas price changed; topping up the current estimated transfer fee")
            return
        await _prepare_token_transfer(client, sweep_id, address_index, address_value, treasury,
                                      token_balance, settings, contract)
        async with SessionLocal() as session:
            sweep = await session.get(DepositSweep, sweep_id)
            if sweep and sweep.transfer_raw_transaction:
                _broadcast(client, decrypt_inventory(sweep.transfer_raw_transaction))
        return

    if status == "SWEEPING":
        if not transfer_hash or not transfer_raw:
            raise RuntimeError("sweep transfer is missing its durable signed payload")
        receipt = _receipt_from_clients(receipt_clients, transfer_hash)
        if receipt is None:
            _broadcast(client, transfer_raw)
            return
        if int(receipt.status) != 1:
            await _set_sweep_state(sweep_id, "FAILED", "USDT transfer transaction reverted")
            return
        if _confirmations(client, receipt) < settings.bsc_sweep_confirmations:
            return
        await _set_sweep_state(sweep_id, "RETURNING_GAS", "Returning unused BNB to treasury", saved_amount)
        return

    if status == "RETURNING_GAS":
        if gas_return_hash and gas_return_raw:
            receipt = _receipt_from_clients(receipt_clients, gas_return_hash)
            if receipt is None:
                _broadcast(client, gas_return_raw)
                return
            if int(receipt.status) != 1:
                await _set_sweep_state(sweep_id, "FAILED", "Unused BNB return transaction reverted")
                return
            if _confirmations(client, receipt) < settings.bsc_sweep_confirmations:
                return
            await _set_sweep_state(sweep_id, "CONFIRMED", None, saved_amount, datetime.now(UTC))
            return
        await _prepare_gas_return(client, sweep_id, address_index, address_value, treasury, settings)
        async with SessionLocal() as session:
            sweep = await session.get(DepositSweep, sweep_id)
            if sweep and sweep.gas_return_raw_transaction:
                _broadcast(client, decrypt_inventory(sweep.gas_return_raw_transaction))
        return

    pending_credit = await _has_uncredited_transfers(address.id)
    if pending_credit:
        await _set_sweep_state(sweep_id, "WAITING_CONFIRMATIONS", "Waiting for all incoming transfers to be verified")
        return
    if status == "WAITING_CONFIRMATIONS":
        await _set_sweep_state(sweep_id, "QUEUED", None)

    source = Account.from_mnemonic(settings.bsc_deposit_mnemonic,
                                   account_path=f"m/44'/60'/0'/0/{address_index}")
    if source.address.lower() != address_value.lower():
        await _set_sweep_state(sweep_id, "FAILED", "Derived sender does not match the registered deposit address")
        return
    if source.address.lower() == treasury.lower():
        balance = int(contract.functions.balanceOf(source.address).call())
        await _set_sweep_state(sweep_id, "ALREADY_TREASURY", None, Decimal(balance) / Decimal(10**18), datetime.now(UTC))
        return
    raw_balance = int(contract.functions.balanceOf(source.address).call())
    if raw_balance <= 0:
        await _set_sweep_state(sweep_id, "FAILED", "No USDT remains at this address")
        return
    amount = Decimal(raw_balance) / Decimal(10**18)
    if not force and amount < settings.bsc_sweep_min_usdt:
        await _set_sweep_state(sweep_id, "FAILED", "Balance is below the automatic sweep threshold", amount)
        return

    gas_price = int(client.eth.gas_price)
    try:
        estimated_gas = int(contract.functions.transfer(treasury, raw_balance).estimate_gas({"from": source.address}))
    except Exception as exc:
        await _set_sweep_state(sweep_id, "NEEDS_GAS", f"Could not estimate token transfer gas ({type(exc).__name__})", amount)
        return
    transfer_gas = max(65_000, estimated_gas * 120 // 100)
    native_balance = int(client.eth.get_balance(source.address))
    if native_balance < transfer_gas * gas_price:
        if source.address.lower() == payer.address.lower():
            await _set_sweep_state(sweep_id, "NEEDS_GAS", "Mnemonic wallet needs BNB to pay its network fee", amount)
            return
        # Keep the normal top-up small, but grow it when the current gas price
        # means the source address needs more BNB to cover its token transfer.
        exact_gas_target = transfer_gas * gas_price
        topup = max(int(settings.bsc_sweep_gas_topup_bnb * Decimal(10**18)), exact_gas_target - native_balance)
        payer_balance = int(client.eth.get_balance(payer.address))
        funding_fee = 21_000 * gas_price
        reserve = int(settings.bsc_sweep_gas_reserve_bnb * Decimal(10**18))
        if payer_balance < topup + funding_fee + reserve:
            await _set_sweep_state(sweep_id, "NEEDS_GAS", "Mnemonic wallet BNB balance is below the configured gas reserve", amount)
            return
        nonce = (nonce_allocator or _PendingNonceAllocator(client, payer.address)).reserve()
        raw, tx_hash = _sign_raw_transaction(client, payer, {
            "to": source.address, "value": topup, "nonce": nonce,
            "gas": 21_000, "gasPrice": gas_price,
        })
        async with SessionLocal() as session, session.begin():
            sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
            if not sweep or sweep.status not in ACTIVE_SWEEP_STATES:
                return
            sweep.status = "FUNDING"
            sweep.amount = amount
            sweep.funding_tx_hash = tx_hash
            sweep.funding_raw_transaction = encrypt_inventory(raw)
            sweep.error = None
        _broadcast(client, raw)
        return

    await _prepare_token_transfer(client, sweep_id, address_index, address_value, treasury,
                                  raw_balance, settings, contract)
    async with SessionLocal() as session:
        sweep = await session.get(DepositSweep, sweep_id)
        if sweep and sweep.transfer_raw_transaction:
            _broadcast(client, decrypt_inventory(sweep.transfer_raw_transaction))


async def _progress_bnb_recovery(client: Web3, sweep_id, status: str, address: DepositAddress,
                                 address_index: int, address_value: str, saved_amount: Decimal,
                                 transfer_hash: str | None, transfer_raw: str | None, settings,
                                 receipt_clients: list[Web3]) -> None:
    """Sweep only native BNB after an admin submits a confirmed source transaction hash."""
    if status == "SWEEPING":
        if not transfer_hash or not transfer_raw:
            raise RuntimeError("BNB recovery is missing its durable signed transaction")
        receipt = _receipt_from_clients(receipt_clients, transfer_hash)
        if receipt is None:
            _broadcast(client, transfer_raw)
            return
        if int(receipt.status) != 1:
            await _set_sweep_state(sweep_id, "FAILED", "Native BNB transfer reverted")
            return
        if _confirmations(client, receipt) < settings.bsc_sweep_confirmations:
            return
        await _set_sweep_state(sweep_id, "CONFIRMED", None, saved_amount, datetime.now(UTC))
        return

    source = Account.from_mnemonic(settings.bsc_deposit_mnemonic,
                                   account_path=f"m/44'/60'/0'/0/{address_index}")
    if source.address.lower() != address_value.lower():
        await _set_sweep_state(sweep_id, "FAILED", "Derived sender does not match the registered deposit address")
        return
    payer = _accounts(settings)
    treasury = _treasury_address(settings, payer)
    if source.address.lower() == treasury.lower():
        await _set_sweep_state(sweep_id, "ALREADY_TREASURY", None, Decimal("0"), datetime.now(UTC))
        return
    pending_credit = await _has_uncredited_transfers(address.id)
    if pending_credit:
        await _set_sweep_state(sweep_id, "WAITING_CONFIRMATIONS", "Waiting for USDT transfers to be resolved")
        return
    if status == "WAITING_CONFIRMATIONS":
        await _set_sweep_state(sweep_id, "QUEUED", None)

    balance = int(client.eth.get_balance(source.address))
    gas_price = int(client.eth.gas_price)
    try:
        estimated = int(client.eth.estimate_gas({
            "from": source.address, "to": treasury, "value": 1,
        }))
        gas_limit = max(21_000, estimated * 120 // 100)
    except Exception as exc:
        await _set_sweep_state(sweep_id, "FAILED", f"Could not estimate native BNB transfer gas ({type(exc).__name__})")
        return
    fee_reserve = gas_limit * gas_price
    value = balance - fee_reserve
    if value <= 0:
        await _set_sweep_state(sweep_id, "FAILED", "Deposit address has no BNB left after reserving its network fee", Decimal("0"))
        return

    nonce = int(client.eth.get_transaction_count(source.address, "pending"))
    raw, tx_hash = _sign_raw_transaction(client, source, {
        "to": treasury, "value": value, "nonce": nonce, "gas": gas_limit, "gasPrice": gas_price,
    })
    amount = Decimal(value) / Decimal(10**18)
    async with SessionLocal() as session, session.begin():
        sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
        if not sweep or sweep.status not in ACTIVE_SWEEP_STATES or sweep.asset != "BNB":
            return
        sweep.status = "SWEEPING"
        sweep.amount = amount
        sweep.transfer_tx_hash = tx_hash
        sweep.transfer_raw_transaction = encrypt_inventory(raw)
        sweep.error = None
    _broadcast(client, raw)


async def _prepare_token_transfer(client, sweep_id, address_index, source_address, treasury,
                                  raw_balance, settings, contract) -> None:
    account = Account.from_mnemonic(settings.bsc_deposit_mnemonic,
                                    account_path=f"m/44'/60'/0'/0/{address_index}")
    if account.address.lower() != source_address.lower():
        raise RuntimeError("derived sender does not match deposit record")
    amount = Decimal(raw_balance) / Decimal(10**18)
    gas_price = int(client.eth.gas_price)
    gas_limit = max(65_000, int(contract.functions.transfer(treasury, raw_balance).estimate_gas(
        {"from": account.address})) * 120 // 100)
    nonce = int(client.eth.get_transaction_count(account.address, "pending"))
    raw, tx_hash = _sign_raw_transaction(client, account, {
        "to": Web3.to_checksum_address(settings.usdt_bep20_contract),
        "value": 0, "nonce": nonce, "gas": gas_limit, "gasPrice": gas_price,
        "data": contract.encode_abi("transfer", args=[treasury, raw_balance]),
    })
    async with SessionLocal() as session, session.begin():
        sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
        if not sweep or sweep.status not in ACTIVE_SWEEP_STATES:
            return
        sweep.status = "SWEEPING"
        sweep.amount = amount
        sweep.transfer_tx_hash = tx_hash
        sweep.transfer_raw_transaction = encrypt_inventory(raw)
        sweep.error = None


async def _prepare_gas_return(client, sweep_id, address_index, source_address, treasury, settings) -> None:
    account = Account.from_mnemonic(settings.bsc_deposit_mnemonic,
                                    account_path=f"m/44'/60'/0'/0/{address_index}")
    if account.address.lower() != source_address.lower() or account.address.lower() == treasury.lower():
        await _set_sweep_state(sweep_id, "CONFIRMED", None, confirmed_at=datetime.now(UTC))
        return
    gas_price = int(client.eth.gas_price)
    gas_limit = 21_000
    fee = gas_limit * gas_price
    balance = int(client.eth.get_balance(account.address))
    # Keep one native-transfer fee as dust; future USDT sweeps top up only their
    # estimated token-transfer gas requirement.
    value = balance - fee * 2
    if value <= 0:
        await _set_sweep_state(sweep_id, "CONFIRMED", None, confirmed_at=datetime.now(UTC))
        return
    nonce = int(client.eth.get_transaction_count(account.address, "pending"))
    raw, tx_hash = _sign_raw_transaction(client, account, {
        "to": Web3.to_checksum_address(treasury), "value": value, "nonce": nonce,
        "gas": gas_limit, "gasPrice": gas_price,
    })
    async with SessionLocal() as session, session.begin():
        sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
        if not sweep or sweep.status != "RETURNING_GAS":
            return
        sweep.gas_return_tx_hash = tx_hash
        sweep.gas_return_raw_transaction = encrypt_inventory(raw)
        sweep.gas_returned_amount = Decimal(value) / Decimal(10**18)
        sweep.error = None


def _receipt(client: Web3, tx_hash: str):
    try:
        return client.eth.get_transaction_receipt(tx_hash)
    except Exception:
        return None


def _receipt_from_clients(clients: list[Web3], tx_hash: str):
    """Try each chain-validated RPC before deciding a transaction is absent."""
    for client in clients:
        receipt = _receipt(client, tx_hash)
        if receipt is not None:
            return receipt
    return None


def _nonce_was_consumed(clients: list[Web3], address: str, tx_nonce: int) -> bool:
    """Check confirmed account nonces across healthy RPCs, ignoring provider errors."""
    observed: list[int] = []
    for client in clients:
        try:
            observed.append(int(client.eth.get_transaction_count(address, "latest")))
        except Exception as exc:
            log.warning("Could not reconcile BSC nonce on an RPC (%s)", type(exc).__name__)
    return bool(observed) and max(observed) > tx_nonce


def _confirmations(client: Web3, receipt) -> int:
    latest = int(client.eth.block_number)
    return max(0, latest - int(receipt.blockNumber) + 1)


async def _has_uncredited_transfers(address_id) -> bool:
    async with SessionLocal() as session:
        count = await session.scalar(select(func.count()).select_from(BlockchainTransaction).where(
            BlockchainTransaction.deposit_address_id == address_id,
            unresolved_deposit(get_settings().bsc_confirmations),
        ))
    return bool(count)


async def _set_sweep_state(sweep_id, status: str, error: str | None,
                           amount: Decimal | None = None, confirmed_at: datetime | None = None) -> None:
    async with SessionLocal() as session, session.begin():
        sweep = await session.get(DepositSweep, sweep_id, with_for_update=True)
        if not sweep:
            return
        sweep.status = status
        sweep.error = error
        if amount is not None:
            sweep.amount = amount
        if confirmed_at:
            sweep.confirmed_at = confirmed_at
            sweep.funding_raw_transaction = None
            sweep.transfer_raw_transaction = None
            sweep.gas_return_raw_transaction = None
