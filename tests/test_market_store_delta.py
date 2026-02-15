from __future__ import annotations

import pytest

from src.core.events import EventBus
from src.core.models import Market, Token
from src.data.market_store import MarketStore


def _make_store_with_market() -> tuple[EventBus, MarketStore]:
    event_bus = EventBus()
    store = MarketStore(event_bus)
    market = Market(
        condition_id="cond_1",
        question="Test",
        tokens=[
            Token(token_id="yes_1", outcome="Yes", condition_id="cond_1"),
            Token(token_id="no_1", outcome="No", condition_id="cond_1"),
        ],
    )
    store.add_market(market)
    return event_bus, store


@pytest.mark.asyncio
async def test_orderbook_delta_parses_price_changes_shape() -> None:
    event_bus, store = _make_store_with_market()

    await event_bus.publish("orderbook_snapshot", {
        "asset_id": "yes_1",
        "bids": [{"price": "0.50", "size": "100"}],
        "asks": [{"price": "0.55", "size": "100"}],
    })

    await event_bus.publish("orderbook_delta", {
        "event_type": "price_change",
        "price_changes": [
            {
                "asset_id": "yes_1",
                "price": "0.51",
                "size": "120",
                "side": "BUY",
            }
        ],
    })

    ob = store.get_orderbook("yes_1")
    assert ob is not None
    assert ob.book.best_bid == 0.51
    assert ob.book.best_bid_size == 120.0


@pytest.mark.asyncio
async def test_orderbook_delta_supports_legacy_changes_shape() -> None:
    event_bus, store = _make_store_with_market()

    await event_bus.publish("orderbook_snapshot", {
        "asset_id": "yes_1",
        "bids": [],
        "asks": [],
    })

    await event_bus.publish("orderbook_delta", {
        "asset_id": "yes_1",
        "changes": [
            {
                "price": "0.56",
                "size": "90",
                "side": "SELL",
            }
        ],
    })

    ob = store.get_orderbook("yes_1")
    assert ob is not None
    assert ob.book.best_ask == 0.56
    assert ob.book.best_ask_size == 90.0
