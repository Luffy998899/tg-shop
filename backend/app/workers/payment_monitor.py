import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aiogram import Bot
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from web3 import HTTPProvider, Web3
from web3.middleware import ExtraDataToPOAMiddleware

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.entities import DepositAddress, DepositInvoice, InvoiceStatus, Setting, User, Wallet, BlockchainTransaction, Order, OrderItem, Product, WalletTransaction
from app.services.payments.bep20 import decode_transfer_log, transfer_topics
from app.services.wallet import post_wallet_transaction
from app.services.orders import purchase_product
from app.services.inventory import encrypt_inventory, decrypt_inventory
from app.services.telegram_orders import delivered_order_message
from app.services.payments.sweeper import process_bsc_sweeps

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("nova.payment-monitor")


def connected_clients():
    settings = get_settings()
    # Keep a third-party provider with eth_getLogs enabled as a last resort. The
    # BNB Chain public dataseed endpoints disable eth_getLogs, so they cannot scan
    # BEP20 deposits. A configured RPC outage must not stall invoice detection.
    endpoints = settings.bsc_endpoints
    for endpoint in endpoints:
        client = Web3(HTTPProvider(endpoint, request_kwargs={"timeout": 12}))
        # BNB Smart Chain uses PoA-style headers with extraData longer than Ethereum's
        # 32-byte limit. Normalize that field before Web3 validates block responses.
        client.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        try:
            if client.is_connected() and int(client.eth.chain_id) == settings.bsc_chain_id:
                yield client
        except Exception as exc:
            log.warning("BSC RPC unavailable (%s): %s", endpoint, type(exc).__name__)


async def scan_once() -> None:
    settings = get_settings()
    async with SessionLocal() as session, session.begin():
        result = await session.execute(update(DepositInvoice).where(
            DepositInvoice.status.in_([InvoiceStatus.OPEN, InvoiceStatus.EXPIRED]),
            DepositInvoice.expires_at <= datetime.now(UTC),
        ).values(status=InvoiceStatus.VOIDED))
        if result.rowcount:
            log.info("Expired %s unpaid deposit invoice(s)", result.rowcount)
    if not settings.usdt_bep20_contract or not settings.usdt_bep20_receiver_address:
        return
    # The persisted cursor plus a small overlap recovers crashes. Known events remain
    # in the database and their confirmation counts are refreshed below.
    clients = list(connected_clients())
    if not clients:
        log.warning("No BSC RPC endpoint passed connectivity and chain-id checks")
        return
    client = clients[0]
    latest = int(client.eth.block_number)
    async with SessionLocal() as session:
        cursor_row = await session.scalar(select(Setting).where(Setting.key == "bep20_scan_cursor"))
        start = max(0, int(cursor_row.value) - 12) if cursor_row else max(0, latest - 1200)
    end = min(start + 1999, latest)
    filter_data = {
            "fromBlock": start, "toBlock": end,
            "address": Web3.to_checksum_address(settings.usdt_bep20_contract),
            "topics": transfer_topics(settings.usdt_bep20_receiver_address),
        }
    for candidate in clients:
        try:
            logs = candidate.eth.get_logs(filter_data)
            client = candidate
            latest = int(client.eth.block_number)
            break
        except Exception as exc:
            log.warning("BSC log query failed on an RPC endpoint (%s)", type(exc).__name__)
    else:
        return
    try:
        token_decimals = 18
        block_times = {}
        for raw in logs:
            transfer = decode_transfer_log(raw, token_decimals)
            if transfer.block_number not in block_times:
                block_times[transfer.block_number] = datetime.fromtimestamp(
                    int(client.eth.get_block(transfer.block_number).timestamp), UTC
                )
            block_time = block_times[transfer.block_number]
            confirmations = max(0, latest - transfer.block_number + 1)
            async with SessionLocal() as session, session.begin():
                seen = await session.scalar(select(BlockchainTransaction.id).where(
                    BlockchainTransaction.network == "BEP20", BlockchainTransaction.tx_hash == transfer.tx_hash,
                    BlockchainTransaction.event_index == transfer.log_index,
                ).with_for_update())
                if seen:
                    row = await session.get(BlockchainTransaction, seen)
                    row.confirmations = confirmations
                    row.block_number = transfer.block_number
                    row.block_hash = transfer.block_hash
                    row.block_timestamp = block_time
                    invoice = await session.scalar(select(DepositInvoice).where(DepositInvoice.id == row.invoice_id).with_for_update()) if row.invoice_id else None
                    await _credit_if_confirmed(session, invoice, confirmations, settings.bsc_confirmations)
                    continue
                invoice = await session.scalar(select(DepositInvoice).where(
                    DepositInvoice.network == "BEP20", DepositInvoice.receiver.ilike(transfer.receiver),
                    DepositInvoice.expected_amount == transfer.amount,
                    DepositInvoice.status.in_([InvoiceStatus.OPEN, InvoiceStatus.CONFIRMING]),
                    DepositInvoice.created_at <= block_time + timedelta(minutes=2),
                    DepositInvoice.expires_at >= block_time,
                ).with_for_update())
                tx = BlockchainTransaction(network="BEP20", tx_hash=transfer.tx_hash,
                    event_index=transfer.log_index, receiver=transfer.receiver, amount=transfer.amount,
                    confirmations=confirmations, block_number=transfer.block_number,
                    block_hash=transfer.block_hash, block_timestamp=block_time,
                    invoice_id=invoice.id if invoice else None)
                session.add(tx)
                if invoice:
                    invoice.status = InvoiceStatus.CONFIRMING
                    await _credit_if_confirmed(session, invoice, confirmations, settings.bsc_confirmations)
    except IntegrityError:
        # Concurrent replicas can observe the same log. Unique chain-event and ledger keys win.
        log.info("Duplicate BSC event ignored")
        return
    # Advance only after this bounded chunk was processed. The overlap handles a crash
    # between per-event commits and this cursor update, while a long outage is caught up
    # over successive worker cycles without exceeding common RPC range limits.
    async with SessionLocal() as session, session.begin():
        cursor = await session.scalar(select(Setting).where(Setting.key == "bep20_scan_cursor").with_for_update())
        if cursor:
            cursor.value = str(end)
        else:
            session.add(Setting(key="bep20_scan_cursor", value=str(end), secret=False))
    async with SessionLocal() as session, session.begin():
        pending = (await session.scalars(select(BlockchainTransaction).where(
            BlockchainTransaction.network == "BEP20", BlockchainTransaction.invoice_id.is_not(None),
            BlockchainTransaction.confirmations < settings.bsc_confirmations,
        ).with_for_update())).all()
        for tx in pending:
            canonical_hash = Web3.to_hex(client.eth.get_block(tx.block_number).hash)
            if canonical_hash.lower() != tx.block_hash.lower():
                tx.confirmations = 0
                continue
            tx.confirmations = max(0, latest - tx.block_number + 1)
            invoice = await session.scalar(select(DepositInvoice).where(DepositInvoice.id == tx.invoice_id).with_for_update())
            await _credit_if_confirmed(session, invoice, tx.confirmations, settings.bsc_confirmations)
    await _send_pending_credit_notifications()


