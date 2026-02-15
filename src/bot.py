from __future__ import annotations

import asyncio
import logging
import signal
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Coroutine

import structlog

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, OpportunityStatus
from src.core.events import EventBus
from src.core.models import ArbitrageOpportunity
from src.core.strategy_state_store import StrategyStateStore
from src.data.gamma_client import GammaClient
from src.data.market_store import MarketStore
from src.data.rest_client import RestClient
from src.data.websocket_client import WebSocketClient
from src.detection.base import BaseDetector
from src.detection.single_condition import SingleConditionDetector
from src.execution.executor import Executor
from src.monitoring.metrics import BotMetrics
from src.monitoring.pnl_tracker import PnLTracker
from src.risk.kill_switch import KillSwitch
from src.risk.risk_manager import RiskManager

logger = structlog.get_logger()


STRATEGY_ORDER: list[str] = [
    ArbitrageType.SINGLE_CONDITION.value,
    ArbitrageType.NEGRISK_REBALANCE.value,
    ArbitrageType.MARKET_MAKING.value,
    ArbitrageType.EXPIRY_CONVERGENCE.value,
    ArbitrageType.MOMENTUM.value,
    ArbitrageType.COPY_TRADE.value,
    ArbitrageType.LIQUIDITY_IMBALANCE.value,
    ArbitrageType.NEWS_DRIVEN.value,
    ArbitrageType.BTC_5M_ORDERFLOW.value,
]


@dataclass
class StrategyRuntime:
    id: str
    name: str
    description: str
    settlement_type: str  # instant | deferred
    arb_type: ArbitrageType
    detector: BaseDetector | None
    enabled: bool
    available: bool
    unavailable_reason: str = ""
    initialized: bool = False


