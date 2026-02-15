from __future__ import annotations

import pytest

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, Side
from src.core.events import EventBus
from src.core.models import ArbitrageOpportunity, PlannedTrade
from src.data.market_store import MarketStore
from src.execution.executor import Executor
from src.execution.live_client import LiveOrderResult


class _FakeLiveClient:
    def __init__(
        self,
        *,
        submit_result: LiveOrderResult | None = None,
        order_result: LiveOrderResult | None = None,
    ) -> None:
        self.submit_result = submit_result or LiveOrderResult(
            accepted=True,
            order_id="ord_1",
            status="filled",
            fill_price=0.50,
            fill_size=5.0,
        )
        self.order_result = order_result or self.submit_result
        self.submit_calls: list[tuple[str, Side, float, float]] = []

    async def preflight(self) -> dict[str, str]:
        return {"address": "0xabc"}

    async def place_limit_order_fok(
        self,
        *,
        token_id: str,
        side: Side,
        size: float,
        limit_price: float,
    ) -> LiveOrderResult:
        self.submit_calls.append((token_id, side, size, limit_price))
        return self.submit_result

    async def get_order(self, order_id: str) -> LiveOrderResult:
        _ = order_id
        return self.order_result


def _make_btc5m_opportunity(
    *,
    strategy: ArbitrageType = ArbitrageType.BTC_5M_ORDERFLOW,
    size: float = 5.0,
    limit_price: float = 0.50,
    expected_fill_price: float = 0.50,
) -> ArbitrageOpportunity:
    return ArbitrageOpportunity(
        type=strategy,
        condition_id="cond_live",
        trades=[
            PlannedTrade(
                token_id="tok_up",
                condition_id="cond_live",
                side=Side.BUY,
                size=size,
                limit_price=limit_price,
                expected_fill_price=expected_fill_price,
            )
        ],
        expected_profit=0.2,
        expected_cost=size * expected_fill_price,
    )


def test_btc5m_payout_uses_directional_branch():
    settings = Settings(execution_mode=ExecutionMode.PAPER)
    executor = Executor(settings, MarketStore(EventBus()))

    opp = ArbitrageOpportunity(
        type=ArbitrageType.BTC_5M_ORDERFLOW,
        condition_id="cond_1",
        trades=[
            PlannedTrade(
                token_id="tok_up",
                condition_id="cond_1",
                side=Side.BUY,
                size=50.0,
                limit_price=0.5,
                expected_fill_price=0.5,
            )
        ],
        expected_profit=3.0,
        expected_cost=25.0,
    )

    payout = executor._calculate_payout(
        opp,
        total_cost=25.0,
        total_revenue=0.0,
    )
    assert payout == 28.0


@pytest.mark.asyncio
async def test_live_mode_rejects_non_allowlisted_strategy():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="momentum",
    )
    fake_live = _FakeLiveClient()
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity()

    result = await executor.execute(opp)

    assert result.success is False
    assert "not enabled for live execution" in result.error
    assert fake_live.submit_calls == []


@pytest.mark.asyncio
async def test_live_mode_submits_protected_fok_order():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="btc_5m_orderflow",
        live_price_protection_bps=25,
        live_max_notional_per_order=100.0,
    )
    fake_live = _FakeLiveClient()
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity(size=5.0, limit_price=0.50)

    result = await executor.execute(opp)

    assert result.success is True
    assert len(fake_live.submit_calls) == 1
    token_id, side, size, protected_limit = fake_live.submit_calls[0]
    assert token_id == "tok_up"
    assert side == Side.BUY
    assert size == 5.0
    assert protected_limit == pytest.approx(0.50125)


@pytest.mark.asyncio
async def test_live_mode_returns_failure_when_order_rejected():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="btc_5m_orderflow",
        live_max_notional_per_order=100.0,
    )
    fake_live = _FakeLiveClient(
        submit_result=LiveOrderResult(
            accepted=False,
            order_id="ord_reject",
            status="rejected",
            message="rejected",
        ),
    )
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity()

    result = await executor.execute(opp)

    assert result.success is False
    assert result.order_id == "ord_reject"
    assert "rejected" in result.error


@pytest.mark.asyncio
async def test_live_mode_reconciles_fill_when_submit_has_no_fill_data():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="btc_5m_orderflow",
        live_order_reconcile_timeout_seconds=1.0,
        live_max_notional_per_order=100.0,
    )
    fake_live = _FakeLiveClient(
        submit_result=LiveOrderResult(
            accepted=True,
            order_id="ord_partial",
            status="accepted",
            fill_price=None,
            fill_size=None,
        ),
        order_result=LiveOrderResult(
            accepted=True,
            order_id="ord_partial",
            status="filled",
            fill_price=0.49,
            fill_size=5.0,
        ),
    )
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity(size=5.0, expected_fill_price=0.50)

    result = await executor.execute(opp)

    assert result.success is True
    assert result.total_cost == pytest.approx(2.45)
    assert result.fill_price == pytest.approx(0.49)
    assert result.fill_size == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_live_mode_fails_when_notional_exceeds_cap():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="btc_5m_orderflow",
        live_max_notional_per_order=2.0,
    )
    fake_live = _FakeLiveClient()
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity(size=5.0, limit_price=0.50)

    result = await executor.execute(opp)

    assert result.success is False
    assert "per-order cap" in result.error
    assert fake_live.submit_calls == []


@pytest.mark.asyncio
async def test_live_mode_fails_on_slippage_breach():
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        live_enable=True,
        live_enabled_strategies="btc_5m_orderflow",
        max_slippage_bps=50,
        live_max_notional_per_order=100.0,
    )
    fake_live = _FakeLiveClient(
        submit_result=LiveOrderResult(
            accepted=True,
            order_id="ord_slip",
            status="filled",
            fill_price=0.60,
            fill_size=5.0,
        ),
    )
    executor = Executor(settings, MarketStore(EventBus()), live_client=fake_live)
    opp = _make_btc5m_opportunity(size=5.0, expected_fill_price=0.50)

    result = await executor.execute(opp)

    assert result.success is False
    assert "slippage guard" in result.error
