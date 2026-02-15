from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp

from config.settings import Settings
from src.data.wallet_tracker import WalletTracker

logger = logging.getLogger(__name__)

LEADERBOARD_URL = "https://data-api.polymarket.com/v1/leaderboard"

# Weights for scoring wallets across time periods.
# Higher weight on WEEK and MONTH favours recent + sustained performers.
PERIOD_WEIGHTS: dict[str, float] = {
    "WEEK": 0.4,
    "MONTH": 0.4,
    "ALL": 0.2,
}


class WalletDiscovery:
    """Discovers high-performing wallets from the Polymarket leaderboard.

    Periodically fetches leaderboards across multiple time periods,
    scores wallets by consistency (weighted inverse-rank across periods),
    and updates the WalletTracker with the top performers.

    Manual wallets from settings are always preserved.
    """

    def __init__(
        self,
        settings: Settings,
        wallet_tracker: WalletTracker,
    ) -> None:
        self._wallet_tracker = wallet_tracker
        self._manual_wallets: list[str] = list(settings.copy_trade_wallets)
        self._wallet_count: int = settings.discovery_wallet_count
        self._refresh_interval: float = settings.discovery_refresh_hours * 3600
        self._min_pnl: float = settings.discovery_min_pnl
        self._timeout: float = settings.http_timeout_seconds
        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False

    async def _get_session(self) -> aiohttp.ClientSession:
        """Lazy-init aiohttp session."""
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            self._session = aiohttp.ClientSession(
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
        return self._session

    async def run(self) -> None:
        """Main loop: fetch leaderboard -> score -> update tracker.

        Runs an initial discovery immediately, then refreshes on a
        configurable interval (default 6 hours).
        """
        self._running = True
        logger.info(
            "WalletDiscovery started, target=%d wallets, refresh=%.1fh",
            self._wallet_count,
            self._refresh_interval / 3600,
        )

        # Initial discovery
        try:
            await self._refresh()
        except Exception:
            logger.exception("Error in initial wallet discovery")

        # Periodic refresh
        while self._running:
            await asyncio.sleep(self._refresh_interval)
            if not self._running:
                break
            try:
                await self._refresh()
            except Exception:
                logger.exception("Error refreshing wallet discovery")

    async def stop(self) -> None:
        """Stop the discovery loop and close the HTTP session."""
        self._running = False
        if self._session and not self._session.closed:
            await self._session.close()
        logger.info("WalletDiscovery stopped")

    async def _refresh(self) -> None:
        """Fetch leaderboards, score wallets, update tracker."""
        # Collect rankings across all time periods
        rankings: dict[str, dict[str, tuple[int, float]]] = {}

        for period in PERIOD_WEIGHTS:
            try:
                entries = await self._fetch_leaderboard(period)
            except Exception:
                logger.exception(
                    "Failed to fetch leaderboard for period=%s", period,
                )
                continue

            for entry in entries:
                wallet = entry.get("proxyWallet", "")
                if not wallet:
                    continue
                try:
                    rank = int(entry.get("rank", 0))
                    pnl = float(entry.get("pnl", 0))
                except (ValueError, TypeError):
                    continue

                if rank <= 0 or pnl < self._min_pnl:
                    continue

                rankings.setdefault(wallet, {})[period] = (rank, pnl)

        # Score and select top wallets
        scored = self._score_wallets(rankings)
        top_wallets = [w for w, _ in scored[: self._wallet_count]]

        # Merge with manual wallets (always included)
        combined = list(set(self._manual_wallets + top_wallets))

        logger.info(
            "WalletDiscovery: scored %d wallets, selected top %d, "
            "%d manual, %d combined",
            len(scored),
            len(top_wallets),
            len(self._manual_wallets),
            len(combined),
        )

        await self._wallet_tracker.update_wallets(combined)

    def _score_wallets(
        self,
        rankings: dict[str, dict[str, tuple[int, float]]],
    ) -> list[tuple[str, float]]:
        """Score wallets by weighted inverse rank across periods.

        A wallet that ranks #1 on WEEK, #2 on MONTH, #5 on ALL gets:
            score = 0.4 * (1/1) + 0.4 * (1/2) + 0.2 * (1/5)
                  = 0.4 + 0.2 + 0.04 = 0.64

        Wallets appearing in more periods score higher (consistency bonus).
        """
        scores: list[tuple[str, float]] = []
        for wallet, periods in rankings.items():
            score = sum(
                PERIOD_WEIGHTS[p] * (1.0 / rank)
                for p, (rank, _) in periods.items()
            )
            scores.append((wallet, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores

    async def _fetch_leaderboard(
        self,
        period: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Fetch leaderboard for a given time period.

        GET https://data-api.polymarket.com/v1/leaderboard
            ?timePeriod=WEEK&orderBy=PNL&limit=50
        """
        session = await self._get_session()
        params: dict[str, str] = {
            "timePeriod": period,
            "orderBy": "PNL",
            "limit": str(limit),
        }

        logger.info("WalletDiscovery: fetching leaderboard %s...", period)

        try:
            async with session.get(LEADERBOARD_URL, params=params) as resp:
                resp.raise_for_status()
                data: list[dict[str, Any]] = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            logger.warning("Failed to fetch leaderboard %s: %s", period, e)
            return []

        if not isinstance(data, list):
            return []

        logger.info(
            "WalletDiscovery: got %d entries for %s", len(data), period,
        )
        return data
