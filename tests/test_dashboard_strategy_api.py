from __future__ import annotations

from dataclasses import dataclass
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
        self.risk_manager = SimpleNamespace(daily_pnl=0.0, total_exposure=0.0)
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
    assert payload[0]["id"] == "momentum"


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
    assert payload["trading_enabled"] is True
    assert payload["changed"] is False


def test_patch_bot_control_toggles_state(tmp_path):
    bot = _FakeBot(tmp_path)
    client = TestClient(DashboardServer(bot).app)

    response = client.patch("/api/bot/control", json={"trading_enabled": False})

    assert response.status_code == 200
    payload = response.json()
    assert payload["changed"] is True
    assert payload["trading_enabled"] is False


def test_status_payload_includes_trading_enabled(tmp_path):
    bot = _FakeBot(tmp_path)
    server = DashboardServer(bot)

    status = server._build_status()

    assert status.trading_enabled is True
