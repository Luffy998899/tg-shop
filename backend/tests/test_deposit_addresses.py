from app.services.payments.addresses import derive_bsc_deposit_address


TEST_MNEMONIC = "test test test test test test test test test test test junk"


def test_bsc_address_derivation_is_stable_per_index() -> None:
    first = derive_bsc_deposit_address(TEST_MNEMONIC, 0)
    assert first == derive_bsc_deposit_address(TEST_MNEMONIC, 0)
    assert first.startswith("0x")
    assert len(first) == 42


def test_bsc_addresses_are_distinct_between_indices() -> None:
    assert derive_bsc_deposit_address(TEST_MNEMONIC, 0) != derive_bsc_deposit_address(TEST_MNEMONIC, 1)
