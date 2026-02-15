from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from config.settings import Settings
from src.api.server import DashboardServer
from src.core.events import EventBus
from src.monitoring.metrics import BotMetrics
from src.monitoring.pnl_tracker import PnLTracker
from src.risk.kill_switch import KillSwitch


@dataclass
class _ToggleResponse:
    ok: bool
    changed: bool
    open_positions_closed: int
    message: str
    strategy: dict[str, Any] | None = None
    status_code: int = 200
    requires_force_close: bool = False
    open_positions: int = 0


class _FakeBot:
    def __init__(self, tmp_path: Path, admin_token: str = "secret") -> None:
        self.settings = Settings(
            dashboard_admin_token=admin_token,
            trade_journal_path=str(tmp_path / "trades"),
        )
        self.event_bus = EventBus()
        self.metrics = BotMetrics()
        self.pnl_tracker = PnLTracker(str(tmp_path / "trades"))
        self.kill_switch = KillSwitch()
        self.risk_manager = SimpleNamespace(
            daily_pnl=0.0,
            total_exposure=0.0,
            live_successful_fills_count=0,
            live_fill_cap=0,
        )
        self.market_store = SimpleNamespace(market_count=0)
        self.position_manager = None
        self._running = True
        self._trading_enabled = True

        self._strategies = [
            {
                "id": "momentum",
                "name": "Momentum",
                "description": "Trades short-horizon directional price continuation.",
                "enabled": True,
                "available": True,
                "unavailable_reason": "",
                "settlement_type": "deferred",
                "open_positions": 2,
            }
        ]
        self._next_toggle = _ToggleResponse(
            ok=True,
            changed=True,
            open_positions_closed=0,
            message="Momentum disabled",
            strategy={**self._strategies[0], "enabled": False, "open_positions": 0},
        )

    def is_trading_enabled(self) -> bool:
        return self._trading_enabled

    async def set_trading_enabled(self, enabled: bool) -> dict[str, Any]:
        enabled = bool(enabled)
        changed = self._trading_enabled != enabled
        self._trading_enabled = enabled
        return {
            "changed": changed,
            "trading_enabled": self._trading_enabled,
            "message": "Trading started" if enabled else "Trading stopped",
        }

    def list_strategies(self) -> list[dict[str, Any]]:
        return list(self._strategies)

    async def set_strategy_enabled(
        self,
        strategy_id: str,
        enabled: bool,
        force_close_open_positions: bool = False,
    ) -> dict[str, Any]:
        _ = (strategy_id, enabled, force_close_open_positions)
        response = self._next_toggle
        payload: dict[str, Any] = {
            "ok": response.ok,
            "changed": response.changed,
            "open_positions_closed": response.open_positions_closed,
            "message": response.message,
            "status_code": response.status_code,
        }
        if response.strategy is not None:
            payload["strategy"] = response.strategy
        if response.requires_force_close:
            payload["requires_force_close"] = True
            payload["open_positions"] = response.open_positions
        return payload


def test_get_strategies_returns_runtime_list(tmp_path):
    bot = _FakeBot(tmp_path)
    client = TestClient(DashboardServer(bot).app)

    response = client.get("/api/strategies")

    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, list)
    assert set(payload[0].keys()) == {
        "id",
        "name",
        "description",
        "enabled",
        "available",
        "unavailable_reason",
        "settlement_type",
        "open_positions",
    }
    assert payload[0]["id"] == "momentum"
    assert isinstance(payload[0]["open_positions"], int)


