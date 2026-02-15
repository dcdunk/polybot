from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.bot import PolymarketBot


def _raw_market(
    slug: str,
    *,
    start: datetime,
    end: datetime,
    active: bool = True,
    closed: bool = False,
    enable_orderbook: bool = True,
    accepting_orders: bool = True,
) -> dict:
    return {
        "slug": slug,
        "conditionId": f"cond_{slug}",
        "question": "Bitcoin Up or Down",
        "outcomes": '["Up","Down"]',
        "clobTokenIds": '["t_up","t_down"]',
        "active": active,
        "closed": closed,
        "enableOrderBook": enable_orderbook,
        "acceptingOrders": accepting_orders,
        "eventStartTime": start.isoformat().replace("+00:00", "Z"),
        "endDate": end.isoformat().replace("+00:00", "Z"),
    }


def test_candidate_slug_generation():
    # 1771140123 floors to 1771140000
    slugs = PolymarketBot._btc5m_candidate_slugs(1771140123)
    assert slugs == [
        "btc-updown-5m-1771140000",
        "btc-updown-5m-1771139700",
        "btc-updown-5m-1771140300",
    ]


def test_select_live_market_prefers_live_and_earliest_end():
    now = datetime.now(timezone.utc)
    stale = _raw_market(
        "btc-updown-5m-1",
        start=now - timedelta(minutes=10),
        end=now - timedelta(minutes=5),
    )
    live_late = _raw_market(
        "btc-updown-5m-2",
        start=now - timedelta(seconds=10),
        end=now + timedelta(minutes=3),
    )
    live_soon = _raw_market(
        "btc-updown-5m-3",
        start=now - timedelta(seconds=10),
        end=now + timedelta(minutes=1),
    )

    selected = PolymarketBot._select_live_btc5m_market(
        [stale, live_late, live_soon],
        now=now,
    )
    assert selected is not None
    assert selected["slug"] == "btc-updown-5m-3"


def test_select_live_market_rejects_non_tradable():
    now = datetime.now(timezone.utc)
    not_tradable = _raw_market(
        "btc-updown-5m-1",
        start=now - timedelta(seconds=10),
        end=now + timedelta(minutes=1),
        enable_orderbook=False,
    )
    not_accepting = _raw_market(
        "btc-updown-5m-2",
        start=now - timedelta(seconds=10),
        end=now + timedelta(minutes=1),
        accepting_orders=False,
    )

    selected = PolymarketBot._select_live_btc5m_market(
        [not_tradable, not_accepting],
        now=now,
    )
    assert selected is None


def test_select_live_market_accepts_naive_iso_timestamps_as_utc():
    now = datetime.now(timezone.utc)
    raw = _raw_market(
        "btc-updown-5m-utc-naive",
        start=now - timedelta(seconds=10),
        end=now + timedelta(minutes=1),
    )
    raw["eventStartTime"] = raw["eventStartTime"].replace("Z", "")
    raw["endDate"] = raw["endDate"].replace("Z", "")

    selected = PolymarketBot._select_live_btc5m_market([raw], now=now)
    assert selected is not None
    assert selected["slug"] == "btc-updown-5m-utc-naive"
