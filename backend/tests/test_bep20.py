from decimal import Decimal

import pytest
from web3 import Web3

from app.services.payments.bep20 import TRANSFER_TOPIC, decode_transfer_log, transfer_topics


def make_log(amount: int, receiver: str | None = None) -> dict:
    sender = "11" * 20
    target = (receiver or "22" * 20).removeprefix("0x").lower()
    return {
        "topics": [TRANSFER_TOPIC, "0x" + sender.rjust(64, "0"), "0x" + target.rjust(64, "0")],
        "data": Web3.to_hex(amount), "transactionHash": "0x" + "ab" * 32,
        "logIndex": 7, "blockNumber": 123456, "blockHash": "0x" + "cd" * 32,
    }


def test_transfer_log_decodes_exact_integer_units() -> None:
    result = decode_transfer_log(make_log(int(Decimal("25.123456") * 10**18)), decimals=18)
    assert result.amount == Decimal("25.123456")
    assert result.log_index == 7
    assert result.block_number == 123456
    assert result.tx_hash == "0x" + "ab" * 32
    assert result.block_hash == "0x" + "cd" * 32


def test_transfer_log_rejects_non_transfer_topic() -> None:
    log = make_log(1)
    log["topics"][0] = "0x" + "00" * 32
    with pytest.raises(ValueError, match="not an ERC20 Transfer"):
        decode_transfer_log(log)


def test_receiver_topic_is_padded_to_32_bytes() -> None:
    topics = transfer_topics("0x" + "22" * 20)
    assert topics[0] == TRANSFER_TOPIC
    assert topics[2] == "0x" + "00" * 12 + "22" * 20


def test_receiver_topics_support_multiple_registered_addresses() -> None:
    topics = transfer_topics(["0x" + "22" * 20, "0x" + "33" * 20])
    assert topics[0] == TRANSFER_TOPIC
    assert topics[2] == ["0x" + "00" * 12 + "22" * 20,
                         "0x" + "00" * 12 + "33" * 20]