async def scan_personal_deposits() -> None:
    """Scan Alchemy BSC logs for transfers to registered per-user deposit addresses."""
    settings = get_settings()
    if not settings.usdt_bep20_contract or not settings.bsc_deposit_mnemonic:
        return
    clients = list(connected_clients())
    if not clients:
        return
    client = clients[0]
    latest = int(client.eth.block_number)
    async with SessionLocal() as session:
        addresses = (await session.execute(select(DepositAddress.id, DepositAddress.user_id, DepositAddress.address)
                                           .where(DepositAddress.network == "BEP20",
                                                  DepositAddress.derivation_index > 0,
                                                  DepositAddress.user_id.is_not(None)))).all()
        cursor_row = await session.scalar(select(Setting).where(Setting.key == "bep20_personal_scan_cursor"))
        start = max(0, int(cursor_row.value) - 12) if cursor_row else max(0, latest - 1200)
    if not addresses:
        return
    end = min(start + 1999, latest)
    address_map = {address.lower(): (address_id, user_id) for address_id, user_id, address in addresses}
    all_logs = []
    active_client = client
    try:
        for offset in range(0, len(addresses), 100):
            group = [row[2] for row in addresses[offset:offset + 100]]
            filter_data = {
                "fromBlock": start, "toBlock": end,
                "address": Web3.to_checksum_address(settings.usdt_bep20_contract),
                "topics": transfer_topics(group),
            }
            last_error = None
            for candidate in clients:
                try:
                    logs = candidate.eth.get_logs(filter_data)
                    active_client = candidate
                    break
                except Exception as exc:
                    last_error = exc
            else:
                raise RuntimeError(f"no BSC RPC accepted address filter ({type(last_error).__name__})")
            all_logs.extend(logs)
    except Exception as exc:
        log.warning("Per-user BSC scan failed (%s)", type(exc).__name__)
        return

    try:
        block_times = {}
        for raw in all_logs:
            transfer = decode_transfer_log(raw, decimals=18)
            address_info = address_map.get(transfer.receiver.lower())
            if not address_info:
                continue
            address_id, user_id = address_info
            if transfer.block_number not in block_times:
                block_times[transfer.block_number] = datetime.fromtimestamp(
                    int(active_client.eth.get_block(transfer.block_number).timestamp), UTC)
            block_time = block_times[transfer.block_number]
            confirmations = max(0, latest - transfer.block_number + 1)
            async with SessionLocal() as session, session.begin():
                tx = await session.scalar(select(BlockchainTransaction).where(
                    BlockchainTransaction.network == "BEP20",
                    BlockchainTransaction.tx_hash == transfer.tx_hash,
                    BlockchainTransaction.event_index == transfer.log_index,
                ).with_for_update())
                if tx is None:
                    tx = BlockchainTransaction(
                        network="BEP20", tx_hash=transfer.tx_hash, event_index=transfer.log_index,
                        receiver=transfer.receiver, amount=transfer.amount, confirmations=confirmations,
                        block_number=transfer.block_number, block_hash=transfer.block_hash,
                        block_timestamp=block_time, deposit_address_id=address_id, user_id=user_id,
                    )
                    session.add(tx)
                    await session.flush()
                else:
                    tx.confirmations = confirmations
                    tx.block_number = transfer.block_number
                    tx.block_hash = transfer.block_hash
                    tx.block_timestamp = block_time
                    tx.deposit_address_id = address_id
                    tx.user_id = user_id
                await _credit_user_deposit_if_confirmed(session, tx, confirmations, settings.bsc_confirmations)
    except IntegrityError:
        log.info("Duplicate per-user BSC transfer ignored")
        return

    async with SessionLocal() as session, session.begin():
        cursor = await session.scalar(select(Setting).where(
            Setting.key == "bep20_personal_scan_cursor").with_for_update())
        if cursor:
            cursor.value = str(end)
        else:
            session.add(Setting(key="bep20_personal_scan_cursor", value=str(end), secret=False))

    async with SessionLocal() as session, session.begin():
        pending = (await session.scalars(select(BlockchainTransaction).where(
            BlockchainTransaction.network == "BEP20",
            BlockchainTransaction.deposit_address_id.is_not(None),
            BlockchainTransaction.confirmations < settings.bsc_confirmations,
        ).with_for_update())).all()
        for tx in pending:
            canonical_hash = Web3.to_hex(active_client.eth.get_block(tx.block_number).hash)
            if canonical_hash.lower() != tx.block_hash.lower():
                tx.confirmations = 0
                continue
            tx.confirmations = max(0, latest - tx.block_number + 1)
            await _credit_user_deposit_if_confirmed(session, tx, tx.confirmations, settings.bsc_confirmations)
    await _send_pending_transfer_notifications()


