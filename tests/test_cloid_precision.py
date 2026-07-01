from __future__ import annotations

from decimal import Decimal

import pytest

from hyperliquid_copytrader.cloid import deterministic_cloid, validate_cloid
from hyperliquid_copytrader.precision import aggressive_ioc_price, quantize_price, quantize_size


def test_deterministic_cloid_is_stable_and_valid():
    first = deterministic_cloid("source", 1, {"coin": "BTC"})
    second = deterministic_cloid("source", 1, {"coin": "BTC"})
    assert first == second
    assert validate_cloid(first) == first


def test_invalid_cloid_rejected():
    with pytest.raises(ValueError):
        validate_cloid("0xabc")


def test_size_rounds_toward_zero():
    assert quantize_size(Decimal("1.234567"), 3) == Decimal("1.234")
    assert quantize_size(Decimal("-1.234567"), 3) == Decimal("-1.234")


def test_price_respects_sig_figs_and_decimal_budget():
    assert quantize_price(Decimal("1234.56"), sz_decimals=1) == Decimal("1234.6")
    assert quantize_price(Decimal("0.0012345"), sz_decimals=1) == Decimal("0.00123")
    assert aggressive_ioc_price(Decimal("100"), True, Decimal("25"), 3) == Decimal("100.25")

