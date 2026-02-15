from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import Settings
from src.bot import PolymarketBot


class _CountingDetector:
    name = "CountingDetector"
    is_multi_market = False
    is_stateful = False

    def __init__(self) -> None:
        self.calls = 0

    def detect(self, market):  # type: ignore[no-untyped-def]
        self.calls += 1
        return None


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        strategy_state_path=str(tmp_path / "strategy_state.json"),
        enable_single_condition=False,
        enable_negrisk=False,
        enable_market_making=False,
        enable_momentum=False,
        enable_copy_trade=False,
        enable_liquidity_imbalance=False,
        enable_news_trading=False,
        enable_expiry_convergence=False,
        enable_btc_5m_orderflow=False,
    )


@pytest.mark.asyncio
async def test_set_trading_enabled_toggles_runtime_state(tmp_path):
    bot = PolymarketBot(_settings(tmp_path))

    result = await bot.set_trading_enabled(False)

    assert result["changed"] is True
    assert result["trading_enabled"] is False
    assert bot.is_trading_enabled() is False


@pytest.mark.asyncio
async def test_set_trading_enabled_is_idempotent(tmp_path):
    bot = PolymarketBot(_settings(tmp_path))
    await bot.set_trading_enabled(False)

    result = await bot.set_trading_enabled(False)

    assert result["changed"] is False
    assert result["trading_enabled"] is False


@pytest.mark.asyncio
async def test_scan_all_markets_skips_detection_when_trading_stopped(tmp_path):
    bot = PolymarketBot(_settings(tmp_path))
    detector = _CountingDetector()
    bot.detectors = [detector]  # type: ignore[assignment]
    bot.market_store.get_active_markets = lambda: [object()]  # type: ignore[method-assign]

    await bot.set_trading_enabled(False)
    await bot._scan_all_markets()

    assert detector.calls == 0