async def _credit_user_deposit_if_confirmed(session, tx: BlockchainTransaction,
                                           confirmations: int, threshold: int) -> None:
    if not tx.deposit_address_id or not tx.user_id or tx.credited_at or confirmations < threshold:
        return
    if tx.amount < Decimal("0.01") or tx.amount > Decimal("10000"):
        tx.credit_status = "FAILED"
        log.warning("BSC transfer outside credit limits ignored for %s", tx.tx_hash)
        return
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == tx.user_id).with_for_update())
    if wallet is None:
        log.error("BSC deposit %s has no wallet; left pending for reconciliation", tx.tx_hash)
        return
    reference = f"BEP20:{tx.tx_hash}:{tx.event_index}"
    await post_wallet_transaction(session, wallet.id, amount=tx.amount, kind="DEPOSIT",
                                  reference=reference, idempotency_key=f"chain:{reference}")
    tx.credited_at = datetime.now(UTC)
    tx.credit_status = "CREDITED"


async def _send_pending_transfer_notifications() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        return
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(BlockchainTransaction, User.telegram_id, Wallet.balance)
            .join(User, User.id == BlockchainTransaction.user_id)
            .join(Wallet, Wallet.user_id == User.id)
            .where(BlockchainTransaction.deposit_address_id.is_not(None),
                   BlockchainTransaction.credited_at.is_not(None),
                   BlockchainTransaction.credit_notice_sent_at.is_(None))
            .order_by(BlockchainTransaction.block_timestamp).limit(20)
        )).all()
        pending = [(tx.id, telegram_id, tx.amount, balance, tx.tx_hash, tx.confirmations)
                   for tx, telegram_id, balance in rows]
    if not pending:
        return
    async with Bot(settings.telegram_bot_token) as bot:
        for tx_id, telegram_id, amount, balance, tx_hash, confirmations in pending:
            try:
                await bot.send_message(
                    telegram_id,
                    f"✅ Deposit Successful!\n\nAmount: {amount.normalize()} USDT\nNetwork: BNB Smart Chain (BEP20)\n"
                    f"New Balance: {balance.normalize()} USD\nHash: {tx_hash}",
                )
            except Exception as exc:
                log.warning("Could not send BSC deposit notice (%s)", type(exc).__name__)
                continue
            async with SessionLocal() as session, session.begin():
                tx = await session.scalar(select(BlockchainTransaction).where(
                    BlockchainTransaction.id == tx_id).with_for_update())
                if tx and tx.credited_at and tx.credit_notice_sent_at is None:
                    tx.credit_notice_sent_at = datetime.now(UTC)


