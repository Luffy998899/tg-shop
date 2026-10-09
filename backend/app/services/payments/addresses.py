from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from web3 import Account, Web3
import httpx

from app.core.config import get_settings
from app.models.entities import DepositAddress, User


def derive_bsc_deposit_address(mnemonic: str, index: int) -> str:
    """Derive one public BSC address from the dedicated BIP-39 deposit wallet."""
    if index < 0 or index >= 2**31:
        raise ValueError("deposit address index is outside the supported range")
    Account.enable_unaudited_hdwallet_features()
    account = Account.from_mnemonic(mnemonic, account_path=f"m/44'/60'/0'/0/{index}")
    return Web3.to_checksum_address(account.address)


async def get_or_create_bsc_deposit_address(session: AsyncSession, user_id) -> DepositAddress:
    settings = get_settings()
    if not settings.bsc_deposit_mnemonic:
        raise RuntimeError("BSC deposit wallet is not configured")
    if not settings.usdt_bep20_contract:
        raise RuntimeError("USDT BEP20 contract is not configured")

    # Serialize concurrent first-time requests for one user so they cannot consume
    # multiple derivation indices or collide on the unique user/network constraint.
    await session.scalar(select(User.id).where(User.id == user_id).with_for_update())
    current = await session.scalar(select(DepositAddress).where(
        DepositAddress.user_id == user_id, DepositAddress.network == "BEP20",
        DepositAddress.derivation_index > 0,
    ))
    if current:
        return current

    # The PostgreSQL sequence allocates indices safely under concurrent first deposits.
    index = await session.scalar(text("SELECT nextval('bsc_deposit_address_index_seq')"))
    while int(index) == 0:
        index = await session.scalar(text("SELECT nextval('bsc_deposit_address_index_seq')"))
    address = derive_bsc_deposit_address(settings.bsc_deposit_mnemonic, int(index))
    row = DepositAddress(user_id=user_id, network="BEP20", asset="USDT",
                         address=address, derivation_index=int(index))
    session.add(row)
    await session.flush()
    return row


async def register_bsc_webhook_address(address: str) -> None:
    """Idempotently add a generated address to an existing Alchemy activity webhook."""
    settings = get_settings()
    if not settings.alchemy_notify_auth_token or not settings.alchemy_bsc_webhook_id:
        return
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.patch(
            "https://dashboard.alchemy.com/api/update-webhook-addresses",
            headers={"X-Alchemy-Token": settings.alchemy_notify_auth_token,
                     "Content-Type": "application/json"},
            json={"webhook_id": settings.alchemy_bsc_webhook_id,
                  "addresses_to_add": [Web3.to_checksum_address(address)],
                  "addresses_to_remove": []},
        )
        response.raise_for_status()
