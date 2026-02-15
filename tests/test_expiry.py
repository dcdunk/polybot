"""Tests for the Expiry Convergence detector."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.detection.expiry import ExpiryConvergenceDetector


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_market(
    yes_asks: list[tuple[float, float]] | None = None,
    no_asks: list[tuple[float, float]] | None = None,
    days_until_expiry: float = 1.0,
    end_date: datetime | None = ...,  # type: ignore[assignment]  # sentinel
    condition_id: str = "cond_exp",
    question: str = "Will X happen by Friday?",
) -> Market:
    """Build a Market with configurable end_date and order books."""
    yes_token = Token(token_id="t_yes", outcome="Yes", condition_id=condition_id)
    no_token = Token(token_id="t_no", outcome="No", condition_id=condition_id)

    orderbooks: dict[str, OrderBook] = {}

    if yes_asks is not None:
        orderbooks["t_yes"] = OrderBook(
            token_id="t_yes",
            asks=[OrderBookLevel(price=p, size=s) for p, s in yes_asks],
        )

    if no_asks is not None:
        orderbooks["t_no"] = OrderBook(
            token_id="t_no",
            asks=[OrderBookLevel(price=p, size=s) for p, s in no_asks],
        )

    # Use the sentinel to decide between computed vs explicit end_date
    if end_date is ...:
        resolved_end = datetime.now(timezone.utc) + timedelta(days=days_until_expiry)
    else:
        resolved_end = end_date

    return Market(
        condition_id=condition_id,
        question=question,
        tokens=[yes_token, no_token],
        orderbooks=orderbooks,
        end_date=resolved_end,
    )


# ---------------------------------------------------------------------------
# Test suite
# ---------------------------------------------------------------------------

class TestExpiryConvergenceDetector:
    """Tests for ExpiryConvergenceDetector."""

    def setup_method(self) -> None:
        self.detector = ExpiryConvergenceDetector(
            max_days=3.0,
            min_price=0.90,
            max_price=0.99,
            order_size=100.0,
            min_profit_per_share=0.01,
            min_total_profit=0.05,
        )

    # -- Properties --------------------------------------------------------

    def test_name(self) -> None:
        assert self.detector.name == "ExpiryConvergence"

    def test_not_stateful(self) -> None:
        assert self.detector.is_stateful is False

    def test_not_multi_market(self) -> None:
        assert self.detector.is_multi_market is False

    # -- YES-side detection ------------------------------------------------

    def test_detects_yes_near_certain(self) -> None:
        """YES at $0.93 with 1 day to expiry → BUY YES, $7.00 profit."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.type == ArbitrageType.EXPIRY_CONVERGENCE
        assert opp.condition_id == "cond_exp"
        assert len(opp.trades) == 1

        trade = opp.trades[0]
        assert trade.side == Side.BUY
        assert trade.token_id == "t_yes"
        assert trade.size == 100.0
        assert opp.expected_profit == pytest.approx(7.0)   # 100 * (1 - 0.93)
        assert opp.expected_cost == pytest.approx(93.0)     # 100 * 0.93

    def test_yes_at_boundary_min_price(self) -> None:
        """YES at exactly min_price ($0.90) should be detected."""
        market = _make_market(yes_asks=[(0.90, 200)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.expected_profit == pytest.approx(10.0)  # 100 * 0.10

    def test_yes_at_boundary_max_price(self) -> None:
        """YES at exactly max_price ($0.99) should be detected."""
        market = _make_market(yes_asks=[(0.99, 200)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.expected_profit == pytest.approx(1.0)   # 100 * 0.01

    # -- NO-side detection -------------------------------------------------

    def test_detects_no_near_certain(self) -> None:
        """YES too cheap → check NO at $0.93 → BUY NO."""
        market = _make_market(
            yes_asks=[(0.05, 200)],  # YES cheap = NO near-certain
            no_asks=[(0.93, 200)],
            days_until_expiry=1.0,
        )
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].token_id == "t_no"
        assert opp.trades[0].side == Side.BUY
        assert opp.expected_profit == pytest.approx(7.0)

    def test_yes_checked_before_no(self) -> None:
        """If both YES and NO qualify, YES wins (checked first)."""
        market = _make_market(
            yes_asks=[(0.93, 200)],
            no_asks=[(0.93, 200)],
            days_until_expiry=1.0,
        )
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].token_id == "t_yes"

    # -- Gate: no end_date -------------------------------------------------

    def test_no_end_date_returns_none(self) -> None:
        """Markets without end_date should be skipped."""
        market = _make_market(yes_asks=[(0.93, 200)], end_date=None)
        assert self.detector.detect(market) is None

    # -- Gate: time window -------------------------------------------------

    def test_too_far_from_expiry_returns_none(self) -> None:
        """10 days out exceeds max_days=3 → skip."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=10.0)
        assert self.detector.detect(market) is None

    def test_already_expired_returns_none(self) -> None:
        """Market past its end_date → skip."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=-1.0)
        assert self.detector.detect(market) is None

    def test_exactly_at_max_days(self) -> None:
        """Market exactly at the max_days boundary should still be considered."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=3.0)
        opp = self.detector.detect(market)
        assert opp is not None

    def test_just_over_max_days_returns_none(self) -> None:
        """Market just past the max_days boundary should be skipped."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=3.01)
        assert self.detector.detect(market) is None

    # -- Gate: price thresholds --------------------------------------------

    def test_price_below_min_returns_none(self) -> None:
        """YES at $0.85 is below min_price=0.90 → not near-certain enough."""
        market = _make_market(yes_asks=[(0.85, 200)], days_until_expiry=1.0)
        assert self.detector.detect(market) is None

    def test_price_above_max_returns_none(self) -> None:
        """YES at $0.995 exceeds max_price=0.99 → not enough margin."""
        market = _make_market(yes_asks=[(0.995, 200)], days_until_expiry=1.0)
        assert self.detector.detect(market) is None

    # -- Gate: profit thresholds -------------------------------------------

    def test_below_total_profit_threshold(self) -> None:
        """Only 2 shares at $0.98 → profit $0.04 < min_total_profit $0.05."""
        market = _make_market(yes_asks=[(0.98, 2)], days_until_expiry=1.0)
        assert self.detector.detect(market) is None

    def test_below_per_share_profit_via_vwap(self) -> None:
        """Multi-level VWAP pushes per-share profit below threshold."""
        # 50 shares at 0.98 + 50 at 0.998 → VWAP = 0.989
        # profit/share = 1 - 0.989 = 0.011 — above 0.01, so this should pass
        # But if we raise min_profit_per_share to 0.02, it should fail
        det = ExpiryConvergenceDetector(
            max_days=3.0,
            min_price=0.90,
            max_price=0.999,
            order_size=100.0,
            min_profit_per_share=0.02,
            min_total_profit=0.05,
        )
        market = _make_market(
            yes_asks=[(0.98, 50), (0.998, 50)],
            days_until_expiry=1.0,
        )
        assert det.detect(market) is None

    # -- Order sizing ------------------------------------------------------

    def test_order_size_capped(self) -> None:
        """Should not buy more than order_size even with deep book."""
        market = _make_market(yes_asks=[(0.93, 500)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].size == 100.0

    def test_limited_by_book_depth(self) -> None:
        """Only 30 shares available → buy 30."""
        market = _make_market(yes_asks=[(0.93, 30)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].size == 30.0
        assert opp.expected_profit == pytest.approx(2.1)   # 30 * 0.07

    # -- VWAP / multi-level fills ------------------------------------------

    def test_walks_multiple_ask_levels(self) -> None:
        """VWAP reflects walking multiple price levels."""
        market = _make_market(
            yes_asks=[(0.92, 50), (0.95, 50)],
            days_until_expiry=1.0,
        )
        opp = self.detector.detect(market)

        assert opp is not None
        # VWAP = (50*0.92 + 50*0.95) / 100 = 0.935
        assert opp.trades[0].expected_fill_price == pytest.approx(0.935)
        expected_profit = (1.0 - 0.935) * 100  # 6.5
        assert opp.expected_profit == pytest.approx(expected_profit)

    def test_partial_fill_across_levels(self) -> None:
        """First level has 60 shares, second level 20 → 80 total (< 100)."""
        market = _make_market(
            yes_asks=[(0.92, 60), (0.95, 20)],
            days_until_expiry=1.0,
        )
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].size == 80.0
        # VWAP = (60*0.92 + 20*0.95) / 80 = (55.2 + 19) / 80 = 0.9275
        assert opp.trades[0].expected_fill_price == pytest.approx(0.9275)

    # -- Edge cases --------------------------------------------------------

    def test_empty_ask_book_returns_none(self) -> None:
        """No asks → cannot buy."""
        market = _make_market(yes_asks=[], days_until_expiry=1.0)
        assert self.detector.detect(market) is None

    def test_no_orderbook_at_all_returns_none(self) -> None:
        """Market with no order books loaded → skip."""
        market = _make_market(days_until_expiry=1.0)
        # Remove order books entirely
        market.orderbooks.clear()
        assert self.detector.detect(market) is None

    def test_missing_tokens_returns_none(self) -> None:
        """Market with no YES/NO tokens (e.g., non-binary) → skip."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=1.0)
        market.tokens.clear()
        assert self.detector.detect(market) is None

    def test_profit_pct_calculation(self) -> None:
        """Verify the profit_pct property on the opportunity."""
        market = _make_market(yes_asks=[(0.93, 200)], days_until_expiry=1.0)
        opp = self.detector.detect(market)

        assert opp is not None
        # profit_pct = (profit / cost) * 100 = (7 / 93) * 100 ≈ 7.527
        assert opp.profit_pct == pytest.approx(7.0 / 93.0 * 100, rel=1e-3)

    def test_limit_price_is_best_ask(self) -> None:
        """PlannedTrade.limit_price should be the best ask (top of book)."""
        market = _make_market(
            yes_asks=[(0.92, 50), (0.95, 50)],
            days_until_expiry=1.0,
        )
        opp = self.detector.detect(market)

        assert opp is not None
        assert opp.trades[0].limit_price == 0.92


class TestMarketStoreEndDateParsing:
    """Tests for end_date parsing in MarketStore.load_markets_from_gamma."""

    def test_parses_end_date_iso(self) -> None:
        """endDateIso field should be parsed into Market.end_date."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_1",
                "question": "Test?",
                "clobTokenIds": '["tok_a", "tok_b"]',
                "outcomes": '["Yes", "No"]',
                "endDateIso": "2025-06-15T12:00:00Z",
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_1")

        assert market is not None
        assert market.end_date is not None
        assert market.end_date.year == 2025
        assert market.end_date.month == 6
        assert market.end_date.day == 15

    def test_falls_back_to_end_date(self) -> None:
        """If endDateIso is missing, fall back to endDate field."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_2",
                "question": "Fallback?",
                "clobTokenIds": '["tok_c", "tok_d"]',
                "outcomes": '["Yes", "No"]',
                "endDate": "2025-09-01T00:00:00Z",
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_2")

        assert market is not None
        assert market.end_date is not None
        assert market.end_date.month == 9

    def test_prefers_end_date_when_both_fields_present(self) -> None:
        """When both fields exist, prefer endDate (it carries intraday timestamp for 5m markets)."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_2b",
                "question": "Both dates?",
                "clobTokenIds": '["tok_c1", "tok_d1"]',
                "outcomes": '["Yes", "No"]',
                "endDateIso": "2025-09-01",
                "endDate": "2025-09-01T08:05:00Z",
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_2b")

        assert market is not None
        assert market.end_date is not None
        assert market.end_date.hour == 8
        assert market.end_date.minute == 5

    def test_no_end_date_field(self) -> None:
        """Markets without any end date field get end_date=None."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_3",
                "question": "No date?",
                "clobTokenIds": '["tok_e", "tok_f"]',
                "outcomes": '["Yes", "No"]',
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_3")

        assert market is not None
        assert market.end_date is None

    def test_invalid_date_string(self) -> None:
        """Malformed date string → end_date=None, market still loads."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_4",
                "question": "Bad date?",
                "clobTokenIds": '["tok_g", "tok_h"]',
                "outcomes": '["Yes", "No"]',
                "endDateIso": "not-a-date",
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_4")

        assert market is not None
        assert market.end_date is None

    def test_iso_date_with_offset(self) -> None:
        """ISO date with explicit UTC offset should parse correctly."""
        from src.core.events import EventBus
        from src.data.market_store import MarketStore

        store = MarketStore(EventBus())
        raw = [
            {
                "conditionId": "cond_5",
                "question": "Offset?",
                "clobTokenIds": '["tok_i", "tok_j"]',
                "outcomes": '["Yes", "No"]',
                "endDateIso": "2025-12-31T23:59:59+00:00",
                "active": True,
            }
        ]
        store.load_markets_from_gamma(raw)
        market = store.get_market("cond_5")

        assert market is not None
        assert market.end_date is not None
        assert market.end_date.year == 2025
        assert market.end_date.month == 12
