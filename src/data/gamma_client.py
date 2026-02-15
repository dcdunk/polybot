from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp

from config.settings import Settings

logger = logging.getLogger(__name__)


class GammaClient:
    """Client for the Polymarket Gamma API (market discovery and metadata).

    The Gamma API provides higher-level event and market information
    that isn't available through the CLOB API alone, including:
    - Event grouping (which markets belong to the same event)
    - NegRisk flag (whether an event uses NegRisk adapter)
    - Market descriptions and metadata
    """

    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.gamma_url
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

    async def get_events(
        self,
        active: bool = True,
        closed: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch events from Gamma API."""
        params: dict[str, Any] = {
            "active": str(active).lower(),
            "closed": str(closed).lower(),
            "limit": limit,
            "offset": offset,
        }
        return await self._request_with_retry(
            "GET", f"{self.base_url}/events", params=params,
        )

    async def get_markets(
        self,
        active: bool = True,
        closed: bool = False,
        limit: int = 100,
        offset: int = 0,
        order: str = "",
        ascending: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch markets from Gamma API."""
        params: dict[str, Any] = {
            "active": str(active).lower(),
            "closed": str(closed).lower(),
            "limit": limit,
            "offset": offset,
        }
        if order:
            params["order"] = order
            params["ascending"] = str(ascending).lower()
        return await self._request_with_retry(
            "GET", f"{self.base_url}/markets", params=params,
        )

    async def get_active_markets(self, max_markets: int = 50) -> list[dict[str, Any]]:
        """Fetch active, open markets sorted by 24h volume, up to a limit."""
        all_markets: list[dict[str, Any]] = []
        offset = 0
        page_size = min(100, max_markets)

        while len(all_markets) < max_markets:
            batch = await self.get_markets(
                active=True,
                closed=False,
                limit=page_size,
                offset=offset,
                order="volume24hr",
                ascending=False,
            )
            if not batch:
                break
            all_markets.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size

        result = all_markets[:max_markets]
        logger.info("Fetched %d active markets from Gamma API", len(result))
        return result

    async def get_all_active_markets(self) -> list[dict[str, Any]]:
        """Fetch all active markets, handling pagination."""
        all_markets: list[dict[str, Any]] = []
        offset = 0
        limit = 100

        while True:
            batch = await self.get_markets(active=True, limit=limit, offset=offset)
            if not batch:
                break
            all_markets.extend(batch)
            if len(batch) < limit:
                break
            offset += limit

        logger.info("Fetched %d active markets from Gamma API", len(all_markets))
        return all_markets

    async def get_market_by_slug(self, slug: str) -> Optional[dict[str, Any]]:
        """Fetch one market by slug from Gamma API."""
        markets = await self._request_with_retry(
            "GET",
            f"{self.base_url}/markets",
            params={"slug": slug},
        )
        if not markets:
            return None
        if not isinstance(markets, list):
            return None
        return markets[0] if markets else None
