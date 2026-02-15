"""Tests for the WalletTracker data source."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.enums import Side
from src.core.events import EventBus
from src.core.models import WalletTrade
from src.data.wallet_tracker import WalletTracker


def _make_settings(**overrides):
    """Create a minimal Settings-like object for WalletTracker."""
    defaults = {
        "copy_trade_wallets": ["0xabc123"],
        "copy_trade_poll_interval": 10.0,
        "copy_trade_min_trade_size": 50.0,
        "http_timeout_seconds": 15.0,
    }
    defaults.update(overrides)
    s = MagicMock()
    for k, v in defaults.items():
        setattr(s, k, v)
    return s


def _make_activity(
    *,
    tx_hash: str = "0xtx1",
    side: str = "BUY",
    asset: str = "token_abc",
    condition_id: str = "0xcond1",
    size: float = 200.0,
    price: float = 0.55,
    timestamp: int = 1700000000,
    title: str = "Will it happen?",
    activity_type: str = "TRADE",
) -> dict:
    return {
        "transactionHash": tx_hash,
        "type": activity_type,
        "side": side,
        "asset": asset,
        "conditionId": condition_id,
        "size": size,
        "price": price,
        "timestamp": timestamp,
        "title": title,
    }


class TestParseActivity:
    """Test WalletTracker._parse_activity()."""

    def test_parse_valid_buy(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(side="BUY")
        trade = tracker._parse_activity("0xwallet", activity)

        assert trade is not None
        assert trade.side == Side.BUY
        assert trade.token_id == "token_abc"
        assert trade.condition_id == "0xcond1"
        assert trade.size == 200.0
        assert trade.price == 0.55
        assert trade.trade_id == "0xtx1"
        assert trade.wallet_address == "0xwallet"
        assert trade.market_question == "Will it happen?"

    def test_parse_valid_sell(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(side="SELL")
        trade = tracker._parse_activity("0xwallet", activity)

        assert trade is not None
        assert trade.side == Side.SELL

    def test_non_trade_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(activity_type="MINT")
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_missing_tx_hash_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(tx_hash="")
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_missing_asset_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(asset="")
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_invalid_side_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(side="UNKNOWN")
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_zero_size_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(size=0)
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_negative_price_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        activity = _make_activity(price=-1.0)
        trade = tracker._parse_activity("0xwallet", activity)
        assert trade is None

    def test_empty_dict_returns_none(self):
        tracker = WalletTracker(_make_settings(), EventBus())
        trade = tracker._parse_activity("0xwallet", {})
        assert trade is None


class TestDeduplication:
    """Test that duplicate trades are not published."""

    @pytest.mark.asyncio
    async def test_same_tx_hash_not_published_twice(self):
        event_bus = EventBus()
        published: list[WalletTrade] = []
        event_bus.subscribe("wallet_trade", lambda data: published.append(data))

        tracker = WalletTracker(
            _make_settings(copy_trade_min_trade_size=10.0),
            event_bus,
        )

        activities = [
            _make_activity(tx_hash="0xtx1", size=100),
            _make_activity(tx_hash="0xtx1", size=100),  # duplicate
            _make_activity(tx_hash="0xtx2", size=100),
        ]

        # Mock HTTP response
        mock_resp = AsyncMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = AsyncMock(return_value=activities)
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = AsyncMock()
        mock_session.closed = False
        mock_session.get = MagicMock(return_value=mock_resp)
        tracker._session = mock_session

        await tracker._poll_wallet("0xabc123", seed=False)

        assert len(published) == 2


class TestSeeding:
    """Test that seeding populates dedup set but doesn't publish."""

    @pytest.mark.asyncio
    async def test_seed_does_not_publish(self):
        event_bus = EventBus()
        published: list[WalletTrade] = []
        event_bus.subscribe("wallet_trade", lambda data: published.append(data))

        tracker = WalletTracker(
            _make_settings(copy_trade_min_trade_size=10.0),
            event_bus,
        )

        activities = [
            _make_activity(tx_hash="0xtx1", size=100),
            _make_activity(tx_hash="0xtx2", size=200),
        ]

        mock_resp = AsyncMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = AsyncMock(return_value=activities)
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = AsyncMock()
        mock_session.closed = False
        mock_session.get = MagicMock(return_value=mock_resp)
        tracker._session = mock_session

        # Seed — should not publish
        await tracker._poll_wallet("0xabc123", seed=True)
        assert len(published) == 0

        # Dedup set should have the trade IDs
        assert "0xtx1" in tracker._seen_trades["0xabc123"]
        assert "0xtx2" in tracker._seen_trades["0xabc123"]

        # Poll again — same trades, should not publish (already seen)
        await tracker._poll_wallet("0xabc123", seed=False)
        assert len(published) == 0


class TestSizeFilter:
    """Test that trades below min_trade_size are ignored."""

    @pytest.mark.asyncio
    async def test_small_trades_filtered(self):
        event_bus = EventBus()
        published: list[WalletTrade] = []
        event_bus.subscribe("wallet_trade", lambda data: published.append(data))

        tracker = WalletTracker(
            _make_settings(copy_trade_min_trade_size=100.0),
            event_bus,
        )

        activities = [
            _make_activity(tx_hash="0xtx1", size=50.0),   # below threshold
            _make_activity(tx_hash="0xtx2", size=200.0),   # above threshold
        ]

        mock_resp = AsyncMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = AsyncMock(return_value=activities)
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = AsyncMock()
        mock_session.closed = False
        mock_session.get = MagicMock(return_value=mock_resp)
        tracker._session = mock_session

        await tracker._poll_wallet("0xabc123", seed=False)

        assert len(published) == 1
        assert published[0].size == 200.0
