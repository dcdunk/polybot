from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi import status as http_status
from fastapi.staticfiles import StaticFiles

from src.api.schemas import (
    BotControlRequest,
    BotControlResponse,
    BotStatus,
    InitialState,
    MetricsSnapshot,
    MetricsUpdate,
    NewTrade,
    PositionClosed,
    PositionRecord,
    PositionUpdate,
    StatusUpdate,
    StrategyControl,
    TradeRecord,
    UpdateStrategyRequest,
    UpdateStrategyResponse,
)

if TYPE_CHECKING:
    from src.bot import PolymarketBot

logger = logging.getLogger(__name__)


class DashboardServer:
    """WebSocket + REST server for the trading dashboard.

    Runs as an additional asyncio task alongside the bot in the same
    process and event loop. Pushes real-time trade and metrics updates
    to connected browser clients.
    """

    def __init__(self, bot: PolymarketBot, host: str = "0.0.0.0", port: int = 8080) -> None:
        self.bot = bot
        self.host = host
        self.port = port
        self.app = FastAPI(title="Polymarket Arb Dashboard")
        self._clients: set[WebSocket] = set()
        self._metrics_task: asyncio.Task[None] | None = None

        self._setup_routes()
        self._setup_event_handlers()

    def _setup_routes(self) -> None:
        @self.app.websocket("/ws")
        async def websocket_endpoint(ws: WebSocket) -> None:
            await ws.accept()
            self._clients.add(ws)
            logger.info("Dashboard client connected (%d total)", len(self._clients))
            try:
                initial = self._build_initial_state()
                await ws.send_text(initial.model_dump_json())
                # Keep alive — listen for client messages (none expected)
                while True:
                    await ws.receive_text()
            except WebSocketDisconnect:
                pass
            except Exception:
                pass
            finally:
                self._clients.discard(ws)
                logger.info("Dashboard client disconnected (%d remaining)", len(self._clients))

        @self.app.get("/api/health")
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        @self.app.get("/api/metrics")
        async def get_metrics() -> MetricsSnapshot:
            return self._build_metrics()

        @self.app.get("/api/trades")
        async def get_trades() -> list[TradeRecord]:
            return self._load_trades_from_journal()

        @self.app.get("/api/positions")
        async def get_positions() -> list[PositionRecord]:
            return self._build_positions()

        @self.app.get("/api/strategies")
        async def get_strategies() -> list[StrategyControl]:
            return [
                StrategyControl(**strategy)
                for strategy in self.bot.list_strategies()
            ]

        @self.app.get("/api/bot/control")
        async def get_bot_control() -> BotControlResponse:
            trading_enabled = self.bot.is_trading_enabled()
            return BotControlResponse(
                changed=False,
                trading_enabled=trading_enabled,
                message="Trading enabled" if trading_enabled else "Trading stopped",
            )

        @self.app.patch("/api/bot/control")
        async def update_bot_control(payload: BotControlRequest) -> BotControlResponse:
            result = await self.bot.set_trading_enabled(payload.trading_enabled)
            return BotControlResponse(
                changed=bool(result.get("changed", False)),
                trading_enabled=bool(result.get("trading_enabled", True)),
                message=str(result.get("message", "")),
            )

        @self.app.patch("/api/strategies/{strategy_id}")
        async def update_strategy(
            strategy_id: str,
            payload: UpdateStrategyRequest,
        ) -> UpdateStrategyResponse:
            result = await self.bot.set_strategy_enabled(
                strategy_id=strategy_id,
                enabled=payload.enabled,
                force_close_open_positions=payload.force_close_open_positions,
            )
            if not result.get("ok", False):
                detail: dict[str, Any] = {"message": result.get("message", "Failed")}
                if "open_positions" in result:
                    detail["open_positions"] = result["open_positions"]
                if "requires_force_close" in result:
                    detail["requires_force_close"] = result["requires_force_close"]
                raise HTTPException(
                    status_code=int(result.get("status_code", http_status.HTTP_400_BAD_REQUEST)),
                    detail=detail,
                )

            strategy_payload = result.get("strategy")
            if not isinstance(strategy_payload, dict):
                raise HTTPException(
                    status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail={"message": "Invalid strategy payload from bot"},
                )

            return UpdateStrategyResponse(
                strategy=StrategyControl(**strategy_payload),
                changed=bool(result.get("changed", False)),
                open_positions_closed=int(result.get("open_positions_closed", 0)),
                message=str(result.get("message", "")),
            )

        # Serve React build (catch-all, must be registered last)
        frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
        if frontend_dist.exists():
            self.app.mount(
                "/", StaticFiles(directory=str(frontend_dist), html=True), name="static"
            )

    def _setup_event_handlers(self) -> None:
        self.bot.event_bus.subscribe("arb_trade_executed", self._on_trade_executed)
        self.bot.event_bus.subscribe("position_closed", self._on_position_closed)

    async def _on_trade_executed(self, data: Any) -> None:
        opportunity = data["opportunity"]
        result = data["result"]

        record = TradeRecord(
            timestamp=result.timestamp.isoformat(),
            opportunity_id=opportunity.id,
            type=opportunity.type.value,
            condition_id=opportunity.condition_id,
            expected_profit=opportunity.expected_profit,
            expected_cost=opportunity.expected_cost,
            actual_cost=result.total_cost,
            actual_profit=result.realized_profit,
            slippage=result.slippage,
            latency_ms=result.latency_ms,
            success=result.success,
            error=result.error,
            execution_mode=result.execution_mode,
            order_id=result.order_id,
            venue=result.venue,
            fill_price=result.fill_price,
            fill_size=result.fill_size,
        )
        msg = NewTrade(trade=record)
        await self._broadcast(msg.model_dump_json())

    async def _on_position_closed(self, data: Any) -> None:
        pos = data["position"]
        record = PositionRecord(
            id=pos.id,
            type=pos.type.value,
            condition_id=pos.condition_id,
            token_id=pos.token_id,
            side=pos.side.value,
            size=pos.size,
            entry_price=pos.entry_price,
            entry_cost=pos.entry_cost,
            current_price=pos.current_price,
            unrealized_pnl=pos.unrealized_pnl,
            opened_at=pos.opened_at.isoformat(),
            status=pos.status.value,
        )
        msg = PositionClosed(position=record)
        await self._broadcast(msg.model_dump_json())

    async def _metrics_loop(self) -> None:
        while True:
            await asyncio.sleep(1.5)
            if self._clients:
                msg = MetricsUpdate(metrics=self._build_metrics())
                await self._broadcast(msg.model_dump_json())
                status_msg = StatusUpdate(status=self._build_status())
                await self._broadcast(status_msg.model_dump_json())
                # Also broadcast current positions
                positions = self._build_positions()
                pos_msg = PositionUpdate(positions=positions)
                await self._broadcast(pos_msg.model_dump_json())

    async def _broadcast(self, message: str) -> None:
        disconnected: set[WebSocket] = set()
        for ws in self._clients:
            try:
                await ws.send_text(message)
            except Exception:
                disconnected.add(ws)
        self._clients -= disconnected

    def _build_metrics(self) -> MetricsSnapshot:
        m = self.bot.metrics
        p = self.bot.pnl_tracker
        r = self.bot.risk_manager
        return MetricsSnapshot(
            opportunities_detected=m.opportunities_detected,
            opportunities_executed=m.opportunities_executed,
            opportunities_rejected=m.opportunities_rejected,
            opportunities_failed=m.opportunities_failed,
            total_profit=m.total_profit,
            total_cost=m.total_cost,
            detections_per_minute=m.detections_per_minute,
            avg_latency_ms=m.avg_latency_ms,
            success_rate=m.success_rate,
            uptime_seconds=m.uptime_seconds,
            trade_count=p.trade_count,
            winning_trades=p.winning_trades,
            losing_trades=p.losing_trades,
            win_rate=p.win_rate,
            avg_profit_per_trade=p.avg_profit_per_trade,
            max_drawdown=p.max_drawdown,
            daily_pnl=r.daily_pnl,
            total_exposure=r.total_exposure,
            open_positions=(
                self.bot.position_manager.open_position_count
                if self.bot.position_manager
                else 0
            ),
            unrealized_pnl=(
                self.bot.position_manager.total_unrealized_pnl
                if self.bot.position_manager
                else 0.0
            ),
            live_successful_fills_count=getattr(r, "live_successful_fills_count", 0),
            live_fill_cap=getattr(r, "live_fill_cap", 0),
        )

    def _build_status(self) -> BotStatus:
        market_store = getattr(self.bot, "market_store", None)
        market_count = (
            market_store.market_count
            if market_store is not None
            else getattr(self.bot, "market_count", 0)
        )
        return BotStatus(
            running=self.bot._running,
            trading_enabled=self.bot.is_trading_enabled(),
            execution_mode=self.bot.settings.execution_mode.value,
            kill_switch_engaged=self.bot.kill_switch.is_engaged,
            kill_switch_reason=self.bot.kill_switch.reason,
            market_count=market_count,
            uptime_seconds=self.bot.metrics.uptime_seconds,
        )

    def _build_initial_state(self) -> InitialState:
        return InitialState(
            metrics=self._build_metrics(),
            trades=self._load_trades_from_journal(),
            status=self._build_status(),
            positions=self._build_positions(),
        )

    def _build_positions(self) -> list[PositionRecord]:
        """Build position records from the position manager."""
        if not self.bot.position_manager:
            return []
        return [
            PositionRecord(
                id=pos.id,
                type=pos.type.value,
                condition_id=pos.condition_id,
                token_id=pos.token_id,
                side=pos.side.value,
                size=pos.size,
                entry_price=pos.entry_price,
                entry_cost=pos.entry_cost,
                current_price=pos.current_price,
                unrealized_pnl=pos.unrealized_pnl,
                opened_at=pos.opened_at.isoformat(),
                status=pos.status.value,
            )
            for pos in self.bot.position_manager.open_positions
        ]

    def _load_trades_from_journal(self) -> list[TradeRecord]:
        journal_path = self.bot.pnl_tracker._journal_path
        trades: list[TradeRecord] = []
        if journal_path.exists():
            with open(journal_path) as f:
                for line in f:
                    line = line.strip()
                    if line:
                        data = json.loads(line)
                        trades.append(TradeRecord(**data))
        trades.reverse()  # newest first
        # Limit to last 500 trades to avoid slow initial loads
        return trades[:500]

    async def start(self) -> None:
        import uvicorn

        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
        )
        server = uvicorn.Server(config)
        # Prevent uvicorn from installing its own signal handlers
        server.install_signal_handlers = lambda: None

        self._metrics_task = asyncio.create_task(self._metrics_loop())

        logger.info("Dashboard server starting on http://%s:%d", self.host, self.port)
        await server.serve()

    async def stop(self) -> None:
        if self._metrics_task:
            self._metrics_task.cancel()
            try:
                await self._metrics_task
            except asyncio.CancelledError:
                pass
