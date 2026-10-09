import hashlib
import hmac

from app.services.payments.alchemy import is_bsc_address_activity, verify_webhook_signature


def test_alchemy_signature_uses_raw_body_hmac_sha256() -> None:
    body = b'{"type":"ADDRESS_ACTIVITY"}'
    key = "webhook-signing-key"
    signature = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, signature, key)
    assert not verify_webhook_signature(body + b" ", signature, key)
    assert not verify_webhook_signature(body, None, key)


def test_only_bnb_mainnet_address_activity_wakes_bsc_scanner() -> None:
    assert is_bsc_address_activity({"type": "ADDRESS_ACTIVITY", "event": {"network": "BNB_MAINNET"}})
    assert not is_bsc_address_activity({"type": "ADDRESS_ACTIVITY", "event": {"network": "BNB_TESTNET"}})
    assert not is_bsc_address_activity({"type": "OTHER", "event": {"network": "BNB_MAINNET"}})
    assert not is_bsc_address_activity([])
