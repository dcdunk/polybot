from __future__ import annotations

import json
from pathlib import Path

import pytest

from config.settings import Settings
from src.bot import PolymarketBot
from src.core.enums import ArbitrageType


class _FakePositionManager:
    def __init__(self, open_count: int = 0) -> None:
        self._open_count = open_count
        self.close_calls = 0

    def count_open_positions_by_type(self, arb_type: ArbitrageType) -> int:
        if arb_type == ArbitrageType.MOMENTUM:
            return self._open_count
        return 0

    async def close_positions_by_strategy(self, arb_type: ArbitrageType) -> tuple[int, float]:
        self.close_calls += 1
        if arb_type == ArbitrageType.MOMENTUM:
            count = self._open_count
            self._open_count = 0
            return count, 0.0
        return 0, 0.0


def _settings_with_state(tmp_path: Path, **overrides):
    kwargs = {
        "strategy_state_path": str(tmp_path / "strategy_state.json"),
        "enable_single_condition": True,
        "enable_negrisk": False,
        "enable_market_making": False,
        "enable_momentum": True,
        "enable_btc_5m_orderflow": False,
        "enable_copy_trade": False,
        "enable_liquidity_imbalance": False,
        "enable_news_trading": False,
        "enable_expiry_convergence": False,
    }
    kwargs.update(overrides)
    return Settings(**kwargs)


def test_list_strategies_contains_all_runtime_entries(tmp_path):
    bot = PolymarketBot(_settings_with_state(tmp_path))

    strategies = bot.list_strategies()
    ids = [entry["id"] for entry in strategies]

    assert ids == [
        "single_condition",
        "negrisk_rebalance",
        "market_making",
        "expiry_convergence",
        "momentum",
        "copy_trade",
        "liquidity_imbalance",
        "news_driven",
        "btc_5m_orderflow",
    ]


@pytest.mark.asyncio
async def test_set_strategy_enabled_unknown_returns_400(tmp_path):
    bot = PolymarketBot(_settings_with_state(tmp_path))

    result = await bot.set_strategy_enabled("unknown", True)

    assert result["ok"] is False
    assert result["status_code"] == 400


@pytest.mark.asyncio
async def test_set_strategy_enabled_conflict_on_open_deferred_positions(tmp_path):
    bot = PolymarketBot(_settings_with_state(tmp_path))
    bot.position_manager = _FakePositionManager(open_count=2)

    result = await bot.set_strategy_enabled("momentum", False)

    assert result["ok"] is False
    assert result["status_code"] == 409
    assert result["requires_force_close"] is True
    assert result["open_positions"] == 2


@pytest.mark.asyncio
async def test_set_strategy_enabled_force_close_then_disable(tmp_path):
    bot = PolymarketBot(_settings_with_state(tmp_path))
    fake_pm = _FakePositionManager(open_count=3)
    bot.position_manager = fake_pm

    result = await bot.set_strategy_enabled(
        "momentum",
        False,
        force_close_open_positions=True,
    )

    assert result["ok"] is True
    assert result["changed"] is True
    assert result["open_positions_closed"] == 3
    assert fake_pm.close_calls == 1
    assert bot._strategy_is_enabled("momentum") is False


@pytest.mark.asyncio
async def test_toggle_state_persists_to_disk(tmp_path):
    settings = _settings_with_state(tmp_path)
    bot = PolymarketBot(settings)

    await bot.set_strategy_enabled("single_condition", False)

    data = json.loads(Path(settings.strategy_state_path).read_text())
    assert data["single_condition"] is False

    bot2 = PolymarketBot(settings)
    strategy = next(s for s in bot2.list_strategies() if s["id"] == "single_condition")
    assert strategy["enabled"] is False
