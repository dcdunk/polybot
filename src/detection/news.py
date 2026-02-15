"""News/Event-Driven detector powered by LLM headline analysis.

Monitors breaking news via NewsFetcher, uses Claude to match headlines
to active Polymarket markets, and generates directional trade signals
when the LLM identifies a high-confidence impact on a market.

Architecture:
- NewsFetcher publishes "news_article" events (RawArticle)
- This detector queues articles, runs periodic LLM batch analysis
- LLM returns structured JSON matching headlines → markets with sentiment
- Matching signals are queued and drained by detect() (CopyTrade pattern)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import (
    ArbitrageOpportunity,
    Market,
    NewsSignal,
    PlannedTrade,
)
from src.data.market_store import MarketStore
from src.data.news_fetcher import RawArticle
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)

# LLM analysis interval — check for pending articles every 30 seconds
ANALYSIS_INTERVAL = 30.0


class NewsDetector(BaseDetector):
    """Detects trading opportunities by matching news to markets via LLM.

    Subscribes to "news_article" events from NewsFetcher. Articles
    accumulate in a queue. A background coroutine periodically batches
    them and calls Claude to assess which active markets are affected.
    High-confidence matches become NewsSignal objects in the signal queue,
    consumed by detect() during the scan cycle.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-20250514",
        max_headlines: int = 20,
        min_confidence: float = 0.7,
        min_sentiment: float = 0.6,
        order_size: float = 50.0,
        cooldown: float = 600.0,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._max_headlines = max_headlines
        self._min_confidence = min_confidence
        self._min_sentiment = min_sentiment
        self._order_size = order_size
        self._cooldown = cooldown

        # Queues
        self._pending_articles: deque[RawArticle] = deque(maxlen=500)
        self._pending_signals: deque[NewsSignal] = deque(maxlen=200)

        # Cooldown tracking: condition_id -> last signal time
        self._last_signal: dict[str, float] = {}

        # References set during initialize()
        self._event_bus: Optional[EventBus] = None
        self._market_store: Optional[MarketStore] = None
        self._analysis_task: Optional[asyncio.Task[None]] = None
        self._client: Any = None  # anthropic.AsyncAnthropic

    @property
    def name(self) -> str:
        return "News"

    @property
    def is_stateful(self) -> bool:
        return True

    @property
    def is_multi_market(self) -> bool:
        return False

    async def initialize(self, **kwargs: Any) -> None:
        """Subscribe to news_article events and start background analyzer."""
        event_bus: Optional[EventBus] = kwargs.get("event_bus")
        market_store: Optional[MarketStore] = kwargs.get("market_store")

        if event_bus is None:
            raise ValueError("NewsDetector requires event_bus for initialization")
        if market_store is None:
            raise ValueError("NewsDetector requires market_store for initialization")

        self._event_bus = event_bus
        self._market_store = market_store

        event_bus.subscribe("news_article", self._on_article)

        # Initialize Anthropic client
        import anthropic

        self._client = anthropic.AsyncAnthropic(api_key=self._api_key)

        # Start background analysis loop
        self._analysis_task = asyncio.create_task(self._analysis_loop())

        logger.info(
            "NewsDetector initialized, model=%s, min_confidence=%.2f",
            self._model,
            self._min_confidence,
        )

    async def _on_article(self, data: Any) -> None:
        """Handle incoming news_article events from NewsFetcher."""
        if not isinstance(data, RawArticle):
            return
        self._pending_articles.append(data)
        logger.debug("Queued article: %s", data.title[:80])

    async def _analysis_loop(self) -> None:
        """Periodically analyze accumulated articles via LLM.

        Runs as a background coroutine alongside the main detection loop.
        Drains pending articles, sends them to Claude with active market
        context, and queues resulting NewsSignal objects.
        """
        while True:
            try:
                await asyncio.sleep(ANALYSIS_INTERVAL)

                if not self._pending_articles:
                    continue

                # Drain articles (up to max)
                articles: list[RawArticle] = []
                while self._pending_articles and len(articles) < self._max_headlines:
                    articles.append(self._pending_articles.popleft())

                if not articles:
                    continue

                # Get active markets for LLM context
                if self._market_store is None:
                    continue
                markets = self._market_store.get_active_markets()
                if not markets:
                    continue

                market_context = [
                    (m.condition_id, m.question) for m in markets
                ]

                logger.info(
                    "NewsDetector: analyzing %d articles against %d markets",
                    len(articles),
                    len(market_context),
                )

                # Call LLM
                signals = await self._analyze_with_llm(articles, market_context)

                # Queue valid signals
                for signal in signals:
                    if (
                        signal.confidence >= self._min_confidence
                        and abs(signal.sentiment) >= self._min_sentiment
                    ):
                        self._pending_signals.append(signal)
                        logger.info(
                            "News signal: \"%s\" → %s | sentiment=%.2f "
                            "confidence=%.2f",
                            signal.headline[:60],
                            signal.market_question[:50],
                            signal.sentiment,
                            signal.confidence,
                        )

            except asyncio.CancelledError:
                logger.info("NewsDetector analysis loop cancelled")
                break
            except Exception:
                logger.exception("Error in news analysis loop")

    async def _analyze_with_llm(
        self,
        articles: list[RawArticle],
        market_context: list[tuple[str, str]],
    ) -> list[NewsSignal]:
        """Use Claude to match news articles to active markets.

        Sends a batch of headlines + active market questions to Claude.
        Returns structured NewsSignal objects for each match.
        """
        if self._client is None:
            return []

        # Build the prompt
        headlines_text = "\n".join(
            f"{i + 1}. \"{article.title}\""
            for i, article in enumerate(articles)
        )

        markets_text = "\n".join(
            f"- [{cid}] \"{question}\""
            for cid, question in market_context
        )

        prompt = f"""You are a prediction market analyst. Given these news headlines and active \
prediction markets, identify which headlines are directly relevant to which markets and how they \
affect the likely outcome.

HEADLINES:
{headlines_text}

ACTIVE MARKETS:
{markets_text}

For each relevant headline-market pair, respond with a JSON array. Each element should have:
- "headline_index": (1-based index of the headline)
- "condition_id": (the market condition ID in brackets)
- "sentiment": (float from -1.0 to +1.0, where +1.0 means the headline makes YES much more \
likely, -1.0 means it makes NO much more likely)
- "confidence": (float from 0.0 to 1.0, how confident you are this headline materially affects \
this market)
- "reasoning": (brief explanation, 1-2 sentences)

Rules:
- Only include matches where the headline DIRECTLY and MATERIALLY affects the market outcome
- Do not include tangential or loosely related matches
- Be conservative with confidence scores
- Return an empty array [] if no headlines are relevant to any market

Respond with ONLY the JSON array, no other text."""

        try:
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=2000,
                messages=[{"role": "user", "content": prompt}],
            )

            # Extract text from response
            response_text = ""
            for block in response.content:
                if hasattr(block, "text"):
                    response_text += block.text

            return self._parse_llm_response(response_text, articles, market_context)

        except Exception as e:
            logger.warning("LLM analysis failed: %s", e)
            return []

    def _parse_llm_response(
        self,
        response_text: str,
        articles: list[RawArticle],
        market_context: list[tuple[str, str]],
    ) -> list[NewsSignal]:
        """Parse Claude's JSON response into NewsSignal objects."""
        signals: list[NewsSignal] = []

        # Try to extract JSON array from response
        text = response_text.strip()
        # Handle possible markdown code blocks
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(
                line for line in lines
                if not line.strip().startswith("```")
            )

        try:
            matches = json.loads(text)
        except json.JSONDecodeError:
            logger.warning(
                "Failed to parse LLM response as JSON: %s",
                text[:200],
            )
            return []

        if not isinstance(matches, list):
            return []

        # Build lookup for market questions
        market_lookup: dict[str, str] = {
            cid: question for cid, question in market_context
        }

        for match in matches:
            try:
                idx = int(match.get("headline_index", 0)) - 1  # 1-based → 0-based
                condition_id = str(match.get("condition_id", ""))
                sentiment = float(match.get("sentiment", 0))
                confidence = float(match.get("confidence", 0))
                reasoning = str(match.get("reasoning", ""))

                # Validate
                if idx < 0 or idx >= len(articles):
                    continue
                if condition_id not in market_lookup:
                    continue
                if not (-1.0 <= sentiment <= 1.0):
                    continue
                if not (0.0 <= confidence <= 1.0):
                    continue

                article = articles[idx]
                signals.append(
                    NewsSignal(
                        headline=article.title,
                        source="google_news",
                        url=article.link,
                        published_at=datetime.now(timezone.utc),
                        condition_id=condition_id,
                        market_question=market_lookup[condition_id],
                        sentiment=sentiment,
                        confidence=confidence,
                        reasoning=reasoning,
                        article_id=article.article_id,
                    )
                )
            except (ValueError, TypeError, KeyError):
                continue

        return signals

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check pending signals for this market and generate a trade.

        Called once per market per scan cycle. Drains matching signals
        from the pending queue (same pattern as CopyTradeDetector).
        """
        if not self._pending_signals:
            return None

        # Drain signals matching this market
        matching: list[NewsSignal] = []
        remaining: deque[NewsSignal] = deque()

        for signal in self._pending_signals:
            if signal.condition_id == market.condition_id:
                matching.append(signal)
            else:
                remaining.append(signal)

        self._pending_signals = remaining

        if not matching:
            return None

        # Use the highest-confidence signal
        signal = max(matching, key=lambda s: s.confidence)

        # Cooldown check
        now = time.monotonic()
        last = self._last_signal.get(market.condition_id, 0.0)
        if now - last < self._cooldown:
            logger.debug(
                "News cooldown active for %s (%.0fs remaining)",
                market.condition_id[:20],
                self._cooldown - (now - last),
            )
            return None

        # Determine trade direction from sentiment
        # positive sentiment → YES more likely → BUY YES token
        # negative sentiment → NO more likely → SELL YES token (or BUY NO)
        yes_token = market.yes_token
        if yes_token is None:
            return None

        if signal.sentiment > 0:
            side = Side.BUY
        else:
            side = Side.SELL

        # Get order book and simulate fill
        book = market.get_orderbook(yes_token.token_id)
        if book is None:
            return None

        if side == Side.BUY:
            if not book.asks:
                return None
            vwap, fillable = book.simulate_buy(self._order_size)
        else:
            if not book.bids:
                return None
            vwap, fillable = book.simulate_sell(self._order_size)

        if fillable <= 0:
            return None

        fill_size = min(self._order_size, fillable)
        fill_cost = vwap * fill_size

        # Profit estimation: scale by confidence and sentiment strength
        # Higher confidence + stronger sentiment → higher expected edge
        edge_pct = abs(signal.sentiment) * signal.confidence * 0.05  # up to 5% edge
        expected_profit = fill_cost * edge_pct

        if expected_profit <= 0:
            return None

        # Record cooldown
        self._last_signal[market.condition_id] = now

        logger.info(
            "News trade: \"%s\" → %s %s %.0f@%.4f | "
            "sentiment=%.2f confidence=%.2f profit=$%.2f",
            signal.headline[:50],
            side.value,
            market.question[:40],
            fill_size,
            vwap,
            signal.sentiment,
            signal.confidence,
            expected_profit,
        )

        trade = PlannedTrade(
            token_id=yes_token.token_id,
            condition_id=market.condition_id,
            side=side,
            size=fill_size,
            limit_price=vwap,
            expected_fill_price=vwap,
        )

        return ArbitrageOpportunity(
            type=ArbitrageType.NEWS_DRIVEN,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=expected_profit,
            expected_cost=fill_cost if side == Side.BUY else 0.0,
            liquidity_available=fillable,
        )

    async def cleanup(self) -> None:
        """Cancel the background analysis task."""
        if self._analysis_task is not None:
            self._analysis_task.cancel()
            try:
                await self._analysis_task
            except asyncio.CancelledError:
                pass
        if self._client is not None:
            await self._client.close()