def test_patch_strategy_succeeds_without_token(tmp_path):
    bot = _FakeBot(tmp_path, admin_token="")
    client = TestClient(DashboardServer(bot).app)

    response = client.patch(
        "/api/strategies/momentum",
        json={"enabled": False, "force_close_open_positions": False},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["changed"] is True
    assert set(payload.keys()) == {"strategy", "changed", "open_positions_closed", "message"}
    assert set(payload["strategy"].keys()) == {
        "id",
        "name",
        "description",
        "enabled",
        "available",
        "unavailable_reason",
        "settlement_type",
        "open_positions",
    }
    assert payload["strategy"]["enabled"] is False


def test_patch_strategy_propagates_conflict_details(tmp_path):
    bot = _FakeBot(tmp_path, admin_token="secret")
    bot._next_toggle = _ToggleResponse(
        ok=False,
        changed=False,
        open_positions_closed=0,
        message="Open positions exist",
        status_code=409,
        requires_force_close=True,
        open_positions=2,
    )
    client = TestClient(DashboardServer(bot).app)

    response = client.patch(
        "/api/strategies/momentum",
        json={"enabled": False, "force_close_open_positions": False},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["requires_force_close"] is True
    assert detail["open_positions"] == 2


def test_get_bot_control_returns_trading_state(tmp_path):
    bot = _FakeBot(tmp_path)
    client = TestClient(DashboardServer(bot).app)

    response = client.get("/api/bot/control")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload.keys()) == {"changed", "trading_enabled", "message"}
    assert payload["trading_enabled"] is True
    assert payload["changed"] is False
    assert isinstance(payload["message"], str)


def test_patch_bot_control_toggles_state(tmp_path):
    bot = _FakeBot(tmp_path)
    client = TestClient(DashboardServer(bot).app)

    response = client.patch("/api/bot/control", json={"trading_enabled": False})

    assert response.status_code == 200
    payload = response.json()
    assert set(payload.keys()) == {"changed", "trading_enabled", "message"}
    assert payload["changed"] is True
    assert payload["trading_enabled"] is False
    assert payload["message"] == "Trading stopped"


def test_status_payload_includes_trading_enabled(tmp_path):
    bot = _FakeBot(tmp_path)
    server = DashboardServer(bot)

    status = server._build_status()

    assert status.trading_enabled is True


def test_metrics_payload_includes_live_fill_fields(tmp_path):
    bot = _FakeBot(tmp_path)
    bot.risk_manager.live_successful_fills_count = 4
    bot.risk_manager.live_fill_cap = 10
    client = TestClient(DashboardServer(bot).app)

    response = client.get("/api/metrics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["live_successful_fills_count"] == 4
    assert payload["live_fill_cap"] == 10


def test_trades_endpoint_supports_live_fields_and_backward_compat(tmp_path):
    bot = _FakeBot(tmp_path)
    journal_path = bot.pnl_tracker._journal_path
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    legacy_record = {
        "timestamp": "2026-01-01T00:00:00+00:00",
        "opportunity_id": "legacy_1",
        "type": "momentum",
        "condition_id": "cond_1",
        "expected_profit": 1.0,
        "expected_cost": 10.0,
        "actual_cost": 10.0,
        "actual_profit": 0.5,
        "slippage": 0.0,
        "latency_ms": 12.0,
        "success": True,
        "error": "",
    }
    live_record = {
        "timestamp": "2026-01-01T00:01:00+00:00",
        "opportunity_id": "live_1",
        "type": "btc_5m_orderflow",
        "condition_id": "cond_2",
        "expected_profit": 0.2,
        "expected_cost": 2.5,
        "actual_cost": 2.6,
        "actual_profit": 0.1,
        "slippage": 0.1,
        "latency_ms": 24.0,
        "success": True,
        "error": "",
        "execution_mode": "live",
        "order_id": "ord_123",
        "venue": "polymarket_clob",
        "fill_price": 0.52,
        "fill_size": 5.0,
    }
    with journal_path.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(legacy_record) + "\n")
        handle.write(json.dumps(live_record) + "\n")

    client = TestClient(DashboardServer(bot).app)
    response = client.get("/api/trades")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 2

    newest = payload[0]
    assert newest["opportunity_id"] == "live_1"
    assert newest["execution_mode"] == "live"
    assert newest["order_id"] == "ord_123"
    assert newest["venue"] == "polymarket_clob"
    assert newest["fill_price"] == 0.52
    assert newest["fill_size"] == 5.0

    legacy = payload[1]
    assert legacy["opportunity_id"] == "legacy_1"
    assert legacy["execution_mode"] == "paper"
    assert legacy["order_id"] is None
    assert legacy["venue"] == "simulated"
