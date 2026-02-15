"""Google News RSS fetcher for the news/event-driven strategy.

Polls Google News RSS feeds for breaking headlines, deduplicates
articles, and publishes "news_article" events to the EventBus.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp
import feedparser

from config.settings import Settings
from src.core.events import EventBus
from src.data.market_store import MarketStore

logger = logging.getLogger(__name__)

GOOGLE_NEWS_TOP = "https://news.google.com/rss"
GOOGLE_NEWS_SEARCH = "https://news.google.com/rss/search"

# Words to strip when extracting search queries from market questions
STOP_WORDS = frozenset({
    "will", "the", "a", "an", "be", "is", "in", "of", "to", "by",
    "for", "on", "at", "with", "has", "have", "had", "do", "does",
    "did", "it", "its", "this", "that", "and", "or", "not", "no",
    "yes", "if", "as", "are", "was", "were", "been", "being", "what",
    "who", "how", "when", "where", "which", "than", "more", "before",
    "after", "during", "between", "any", "each", "all", "most", "some",
    "there", "their", "they", "them", "about", "from",
})

MAX_SEEN_ARTICLES = 5000


@dataclass
class RawArticle:
    """A raw news article parsed from an RSS feed."""

    title: str
    link: str
    published: str  # RFC 822 date string from RSS
    description: str
    article_id: str  # Hash of title + link for deduplication


class NewsFetcher:
    """Polls Google News RSS feeds for breaking headlines.

    Runs as a long-lived async task. Fetches top headlines and
    market-specific keyword searches, deduplicates articles, and
    publishes "news_article" events to the EventBus.

    Follows the same lifecycle pattern as WalletTracker/WalletDiscovery.
    """

    def __init__(
        self,
        settings: Settings,
        event_bus: EventBus,
        market_store: MarketStore,
    ) -> None:
        self._event_bus = event_bus
        self._market_store = market_store
        self._poll_interval = settings.news_poll_interval
        self._max_headlines = settings.news_max_headlines
        self._extra_queries = list(settings.news_search_queries)
        self._timeout = settings.http_timeout_seconds
        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False

        # Ordered dict for LRU-style dedup: article_id -> True
        self._seen_articles: OrderedDict[str, bool] = OrderedDict()

    async def _get_session(self) -> aiohttp.ClientSession:
        """Lazy-init aiohttp session."""
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            self._session = aiohttp.ClientSession(
                headers={
                    "Accept": "application/xml",
                    "User-Agent": "PolymarketBot/1.0",
                },
                timeout=timeout,
            )
        return self._session

    async def run(self) -> None:
        """Main loop: fetch RSS → parse → deduplicate → publish events.

        First pass seeds the dedup set without publishing events,
        then enters the polling loop.
        """
        self._running = True
        logger.info(
            "NewsFetcher started, poll_interval=%.0fs, max_headlines=%d",
            self._poll_interval,
            self._max_headlines,
        )

        # Seed: fetch current headlines without publishing events
        try:
            await self._poll(seed=True)
        except Exception:
            logger.exception("Error seeding news feeds")

        logger.info(
            "NewsFetcher seeded with %d articles, entering polling loop",
            len(self._seen_articles),
        )

        while self._running:
            await asyncio.sleep(self._poll_interval)
            if not self._running:
                break
            try:
                await self._poll(seed=False)
            except Exception:
                logger.exception("Error polling news feeds")

    async def stop(self) -> None:
        """Stop the polling loop and close the HTTP session."""
        self._running = False
        if self._session and not self._session.closed:
            await self._session.close()
        logger.info("NewsFetcher stopped")

    async def _poll(self, seed: bool = False) -> None:
        """Fetch headlines from multiple feeds and publish new articles."""
        all_articles: list[RawArticle] = []

        # 1. Fetch top headlines
        top_articles = await self._fetch_feed(GOOGLE_NEWS_TOP, {"hl": "en-US", "gl": "US", "ceid": "US:en"})
        all_articles.extend(top_articles)

        # 2. Build keyword queries from active markets + extra queries
        queries = self._build_search_queries()
        for query in queries[:10]:  # Limit to 10 keyword feeds per cycle
            if not self._running:
                break
            articles = await self._fetch_feed(
                GOOGLE_NEWS_SEARCH,
                {"q": f"{query} when:1h", "hl": "en-US", "gl": "US", "ceid": "US:en"},
            )
            all_articles.extend(articles)

            # Brief delay between feed requests to avoid rate limits
            await asyncio.sleep(1.0)

        # 3. Deduplicate and publish
        new_count = 0
        for article in all_articles:
            if article.article_id in self._seen_articles:
                continue

            # Record in dedup set
            self._seen_articles[article.article_id] = True
            self._prune_seen()

            # During seeding, record IDs but don't publish events
            if seed:
                continue

            new_count += 1
            await self._event_bus.publish("news_article", article)

        if new_count > 0:
            logger.info(
                "NewsFetcher: published %d new articles (total seen: %d)",
                new_count,
                len(self._seen_articles),
            )

    async def _fetch_feed(
        self,
        url: str,
        params: dict[str, str],
    ) -> list[RawArticle]:
        """Fetch and parse an RSS feed, returning RawArticle objects."""
        session = await self._get_session()
        try:
            async with session.get(url, params=params) as resp:
                resp.raise_for_status()
                content = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            logger.warning("Failed to fetch feed %s: %s", url, e)
            return []

        return self._parse_feed(content)

    def _parse_feed(self, content: str) -> list[RawArticle]:
        """Parse RSS XML content into RawArticle objects."""
        feed = feedparser.parse(content)
        articles: list[RawArticle] = []

        for entry in feed.entries:
            title = entry.get("title", "").strip()
            link = entry.get("link", "").strip()
            if not title or not link:
                continue

            article_id = hashlib.md5(
                f"{title}:{link}".encode("utf-8"),
            ).hexdigest()

            articles.append(
                RawArticle(
                    title=title,
                    link=link,
                    published=entry.get("published", ""),
                    description=entry.get("summary", ""),
                    article_id=article_id,
                )
            )

        return articles

    def _build_search_queries(self) -> list[str]:
        """Extract search queries from active market questions.

        Example: "Will Donald Trump win the 2024 election?"
                → "Donald Trump 2024 election"

        Also includes user-configured extra queries.
        """
        queries: list[str] = list(self._extra_queries)

        markets = self._market_store.get_active_markets()
        for market in markets:
            query = self._extract_keywords(market.question)
            if query and query not in queries:
                queries.append(query)

        return queries

    @staticmethod
    def _extract_keywords(question: str) -> str:
        """Extract key terms from a market question.

        Removes stop words and punctuation, returns top 4 keywords.
        """
        # Remove punctuation and split
        cleaned = "".join(
            c if c.isalnum() or c.isspace() else " " for c in question
        )
        words = cleaned.split()

        # Filter stop words, keep words with 2+ chars
        keywords = [
            w for w in words
            if w.lower() not in STOP_WORDS and len(w) >= 2
        ]

        # Take top 4 keywords
        return " ".join(keywords[:4])

    def _prune_seen(self) -> None:
        """Prune the dedup set if it exceeds max size."""
        while len(self._seen_articles) > MAX_SEEN_ARTICLES:
            self._seen_articles.popitem(last=False)  # Remove oldest
