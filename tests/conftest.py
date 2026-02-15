from __future__ import annotations

import pytest

from src.core.models import Market, OrderBook, OrderBookLevel, Token


@pytest.fixture
def make_orderbook():
    """Factory fixture for creating order books with specified levels."""

    def _make(
        token_id: str = "token_yes",
        bids: list[tuple[float, float]] | None = None,
        asks: list[tuple[float, float]] | None = None,
    ) -> OrderBook:
        bid_levels = [
            OrderBookLevel(price=p, size=s) for p, s in (bids or [])
        ]
        ask_levels = [
            OrderBookLevel(price=p, size=s) for p, s in (asks or [])
        ]
        # Ensure correct sort order
        bid_levels.sort(key=lambda x: x.price, reverse=True)
        ask_levels.sort(key=lambda x: x.price)
        return OrderBook(token_id=token_id, bids=bid_levels, asks=ask_levels)

    return _make


@pytest.fixture
def make_market(make_orderbook):
    """Factory fixture for creating binary markets with order books."""

    def _make(
        condition_id: str = "cond_1",
        question: str = "Will it rain tomorrow?",
        yes_bids: list[tuple[float, float]] | None = None,
        yes_asks: list[tuple[float, float]] | None = None,
        no_bids: list[tuple[float, float]] | None = None,
        no_asks: list[tuple[float, float]] | None = None,
    ) -> Market:
        yes_token = Token(
            token_id="token_yes", outcome="Yes", condition_id=condition_id
        )
        no_token = Token(
            token_id="token_no", outcome="No", condition_id=condition_id
        )

        yes_book = make_orderbook(
            token_id="token_yes",
            bids=yes_bids if yes_bids is not None else [(0.45, 100)],
            asks=yes_asks if yes_asks is not None else [(0.48, 100)],
        )
        no_book = make_orderbook(
            token_id="token_no",
            bids=no_bids if no_bids is not None else [(0.50, 100)],
            asks=no_asks if no_asks is not None else [(0.52, 100)],
        )

        return Market(
            condition_id=condition_id,
            question=question,
            tokens=[yes_token, no_token],
            orderbooks={
                "token_yes": yes_book,
                "token_no": no_book,
            },
        )

    return _make


@pytest.fixture
def arb_market(make_market):
    """A market with clear single-condition arbitrage.

    YES ask = 0.30, NO ask = 0.30 => combined = 0.60
    Guaranteed profit = $0.40 per share
    """
    return make_market(
        question="Arb test market",
        yes_bids=[(0.28, 500)],
        yes_asks=[(0.30, 500)],
        no_bids=[(0.28, 500)],
        no_asks=[(0.30, 500)],
    )


@pytest.fixture
def no_arb_market(make_market):
    """A market with no arbitrage (YES + NO > $1)."""
    return make_market(
        question="No arb test market",
        yes_bids=[(0.45, 100)],
        yes_asks=[(0.55, 100)],
        no_bids=[(0.45, 100)],
        no_asks=[(0.50, 100)],
    )


@pytest.fixture
def make_negrisk_event(make_orderbook):
    """Factory for creating multi-outcome NegRisk events."""

    def _make(
        event_slug: str = "election_2024",
        outcomes: list[dict] | None = None,
    ) -> list[Market]:
        if outcomes is None:
            outcomes = [
                {"name": "Candidate A", "yes_ask": 0.25, "yes_ask_size": 500},
                {"name": "Candidate B", "yes_ask": 0.30, "yes_ask_size": 500},
                {"name": "Candidate C", "yes_ask": 0.25, "yes_ask_size": 500},
            ]
        markets = []
        for i, oc in enumerate(outcomes):
            cid = f"cond_neg_{i}"
            yes_tid = f"yes_neg_{i}"
            no_tid = f"no_neg_{i}"
            yes_token = Token(
                token_id=yes_tid, outcome="Yes", condition_id=cid
            )
            no_token = Token(
                token_id=no_tid, outcome="No", condition_id=cid
            )
            yes_book = make_orderbook(
                token_id=yes_tid,
                bids=[(oc.get("yes_ask", 0.3) - 0.02, 500)],
                asks=[(oc["yes_ask"], oc.get("yes_ask_size", 500))],
            )
            market = Market(
                condition_id=cid,
                question=oc["name"],
                tokens=[yes_token, no_token],
                orderbooks={yes_tid: yes_book},
                neg_risk=True,
                event_slug=event_slug,
            )
            markets.append(market)
        return markets

    return _make


@pytest.fixture
def wide_spread_market(make_orderbook):
    """A market with a wide bid-ask spread for market making tests."""
    yes_token = Token(token_id="token_yes", outcome="Yes", condition_id="cond_mm")
    no_token = Token(token_id="token_no", outcome="No", condition_id="cond_mm")
    yes_book = make_orderbook(
        token_id="token_yes",
        bids=[(0.40, 200)],
        asks=[(0.50, 200)],
    )
    return Market(
        condition_id="cond_mm",
        question="Wide spread market",
        tokens=[yes_token, no_token],
        orderbooks={"token_yes": yes_book},
    )
