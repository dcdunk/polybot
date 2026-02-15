"""Demo mode: runs the bot with fake markets and simulated trades.

Usage:
    python -m src.demo
"""
from __future__ import annotations

import asyncio
import logging
import random
import signal
import uuid

import structlog

from config.settings import Settings
from src.api.server import DashboardServer
from src.core.enums import ArbitrageType, ExecutionMode, Side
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
from src.monitoring.metrics import BotMetrics
from src.monitoring.pnl_tracker import PnLTracker
from src.risk.kill_switch import KillSwitch
from src.risk.risk_manager import RiskManager

logger = structlog.get_logger()

# Sample market questions for the demo
DEMO_QUESTIONS = [
    "Will BTC exceed $100k by March 2026?",
    "Will the Fed cut rates in Q1 2026?",
    "Will ETH flip BTC in market cap?",
    "Will SpaceX launch Starship successfully?",
    "Will AI pass the Turing test by 2027?",
    "Will US GDP grow over 3% in 2026?",
    "Will gold hit $3000/oz?",
    "Will the S&P 500 reach 6000?",
]


def _make_demo_markets() -> list[Market]:
    """Create fake markets with order books that sometimes have arb."""
    markets = []
    for i, question in enumerate(DEMO_QUESTIONS):
        cid = f"demo_cond_{i}"
        yes_token = Token(token_id=f"demo_yes_{i}", outcome="Yes", condition_id=cid)
        no_token = Token(token_id=f"demo_no_{i}", outcome="No", condition_id=cid)

        yes_ask = round(random.uniform(0.20, 0.70), 2)
        no_ask = round(random.uniform(0.20, 0.70), 2)

        yes_book = OrderBook(
            token_id=yes_token.token_id,
            bids=[OrderBookLevel(price=yes_ask - 0.02, size=random.randint(50, 500))],
            asks=[OrderBookLevel(price=yes_ask, size=random.randint(50, 500))],
        )
        no_book = OrderBook(
            token_id=no_token.token_id,
            bids=[OrderBookLevel(price=no_ask - 0.02, size=random.randint(50, 500))],
            asks=[OrderBookLevel(price=no_ask, size=random.randint(50, 500))],
        )
        markets.append(
            Market(
                condition_id=cid,
                question=question,
                tokens=[yes_token, no_token],
                orderbooks={
                    yes_token.token_id: yes_book,
                    no_token.token_id: no_book,
                },
            )
        )
    return markets


class DemoBot:
    """A simplified bot that generates fake trades for dashboard testing."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.event_bus = EventBus()
        self.kill_switch = KillSwitch()
        self.risk_manager = RiskManager(settings, self.kill_switch)
        self.metrics = BotMetrics()
        self.pnl_tracker = PnLTracker(settings.trade_journal_path)
        self.dashboard: DashboardServer | None = None
        self._running = False
        self.markets = _make_demo_markets()

    @property
    def market_count(self) -> int:
        return len(self.markets)

    async def start(self) -> None:
        self._running = True
        logger.info("Starting demo bot", mode="PAPER", markets=len(self.markets))

        self.dashboard = DashboardServer(
            self,
            host=self.settings.dashboard_host,
            port=self.settings.dashboard_port,
        )

        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self.dashboard.start(), name="dashboard")
                tg.create_task(self._trade_loop(), name="trade_sim")
        except* KeyboardInterrupt:
            logger.info("Shutting down demo bot")
        except* Exception as eg:
            for exc in eg.exceptions:
                logger.exception("Task error", exc_info=exc)
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._running = False
        if self.dashboard:
            await self.dashboard.stop()
        logger.info("Demo bot stopped")

    async def _trade_loop(self) -> None:
        """Generate a simulated trade every few seconds."""
        await asyncio.sleep(2.0)
        logger.info("Demo trade loop started — generating simulated trades")

        while self._running:
            # Wait a random interval between trades
            await asyncio.sleep(random.uniform(2.0, 6.0))
            if not self._running:
                break

            # Pick a random market
            market = random.choice(self.markets)
            yes_token = market.tokens[0]
            no_token = market.tokens[1]

            # Randomize prices to sometimes create arb
            yes_price = round(random.uniform(0.20, 0.55), 2)
            no_price = round(random.uniform(0.20, 0.55), 2)
            combined = yes_price + no_price
            size = random.randint(20, 200)

            if combined < 1.0:
                # Arb opportunity
                profit_per_share = 1.0 - combined
                gross_profit = round(profit_per_share * size, 2)
                cost = round(combined * size, 2)

                # Add some noise — occasional failures
                success = random.random() > 0.1
                slippage = round(random.uniform(0, 0.02), 4)
                latency = round(random.uniform(10, 80), 1)

                actual_profit = round(gross_profit - slippage * size, 2) if success else 0.0

                opportunity = ArbitrageOpportunity(
                    type=ArbitrageType.SINGLE_CONDITION,
                    condition_id=market.condition_id,
                    trades=[
                        PlannedTrade(
                            token_id=yes_token.token_id,
                            condition_id=market.condition_id,
                            side=Side.BUY,
                            size=size,
                            limit_price=yes_price,
                            expected_fill_price=yes_price,
                        ),
                        PlannedTrade(
                            token_id=no_token.token_id,
                            condition_id=market.condition_id,
                            side=Side.BUY,
                            size=size,
                            limit_price=no_price,
                            expected_fill_price=no_price,
                        ),
                    ],
                    expected_profit=gross_profit,
                    expected_cost=cost,
                )

                result = ExecutionResult(
                    opportunity_id=opportunity.id,
                    success=success,
                    total_cost=cost if success else 0.0,
                    realized_profit=actual_profit,
                    slippage=slippage,
                    latency_ms=latency,
                    error="" if success else "Simulated fill failure",
                )

                self.metrics.record_detection()
                if success:
                    self.metrics.record_execution(
                        profit=actual_profit, cost=cost, latency_ms=latency
                    )
                    self.risk_manager.record_execution(
                        market.condition_id, cost=cost, pnl=actual_profit
                    )
                else:
                    self.metrics.record_failure()

                self.pnl_tracker.record_trade(opportunity, result)

                await self.event_bus.publish(
                    "arb_trade_executed",
                    {"opportunity": opportunity, "result": result},
                )

                logger.info(
                    "Simulated trade",
                    market=market.question[:40],
                    profit=actual_profit,
                    cost=cost,
                    success=success,
                )
            else:
                # No arb — just record a detection miss
                self.metrics.record_rejection()


def setup_logging(level: str = "INFO") -> None:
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
    settings = Settings()
    setup_logging(settings.log_level)

    bot = DemoBot(settings)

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
