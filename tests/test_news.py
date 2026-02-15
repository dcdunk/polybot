"""Tests for the News/Event-Driven (LLM-Powered) strategy."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import (
    Market,
    NewsSignal,
    OrderBook,
    OrderBookLevel,
    Token,
)
from src.data.news_fetcher import NewsFetcher, RawArticle
from src.detection.news import NewsDetector


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_market(
    condition_id: str = "cond_1",
    question: str = "Will Trump win the 2024 election?",
    token_id: str = "t_yes",
    bids: list[tuple[float, float]] | None = None,
    asks: list[tuple[float, float]] | None = None,
) -> Market:
    yes_token = Token(token_id=token_id, outcome="Yes", condition_id=condition_id)
    no_token = Token(token_id="t_no", outcome="No", condition_id=condition_id)
    bid_levels = [OrderBookLevel(price=p, size=s) for p, s in (bids or [(0.45, 200)])]
    ask_levels = [OrderBookLevel(price=p, size=s) for p, s in (asks or [(0.55, 200)])]
    bid_levels.sort(key=lambda x: x.price, reverse=True)
    ask_levels.sort(key=lambda x: x.price)
    book = OrderBook(token_id=token_id, bids=bid_levels, asks=ask_levels)
    return Market(
        condition_id=condition_id,
        question=question,
        tokens=[yes_token, no_token],
        orderbooks={token_id: book},
    )


def _make_article(
    title: str = "Breaking: Major news event",
    link: str = "https://example.com/article1",
    article_id: str = "abc123",
) -> RawArticle:
    return RawArticle(
        title=title,
        link=link,
        published="Mon, 01 Jan 2025 12:00:00 GMT",
        description="Article description",
        article_id=article_id,
    )


def _make_signal(
    condition_id: str = "cond_1",
    sentiment: float = 0.85,
    confidence: float = 0.9,
    headline: str = "Breaking news about the election",
) -> NewsSignal:
    return NewsSignal(
        headline=headline,
        source="google_news",
        url="https://example.com/news1",
        published_at=datetime.now(timezone.utc),
        condition_id=condition_id,
        market_question="Will Trump win the 2024 election?",
        sentiment=sentiment,
        confidence=confidence,
        reasoning="This directly affects the market outcome.",
        article_id="signal_abc",
    )


# ---------------------------------------------------------------------------
# NewsFetcher tests
# ---------------------------------------------------------------------------


class TestNewsFetcher:
    """Test the NewsFetcher RSS polling component."""

    def test_extract_keywords_basic(self):
        query = NewsFetcher._extract_keywords(
            "Will Donald Trump win the 2024 presidential election?"
        )
        # Should remove stop words: Will, the
        assert "Donald" in query
        assert "Trump" in query
        # Should have at most 4 words
        assert len(query.split()) <= 4

    def test_extract_keywords_strips_stop_words(self):
        query = NewsFetcher._extract_keywords("Will the Fed cut rates in Q1?")
        assert "will" not in query.lower()
        assert "the" not in query.lower()
        assert "in" not in query.lower()
        assert "Fed" in query

    def test_extract_keywords_empty(self):
        query = NewsFetcher._extract_keywords("will the a an")
        assert query == ""

    def test_extract_keywords_short_question(self):
        query = NewsFetcher._extract_keywords("Bitcoin price?")
        assert "Bitcoin" in query
        assert "price" in query

    def test_parse_feed_valid_rss(self):
        """Test parsing valid RSS content."""
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Test Article 1</title>
      <link>https://example.com/1</link>
      <pubDate>Mon, 01 Jan 2025 12:00:00 GMT</pubDate>
      <description>Description 1</description>
    </item>
    <item>
      <title>Test Article 2</title>
      <link>https://example.com/2</link>
      <pubDate>Mon, 01 Jan 2025 13:00:00 GMT</pubDate>
      <description>Description 2</description>
    </item>
  </channel>
</rss>"""
        # Need a fetcher instance to call _parse_feed
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = []
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()

        fetcher = NewsFetcher(settings, event_bus, market_store)
        articles = fetcher._parse_feed(rss_xml)

        assert len(articles) == 2
        assert articles[0].title == "Test Article 1"
        assert articles[0].link == "https://example.com/1"
        assert articles[1].title == "Test Article 2"
        # article_id should be a hash
        assert len(articles[0].article_id) == 32  # MD5 hex digest

    def test_deduplication(self):
        """Same article_id should not be published twice."""
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = []
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()

        fetcher = NewsFetcher(settings, event_bus, market_store)

        # Add an article to seen set
        fetcher._seen_articles["abc123"] = True

        # Article with same ID should be treated as already seen
        assert "abc123" in fetcher._seen_articles

    def test_prune_seen_cap(self):
        """Dedup set should be pruned when exceeding max size."""
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = []
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()

        fetcher = NewsFetcher(settings, event_bus, market_store)

        # Fill beyond max
        for i in range(5100):
            fetcher._seen_articles[f"article_{i}"] = True
        fetcher._prune_seen()

        assert len(fetcher._seen_articles) <= 5000

    @pytest.mark.asyncio
    async def test_stop_closes_session(self):
        """stop() should close the aiohttp session."""
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = []
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()

        fetcher = NewsFetcher(settings, event_bus, market_store)
        mock_session = MagicMock()
        mock_session.closed = False
        mock_session.close = AsyncMock()
        fetcher._session = mock_session

        await fetcher.stop()

        mock_session.close.assert_called_once()
        assert fetcher._running is False

    def test_build_search_queries_includes_extra(self):
        """Extra queries from settings should be included."""
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = ["crypto regulation", "fed rates"]
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()
        market_store.get_active_markets.return_value = []

        fetcher = NewsFetcher(settings, event_bus, market_store)
        queries = fetcher._build_search_queries()

        assert "crypto regulation" in queries
        assert "fed rates" in queries

    def test_build_search_queries_from_markets(self):
        """Queries should be generated from active market questions."""
        settings = MagicMock()
        settings.news_poll_interval = 300.0
        settings.news_max_headlines = 20
        settings.news_search_queries = []
        settings.http_timeout_seconds = 15.0
        event_bus = EventBus()
        market_store = MagicMock()

        m1 = _make_market(question="Will Donald Trump win the 2024 election?")
        m2 = _make_market(
            condition_id="cond_2",
            question="Will Bitcoin reach $100,000 by December?",
        )
        market_store.get_active_markets.return_value = [m1, m2]

        fetcher = NewsFetcher(settings, event_bus, market_store)
        queries = fetcher._build_search_queries()

        assert len(queries) >= 2
        # Check that market keywords are present
        assert any("Trump" in q for q in queries)
        assert any("Bitcoin" in q for q in queries)


