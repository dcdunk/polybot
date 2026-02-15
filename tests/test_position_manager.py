"""Tests for the PositionManager — position lifecycle, mark-to-market, and exit conditions."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, PositionStatus, Side
from src.core.events import EventBus
from src.core.models import (
    ArbitrageOpportunity,
    ExecutionResult,
    Market,
    OrderBook,
    OrderBookLevel,
    PlannedTrade,
    Token,
)
from src.data.market_store import MarketStore
from src.execution.position_manager import Position, PositionManager
from src.monitoring.metrics import BotMetrics
from src.monitoring.pnl_tracker import PnLTracker
from src.risk.kill_switch import KillSwitch
from src.risk.risk_manager import RiskManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings():
    return Settings(
        execution_mode=ExecutionMode.PAPER,
        position_hold_seconds=300.0,
        position_take_profit_pct=0.05,
        position_stop_loss_pct=0.03,
        position_mtm_interval=5.0,
    )


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def market_store(event_bus):
    return MarketStore(event_bus)


@pytest.fixture
def pnl_tracker(tmp_path):
    return PnLTracker(journal_dir=str(tmp_path / "trades"))


@pytest.fixture
def metrics():
    return BotMetrics()


@pytest.fixture
def risk_manager(settings):
    return RiskManager(settings, KillSwitch())


@pytest.fixture
def pm(settings, market_store, pnl_tracker, metrics, risk_manager, event_bus):
    """A fully-wired PositionManager for testing."""
    return PositionManager(
        settings=settings,
        market_store=market_store,
        pnl_tracker=pnl_tracker,
        metrics=metrics,
        risk_manager=risk_manager,
        event_bus=event_bus,
    )


def _make_opportunity(
    arb_type: ArbitrageType = ArbitrageType.MOMENTUM,
    opp_id: str = "opp_1",
    condition_id: str = "cond_1",
    token_id: str = "token_yes",
    side: Side = Side.BUY,
    size: float = 100.0,
    expected_profit: float = 5.0,
    expected_cost: float = 50.0,
) -> ArbitrageOpportunity:
    return ArbitrageOpportunity(
        id=opp_id,
        type=arb_type,
        condition_id=condition_id,
        trades=[
            PlannedTrade(
                token_id=token_id,
                condition_id=condition_id,
                side=side,
                size=size,
                limit_price=0.50,
                expected_fill_price=0.50,
            ),
        ],
        expected_profit=expected_profit,
        expected_cost=expected_cost,
    )


def _make_result(
    opp_id: str = "opp_1",
    total_cost: float = 50.0,
) -> ExecutionResult:
    return ExecutionResult(
        opportunity_id=opp_id,
        success=True,
        total_cost=total_cost,
        total_payout=55.0,
        realized_profit=5.0,
    )


def _setup_orderbook(market_store: MarketStore, token_id: str, bid: float, ask: float) -> None:
    """Register a market with the given token and set up an order book."""
    cond_id = "cond_1"
    yes_token = Token(token_id=token_id, outcome="Yes", condition_id=cond_id)
    no_token = Token(token_id="token_no", outcome="No", condition_id=cond_id)
    market = Market(
        condition_id=cond_id,
        question="Test market",
        tokens=[yes_token, no_token],
        orderbooks={
            token_id: OrderBook(
                token_id=token_id,
                bids=[OrderBookLevel(price=bid, size=500)],
                asks=[OrderBookLevel(price=ask, size=500)],
            ),
        },
    )
    market_store.add_market(market)
    # Apply snapshot to local order book so `.get_orderbook()` returns it
    ob = market_store.get_orderbook(token_id)
    ob.apply_snapshot({
        "bids": [{"price": str(bid), "size": "500"}],
        "asks": [{"price": str(ask), "size": "500"}],
    })


# ===========================================================================
# is_deferred classification
# ===========================================================================


class TestIsDeferred:
    """Test strategy classification — deferred vs instant-settle."""

    def test_momentum_is_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.MOMENTUM) is True

    def test_copy_trade_is_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.COPY_TRADE) is True

    def test_liquidity_imbalance_is_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.LIQUIDITY_IMBALANCE) is True

    def test_news_driven_is_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.NEWS_DRIVEN) is True

    def test_btc_5m_orderflow_is_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.BTC_5M_ORDERFLOW) is True

    def test_single_condition_not_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.SINGLE_CONDITION) is False

    def test_negrisk_not_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.NEGRISK_REBALANCE) is False

    def test_market_making_not_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.MARKET_MAKING) is False

    def test_expiry_convergence_not_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.EXPIRY_CONVERGENCE) is False

    def test_combinatorial_not_deferred(self):
        assert PositionManager.is_deferred(ArbitrageType.COMBINATORIAL) is False


# ===========================================================================
# Position lifecycle
# ===========================================================================


class TestOpenPosition:
    """Tests for opening positions."""

    def test_open_position_creates_entry(self, pm):
        opp = _make_opportunity()
        result = _make_result()

        pos = pm.open_position(opp, result)

        assert pos.id == "opp_1"
        assert pos.type == ArbitrageType.MOMENTUM
        assert pos.condition_id == "cond_1"
        assert pos.token_id == "token_yes"
        assert pos.side == Side.BUY
        assert pos.size == 100.0
        assert pos.entry_price == pytest.approx(0.50)
        assert pos.entry_cost == pytest.approx(50.0)
        assert pos.status == PositionStatus.OPEN
        assert pos.unrealized_pnl == 0.0

    def test_open_position_appears_in_open_list(self, pm):
        opp = _make_opportunity()
        result = _make_result()

        pm.open_position(opp, result)

        assert pm.open_position_count == 1
        assert pm.open_positions[0].id == "opp_1"

    def test_open_multiple_positions(self, pm):
        for i in range(3):
            opp = _make_opportunity(opp_id=f"opp_{i}")
            result = _make_result(opp_id=f"opp_{i}")
            pm.open_position(opp, result)

        assert pm.open_position_count == 3


# ===========================================================================
# Mark-to-market
# ===========================================================================


class TestMarkToMarket:
    """Tests for mark-to-market pricing and P&L updates."""

    def test_mtm_updates_current_price(self, pm, market_store):
        # Small move: mid=0.51, pnl_pct=2% — stays within TP/SL thresholds
        _setup_orderbook(market_store, "token_yes", bid=0.505, ask=0.515)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        pos = pm.open_positions[0]
        assert pos.current_price == pytest.approx(0.51)  # midpoint

    def test_mtm_buy_profit(self, pm, market_store):
        """Price goes up slightly after BUY → small positive P&L (stays open)."""
        # mid=0.51, pnl = (0.51-0.50)*100 = 1.0, pct = 1.0/50 = 2% < 5% TP
        _setup_orderbook(market_store, "token_yes", bid=0.505, ask=0.515)
        opp = _make_opportunity(side=Side.BUY)
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        pos = pm.open_positions[0]
        assert pos.unrealized_pnl == pytest.approx(1.0)

    def test_mtm_buy_loss(self, pm, market_store):
        """Price goes down slightly after BUY → small negative P&L (stays open)."""
        # mid=0.495, pnl = (0.495-0.50)*100 = -0.5, pct = -0.5/50 = -1% > -3% SL
        _setup_orderbook(market_store, "token_yes", bid=0.49, ask=0.50)
        opp = _make_opportunity(side=Side.BUY)
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        pos = pm.open_positions[0]
        assert pos.unrealized_pnl == pytest.approx(-0.5)

    def test_mtm_sell_profit(self, pm, market_store):
        """Price goes down slightly after SELL → small positive P&L (stays open)."""
        # mid=0.495, pnl = (0.50-0.495)*100 = 0.5, pct = 0.5/50 = 1% < 5% TP
        _setup_orderbook(market_store, "token_yes", bid=0.49, ask=0.50)
        opp = _make_opportunity(side=Side.SELL)
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        pos = pm.open_positions[0]
        assert pos.unrealized_pnl == pytest.approx(0.5)

    def test_mtm_sell_loss(self, pm, market_store):
        """Price goes up slightly after SELL → small negative P&L (stays open)."""
        # mid=0.51, pnl = (0.50-0.51)*100 = -1.0, pct = -1.0/50 = -2% > -3% SL
        _setup_orderbook(market_store, "token_yes", bid=0.505, ask=0.515)
        opp = _make_opportunity(side=Side.SELL)
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        pos = pm.open_positions[0]
        assert pos.unrealized_pnl == pytest.approx(-1.0)

    def test_mtm_no_orderbook_skips(self, pm):
        """Position without order book in store is skipped (no crash)."""
        opp = _make_opportunity(token_id="nonexistent_token")
        result = _make_result()
        pm.open_position(opp, result)

        # Should not raise
        closed = pm._mark_to_market()
        assert closed == []
        assert pm.open_positions[0].current_price == pytest.approx(0.50)  # unchanged

    def test_mtm_no_midpoint_skips(self, pm, market_store):
        """Order book with no bids/asks → midpoint is None → skip."""
        # Set up an empty order book
        cond_id = "cond_1"
        yes_token = Token(token_id="token_yes", outcome="Yes", condition_id=cond_id)
        no_token = Token(token_id="token_no", outcome="No", condition_id=cond_id)
        market = Market(
            condition_id=cond_id,
            question="Test",
            tokens=[yes_token, no_token],
        )
        market_store.add_market(market)
        # Don't apply any snapshot — orderbook will be empty

        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        closed = pm._mark_to_market()
        assert closed == []

    def test_total_unrealized_pnl(self, pm, market_store):
        """total_unrealized_pnl sums across all open positions."""
        # Small move: mid=0.51, pnl = 1.0 per position, pct=2% → stays open
        _setup_orderbook(market_store, "token_yes", bid=0.505, ask=0.515)

        for i in range(3):
            opp = _make_opportunity(opp_id=f"opp_{i}")
            result = _make_result(opp_id=f"opp_{i}")
            pm.open_position(opp, result)

        pm._mark_to_market()

        # Each position: (0.51 - 0.50) * 100 = 1.0, total = 3.0
        assert pm.total_unrealized_pnl == pytest.approx(3.0)


# ===========================================================================
# Exit conditions
# ===========================================================================


class TestExitConditions:
    """Tests for take-profit, stop-loss, and time expiry."""

    def test_take_profit_closes(self, pm, market_store, settings):
        """Position with pnl_pct >= 5% closes as CLOSED_TP."""
        _setup_orderbook(market_store, "token_yes", bid=0.54, ask=0.56)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        # midpoint = 0.55, pnl = (0.55-0.50)*100 = 5.0, pct = 5.0/50.0 = 0.10 >= 0.05
        closed = pm._mark_to_market()

        assert len(closed) == 1
        assert closed[0].status == PositionStatus.CLOSED_TP
        assert closed[0].realized_pnl == pytest.approx(5.0)
        assert pm.open_position_count == 0

    def test_stop_loss_closes(self, pm, market_store, settings):
        """Position with pnl_pct <= -3% closes as CLOSED_SL."""
        # entry = 0.50, midpoint needs to give >= 3% loss
        # pnl_pct = (mid - 0.50) * 100 / 50.0 >= -0.03
        # (mid - 0.50) * 2 <= -0.03 → mid <= 0.485
        _setup_orderbook(market_store, "token_yes", bid=0.47, ask=0.49)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        # midpoint = 0.48, pnl = (0.48-0.50)*100 = -2.0, pct = -2.0/50.0 = -0.04 <= -0.03
        closed = pm._mark_to_market()

        assert len(closed) == 1
        assert closed[0].status == PositionStatus.CLOSED_SL
        assert closed[0].realized_pnl == pytest.approx(-2.0)

    def test_time_expiry_closes(self, pm, market_store, settings):
        """Position held longer than hold_seconds closes as CLOSED_TIME."""
        _setup_orderbook(market_store, "token_yes", bid=0.50, ask=0.52)
        opp = _make_opportunity()
        result = _make_result()
        pos = pm.open_position(opp, result)

        # Backdate opened_at to exceed hold time
        pos.opened_at = datetime.now(timezone.utc) - timedelta(seconds=301)

        closed = pm._mark_to_market()

        assert len(closed) == 1
        assert closed[0].status == PositionStatus.CLOSED_TIME

    def test_no_exit_within_thresholds(self, pm, market_store, settings):
        """Position within TP/SL/time thresholds stays open."""
        # midpoint = 0.505, pnl = 0.5, pct = 1% — within bounds
        _setup_orderbook(market_store, "token_yes", bid=0.50, ask=0.51)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        closed = pm._mark_to_market()

        assert len(closed) == 0
        assert pm.open_position_count == 1

    def test_close_records_pnl(self, pm, market_store, pnl_tracker):
        """Closing a position updates the PnL tracker."""
        _setup_orderbook(market_store, "token_yes", bid=0.54, ask=0.56)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        assert pnl_tracker.trade_count == 1
        assert pnl_tracker.winning_trades == 1
        assert pnl_tracker.total_profit == pytest.approx(5.0)

    def test_close_updates_metrics(self, pm, market_store, metrics):
        """Closing a position updates bot metrics."""
        _setup_orderbook(market_store, "token_yes", bid=0.54, ask=0.56)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        # record_position_close should add realized P&L
        assert metrics.total_profit == pytest.approx(5.0)
        assert len(metrics._profits) == 1

    def test_close_updates_risk_manager(self, pm, market_store, risk_manager):
        """Closing a position updates the risk manager's daily P&L."""
        _setup_orderbook(market_store, "token_yes", bid=0.54, ask=0.56)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        assert risk_manager.daily_pnl == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_close_publishes_event(self, pm, market_store, event_bus):
        """Closing a position publishes a 'position_closed' event."""
        _setup_orderbook(market_store, "token_yes", bid=0.54, ask=0.56)

        received_events: list = []

        async def handler(data):
            received_events.append(data)

        event_bus.subscribe("position_closed", handler)

        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        # Simulate one MTM cycle via the run method's logic
        newly_closed = pm._mark_to_market()
        for pos in newly_closed:
            await event_bus.publish("position_closed", {"position": pos})

        assert len(received_events) == 1
        assert received_events[0]["position"].status == PositionStatus.CLOSED_TP

    @pytest.mark.asyncio
    async def test_stop_closes_all(self, pm, market_store, event_bus):
        """stop() closes all remaining open positions as CLOSED_MANUAL."""
        _setup_orderbook(market_store, "token_yes", bid=0.50, ask=0.52)

        for i in range(3):
            opp = _make_opportunity(opp_id=f"opp_{i}")
            result = _make_result(opp_id=f"opp_{i}")
            pm.open_position(opp, result)

        assert pm.open_position_count == 3

        await pm.stop()

        assert pm.open_position_count == 0
        # All should be CLOSED_MANUAL
        for pos in pm._positions.values():
            assert pos.status == PositionStatus.CLOSED_MANUAL

    def test_stop_loss_records_losing_trade(self, pm, market_store, pnl_tracker):
        """A stop-loss close is recorded as a losing trade."""
        _setup_orderbook(market_store, "token_yes", bid=0.47, ask=0.49)
        opp = _make_opportunity()
        result = _make_result()
        pm.open_position(opp, result)

        pm._mark_to_market()

        assert pnl_tracker.losing_trades == 1
        assert pnl_tracker.winning_trades == 0
        assert pnl_tracker.total_profit == pytest.approx(-2.0)


