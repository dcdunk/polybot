from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp

from config.settings import Settings
from src.core.enums import Side
from src.core.events import EventBus
from src.core.models import WalletTrade

logger = logging.getLogger(__name__)

ACTIVITY_API_BASE = "https://data-api.polymarket.com"


class WalletTracker:
    """Polls the Polymarket Activity API for trades by tracked wallets.

    Runs as a long-lived async task. For each configured wallet,
    periodically polls the activity endpoint, deduplicates trades,
    and publishes "wallet_trade" events to the EventBus.
    """

    def __init__(self, settings: Settings, event_bus: EventBus) -> None:
        self.event_bus = event_bus
        self._wallets: list[str] = list(settings.copy_trade_wallets)
        self._poll_interval: float = settings.copy_trade_poll_interval
        self._min_trade_size: float = settings.copy_trade_min_trade_size
        self._timeout: float = settings.http_timeout_seconds
        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False

        # Deduplication: wallet_address -> set of seen transaction hashes
        self._seen_trades: dict[str, set[str]] = {
            w: set() for w in self._wallets
        }

    async def _get_session(self) -> aiohttp.ClientSession:
        """Lazy-init aiohttp session."""
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            self._session = aiohttp.ClientSession(
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
        return self._session

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()

    async def run(self) -> None:
        """Main polling loop. Runs until stop() is called.

        First pass seeds the dedup set without publishing events,
        then enters the polling loop.
        """
        self._running = True
        logger.info(
            "WalletTracker started, tracking %d wallets, poll interval=%.1fs",
            len(self._wallets),
            self._poll_interval,
        )

        # Seed: fetch current state without publishing events
        for wallet in self._wallets:
            try:
                await self._poll_wallet(wallet, seed=True)
            except Exception:
                logger.exception("Error seeding wallet %s", wallet[:10])

        logger.info("WalletTracker seeded, entering polling loop")

        while self._running:
            for wallet in self._wallets:
                if not self._running:
                    break
                try:
                    await self._poll_wallet(wallet, seed=False)
                except Exception:
                    logger.exception(
                        "Error polling wallet %s", wallet[:10] + "..."
                    )
            await asyncio.sleep(self._poll_interval)

    async def update_wallets(self, new_wallets: list[str]) -> None:
        """Dynamically update the tracked wallet list.

        - New wallets get added to _seen_trades and seeded
        - Removed wallets get cleaned up from _seen_trades
        - Currently tracked wallets are untouched
        """
        current = set(self._wallets)
        updated = set(new_wallets)

        added = updated - current
        removed = current - updated

        if not added and not removed:
            return

        # Add new wallets
        for wallet in added:
            self._seen_trades[wallet] = set()
            try:
                await self._poll_wallet(wallet, seed=True)
            except Exception:
                logger.exception("Error seeding new wallet %s", wallet[:10])

        # Remove old wallets
        for wallet in removed:
            self._seen_trades.pop(wallet, None)

        self._wallets = list(updated)

        logger.info(
            "Wallet list updated: +%d added, -%d removed, %d total",
            len(added), len(removed), len(self._wallets),
        )

    async def stop(self) -> None:
        """Stop the polling loop and close the session."""
        self._running = False
        await self.close()
        logger.info("WalletTracker stopped")

    async def _poll_wallet(self, wallet: str, seed: bool = False) -> None:
        """Fetch recent activity for a wallet and publish new trades."""
        session = await self._get_session()
        url = f"{ACTIVITY_API_BASE}/activity"
        params: dict[str, str] = {
            "user": wallet,
            "type": "TRADE",
            "limit": "100",
        }

        try:
            async with session.get(url, params=params) as resp:
                resp.raise_for_status()
                activities: list[dict[str, Any]] = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            logger.warning("Failed to fetch activity for %s: %s", wallet[:10], e)
            return

        if not isinstance(activities, list):
            return

        new_count = 0
        for activity in activities:
            trade = self._parse_activity(wallet, activity)
            if trade is None:
                continue

            # Deduplication
            if trade.trade_id in self._seen_trades[wallet]:
                continue

            self._seen_trades[wallet].add(trade.trade_id)

            # During seeding, record IDs but don't publish events
            if seed:
                continue

            # Size filter
            if trade.size < self._min_trade_size:
                continue

            new_count += 1
            await self.event_bus.publish("wallet_trade", trade)

            logger.info(
                "Wallet trade: %s | %s %s %.0f@%.4f | %s",
                wallet[:10] + "...",
                trade.side.value,
                trade.token_id[:10] + "...",
                trade.size,
                trade.price,
                trade.market_question[:50],
            )

        if new_count > 0:
            logger.info(
                "Published %d new trades from wallet %s",
                new_count,
                wallet[:10] + "...",
            )

    def _parse_activity(
        self, wallet: str, activity: dict[str, Any]
    ) -> Optional[WalletTrade]:
        """Parse a single activity record into a WalletTrade.

        The Polymarket Activity API returns records like:
        {
            "transactionHash": "0x...",
            "type": "TRADE",
            "side": "BUY",
            "asset": "28542...",     # token_id
            "conditionId": "0x...",
            "size": 199.95,
            "price": 0.966,
            "timestamp": 1731489409,
            "title": "Will X happen?",
            ...
        }
        """
        activity_type = str(activity.get("type", "")).upper()
        if activity_type != "TRADE":
            return None

        try:
            trade_id = str(activity.get("transactionHash", ""))
            if not trade_id:
                return None

            side_str = str(activity.get("side", "")).upper()
            if side_str not in ("BUY", "SELL"):
                return None
            side = Side.BUY if side_str == "BUY" else Side.SELL

            token_id = str(activity.get("asset", ""))
            if not token_id:
                return None

            condition_id = str(activity.get("conditionId", ""))
            size = float(activity.get("size", 0))
            price = float(activity.get("price", 0))
            timestamp = int(activity.get("timestamp", 0))
            question = str(activity.get("title", ""))

            if size <= 0 or price <= 0:
                return None

            return WalletTrade(
                wallet_address=wallet,
                token_id=token_id,
                condition_id=condition_id,
                side=side,
                size=size,
                price=price,
                timestamp=timestamp,
                trade_id=trade_id,
                market_question=question,
            )
        except (ValueError, TypeError, KeyError):
            return None