async def _credit_if_confirmed(session, invoice, confirmations: int, threshold: int) -> None:
    if not invoice or confirmations < threshold or invoice.status == InvoiceStatus.CREDITED:
        return
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == invoice.user_id).with_for_update())
    if wallet is None:
        log.error("Invoice %s has no wallet; credit requires operator reconciliation", invoice.public_code)
        return
    key = f"deposit:{invoice.network}:{invoice.id}"
    await post_wallet_transaction(session, wallet.id, amount=invoice.credit_amount, kind="DEPOSIT",
                                  reference=invoice.public_code, idempotency_key=key)
    invoice.status = InvoiceStatus.CREDITED
    if invoice.checkout_product_id and invoice.checkout_quantity:
        try:
            async with session.begin_nested():
                order, delivered = await purchase_product(
                    session, invoice.user_id, invoice.checkout_product_id, invoice.checkout_quantity)
                if delivered:
                    order.delivery_content = encrypt_inventory("\n\n".join(delivered))
                invoice.checkout_order_id = order.id
        except ValueError as exc:
            log.warning("Checkout invoice %s credited to wallet; order could not be placed: %s", invoice.public_code, exc)


async def _send_pending_credit_notifications() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        return
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(DepositInvoice, User.telegram_id)
            .join(User, User.id == DepositInvoice.user_id)
            .where(DepositInvoice.status == InvoiceStatus.CREDITED,
                   DepositInvoice.credit_notice_sent_at.is_(None))
            .order_by(DepositInvoice.created_at)
            .limit(20)
        )).all()
        pending = [(invoice.id, telegram_id, invoice.public_code, invoice.credit_amount, invoice.checkout_order_id) for invoice, telegram_id in rows]
    if not pending:
        return
    async with Bot(settings.telegram_bot_token) as bot:
        for invoice_id, telegram_id, code, amount, order_id in pending:
            try:
                if order_id:
                    async with SessionLocal() as session:
                        order = await session.get(Order, order_id)
                        if order and order.status.value == "FULFILLED" and order.delivery_content:
                            content = decrypt_inventory(order.delivery_content)
                            item = await session.scalar(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id).limit(1))
                            product = await session.get(Product, item.product_id) if item else None
                            message = delivered_order_message(
                                code=order.public_code, product_name=item.product_name if item else "Product",
                                quantity=item.quantity if item else 1, amount=order.total,
                                created_at=order.created_at, delivered_content=content,
                                instructions=product.delivery_instructions if product else "",
                            )
                        elif order:
                            message = f"✅ Payment confirmed · {code}\n📦 Order {order.public_code} is paid. An admin will deliver it shortly."
                        else:
                            message = f"💰 Your Wallet Has Been Credited With ${amount:.2f}\nInvoice: {code}"
                else:
                    message = f"💰 Your Wallet Has Been Credited With ${amount:.2f}\nInvoice: {code}"
                await bot.send_message(telegram_id, message, parse_mode="HTML" if order_id else None)
            except Exception as exc:
                log.warning("Could not send deposit credit notice for %s (%s)", code, type(exc).__name__)
                continue
            async with SessionLocal() as session, session.begin():
                invoice = await session.scalar(
                    select(DepositInvoice).where(DepositInvoice.id == invoice_id).with_for_update())
                if invoice and invoice.status == InvoiceStatus.CREDITED and invoice.credit_notice_sent_at is None:
                    invoice.credit_notice_sent_at = datetime.now(UTC)


async def main() -> None:
    while True:
        try:
            await scan_once()
            await scan_personal_deposits()
            await process_bsc_sweeps()
        except Exception:
            log.exception("Payment scan failed; it will retry")
        await asyncio.sleep(get_settings().payment_poll_interval)


if __name__ == "__main__":
    asyncio.run(main())
