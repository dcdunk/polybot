from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

import websockets
from websockets.asyncio.client import ClientConnection

from config.settings import Settings
from src.core.events import EventBus

logger = logging.getLogger(__name__)

# WebSocket message types from the Polymarket CLOB
MSG_BOOK = "book"
MSG_PRICE_CHANGE = "price_change"
MSG_LAST_TRADE = "last_trade_price"
MSG_TICK_SIZE = "tick_size_change"

# Internal event types published to the event bus
EVENT_BOOK_SNAPSHOT = "orderbook_snapshot"
EVENT_BOOK_DELTA = "orderbook_delta"
EVENT_TRADE = "trade"


class WebSocketClient:
    """Manages WebSocket connection to Polymarket CLOB for real-time data.

    Connects to the market WebSocket endpoint, subscribes to order book
    updates for specified asset IDs, and publishes parsed events to the
    internal event bus.

    Handles reconnection with exponential backoff on disconnection.
    """

    def __init__(self, settings: Settings, event_bus: EventBus) -> None:
        self.ws_url = settings.ws_url
        self.event_bus = event_bus
        self._ws: Optional[ClientConnection] = None
        self._running = False
        self._asset_ids: list[str] = []
        self._reconnect_delay = 1.0
        self._max_reconnect_delay = 60.0

    async def connect(self, asset_ids: list[str]) -> None:
        """Connect to the WebSocket and subscribe to the given asset IDs.

        This method runs indefinitely, reconnecting on failure.
        Call stop() to terminate.
        """
        self._asset_ids = asset_ids
        self._running = True

        while self._running:
            try:
                await self._connect_and_listen()
            except websockets.exceptions.ConnectionClosed as e:
                if not self._running:
                    break
                logger.warning(
                    "WebSocket connection closed: %s. Reconnecting in %.1fs...",
                    e,
                    self._reconnect_delay,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    self._max_reconnect_delay,
                )
            except Exception:
                if not self._running:
                    break
                logger.exception(
                    "WebSocket error. Reconnecting in %.1fs...",
                    self._reconnect_delay,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    self._max_reconnect_delay,
                )

    async def _connect_and_listen(self) -> None:
        """Establish connection, subscribe, and process messages."""
        logger.info("Connecting to WebSocket at %s", self.ws_url)

        async with websockets.connect(
            self.ws_url,
            ping_interval=20,
            ping_timeout=10,
            close_timeout=5,
        ) as ws:
            self._ws = ws
            self._reconnect_delay = 1.0  # Reset backoff on successful connect
            logger.info("WebSocket connected")

            # Subscribe to market data for our asset IDs
            # Polymarket WS expects subscription messages per batch of assets
            if self._asset_ids:
                await self._subscribe(ws, self._asset_ids)

            # Process messages
            async for raw_msg in ws:
                if not self._running:
                    break
                try:
                    await self._handle_message(raw_msg)
                except Exception:
                    logger.exception("Error handling WebSocket message")

    async def _subscribe(self, ws: ClientConnection, asset_ids: list[str]) -> None:
        """Send subscription message for the given asset IDs.

        The Polymarket market WebSocket accepts subscription messages in the format:
        {"assets_ids": ["token1", "token2", ...], "type": "market"}
        """
        # Subscribe in batches to avoid message size limits
        batch_size = 100
        for i in range(0, len(asset_ids), batch_size):
            batch = asset_ids[i : i + batch_size]
            subscribe_msg = {
                "assets_ids": batch,
                "type": "market",
            }
            await ws.send(json.dumps(subscribe_msg))
            logger.info(
                "Subscribed to %d assets (batch %d/%d)",
                len(batch),
                i // batch_size + 1,
                (len(asset_ids) + batch_size - 1) // batch_size,
            )

    async def _handle_message(self, raw: str | bytes) -> None:
        """Parse and dispatch a WebSocket message."""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        try:
            data: list[dict[str, Any]] = json.loads(raw)
        except json.JSONDecodeError:
            # WS occasionally sends non-JSON control payloads.
            logger.debug("Ignoring non-JSON WebSocket payload: %r", raw[:120])
            return

        # Messages arrive as arrays of events
        if not isinstance(data, list):
            data = [data]

        for msg in data:
            event_type = msg.get("event_type", "")
            asset_id = msg.get("asset_id", "")

            if event_type == MSG_BOOK:
                await self.event_bus.publish(EVENT_BOOK_SNAPSHOT, msg)
            elif event_type == MSG_PRICE_CHANGE:
                await self.event_bus.publish(EVENT_BOOK_DELTA, msg)
            elif event_type == MSG_LAST_TRADE:
                await self.event_bus.publish(EVENT_TRADE, msg)
            # Silently ignore tick_size_change and unknown types

    async def stop(self) -> None:
        """Gracefully shut down the WebSocket connection."""
        self._running = False
        if self._ws:
            await self._ws.close()
            self._ws = None
        logger.info("WebSocket client stopped")

    def add_assets(self, asset_ids: list[str]) -> None:
        """Add asset IDs to subscribe to. Takes effect on next reconnect.

        For live subscription, use subscribe_live() instead.
        """
        self._asset_ids.extend(asset_ids)

    async def subscribe_live(self, asset_ids: list[str]) -> None:
        """Subscribe to additional assets on the live connection."""
        self._asset_ids.extend(asset_ids)
        if self._ws:
            await self._subscribe(self._ws, asset_ids)
