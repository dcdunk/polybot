from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
import uuid

from src.core.enums import ArbitrageType, OpportunityStatus, Side


@dataclass(frozen=True)
class Token:
    """A single outcome token in a market (e.g., YES or NO)."""

    token_id: str
    outcome: str  # "Yes" or "No"
    condition_id: str


@dataclass
class OrderBookLevel:
    """A single price level in the order book."""

    price: float
    size: float  # Number of shares available at this price


@dataclass
class OrderBook:
    """Local mirror of the order book for a single token."""

    token_id: str
    bids: list[OrderBookLevel] = field(default_factory=list)  # Descending by price
    asks: list[OrderBookLevel] = field(default_factory=list)  # Ascending by price
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    book_hash: str = ""

    @property
    def best_bid(self) -> Optional[float]:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> Optional[float]:
        return self.asks[0].price if self.asks else None

    @property
    def best_bid_size(self) -> float:
        return self.bids[0].size if self.bids else 0.0

    @property
    def best_ask_size(self) -> float:
        return self.asks[0].size if self.asks else 0.0

    @property
    def midpoint(self) -> Optional[float]:
        if self.best_bid is not None and self.best_ask is not None:
            return (self.best_bid + self.best_ask) / 2
        return None

    @property
    def spread(self) -> Optional[float]:
        if self.best_bid is not None and self.best_ask is not None:
            return self.best_ask - self.best_bid
        return None

    def simulate_buy(self, size: float) -> tuple[float, float]:
        """Walk the ask side to estimate fill for buying `size` shares.

        Returns:
            (vwap, fillable_size): Volume-weighted average price and
            the maximum size that can actually be filled.
        """
        total_cost = 0.0
        filled = 0.0
        for level in self.asks:
            available = min(level.size, size - filled)
            total_cost += available * level.price
            filled += available
            if filled >= size:
                break
        if filled == 0:
            return 0.0, 0.0
        return total_cost / filled, filled

    def simulate_sell(self, size: float) -> tuple[float, float]:
        """Walk the bid side to estimate fill for selling `size` shares.

        Returns:
            (vwap, fillable_size): Volume-weighted average price and
            the maximum size that can actually be filled.
        """
        total_revenue = 0.0
        filled = 0.0
        for level in self.bids:
            available = min(level.size, size - filled)
            total_revenue += available * level.price
            filled += available
            if filled >= size:
                break
        if filled == 0:
            return 0.0, 0.0
        return total_revenue / filled, filled


@dataclass
class Market:
    """A binary prediction market with YES and NO tokens."""

    condition_id: str
    question: str
    tokens: list[Token]
    orderbooks: dict[str, OrderBook] = field(default_factory=dict)  # token_id -> OrderBook
    active: bool = True
    neg_risk: bool = False
    event_slug: str = ""
    start_date: datetime | None = None  # Market open date (UTC)
    event_start_time: datetime | None = None  # Trading window start (UTC)
    end_date: datetime | None = None  # Market resolution / expiry date (UTC)

    @property
    def yes_token(self) -> Optional[Token]:
        for t in self.tokens:
            if t.outcome.lower() == "yes":
                return t
        return None

    @property
    def no_token(self) -> Optional[Token]:
        for t in self.tokens:
            if t.outcome.lower() == "no":
                return t
        return None

    def get_orderbook(self, token_id: str) -> Optional[OrderBook]:
        return self.orderbooks.get(token_id)


@dataclass
class PlannedTrade:
    """A single leg of a planned arbitrage trade."""

    token_id: str
    condition_id: str
    side: Side
    size: float  # Number of shares
    limit_price: float
    expected_fill_price: float  # VWAP estimate

    @property
    def expected_cost(self) -> float:
        return self.size * self.expected_fill_price


@dataclass
class ArbitrageOpportunity:
    """A detected arbitrage opportunity with planned trades."""

    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    type: ArbitrageType = ArbitrageType.SINGLE_CONDITION
    condition_id: str = ""  # Primary market condition_id
    trades: list[PlannedTrade] = field(default_factory=list)
    expected_profit: float = 0.0  # In dollars
    expected_cost: float = 0.0  # Total cost of all legs
    liquidity_available: float = 0.0  # Min liquidity across legs
    status: OpportunityStatus = OpportunityStatus.DETECTED
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def profit_pct(self) -> float:
        if self.expected_cost == 0:
            return 0.0
        return self.expected_profit / self.expected_cost * 100


@dataclass
class ExecutionResult:
    """Result of executing an arbitrage opportunity."""

    opportunity_id: str
    success: bool
    total_cost: float = 0.0
    total_payout: float = 0.0  # Expected payout at resolution
    realized_profit: float = 0.0  # expected_payout - total_cost
    slippage: float = 0.0  # Actual cost - expected cost
    latency_ms: float = 0.0
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    error: str = ""
    execution_mode: str = "paper"
    order_id: str | None = None
    venue: str = "simulated"
    fill_price: float | None = None
    fill_size: float | None = None


@dataclass
class WalletTrade:
    """A trade observed from a tracked wallet via the Activity API."""

    wallet_address: str
    token_id: str
    condition_id: str
    side: Side
    size: float  # Number of shares
    price: float  # Price per share
    timestamp: int  # Unix timestamp from API
    trade_id: str  # transactionHash for deduplication
    market_question: str = ""


@dataclass
class NewsSignal:
    """A trading signal derived from LLM news analysis."""

    headline: str
    source: str
    url: str
    published_at: datetime
    condition_id: str  # Matched market
    market_question: str
    sentiment: float  # -1.0 (bearish / NO more likely) to +1.0 (bullish / YES more likely)
    confidence: float  # 0.0 to 1.0
    reasoning: str  # LLM's reasoning for the match
    article_id: str  # Hash for deduplication
