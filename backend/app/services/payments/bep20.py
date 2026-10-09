from dataclasses import dataclass
from decimal import Decimal

from web3 import Web3

TRANSFER_TOPIC = Web3.to_hex(Web3.keccak(text="Transfer(address,address,uint256)"))


def _hex(value) -> str:
    if isinstance(value, str):
        return value if value.startswith("0x") else "0x" + value
    return Web3.to_hex(value)


@dataclass(frozen=True)
class Transfer:
    tx_hash: str
    log_index: int
    sender: str
    receiver: str
    amount: Decimal
    block_number: int
    block_hash: str


def decode_transfer_log(log: dict, decimals: int = 18) -> Transfer:
    """Decode a standard ERC20 Transfer log into an exact Decimal amount."""
    topics = log.get("topics", [])
    if len(topics) != 3 or _hex(topics[0]).lower() != TRANSFER_TOPIC.lower():
        raise ValueError("not an ERC20 Transfer event")
    sender = Web3.to_checksum_address("0x" + _hex(topics[1])[-40:])
    receiver = Web3.to_checksum_address("0x" + _hex(topics[2])[-40:])
    raw_value = int(_hex(log["data"]), 16)
    return Transfer(
        tx_hash=_hex(log["transactionHash"]), log_index=int(log["logIndex"]),
        sender=sender, receiver=receiver,
        amount=Decimal(raw_value).scaleb(-decimals), block_number=int(log["blockNumber"]),
        block_hash=_hex(log["blockHash"]),
    )


def transfer_topics(receiver: str | list[str]) -> list:
    receivers = [receiver] if isinstance(receiver, str) else receiver
    padded = ["0x" + address.lower().removeprefix("0x").rjust(64, "0") for address in receivers]
    return [TRANSFER_TOPIC, None, padded[0] if len(padded) == 1 else padded]
