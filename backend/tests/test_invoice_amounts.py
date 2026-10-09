from decimal import Decimal

import pytest

from app.services.payments.invoices import format_payment_amount, random_invoice_expiry_seconds, validate_credit_amount


@pytest.mark.parametrize("amount", ["0.10", "0.25", "1.00", "10.00", "10000.00"])
def test_accepts_valid_deposit_amounts(amount: str) -> None:
    assert validate_credit_amount(Decimal(amount)) == Decimal(amount)


@pytest.mark.parametrize("amount", ["0.09", "10000.01", "NaN", "Infinity"])
def test_rejects_amount_outside_deposit_range(amount: str) -> None:
    with pytest.raises(ValueError, match="between 0.10 and 10000"):
        validate_credit_amount(Decimal(amount))


def test_rejects_amount_with_fractional_cents() -> None:
    with pytest.raises(ValueError, match="no more than 2 decimal places"):
        validate_credit_amount(Decimal("0.101"))


def test_invoice_expiry_is_random_within_one_to_two_hours() -> None:
    durations = [random_invoice_expiry_seconds(3600, 7200) for _ in range(100)]
    assert all(3600 <= duration <= 7200 for duration in durations)


@pytest.mark.parametrize("minimum,maximum", [(3599, 7200), (3600, 7201), (7200, 3600)])
def test_rejects_expiry_range_outside_one_to_two_hours(minimum: int, maximum: int) -> None:
    with pytest.raises(ValueError, match="between 3600 and 7200"):
        random_invoice_expiry_seconds(minimum, maximum)


def test_invoice_amount_is_formatted_to_six_copyable_decimals() -> None:
    assert format_payment_amount(Decimal("0.107038000000")) == "0.107038"
