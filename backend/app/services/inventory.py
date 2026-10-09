import base64
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import InventoryItem, InventoryStatus


def _fernet() -> Fernet:
    key = get_settings().inventory_encryption_key
    if not key:
        raise RuntimeError("INVENTORY_ENCRYPTION_KEY must be configured before handling inventory")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("INVENTORY_ENCRYPTION_KEY must be a valid Fernet key") from exc


def encrypt_inventory(value: str) -> str:
    if not value.strip():
        raise ValueError("inventory content cannot be blank")
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_inventory(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError) as exc:
        raise RuntimeError("inventory item could not be decrypted; check the configured key") from exc


def inventory_fingerprint(value: str) -> str:
    key = get_settings().inventory_encryption_key
    if not key:
        raise RuntimeError("INVENTORY_ENCRYPTION_KEY must be configured before handling inventory")
    signing_key = base64.urlsafe_b64decode(key.encode("ascii"))
    return hmac.new(signing_key, value.strip().encode("utf-8"), hashlib.sha256).hexdigest()


async def add_inventory_item(session: AsyncSession, product_id, value: str) -> InventoryItem:
    item = InventoryItem(product_id=product_id, encrypted_payload=encrypt_inventory(value),
                         payload_fingerprint=inventory_fingerprint(value), status=InventoryStatus.AVAILABLE)
    session.add(item)
    await session.flush()
    return item
