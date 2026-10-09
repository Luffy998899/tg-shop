import hashlib
import hmac


def verify_webhook_signature(raw_body: bytes, signature: str | None, signing_key: str) -> bool:
    if not signature or not signing_key:
        return False
    digest = hmac.new(signing_key.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, signature)


def is_bsc_address_activity(payload: object) -> bool:
    if not isinstance(payload, dict) or payload.get("type") != "ADDRESS_ACTIVITY":
        return False
    event = payload.get("event")
    if not isinstance(event, dict):
        return False
    return str(event.get("network", "")).upper() in {"BNB_MAINNET", "BSC_MAINNET"}
