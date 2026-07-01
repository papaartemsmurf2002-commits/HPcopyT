from __future__ import annotations

from decimal import Decimal

import pytest

from hyperliquid_copytrader.config import AppConfig, ExchangeConfig, RiskConfig
from hyperliquid_copytrader.models import Mode
from hyperliquid_copytrader.persistence import SQLiteStore


@pytest.fixture()
def store(tmp_path):
    db = SQLiteStore(tmp_path / "copytrader.sqlite3")
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def base_config(tmp_path):
    return AppConfig(
        mode=Mode.SHADOW,
        db_path=tmp_path / "copytrader.sqlite3",
        risk=RiskConfig(
            allowed_symbols=("BTC", "ETH", "SOL"),
            fixed_multiplier=Decimal("0.10"),
            max_notional_usd=Decimal("250"),
            max_leverage=3,
            min_order_size=Decimal("0.00001"),
            slippage_bps=Decimal("25"),
        ),
        exchange=ExchangeConfig(),
    )

