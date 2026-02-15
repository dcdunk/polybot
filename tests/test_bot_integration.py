from __future__ import annotations

import pytest

from config.settings import Settings
from src.bot import PolymarketBot
from src.core.enums import ExecutionMode
from src.core.events import EventBus
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.data.market_store import MarketStore
from src.detection.single_condition import SingleConditionDetector
from src.execution.executor import Executor
from src.risk.kill_switch import KillSwitch
from src.risk.risk_manager import RiskManager


class TestIntegrationPipeline:
    """Integration tests for the detection -> risk -> execution pipeline."""

    def setup_method(self):
        self.settings = Settings(
            execution_mode=ExecutionMode.PAPER,
            min_profit_threshold=0.05,
            max_position_per_market=5000.0,
            max_total_exposure=50000.0,
            daily_loss_limit=1000.0,
            min_liquidity=10.0,
        )
        self.event_bus = EventBus()
        self.market_store = MarketStore(self.event_bus)
        self.detector = SingleConditionDetector(
            min_profit_threshold=self.settings.min_profit_threshold,
            min_liquidity=self.settings.min_liquidity,
        )
        self.kill_switch = KillSwitch()
        self.risk_manager = RiskManager(self.settings, self.kill_switch)
        self.executor = Executor(self.settings, self.market_store)

    def _create_market_with_arb(self) -> Market:
        """Create a market with arbitrage and register it in the store."""
        yes_token = Token(token_id="yes_1", outcome="Yes", condition_id="cond_1")
        no_token = Token(token_id="no_1", outcome="No", condition_id="cond_1")

        yes_book = OrderBook(
            token_id="yes_1",
            bids=[OrderBookLevel(price=0.28, size=500)],
            asks=[OrderBookLevel(price=0.30, size=500)],
        )
        no_book = OrderBook(
            token_id="no_1",
            bids=[OrderBookLevel(price=0.28, size=500)],
            asks=[OrderBookLevel(price=0.30, size=500)],
        )

        market = Market(
            condition_id="cond_1",
            question="Will it rain?",
            tokens=[yes_token, no_token],
            orderbooks={"yes_1": yes_book, "no_1": no_book},
        )
        self.market_store.add_market(market)

        # Also set the orderbook in the local store so executor can find it
        ob_yes = self.market_store.get_orderbook("yes_1")
        ob_yes.apply_snapshot({
            "bids": [{"price": "0.28", "size": "500"}],
            "asks": [{"price": "0.30", "size": "500"}],
        })
        ob_no = self.market_store.get_orderbook("no_1")
        ob_no.apply_snapshot({
            "bids": [{"price": "0.28", "size": "500"}],
            "asks": [{"price": "0.30", "size": "500"}],
        })

        return market

    def test_full_pipeline_detects_and_paper_executes(self):
        market = self._create_market_with_arb()

        # Detect
        opp = self.detector.detect(market)
        assert opp is not None
        assert opp.expected_profit == pytest.approx(200.0)

        # Risk check
        decision = self.risk_manager.evaluate(opp)
        assert decision.approved

    @pytest.mark.asyncio
    async def test_paper_execution(self):
        market = self._create_market_with_arb()

        opp = self.detector.detect(market)
        assert opp is not None

        decision = self.risk_manager.evaluate(opp)
        assert decision.approved

        result = await self.executor.execute(opp)
        assert result.success
        assert result.realized_profit == pytest.approx(200.0)
        assert result.total_cost == pytest.approx(300.0)

    def test_pipeline_no_arb_no_detection(self):
        yes_token = Token(token_id="yes_1", outcome="Yes", condition_id="cond_1")
        no_token = Token(token_id="no_1", outcome="No", condition_id="cond_1")

        market = Market(
            condition_id="cond_1",
            question="No arb market",
            tokens=[yes_token, no_token],
            orderbooks={
                "yes_1": OrderBook(
                    token_id="yes_1",
                    bids=[OrderBookLevel(price=0.45, size=100)],
                    asks=[OrderBookLevel(price=0.55, size=100)],
                ),
                "no_1": OrderBook(
                    token_id="no_1",
                    bids=[OrderBookLevel(price=0.45, size=100)],
                    asks=[OrderBookLevel(price=0.50, size=100)],
                ),
            },
        )

        opp = self.detector.detect(market)
        assert opp is None

    def test_kill_switch_blocks_execution(self):
        market = self._create_market_with_arb()
        self.kill_switch.engage("test")

        opp = self.detector.detect(market)
        assert opp is not None

        decision = self.risk_manager.evaluate(opp)
        assert not decision.approved


class TestEventBusIntegration:
    @pytest.mark.asyncio
    async def test_orderbook_update_via_event_bus(self):
        event_bus = EventBus()
        store = MarketStore(event_bus)

        # Add a market
        yes_token = Token(token_id="yes_1", outcome="Yes", condition_id="cond_1")
        no_token = Token(token_id="no_1", outcome="No", condition_id="cond_1")
        market = Market(
            condition_id="cond_1",
            question="Test",
            tokens=[yes_token, no_token],
        )
        store.add_market(market)

        # Publish a book snapshot via event bus
        await event_bus.publish("orderbook_snapshot", {
            "asset_id": "yes_1",
            "bids": [{"price": "0.45", "size": "100"}],
            "asks": [{"price": "0.55", "size": "200"}],
        })

        # Verify the orderbook was updated
        ob = store.get_orderbook("yes_1")
        assert ob.book.best_bid == 0.45
        assert ob.book.best_ask == 0.55


class TestMarketStoreLoading:
    def test_load_markets_from_api(self):
        event_bus = EventBus()
        store = MarketStore(event_bus)

        raw_markets = [
            {
                "condition_id": "cond_1",
                "question": "Will it rain?",
                "tokens": [
                    {"token_id": "yes_1", "outcome": "Yes"},
                    {"token_id": "no_1", "outcome": "No"},
                ],
                "active": True,
                "neg_risk_enabled": False,
            },
            {
                "condition_id": "cond_2",
                "question": "Will it snow?",
                "tokens": [
                    {"token_id": "yes_2", "outcome": "Yes"},
                    {"token_id": "no_2", "outcome": "No"},
                ],
                "active": True,
            },
            {
                # Non-binary market (should be skipped)
                "condition_id": "cond_3",
                "question": "Who wins?",
                "tokens": [
                    {"token_id": "a", "outcome": "A"},
                    {"token_id": "b", "outcome": "B"},
                    {"token_id": "c", "outcome": "C"},
                ],
            },
        ]

        loaded = store.load_markets_from_api(raw_markets)
        assert loaded == 2  # Only binary markets
        assert store.market_count == 2
        assert len(store.token_ids) == 4  # 2 tokens per binary market


class TestDetectorWiring:
    def test_btc5m_detector_enabled(self):
        settings = Settings(
            enable_single_condition=False,
            enable_negrisk=False,
            enable_market_making=False,
            enable_momentum=False,
            enable_copy_trade=False,
            enable_liquidity_imbalance=False,
            enable_news_trading=False,
            enable_expiry_convergence=False,
            enable_btc_5m_orderflow=True,
        )
        bot = PolymarketBot(settings)

        names = [det.name for det in bot.detectors]
        assert "BTC5MOrderflow" in names
