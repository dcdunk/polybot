from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp

from config.settings import Settings
from src.core.models import OrderBook, OrderBookLevel

logger = logging.getLogger(__name__)


class RestClient:
    """Async REST client for the Polymarket CLOB API.

    Wraps the CLOB REST endpoints for order book snapshots and market data.
    Uses aiohttp for async HTTP rather than py-clob-client (which is sync)
    so the bot's main loop stays non-blocking.
    """

    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.clob_url
        self._timeout = settings.http_timeout_seconds
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            self._session = aiohttp.ClientSession(
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        max_retries: int = 3,
        **kwargs: Any,
    ) -> Any:
        """Make an HTTP request with retry on transient failures."""
        session = await self._get_session()
        last_error: Exception | None = None

        for attempt in range(max_retries):
            try:
                async with session.request(method, url, **kwargs) as resp:
                    resp.raise_for_status()
                    return await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_error = e
                if attempt < max_retries - 1:
                    wait = 2 ** attempt
                    logger.warning(
                        "Request failed (attempt %d/%d): %s. Retrying in %ds...",
                        attempt + 1, max_retries, e, wait,
                    )
                    await asyncio.sleep(wait)

        raise last_error  # type: ignore[misc]

    async def get_markets(self, next_cursor: str = "") -> dict[str, Any]:
        """Fetch paginated list of markets from CLOB API.

        Returns dict with 'data' (list of markets) and 'next_cursor'.
        """
        params: dict[str, str] = {}
        if next_cursor:
            params["next_cursor"] = next_cursor
        return await self._request_with_retry(
            "GET", f"{self.base_url}/markets", params=params,
        )

    async def get_market(self, condition_id: str) -> dict[str, Any]:
        """Fetch a single market by condition ID."""
        return await self._request_with_retry(
            "GET", f"{self.base_url}/markets/{condition_id}",
        )

    async def get_orderbook(self, token_id: str) -> OrderBook:
        """Fetch current order book snapshot for a token.

        The CLOB API returns bids and asks as lists of [price, size] pairs.
        """
        data = await self._request_with_retry(
            "GET",
            f"{self.base_url}/book",
            params={"token_id": token_id},
        )

        bids = [
            OrderBookLevel(price=float(b["price"]), size=float(b["size"]))
            for b in data.get("bids", [])
        ]
        asks = [
            OrderBookLevel(price=float(a["price"]), size=float(a["size"]))
            for a in data.get("asks", [])
        ]

        # Ensure proper sort order
        bids.sort(key=lambda x: x.price, reverse=True)
        asks.sort(key=lambda x: x.price)

        return OrderBook(
            token_id=token_id,
            bids=bids,
            asks=asks,
            book_hash=str(data.get("hash", "")),
        )

    async def get_all_markets(self) -> list[dict[str, Any]]:
        """Fetch all active markets, handling pagination."""
        all_markets: list[dict[str, Any]] = []
        cursor = ""

        while True:
            result = await self.get_markets(next_cursor=cursor)
            markets = result.get("data", [])
            all_markets.extend(markets)

            cursor = result.get("next_cursor", "")
            if not cursor or cursor == "LTE=":
                break

        logger.info("Fetched %d markets from CLOB API", len(all_markets))
        return all_markets