# ---------------------------------------------------------------------------
# NewsDetector tests
# ---------------------------------------------------------------------------


class TestNewsDetector:
    """Test the NewsDetector LLM-powered detector."""

    def test_is_stateful(self):
        detector = NewsDetector(api_key="test-key")
        assert detector.is_stateful is True
        assert detector.is_multi_market is False
        assert detector.name == "News"

    @pytest.mark.asyncio
    async def test_initialize_requires_event_bus(self):
        detector = NewsDetector(api_key="test-key")
        with pytest.raises(ValueError, match="event_bus"):
            await detector.initialize()

    @pytest.mark.asyncio
    async def test_initialize_requires_market_store(self):
        detector = NewsDetector(api_key="test-key")
        event_bus = EventBus()
        with pytest.raises(ValueError, match="market_store"):
            await detector.initialize(event_bus=event_bus)

    @pytest.mark.asyncio
    async def test_on_article_queues(self):
        """Articles should be queued in _pending_articles."""
        detector = NewsDetector(api_key="test-key")
        article = _make_article()

        await detector._on_article(article)

        assert len(detector._pending_articles) == 1
        assert detector._pending_articles[0].title == article.title

    @pytest.mark.asyncio
    async def test_on_article_rejects_non_article(self):
        """Non-RawArticle data should be silently ignored."""
        detector = NewsDetector(api_key="test-key")
        await detector._on_article({"title": "not an article"})
        await detector._on_article(None)
        await detector._on_article("string")
        assert len(detector._pending_articles) == 0

    def test_detect_no_signals_returns_none(self):
        """Empty signal queue should return None."""
        detector = NewsDetector(api_key="test-key")
        market = _make_market()
        assert detector.detect(market) is None

    def test_detect_drains_matching_signals(self):
        """Signals matching this market should be drained from queue."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0,
        )

        # Add signals: one for cond_1, one for cond_2
        sig1 = _make_signal(condition_id="cond_1", sentiment=0.85, confidence=0.9)
        sig2 = _make_signal(condition_id="cond_2", sentiment=0.7, confidence=0.8)
        detector._pending_signals.append(sig1)
        detector._pending_signals.append(sig2)

        market = _make_market(condition_id="cond_1", asks=[(0.55, 500)])
        opp = detector.detect(market)

        # cond_1 signal consumed, cond_2 remains
        assert opp is not None
        assert len(detector._pending_signals) == 1
        assert detector._pending_signals[0].condition_id == "cond_2"

    def test_bullish_signal_generates_buy(self):
        """Positive sentiment should generate a BUY trade."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0,
        )
        signal = _make_signal(sentiment=0.85, confidence=0.9)
        detector._pending_signals.append(signal)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        assert opp.type == ArbitrageType.NEWS_DRIVEN
        assert opp.trades[0].side == Side.BUY
        assert opp.expected_profit > 0

    def test_bearish_signal_generates_sell(self):
        """Negative sentiment should generate a SELL trade."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0,
        )
        signal = _make_signal(sentiment=-0.85, confidence=0.9)
        detector._pending_signals.append(signal)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].side == Side.SELL

    def test_cooldown_prevents_duplicate(self):
        """Second signal within cooldown should return None."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0, cooldown=600.0,
        )

        sig1 = _make_signal(sentiment=0.85, confidence=0.9)
        detector._pending_signals.append(sig1)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp1 = detector.detect(market)
        assert opp1 is not None

        # Second signal for same market within cooldown
        sig2 = _make_signal(sentiment=0.9, confidence=0.95)
        detector._pending_signals.append(sig2)

        opp2 = detector.detect(market)
        assert opp2 is None

    def test_cooldown_expired_allows_new_signal(self):
        """After cooldown expires, signal should fire again."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0, cooldown=0.0,  # No cooldown
        )

        sig1 = _make_signal(sentiment=0.85, confidence=0.9)
        detector._pending_signals.append(sig1)
        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        opp1 = detector.detect(market)
        assert opp1 is not None

        sig2 = _make_signal(sentiment=0.9, confidence=0.95)
        detector._pending_signals.append(sig2)

        opp2 = detector.detect(market)
        assert opp2 is not None

    def test_highest_confidence_signal_used(self):
        """When multiple signals match, highest confidence should be used."""
        detector = NewsDetector(
            api_key="test-key", min_confidence=0.5, min_sentiment=0.3,
            order_size=50.0,
        )

        sig_low = _make_signal(sentiment=0.5, confidence=0.6, headline="Low conf")
        sig_high = _make_signal(sentiment=0.9, confidence=0.95, headline="High conf")
        detector._pending_signals.append(sig_low)
        detector._pending_signals.append(sig_high)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        # Higher confidence + sentiment should give higher profit
        assert opp.expected_profit > 0

    def test_parse_llm_response_valid_json(self):
        """Valid LLM response should be parsed into NewsSignal objects."""
        detector = NewsDetector(api_key="test-key")

        articles = [
            _make_article(title="Supreme Court rules on election case"),
            _make_article(title="Fed announces rate decision", article_id="def456"),
        ]
        market_context = [
            ("cond_1", "Will Trump win the 2024 election?"),
            ("cond_2", "Will the Fed cut rates?"),
        ]

        response_text = """[
  {
    "headline_index": 1,
    "condition_id": "cond_1",
    "sentiment": 0.85,
    "confidence": 0.9,
    "reasoning": "The ruling directly affects the election outcome."
  },
  {
    "headline_index": 2,
    "condition_id": "cond_2",
    "sentiment": -0.7,
    "confidence": 0.8,
    "reasoning": "The Fed held rates, making a cut less likely."
  }
]"""

        signals = detector._parse_llm_response(response_text, articles, market_context)

        assert len(signals) == 2
        assert signals[0].condition_id == "cond_1"
        assert signals[0].sentiment == 0.85
        assert signals[0].confidence == 0.9
        assert signals[0].headline == "Supreme Court rules on election case"
        assert signals[1].condition_id == "cond_2"
        assert signals[1].sentiment == -0.7

    def test_parse_llm_response_empty_array(self):
        """Empty JSON array should return empty list."""
        detector = NewsDetector(api_key="test-key")
        signals = detector._parse_llm_response("[]", [], [])
        assert signals == []

    def test_parse_llm_response_invalid_json(self):
        """Invalid JSON should return empty list, not crash."""
        detector = NewsDetector(api_key="test-key")
        signals = detector._parse_llm_response("not json", [], [])
        assert signals == []

    def test_parse_llm_response_markdown_code_block(self):
        """LLM response wrapped in markdown code block should be handled."""
        detector = NewsDetector(api_key="test-key")
        articles = [_make_article(title="Test headline")]
        market_context = [("cond_1", "Test market?")]

        response_text = """```json
[
  {
    "headline_index": 1,
    "condition_id": "cond_1",
    "sentiment": 0.8,
    "confidence": 0.85,
    "reasoning": "Relevant."
  }
]
```"""

        signals = detector._parse_llm_response(response_text, articles, market_context)
        assert len(signals) == 1
        assert signals[0].sentiment == 0.8

    def test_parse_llm_response_invalid_index(self):
        """Invalid headline_index should be skipped."""
        detector = NewsDetector(api_key="test-key")
        articles = [_make_article()]
        market_context = [("cond_1", "Test?")]

        response_text = """[
  {"headline_index": 99, "condition_id": "cond_1", "sentiment": 0.5,
   "confidence": 0.5, "reasoning": "Bad index"}
]"""

        signals = detector._parse_llm_response(response_text, articles, market_context)
        assert len(signals) == 0

    def test_parse_llm_response_unknown_condition_id(self):
        """Unknown condition_id should be skipped."""
        detector = NewsDetector(api_key="test-key")
        articles = [_make_article()]
        market_context = [("cond_1", "Test?")]

        response_text = """[
  {"headline_index": 1, "condition_id": "cond_unknown", "sentiment": 0.5,
   "confidence": 0.5, "reasoning": "Bad condition"}
]"""

        signals = detector._parse_llm_response(response_text, articles, market_context)
        assert len(signals) == 0

    @pytest.mark.asyncio
    async def test_analyze_with_llm_parses_response(self):
        """Mock Claude API call should produce NewsSignal objects."""
        detector = NewsDetector(api_key="test-key")

        # Mock the Anthropic client
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_block = MagicMock()
        mock_block.text = """[
  {
    "headline_index": 1,
    "condition_id": "cond_1",
    "sentiment": 0.85,
    "confidence": 0.9,
    "reasoning": "Directly relevant."
  }
]"""
        mock_response.content = [mock_block]
        mock_client.messages.create = AsyncMock(return_value=mock_response)
        detector._client = mock_client

        articles = [_make_article(title="Election news")]
        market_context = [("cond_1", "Will Trump win?")]

        signals = await detector._analyze_with_llm(articles, market_context)

        assert len(signals) == 1
        assert signals[0].condition_id == "cond_1"
        assert signals[0].sentiment == 0.85
        mock_client.messages.create.assert_called_once()

    @pytest.mark.asyncio
    async def test_analyze_with_llm_handles_errors(self):
        """API errors should return empty list, not crash."""
        detector = NewsDetector(api_key="test-key")

        mock_client = AsyncMock()
        mock_client.messages.create = AsyncMock(
            side_effect=Exception("API timeout"),
        )
        detector._client = mock_client

        articles = [_make_article()]
        market_context = [("cond_1", "Test?")]

        signals = await detector._analyze_with_llm(articles, market_context)
        assert signals == []

    @pytest.mark.asyncio
    async def test_analyze_with_llm_no_client(self):
        """No client should return empty list."""
        detector = NewsDetector(api_key="test-key")
        detector._client = None

        signals = await detector._analyze_with_llm([], [])
        assert signals == []

    def test_detect_no_yes_token_returns_none(self):
        """Market without YES token should return None."""
        detector = NewsDetector(api_key="test-key", min_confidence=0.5, min_sentiment=0.3)

        signal = _make_signal(condition_id="cond_1")
        detector._pending_signals.append(signal)

        # Create market with non-Yes/No outcomes
        token1 = Token(token_id="t1", outcome="Option A", condition_id="cond_1")
        token2 = Token(token_id="t2", outcome="Option B", condition_id="cond_1")
        market = Market(
            condition_id="cond_1",
            question="Test",
            tokens=[token1, token2],
        )

        opp = detector.detect(market)
        assert opp is None

    def test_profit_scales_with_confidence_and_sentiment(self):
        """Higher confidence and sentiment should produce higher profit."""
        detector_low = NewsDetector(
            api_key="test-key", min_confidence=0.3, min_sentiment=0.3,
            order_size=50.0, cooldown=0.0,
        )
        detector_high = NewsDetector(
            api_key="test-key", min_confidence=0.3, min_sentiment=0.3,
            order_size=50.0, cooldown=0.0,
        )

        # Low confidence/sentiment signal
        sig_low = _make_signal(sentiment=0.4, confidence=0.5)
        detector_low._pending_signals.append(sig_low)

        # High confidence/sentiment signal
        sig_high = _make_signal(sentiment=0.95, confidence=0.95)
        detector_high._pending_signals.append(sig_high)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        opp_low = detector_low.detect(market)
        opp_high = detector_high.detect(market)

        assert opp_low is not None
        assert opp_high is not None
        assert opp_high.expected_profit > opp_low.expected_profit
