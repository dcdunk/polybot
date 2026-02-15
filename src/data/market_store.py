from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from src.core.events import EventBus
from src.core.models import Market, Token
from src.data.orderbook import LocalOrderBook

logger = logging.getLogger(__name__)


class MarketStore:
    """In-memory store of all monitored markets and their order books.

    Subscribes to event bus for order book updates and maintains
    a mapping of condition_id -> Market and token_id -> LocalOrderBook.
    """

    def __init__(self, event_bus: EventBus) -> None:
        self.event_bus = event_bus
        self._markets: dict[str, Market] = {}  # condition_id -> Market
        self._orderbooks: dict[str, LocalOrderBook] = {}  # token_id -> LocalOrderBook
        self._token_to_condition: dict[str, str] = {}  # token_id -> condition_id
        self._event_markets: dict[str, list[str]] = {}  # event_slug -> [condition_id, ...]

        # Subscribe to order book events
        event_bus.subscribe("orderbook_snapshot", self._on_book_snapshot)
        event_bus.subscribe("orderbook_delta", self._on_book_delta)

    def add_market(self, market: Market) -> None:
        """Register a market for monitoring."""
        self._markets[market.condition_id] = market
        for token in market.tokens:
            self._token_to_condition[token.token_id] = market.condition_id
            if token.token_id not in self._orderbooks:
                self._orderbooks[token.token_id] = LocalOrderBook(token.token_id)
        # Index by event_slug for NegRisk grouping
        if market.event_slug:
            if market.event_slug not in self._event_markets:
                self._event_markets[market.event_slug] = []
            if market.condition_id not in self._event_markets[market.event_slug]:
                self._event_markets[market.event_slug].append(market.condition_id)

    def get_market(self, condition_id: str) -> Optional[Market]:
        return self._markets.get(condition_id)

    def get_all_markets(self) -> list[Market]:
        return list(self._markets.values())

    def get_active_markets(self) -> list[Market]:
        return [m for m in self._markets.values() if m.active]

    def get_orderbook(self, token_id: str) -> Optional[LocalOrderBook]:
        return self._orderbooks.get(token_id)

    def get_markets_by_event(self, event_slug: str) -> list[Market]:
        """Return all markets belonging to a given event."""
        cids = self._event_markets.get(event_slug, [])
        return [self._markets[cid] for cid in cids if cid in self._markets]

    def get_negrisk_events(self) -> dict[str, list[Market]]:
        """Return event_slug -> list[Market] for events with neg_risk and 2+ markets."""
        result: dict[str, list[Market]] = {}
        for slug, cids in self._event_markets.items():
            markets = [self._markets[cid] for cid in cids if cid in self._markets]
            if len(markets) >= 2 and any(m.neg_risk for m in markets):
                result[slug] = markets
        return result

    def get_market_for_token(self, token_id: str) -> Optional[Market]:
        cid = self._token_to_condition.get(token_id)
        if cid:
            return self._markets.get(cid)
        return None

    @property
    def market_count(self) -> int:
        return len(self._markets)

    @property
    def token_ids(self) -> list[str]:
        return list(self._orderbooks.keys())

    async def _on_book_snapshot(self, data: Any) -> None:
        """Handle a full order book snapshot from WebSocket."""
        asset_id = data.get("asset_id", "")
        ob = self._orderbooks.get(asset_id)
        if ob is None:
            return

        ob.apply_snapshot(data)

        # Update the market's orderbook reference
        condition_id = self._token_to_condition.get(asset_id)
        if condition_id and condition_id in self._markets:
            self._markets[condition_id].orderbooks[asset_id] = ob.book

    async def _on_book_delta(self, data: Any) -> None:
        """Handle incremental order book update from WebSocket."""
        # Current WS payload shape:
        # {"event_type":"price_change","price_changes":[{asset_id,price,size,side,...}, ...]}
        # Legacy shape supported for tests/backward compatibility:
        # {"asset_id":"...","changes":[{price,size,side}, ...]}
        price_changes = data.get("price_changes", [])
        if price_changes:
            for change in price_changes:
                asset_id = change.get("asset_id", "")
                ob = self._orderbooks.get(asset_id)
                if ob is None:
                    continue
                side = str(change.get("side", "")).upper()
                price = change.get("price", "")
                size = change.get("size", "")
                if side and price:
                    ob.apply_delta(
                        [{"price": price, "size": size}],
                        "buy" if side == "BUY" else "sell",
                    )

                condition_id = self._token_to_condition.get(asset_id)
                if condition_id and condition_id in self._markets:
                    self._markets[condition_id].orderbooks[asset_id] = ob.book
            return

        asset_id = data.get("asset_id", "")
        ob = self._orderbooks.get(asset_id)
        if ob is None:
            return

        for change in data.get("changes", []):
            side = str(change.get("side", "")).upper()
            price = change.get("price", "")
            size = change.get("size", "")
            if side and price:
                ob.apply_delta(
                    [{"price": price, "size": size}],
                    "buy" if side == "BUY" else "sell",
                )

        condition_id = self._token_to_condition.get(asset_id)
        if condition_id and condition_id in self._markets:
            self._markets[condition_id].orderbooks[asset_id] = ob.book

    def load_markets_from_api(self, raw_markets: list[dict[str, Any]]) -> int:
        """Load markets from CLOB API response into the store.

        Returns the number of binary markets loaded.
        """
        loaded = 0
        for raw in raw_markets:
            condition_id = raw.get("condition_id", "")
            if not condition_id:
                continue

            tokens_data = raw.get("tokens", [])
            if len(tokens_data) != 2:
                continue  # Only handle binary markets in Phase 1

            tokens = []
            for td in tokens_data:
                token = Token(
                    token_id=td.get("token_id", ""),
                    outcome=td.get("outcome", ""),
                    condition_id=condition_id,
                )
                tokens.append(token)

            market = Market(
                condition_id=condition_id,
                question=raw.get("question", ""),
                tokens=tokens,
                active=raw.get("active", True),
                neg_risk=raw.get("neg_risk_enabled", False),
                event_slug=raw.get("event_slug", ""),
            )
            self.add_market(market)
            loaded += 1

        logger.info("Loaded %d binary markets into store", loaded)
        return loaded

    def load_markets_from_gamma(self, raw_markets: list[dict[str, Any]]) -> int:
        """Load markets from Gamma API response into the store.

        The Gamma API uses camelCase field names and returns clobTokenIds
        and outcomes as JSON-encoded strings rather than arrays.
        """
        loaded = 0
        skipped = 0
        for raw in raw_markets:
            market = self._parse_market_from_gamma(raw)
            if market is None:
                skipped += 1
                continue
            self.add_market(market)
            loaded += 1

        logger.info("Loaded %d binary markets from Gamma API (%d skipped)", loaded, skipped)
        return loaded

    def upsert_market_from_gamma(self, raw_market: dict[str, Any]) -> bool:
        """Add or replace one market from a Gamma payload.

        Returns True if the market was parsed and added, False otherwise.
        """
        market = self._parse_market_from_gamma(raw_market)
        if market is None:
            return False
        self.add_market(market)
        return True

    def _parse_market_from_gamma(self, raw: dict[str, Any]) -> Market | None:
        """Parse one Gamma market payload into Market."""
        condition_id = raw.get("conditionId", "")
        if not condition_id:
            return None

        # Skip markets without CLOB order book enabled
        if not raw.get("enableOrderBook", True):
            return None

        # Parse JSON-encoded string fields
        try:
            token_ids_raw = raw.get("clobTokenIds", "[]")
            token_ids = (
                json.loads(token_ids_raw)
                if isinstance(token_ids_raw, str)
                else token_ids_raw
            )

            outcomes_raw = raw.get("outcomes", "[]")
            outcomes = (
                json.loads(outcomes_raw)
                if isinstance(outcomes_raw, str)
                else outcomes_raw
            )
        except (json.JSONDecodeError, TypeError):
            return None

        if len(token_ids) != 2 or len(outcomes) != 2:
            return None
        if not all(token_ids):
            return None

        tokens = []
        for tid, outcome in zip(token_ids, outcomes):
            token = Token(
                token_id=str(tid),
                outcome=str(outcome),
                condition_id=condition_id,
            )
            tokens.append(token)

        start_date = self._parse_dt(raw.get("startDate") or raw.get("startDateIso"))
        event_start_time = self._parse_dt(raw.get("eventStartTime"))
        end_date = self._parse_dt(raw.get("endDate") or raw.get("endDateIso"))

        return Market(
            condition_id=condition_id,
            question=raw.get("question", ""),
            tokens=tokens,
            active=raw.get("active", True),
            neg_risk=raw.get("negRisk", False),
            event_slug=raw.get("slug", ""),
            start_date=start_date,
            event_start_time=event_start_time,
            end_date=end_date,
        )

    @staticmethod
    def _parse_dt(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt
        except (ValueError, TypeError):
            return None