class TestStrategySpecificClose:
    def test_count_open_positions_by_type(self, pm, market_store):
        _setup_orderbook(market_store, "token_yes", bid=0.50, ask=0.52)
        pm.open_position(_make_opportunity(arb_type=ArbitrageType.MOMENTUM), _make_result())
        pm.open_position(_make_opportunity(arb_type=ArbitrageType.COPY_TRADE, opp_id="opp_2"), _make_result("opp_2"))
        pm.open_position(_make_opportunity(arb_type=ArbitrageType.MOMENTUM, opp_id="opp_3"), _make_result("opp_3"))

        assert pm.count_open_positions_by_type(ArbitrageType.MOMENTUM) == 2
        assert pm.count_open_positions_by_type(ArbitrageType.COPY_TRADE) == 1

    @pytest.mark.asyncio
    async def test_close_positions_by_strategy_closes_matching_only(self, pm, market_store):
        _setup_orderbook(market_store, "token_yes", bid=0.51, ask=0.53)

        pm.open_position(_make_opportunity(arb_type=ArbitrageType.MOMENTUM), _make_result())
        pm.open_position(
            _make_opportunity(
                arb_type=ArbitrageType.COPY_TRADE,
                opp_id="opp_2",
            ),
            _make_result("opp_2"),
        )

        closed_count, _ = await pm.close_positions_by_strategy(ArbitrageType.MOMENTUM)

        assert closed_count == 1
        assert pm.count_open_positions_by_type(ArbitrageType.MOMENTUM) == 0
        assert pm.count_open_positions_by_type(ArbitrageType.COPY_TRADE) == 1