class PolymarketBot:
    """Main orchestrator for the Polymarket arbitrage bot."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()

        # Core infrastructure
        self.event_bus = EventBus()

        # Data layer
        self.rest_client = RestClient(self.settings)
        self.gamma_client = GammaClient(self.settings)
        self.market_store = MarketStore(self.event_bus)
        self.ws_client = WebSocketClient(self.settings, self.event_bus)

        # Strategy runtime state
        self._strategy_state_store = StrategyStateStore(self.settings.strategy_state_path)
        self._strategies: dict[str, StrategyRuntime] = self._build_strategy_registry()
        self.detectors: list[BaseDetector] = []
        self._sync_detectors()

        # Execution
        self.executor = Executor(self.settings, self.market_store)

        # Risk
        self.kill_switch = KillSwitch()
        self.risk_manager = RiskManager(self.settings, self.kill_switch)

        # Monitoring
        self.metrics = BotMetrics()
        self.pnl_tracker = PnLTracker(self.settings.trade_journal_path)

        # Dashboard
        self.dashboard: Any | None = None

        # Optional services
        self.wallet_tracker: Any | None = None
        self.wallet_discovery: Any | None = None
        self.news_fetcher: Any | None = None
        self.position_manager: Any | None = None

        self._wallet_tracker_task: asyncio.Task[None] | None = None
        self._wallet_discovery_task: asyncio.Task[None] | None = None
        self._news_fetcher_task: asyncio.Task[None] | None = None
        self._btc5m_discovery_task: asyncio.Task[None] | None = None

        # State
        self._running = False
        self._trading_enabled = True

    # ------------------------------------------------------------------
    # Strategy registry
    # ------------------------------------------------------------------

    def _default_strategy_enabled(self) -> dict[str, bool]:
        return {
            ArbitrageType.SINGLE_CONDITION.value: self.settings.enable_single_condition,
            ArbitrageType.NEGRISK_REBALANCE.value: self.settings.enable_negrisk,
            ArbitrageType.MARKET_MAKING.value: self.settings.enable_market_making,
            ArbitrageType.EXPIRY_CONVERGENCE.value: self.settings.enable_expiry_convergence,
            ArbitrageType.MOMENTUM.value: self.settings.enable_momentum,
            ArbitrageType.COPY_TRADE.value: self.settings.enable_copy_trade,
            ArbitrageType.LIQUIDITY_IMBALANCE.value: self.settings.enable_liquidity_imbalance,
            ArbitrageType.NEWS_DRIVEN.value: self.settings.enable_news_trading,
            ArbitrageType.BTC_5M_ORDERFLOW.value: self.settings.enable_btc_5m_orderflow,
        }

    def _build_strategy_registry(self) -> dict[str, StrategyRuntime]:
        defaults = self._default_strategy_enabled()
        desired = self._strategy_state_store.load(defaults)
        strategies: dict[str, StrategyRuntime] = {}

        def register(
            *,
            strategy_id: str,
            name: str,
            description: str,
            settlement_type: str,
            arb_type: ArbitrageType,
            detector: BaseDetector | None,
            available: bool = True,
            unavailable_reason: str = "",
        ) -> None:
            want_enabled = desired.get(strategy_id, defaults.get(strategy_id, False))
            enabled = bool(want_enabled and available and detector is not None)
            if want_enabled and not enabled and unavailable_reason:
                logger.warning(
                    "Strategy requested enabled but unavailable",
                    strategy=strategy_id,
                    reason=unavailable_reason,
                )

            strategies[strategy_id] = StrategyRuntime(
                id=strategy_id,
                name=name,
                description=description,
                settlement_type=settlement_type,
                arb_type=arb_type,
                detector=detector,
                enabled=enabled,
                available=available and detector is not None,
                unavailable_reason=unavailable_reason,
                initialized=False,
            )

        # Instant-settle strategies
        from src.detection.expiry import ExpiryConvergenceDetector
        from src.detection.negrisk import NegRiskDetector
        from src.detection.spread import SpreadDetector

        register(
            strategy_id=ArbitrageType.SINGLE_CONDITION.value,
            name="SingleCondition",
            description="Buys YES + NO when combined cost is below $1.",
            settlement_type="instant",
            arb_type=ArbitrageType.SINGLE_CONDITION,
            detector=SingleConditionDetector(
                min_profit_threshold=self.settings.min_profit_threshold,
                min_liquidity=self.settings.min_liquidity,
            ),
        )
        register(
            strategy_id=ArbitrageType.NEGRISK_REBALANCE.value,
            name="NegRisk",
            description="Buys complementary event outcomes below $1 total.",
            settlement_type="instant",
            arb_type=ArbitrageType.NEGRISK_REBALANCE,
            detector=NegRiskDetector(
                min_profit_threshold=self.settings.negrisk_min_profit,
                min_liquidity=self.settings.min_liquidity,
            ),
        )
        register(
            strategy_id=ArbitrageType.MARKET_MAKING.value,
            name="MarketMaking",
            description="Captures spread via paired limit quotes.",
            settlement_type="instant",
            arb_type=ArbitrageType.MARKET_MAKING,
            detector=SpreadDetector(
                min_spread=self.settings.mm_min_spread,
                order_size=self.settings.mm_order_size,
                max_position=self.settings.mm_max_position,
            ),
        )
        register(
            strategy_id=ArbitrageType.EXPIRY_CONVERGENCE.value,
            name="ExpiryConvergence",
            description="Buys near-certain outcomes near expiry at discount.",
            settlement_type="instant",
            arb_type=ArbitrageType.EXPIRY_CONVERGENCE,
            detector=ExpiryConvergenceDetector(
                max_days=self.settings.expiry_max_days,
                min_price=self.settings.expiry_min_price,
                max_price=self.settings.expiry_max_price,
                order_size=self.settings.expiry_order_size,
                min_profit_per_share=self.settings.expiry_min_profit_per_share,
                min_total_profit=self.settings.min_profit_threshold,
            ),
        )

        # Deferred-settle strategies
        from src.detection.btc_5m_orderflow import BTC5MOrderflowDetector
        from src.detection.liquidity_imbalance import LiquidityImbalanceDetector
        from src.detection.momentum import MomentumDetector

        register(
            strategy_id=ArbitrageType.MOMENTUM.value,
            name="Momentum",
            description="Trades short-horizon directional price continuation.",
            settlement_type="deferred",
            arb_type=ArbitrageType.MOMENTUM,
            detector=MomentumDetector(
                window_size=self.settings.momentum_window_size,
                price_change_threshold=self.settings.momentum_price_change_threshold,
                order_size=self.settings.momentum_order_size,
                min_volume=self.settings.momentum_min_volume,
            ),
        )

        copy_trade_available = bool(
            self.settings.copy_trade_wallets or self.settings.enable_wallet_discovery
        )
        copy_trade_reason = (
            "Copy trade requires tracked wallets or wallet discovery enabled"
            if not copy_trade_available
            else ""
        )
        copy_trade_detector: BaseDetector | None = None
        if copy_trade_available:
            from src.detection.copy_trade import CopyTradeDetector

            copy_trade_detector = CopyTradeDetector(
                size_pct=self.settings.copy_trade_size_pct,
                min_trade_size=self.settings.copy_trade_min_trade_size,
                cooldown=self.settings.copy_trade_cooldown,
            )

        register(
            strategy_id=ArbitrageType.COPY_TRADE.value,
            name="CopyTrade",
            description="Copies tracked wallet trades with configurable sizing.",
            settlement_type="deferred",
            arb_type=ArbitrageType.COPY_TRADE,
            detector=copy_trade_detector,
            available=copy_trade_available,
            unavailable_reason=copy_trade_reason,
        )

        register(
            strategy_id=ArbitrageType.LIQUIDITY_IMBALANCE.value,
            name="LiquidityImbalance",
            description="Trades based on buy/sell flow imbalance.",
            settlement_type="deferred",
            arb_type=ArbitrageType.LIQUIDITY_IMBALANCE,
            detector=LiquidityImbalanceDetector(
                window_seconds=self.settings.imbalance_window_seconds,
                threshold=self.settings.imbalance_threshold,
                min_volume=self.settings.imbalance_min_volume,
                order_size=self.settings.imbalance_order_size,
            ),
        )

        news_available = bool(self.settings.anthropic_api_key)
        news_reason = (
            "News strategy requires POLY_ANTHROPIC_API_KEY"
            if not news_available
            else ""
        )
        news_detector: BaseDetector | None = None
        if news_available:
            from src.detection.news import NewsDetector

            news_detector = NewsDetector(
                api_key=self.settings.anthropic_api_key,
                model=self.settings.news_llm_model,
                max_headlines=self.settings.news_max_headlines,
                min_confidence=self.settings.news_min_confidence,
                min_sentiment=self.settings.news_min_sentiment,
                order_size=self.settings.news_order_size,
                cooldown=self.settings.news_cooldown,
            )

        register(
            strategy_id=ArbitrageType.NEWS_DRIVEN.value,
            name="NewsDriven",
            description="Trades LLM-scored headline impact on active markets.",
            settlement_type="deferred",
            arb_type=ArbitrageType.NEWS_DRIVEN,
            detector=news_detector,
            available=news_available,
            unavailable_reason=news_reason,
        )

        register(
            strategy_id=ArbitrageType.BTC_5M_ORDERFLOW.value,
            name="BTC5MOrderflow",
            description="Trades BTC 5-minute markets from orderflow and microprice.",
            settlement_type="deferred",
            arb_type=ArbitrageType.BTC_5M_ORDERFLOW,
            detector=BTC5MOrderflowDetector(
                order_size=self.settings.btc5m_order_size,
                max_live_order_size=(
                    self.settings.live_btc5m_order_size_cap
                    if self.settings.execution_mode == ExecutionMode.LIVE
                    else None
                ),
                min_trades=self.settings.btc5m_min_trades,
                trade_window_size=self.settings.btc5m_trade_window_size,
                entry_delay_seconds=self.settings.btc5m_entry_delay_seconds,
                no_entry_before_close_seconds=self.settings.btc5m_no_entry_before_close_seconds,
                edge_threshold=self.settings.btc5m_edge_threshold,
                edge_cap=self.settings.btc5m_edge_cap,
                weight_microprice=self.settings.btc5m_weight_microprice,
                weight_imbalance=self.settings.btc5m_weight_imbalance,
                weight_return=self.settings.btc5m_weight_return,
            ),
        )

        return strategies

    def _sync_detectors(self) -> None:
        self.detectors = [
            entry.detector
            for entry in self._strategies.values()
            if entry.enabled and entry.detector is not None
        ]

    def _persist_strategy_state(self) -> None:
        self._strategy_state_store.save({
            strategy_id: entry.enabled
            for strategy_id, entry in self._strategies.items()
        })

    def _strategy_is_enabled(self, strategy_id: str) -> bool:
        entry = self._strategies.get(strategy_id)
        return bool(entry and entry.enabled)

    def is_trading_enabled(self) -> bool:
        return self._trading_enabled

    async def set_trading_enabled(self, enabled: bool) -> dict[str, Any]:
        enabled = bool(enabled)
        if self._trading_enabled == enabled:
            return {
                "changed": False,
                "trading_enabled": self._trading_enabled,
                "message": (
                    "Trading already enabled"
                    if self._trading_enabled
                    else "Trading already stopped"
                ),
            }

        self._trading_enabled = enabled
        return {
            "changed": True,
            "trading_enabled": self._trading_enabled,
            "message": "Trading started" if enabled else "Trading stopped",
        }

    def list_strategies(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for strategy_id in STRATEGY_ORDER:
            entry = self._strategies.get(strategy_id)
            if entry is None:
                continue
            open_positions = 0
            if self.position_manager is not None:
                open_positions = self.position_manager.count_open_positions_by_type(
                    entry.arb_type,
                )
            result.append({
                "id": entry.id,
                "name": entry.name,
                "description": entry.description,
                "enabled": entry.enabled,
                "available": entry.available,
                "unavailable_reason": entry.unavailable_reason,
                "settlement_type": entry.settlement_type,
                "open_positions": open_positions,
            })
        return result

    async def set_strategy_enabled(
        self,
        strategy_id: str,
        enabled: bool,
        force_close_open_positions: bool = False,
    ) -> dict[str, Any]:
        entry = self._strategies.get(strategy_id)
        if entry is None:
            return {
                "ok": False,
                "status_code": 400,
                "message": f"Unknown strategy: {strategy_id}",
            }

        if enabled and not entry.available:
            reason = entry.unavailable_reason or "Strategy is unavailable"
            return {
                "ok": False,
                "status_code": 400,
                "message": reason,
            }

        if entry.enabled == enabled:
            strategy = next(
                s for s in self.list_strategies()
                if s["id"] == strategy_id
            )
            return {
                "ok": True,
                "changed": False,
                "open_positions_closed": 0,
                "message": f"{entry.name} already {'enabled' if enabled else 'disabled'}",
                "strategy": strategy,
            }

        open_positions_closed = 0
        if (
            not enabled
            and entry.settlement_type == "deferred"
            and self.position_manager is not None
        ):
            open_positions = self.position_manager.count_open_positions_by_type(entry.arb_type)
            if open_positions > 0 and not force_close_open_positions:
                return {
                    "ok": False,
                    "status_code": 409,
                    "message": (
                        f"{entry.name} has {open_positions} open position(s). "
                        "Force close to disable."
                    ),
                    "requires_force_close": True,
                    "open_positions": open_positions,
                }

            if open_positions > 0 and force_close_open_positions:
                closed_count, _ = await self.position_manager.close_positions_by_strategy(
                    entry.arb_type,
                )
                open_positions_closed = closed_count

        entry.enabled = enabled
        self._sync_detectors()

        if self._running and enabled:
            await self._initialize_detector_if_needed(entry)

        if self._running:
            await self._reconcile_optional_services()

        self._persist_strategy_state()

        strategy = next(
            s for s in self.list_strategies()
            if s["id"] == strategy_id
        )
        return {
            "ok": True,
            "changed": True,
            "open_positions_closed": open_positions_closed,
            "message": f"{entry.name} {'enabled' if enabled else 'disabled'}",
            "strategy": strategy,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def detector(self) -> BaseDetector:
        """Backward-compat alias for the first enabled detector."""
        if not self.detectors:
            raise RuntimeError("No enabled detectors")
        return self.detectors[0]

    async def start(self) -> None:
        """Start the bot."""
        self._running = True

        logger.info(
            "Starting Polymarket bot",
            mode=self.settings.execution_mode.value,
            min_profit=self.settings.min_profit_threshold,
            strategies=[d.name for d in self.detectors],
        )

        if self.settings.execution_mode == ExecutionMode.LIVE:
            try:
                preflight = await self.executor.preflight_live()
                logger.info(
                    "Live preflight passed",
                    address=preflight.get("address", ""),
                    live_enable=self.settings.live_enable,
                )
            except Exception as exc:
                reason = f"Live preflight failed: {exc}"
                self.kill_switch.engage(reason)
                logger.error(reason)
                await self.stop()
                return

        # Fetch markets
        await self._load_markets()

        if self.market_store.market_count == 0:
            logger.error("No markets loaded. Exiting.")
            return

        logger.info(
            "Loaded markets",
            count=self.market_store.market_count,
            tokens=len(self.market_store.token_ids),
        )

        # Fetch initial order book snapshots
        await self._load_initial_orderbooks()

        # Initialize enabled stateful detectors
        await self._initialize_enabled_stateful_detectors()

        # Initialize position manager for directional strategies
        from src.execution.position_manager import PositionManager

        self.position_manager = PositionManager(
            settings=self.settings,
            market_store=self.market_store,
            pnl_tracker=self.pnl_tracker,
            metrics=self.metrics,
            risk_manager=self.risk_manager,
            event_bus=self.event_bus,
        )

        # Initialize dashboard server
        from src.api.server import DashboardServer

        self.dashboard = DashboardServer(
            self,
            host=self.settings.dashboard_host,
            port=self.settings.dashboard_port,
        )

        # Start optional services based on enabled strategy state
        await self._reconcile_optional_services()

        # Start WebSocket + detection loop + dashboard
        logger.info(
            "Subscribing to %d tokens via WebSocket",
            len(self.market_store.token_ids),
        )
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(
                    self.ws_client.connect(self.market_store.token_ids),
                    name="websocket",
                )
                tg.create_task(self._detection_loop(), name="detection")
                tg.create_task(self._status_loop(), name="status")
                tg.create_task(self.dashboard.start(), name="dashboard")
                tg.create_task(
                    self.position_manager.run(), name="position_manager",
                )
        except* KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
        except* Exception as eg:
            for exc in eg.exceptions:
                logger.exception("Task group error", exc_info=exc)
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Gracefully shut down the bot."""
        self._running = False

        await self._stop_news_service()
        await self._stop_copy_trade_services()
        await self._stop_btc5m_discovery_service()

        if self.position_manager:
            await self.position_manager.stop()
        if self.dashboard:
            await self.dashboard.stop()

        await self.ws_client.stop()
        await self.rest_client.close()
        await self.gamma_client.close()

        logger.info("Bot stopped")
        logger.info("Final metrics: %s", self.metrics.summary())
        logger.info("Final P&L: %s", self.pnl_tracker.summary())

    async def _initialize_detector_if_needed(self, entry: StrategyRuntime) -> None:
        detector = entry.detector
        if detector is None or entry.initialized:
            return
        if not detector.is_stateful:
            entry.initialized = True
            return

        await detector.initialize(
            event_bus=self.event_bus,
            market_store=self.market_store,
        )
        entry.initialized = True
        logger.info("Initialized stateful detector: %s", detector.name)

    async def _initialize_enabled_stateful_detectors(self) -> None:
        for strategy_id in STRATEGY_ORDER:
            entry = self._strategies.get(strategy_id)
            if entry is None or not entry.enabled:
                continue
            await self._initialize_detector_if_needed(entry)

    # ------------------------------------------------------------------
    # Optional service lifecycle
    # ------------------------------------------------------------------

    def _create_background_task(
        self,
        coro: Coroutine[Any, Any, None],
        *,
        name: str,
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(coro, name=name)

        def _done_callback(done_task: asyncio.Task[None]) -> None:
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.exception("Background task failed: %s", name, exc_info=exc)

        task.add_done_callback(_done_callback)
        return task

    async def _cancel_background_task(self, task: asyncio.Task[None] | None) -> None:
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Background task shutdown error")

    async def _start_copy_trade_services(self) -> None:
        from src.data.wallet_tracker import WalletTracker

        if self.wallet_tracker is None:
            self.wallet_tracker = WalletTracker(self.settings, self.event_bus)
        if self._wallet_tracker_task is None or self._wallet_tracker_task.done():
            self._wallet_tracker_task = self._create_background_task(
                self.wallet_tracker.run(),
                name="wallet_tracker",
            )

        if self.settings.enable_wallet_discovery:
            from src.data.wallet_discovery import WalletDiscovery

            if self.wallet_discovery is None:
                self.wallet_discovery = WalletDiscovery(self.settings, self.wallet_tracker)
            if self._wallet_discovery_task is None or self._wallet_discovery_task.done():
                self._wallet_discovery_task = self._create_background_task(
                    self.wallet_discovery.run(),
                    name="wallet_discovery",
                )

    async def _stop_copy_trade_services(self) -> None:
        if self.wallet_discovery is not None:
            await self.wallet_discovery.stop()
        await self._cancel_background_task(self._wallet_discovery_task)
        self._wallet_discovery_task = None
        self.wallet_discovery = None

        if self.wallet_tracker is not None:
            await self.wallet_tracker.stop()
        await self._cancel_background_task(self._wallet_tracker_task)
        self._wallet_tracker_task = None
        self.wallet_tracker = None

    async def _start_news_service(self) -> None:
        from src.data.news_fetcher import NewsFetcher

        if self.news_fetcher is None:
            self.news_fetcher = NewsFetcher(self.settings, self.event_bus, self.market_store)
        if self._news_fetcher_task is None or self._news_fetcher_task.done():
            self._news_fetcher_task = self._create_background_task(
                self.news_fetcher.run(),
                name="news_fetcher",
            )

    async def _stop_news_service(self) -> None:
        if self.news_fetcher is not None:
            await self.news_fetcher.stop()
        await self._cancel_background_task(self._news_fetcher_task)
        self._news_fetcher_task = None
        self.news_fetcher = None

    async def _start_btc5m_discovery_service(self) -> None:
        if self._btc5m_discovery_task is None or self._btc5m_discovery_task.done():
            self._btc5m_discovery_task = self._create_background_task(
                self._btc5m_discovery_loop(),
                name="btc5m_discovery",
            )

    async def _stop_btc5m_discovery_service(self) -> None:
        await self._cancel_background_task(self._btc5m_discovery_task)
        self._btc5m_discovery_task = None

    async def _reconcile_optional_services(self) -> None:
        if self._strategy_is_enabled(ArbitrageType.COPY_TRADE.value):
            await self._start_copy_trade_services()
        else:
            await self._stop_copy_trade_services()

        if self._strategy_is_enabled(ArbitrageType.NEWS_DRIVEN.value):
            await self._start_news_service()
        else:
            await self._stop_news_service()

        if self._strategy_is_enabled(ArbitrageType.BTC_5M_ORDERFLOW.value):
            await self._start_btc5m_discovery_service()
        else:
            await self._stop_btc5m_discovery_service()

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    async def _load_markets(self) -> None:
        """Fetch active markets from the Gamma API (limited set, sorted by volume)."""
        logger.info(
            "Fetching active markets from Gamma API (limit=%d)...",
            self.settings.max_markets,
        )
        try:
            raw_markets = await self.gamma_client.get_active_markets(
                max_markets=self.settings.max_markets,
            )
            self.market_store.load_markets_from_gamma(raw_markets)
        except Exception:
            logger.exception("Failed to fetch markets from Gamma API")
            raise

    async def _load_initial_orderbooks(self) -> None:
        """Fetch initial order book snapshots for all tokens via REST."""
        token_ids = self.market_store.token_ids
        total = len(token_ids)
        logger.info("Fetching initial order books for %d tokens...", total)

        batch_size = 10
        fetched = 0
        failed = 0

        for i in range(0, total, batch_size):
            batch = token_ids[i: i + batch_size]
            results = await asyncio.gather(
                *[self._fetch_orderbook(tid) for tid in batch],
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, Exception):
                    failed += 1
                else:
                    fetched += 1

            logger.info(
                "Order books: %d/%d fetched, %d failed",
                fetched, total, failed,
            )

            if i + batch_size < total:
                await asyncio.sleep(1.0)

        logger.info("Initial order books loaded: %d/%d successful", fetched, total)

    async def _fetch_orderbook(self, token_id: str) -> None:
        """Fetch a single order book and apply it to the store."""
        try:
            book = await self.rest_client.get_orderbook(token_id)
            ob = self.market_store.get_orderbook(token_id)
            if ob:
                ob.apply_snapshot({
                    "bids": [
                        {"price": str(level.price), "size": str(level.size)}
                        for level in book.bids
                    ],
                    "asks": [
                        {"price": str(level.price), "size": str(level.size)}
                        for level in book.asks
                    ],
                    "hash": book.book_hash,
                    "asset_id": token_id,
                })

                market = self.market_store.get_market_for_token(token_id)
                if market:
                    market.orderbooks[token_id] = ob.book
        except asyncio.TimeoutError:
            logger.warning("Timeout fetching orderbook for %s", token_id)
            raise
        except Exception:
            logger.warning("Failed to fetch orderbook for %s", token_id)
            raise

    # ------------------------------------------------------------------
    # Detection
    # ------------------------------------------------------------------

    async def _detection_loop(self) -> None:
        """Main detection loop: scan all markets for arbitrage opportunities."""
        await asyncio.sleep(2.0)
        logger.info("Detection loop started")

        while self._running:
            try:
                if self._trading_enabled:
                    await self._scan_all_markets()
            except Exception:
                logger.exception("Error in detection scan")

            await asyncio.sleep(self.settings.scan_interval_seconds)

    async def _scan_all_markets(self) -> None:
        """Scan all active markets with all enabled detectors."""
        if not self._trading_enabled:
            return

        markets = self.market_store.get_active_markets()
        detectors = list(self.detectors)

        for detector in detectors:
            if not self._running:
                break

            if detector.is_multi_market:
                await self._scan_multi_market(detector)
                continue

            for market in markets:
                if not self._running:
                    break
                opportunity = detector.detect(market)
                if opportunity is not None:
                    await self._process_opportunity(opportunity)

    async def _scan_multi_market(self, detector: BaseDetector) -> None:
        """Run a multi-market detector on grouped markets."""
        if not self._trading_enabled:
            return

        event_groups = self.market_store.get_negrisk_events()
        for _, event_markets in event_groups.items():
            if not self._running:
                break
            opportunities = detector.detect_multi(event_markets)
            for opportunity in opportunities:
                await self._process_opportunity(opportunity)

    async def _process_opportunity(self, opportunity: ArbitrageOpportunity) -> None:
        """Risk check and execute a detected opportunity."""
        from src.execution.position_manager import PositionManager

        if not self._trading_enabled:
            logger.debug(
                "Skipping opportunity while trading is stopped",
                opportunity_id=opportunity.id,
                strategy=opportunity.type.value,
            )
            return

        self.metrics.record_detection()

        decision = self.risk_manager.evaluate(
            opportunity,
            execution_mode=self.settings.execution_mode,
        )
        if not decision.approved:
            self.metrics.record_rejection()
            logger.debug(
                "Risk rejected: %s - %s",
                opportunity.id,
                decision.reason,
            )
            return

        opportunity.status = OpportunityStatus.RISK_APPROVED
        result = await self.executor.execute(opportunity)

        if result.success:
            if result.execution_mode == "live":
                self.risk_manager.record_live_order_success(result.total_cost)
            if self.position_manager and PositionManager.is_deferred(opportunity.type):
                self.position_manager.open_position(opportunity, result)
                self.metrics.record_execution(
                    profit=0.0,
                    cost=result.total_cost,
                    latency_ms=result.latency_ms,
                    defer_profit=True,
                )
                self.risk_manager.record_execution(
                    condition_id=opportunity.condition_id,
                    cost=result.total_cost,
                    pnl=0.0,
                )
                await self.event_bus.publish("position_opened", {
                    "opportunity": opportunity,
                    "result": result,
                })
            else:
                self.metrics.record_execution(
                    profit=result.realized_profit,
                    cost=result.total_cost,
                    latency_ms=result.latency_ms,
                )
                self.risk_manager.record_execution(
                    condition_id=opportunity.condition_id,
                    cost=result.total_cost,
                    pnl=result.realized_profit,
                )
                self.pnl_tracker.record_trade(opportunity, result)
                await self.event_bus.publish("arb_trade_executed", {
                    "opportunity": opportunity,
                    "result": result,
                })
        else:
            if result.execution_mode == "live":
                self.risk_manager.record_live_order_error(
                    result.error or "live_execution_failed"
                )
            self.metrics.record_failure()
            self.pnl_tracker.record_trade(opportunity, result)
            await self.event_bus.publish("arb_trade_executed", {
                "opportunity": opportunity,
                "result": result,
            })

    # ------------------------------------------------------------------
    # BTC 5m discovery helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _btc5m_candidate_slugs(now_epoch: int | None = None) -> list[str]:
        if now_epoch is None:
            now_epoch = int(datetime.now(timezone.utc).timestamp())
        bucket = (now_epoch // 300) * 300
        return [
            f"btc-updown-5m-{bucket}",
            f"btc-updown-5m-{bucket - 300}",
            f"btc-updown-5m-{bucket + 300}",
        ]

    @staticmethod
    def _parse_dt(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            return None

    @classmethod
    def _select_live_btc5m_market(
        cls,
        raw_markets: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        now = now or datetime.now(timezone.utc)
        live: list[tuple[datetime, dict[str, Any]]] = []
        for raw in raw_markets:
            if not raw:
                continue
            if not str(raw.get("slug", "")).startswith("btc-updown-5m-"):
                continue
            if not raw.get("active", False):
                continue
            if raw.get("closed", False):
                continue
            if not raw.get("enableOrderBook", True):
                continue
            if not raw.get("acceptingOrders", False):
                continue

            start = cls._parse_dt(raw.get("eventStartTime") or raw.get("startDate"))
            end = cls._parse_dt(raw.get("endDate"))
            if start is None or end is None:
                continue
            if not (start <= now < end):
                continue

            live.append((end, raw))

        if not live:
            return None
        live.sort(key=lambda item: item[0])
        return live[0][1]

    async def _btc5m_discovery_loop(self) -> None:
        """Discover, upsert, and subscribe to rolling BTC 5M markets."""
        logger.info(
            "BTC 5M discovery loop started (interval=%.1fs)",
            self.settings.btc5m_refresh_seconds,
        )

        while self._running and self._strategy_is_enabled(ArbitrageType.BTC_5M_ORDERFLOW.value):
            try:
                candidates: list[dict[str, Any]] = []
                for slug in self._btc5m_candidate_slugs():
                    raw = await self.gamma_client.get_market_by_slug(slug)
                    if raw is not None:
                        candidates.append(raw)

                selected = self._select_live_btc5m_market(candidates)
                if selected is not None:
                    existing = set(self.market_store.token_ids)
                    added = self.market_store.upsert_market_from_gamma(selected)
                    if added:
                        condition_id = selected.get("conditionId", "")
                        market = self.market_store.get_market(condition_id)
                        if market is not None:
                            token_ids = [token.token_id for token in market.tokens]
                            fetch_results = await asyncio.gather(
                                *[self._fetch_orderbook(token_id) for token_id in token_ids],
                                return_exceptions=True,
                            )
                            for token_id, result in zip(token_ids, fetch_results):
                                if isinstance(result, Exception):
                                    logger.debug("BTC 5M orderbook fetch failed: %s", token_id)

                            new_tokens = [token_id for token_id in token_ids if token_id not in existing]
                            if new_tokens:
                                await self.ws_client.subscribe_live(new_tokens)
                                logger.info(
                                    "BTC 5M market discovered: %s | condition=%s | subscribed_tokens=%d",
                                    selected.get("slug", ""),
                                    condition_id,
                                    len(new_tokens),
                                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error in BTC 5M discovery loop")

            await asyncio.sleep(self.settings.btc5m_refresh_seconds)

    async def _status_loop(self) -> None:
        """Periodically log bot status."""
        while self._running:
            await asyncio.sleep(60)
            if self._running:
                logger.info("Status: %s", self.metrics.summary())
                logger.info("P&L: %s", self.pnl_tracker.summary())


def setup_logging(level: str = "INFO") -> None:
    """Configure structured logging."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(level)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def main() -> None:
    """Entry point for the bot."""
    settings = Settings()
    setup_logging(settings.log_level)

    bot = PolymarketBot(settings)

    loop = asyncio.new_event_loop()

    def handle_signal(sig: int) -> None:
        logger.info("Received signal %d, shutting down...", sig)
        bot._running = False

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, handle_signal, sig)

    try:
        loop.run_until_complete(bot.start())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
