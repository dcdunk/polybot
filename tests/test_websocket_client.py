from __future__ import annotations

import pytest

from config.settings import Settings
from src.core.events import EventBus
from src.data.websocket_client import WebSocketClient


@pytest.mark.asyncio
async def test_handle_message_ignores_non_json_payload() -> None:
    ws = WebSocketClient(Settings(), EventBus())
    await ws._handle_message("PONG")


@pytest.mark.asyncio
async def test_handle_message_dispatches_last_trade_event() -> None:
    event_bus = EventBus()
    ws = WebSocketClient(Settings(), event_bus)
    seen: list[dict] = []

    async def _on_trade(data: dict) -> None:
        seen.append(data)

    event_bus.subscribe("trade", _on_trade)

    await ws._handle_message(
        '[{"event_type":"last_trade_price","asset_id":"t1","price":"0.5"}]'
    )

    assert len(seen) == 1
    assert seen[0]["asset_id"] == "t1"
