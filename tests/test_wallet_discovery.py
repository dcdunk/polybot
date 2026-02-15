"""Tests for WalletDiscovery and WalletTracker.update_wallets()."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.events import EventBus
from src.data.wallet_discovery import WalletDiscovery, PERIOD_WEIGHTS
from src.data.wallet_tracker import WalletTracker


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_settings(**overrides):
    """Create a minimal Settings-like object."""
    defaults = {
        "copy_trade_wallets": [],
        "copy_trade_poll_interval": 10.0,
        "copy_trade_min_trade_size": 50.0,
        "http_timeout_seconds": 15.0,
        "discovery_wallet_count": 5,
        "discovery_refresh_hours": 6.0,
        "discovery_min_pnl": 1000.0,
    }
    defaults.update(overrides)
    s = MagicMock()
    for k, v in defaults.items():
        setattr(s, k, v)
    return s


def _make_leaderboard_entry(
    rank: int,
    wallet: str,
    pnl: float,
    vol: float = 100000.0,
) -> dict:
    return {
        "rank": str(rank),
        "proxyWallet": wallet,
        "userName": f"user_{wallet[:6]}",
        "xUsername": "",
        "verifiedBadge": False,
        "vol": vol,
        "pnl": pnl,
        "profileImage": "",
    }


# ---------------------------------------------------------------------------
# WalletDiscovery._score_wallets()
# ---------------------------------------------------------------------------

class TestScoreWallets:
    """Test the scoring algorithm."""

    def test_multi_period_scores_higher(self):
        """A wallet in all 3 periods should score higher than one in 1."""
        discovery = WalletDiscovery(_make_settings(), MagicMock())

        rankings = {
            "0xmulti": {
                "WEEK": (1, 5000.0),
                "MONTH": (1, 5000.0),
                "ALL": (1, 5000.0),
            },
            "0xsingle": {
                "WEEK": (1, 5000.0),
            },
        }
        scored = discovery._score_wallets(rankings)
        scores = {w: s for w, s in scored}

        assert scores["0xmulti"] > scores["0xsingle"]

    def test_rank_1_beats_rank_10(self):
        """Higher rank (lower number) should yield higher score."""
        discovery = WalletDiscovery(_make_settings(), MagicMock())

        rankings = {
            "0xrank1": {"WEEK": (1, 5000.0)},
            "0xrank10": {"WEEK": (10, 5000.0)},
        }
        scored = discovery._score_wallets(rankings)
        scores = {w: s for w, s in scored}

        assert scores["0xrank1"] > scores["0xrank10"]

    def test_score_formula(self):
        """Verify exact score calculation."""
        discovery = WalletDiscovery(_make_settings(), MagicMock())

        rankings = {
            "0xwallet": {
                "WEEK": (1, 5000.0),    # 0.4 * 1/1 = 0.4
                "MONTH": (2, 5000.0),   # 0.4 * 1/2 = 0.2
                "ALL": (5, 5000.0),     # 0.2 * 1/5 = 0.04
            },
        }
        scored = discovery._score_wallets(rankings)
        assert scored[0][0] == "0xwallet"
        assert scored[0][1] == pytest.approx(0.64)

    def test_sorted_descending(self):
        """Results should be sorted highest score first."""
        discovery = WalletDiscovery(_make_settings(), MagicMock())

        rankings = {
            "0xlow": {"WEEK": (50, 5000.0)},
            "0xhigh": {"WEEK": (1, 5000.0)},
            "0xmid": {"WEEK": (10, 5000.0)},
        }
        scored = discovery._score_wallets(rankings)
        wallets = [w for w, _ in scored]
        assert wallets == ["0xhigh", "0xmid", "0xlow"]

    def test_empty_rankings(self):
        """Empty rankings should return empty list."""
        discovery = WalletDiscovery(_make_settings(), MagicMock())
        scored = discovery._score_wallets({})
        assert scored == []


# ---------------------------------------------------------------------------
# WalletDiscovery._refresh()
# ---------------------------------------------------------------------------

class TestRefresh:
    """Test the refresh logic (fetch → score → update tracker)."""

    @pytest.mark.asyncio
    async def test_min_pnl_filter(self):
        """Wallets below min_pnl should be excluded."""
        tracker = MagicMock()
        tracker.update_wallets = AsyncMock()

        settings = _make_settings(discovery_min_pnl=5000.0, discovery_wallet_count=10)
        discovery = WalletDiscovery(settings, tracker)

        # Mock leaderboard: one above threshold, one below
        async def mock_fetch(period, limit=50):
            return [
                _make_leaderboard_entry(1, "0xrich", pnl=10000.0),
                _make_leaderboard_entry(2, "0xpoor", pnl=500.0),
            ]

        discovery._fetch_leaderboard = mock_fetch  # type: ignore

        await discovery._refresh()

        tracker.update_wallets.assert_called_once()
        wallets = tracker.update_wallets.call_args[0][0]
        assert "0xrich" in wallets
        assert "0xpoor" not in wallets

    @pytest.mark.asyncio
    async def test_manual_wallets_always_included(self):
        """User-configured wallets should survive discovery refresh."""
        tracker = MagicMock()
        tracker.update_wallets = AsyncMock()

        settings = _make_settings(
            copy_trade_wallets=["0xmanual1", "0xmanual2"],
            discovery_wallet_count=2,
            discovery_min_pnl=100.0,
        )
        discovery = WalletDiscovery(settings, tracker)

        async def mock_fetch(period, limit=50):
            return [
                _make_leaderboard_entry(1, "0xdiscovered", pnl=50000.0),
            ]

        discovery._fetch_leaderboard = mock_fetch  # type: ignore

        await discovery._refresh()

        wallets = tracker.update_wallets.call_args[0][0]
        assert "0xmanual1" in wallets
        assert "0xmanual2" in wallets
        assert "0xdiscovered" in wallets

    @pytest.mark.asyncio
    async def test_wallet_count_limit(self):
        """Should only select top N discovered wallets."""
        tracker = MagicMock()
        tracker.update_wallets = AsyncMock()

        settings = _make_settings(
            discovery_wallet_count=2,
            discovery_min_pnl=100.0,
        )
        discovery = WalletDiscovery(settings, tracker)

        async def mock_fetch(period, limit=50):
            return [
                _make_leaderboard_entry(1, "0xfirst", pnl=50000.0),
                _make_leaderboard_entry(2, "0xsecond", pnl=40000.0),
                _make_leaderboard_entry(3, "0xthird", pnl=30000.0),
            ]

        discovery._fetch_leaderboard = mock_fetch  # type: ignore

        await discovery._refresh()

        wallets = tracker.update_wallets.call_args[0][0]
        assert "0xfirst" in wallets
        assert "0xsecond" in wallets
        assert "0xthird" not in wallets

    @pytest.mark.asyncio
    async def test_empty_leaderboard(self):
        """Empty leaderboard should still include manual wallets."""
        tracker = MagicMock()
        tracker.update_wallets = AsyncMock()

        settings = _make_settings(
            copy_trade_wallets=["0xmanual"],
            discovery_wallet_count=5,
        )
        discovery = WalletDiscovery(settings, tracker)

        async def mock_fetch(period, limit=50):
            return []

        discovery._fetch_leaderboard = mock_fetch  # type: ignore

        await discovery._refresh()

        wallets = tracker.update_wallets.call_args[0][0]
        assert wallets == ["0xmanual"]


# ---------------------------------------------------------------------------
# WalletTracker.update_wallets()
# ---------------------------------------------------------------------------

class TestWalletTrackerUpdate:
    """Test dynamic wallet list updates."""

    @pytest.mark.asyncio
    async def test_adds_new_wallets(self):
        """New wallets should be added and seeded."""
        settings = _make_settings(copy_trade_wallets=["0xoriginal"])
        tracker = WalletTracker(settings, EventBus())

        # Mock _poll_wallet to avoid real HTTP
        tracker._poll_wallet = AsyncMock()  # type: ignore

        await tracker.update_wallets(["0xoriginal", "0xnew1"])

        assert "0xnew1" in tracker._wallets
        assert "0xnew1" in tracker._seen_trades
        # Should have seeded the new wallet
        tracker._poll_wallet.assert_called_once_with("0xnew1", seed=True)

    @pytest.mark.asyncio
    async def test_removes_old_wallets(self):
        """Removed wallets should be cleaned up."""
        settings = _make_settings(copy_trade_wallets=["0xa", "0xb"])
        tracker = WalletTracker(settings, EventBus())
        tracker._poll_wallet = AsyncMock()  # type: ignore

        await tracker.update_wallets(["0xa"])

        assert "0xb" not in tracker._wallets
        assert "0xb" not in tracker._seen_trades
        assert "0xa" in tracker._wallets

    @pytest.mark.asyncio
    async def test_preserves_existing(self):
        """Existing wallets should not be re-seeded."""
        settings = _make_settings(copy_trade_wallets=["0xkeep"])
        tracker = WalletTracker(settings, EventBus())
        tracker._seen_trades["0xkeep"].add("0xtx_existing")
        tracker._poll_wallet = AsyncMock()  # type: ignore

        await tracker.update_wallets(["0xkeep"])

        # Should not have called _poll_wallet (no changes)
        tracker._poll_wallet.assert_not_called()
        # Existing dedup set should be preserved
        assert "0xtx_existing" in tracker._seen_trades["0xkeep"]

    @pytest.mark.asyncio
    async def test_no_change_is_noop(self):
        """No changes should be a no-op."""
        settings = _make_settings(copy_trade_wallets=["0xa", "0xb"])
        tracker = WalletTracker(settings, EventBus())
        tracker._poll_wallet = AsyncMock()  # type: ignore

        await tracker.update_wallets(["0xa", "0xb"])

        tracker._poll_wallet.assert_not_called()
        assert set(tracker._wallets) == {"0xa", "0xb"}
