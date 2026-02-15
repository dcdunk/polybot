from __future__ import annotations

from enum import Enum


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class ArbitrageType(str, Enum):
    SINGLE_CONDITION = "single_condition"  # YES + NO != $1
    NEGRISK_REBALANCE = "negrisk_rebalance"  # Sum of YES across event != $1
    COMBINATORIAL = "combinatorial"  # Cross-market logical dependencies
    MARKET_MAKING = "market_making"  # Bid-ask spread capture
    MOMENTUM = "momentum"  # Signal-based directional trading
    COPY_TRADE = "copy_trade"  # Whale wallet copy trading
    LIQUIDITY_IMBALANCE = "liquidity_imbalance"  # Order flow toxicity
    NEWS_DRIVEN = "news_driven"  # LLM-powered news/event trading
    EXPIRY_CONVERGENCE = "expiry_convergence"  # Near-certain outcomes near resolution
    BTC_5M_ORDERFLOW = "btc_5m_orderflow"  # BTC 5-minute up/down microstructure signal


class ExecutionMode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class OpportunityStatus(str, Enum):
    DETECTED = "detected"
    RISK_APPROVED = "risk_approved"
    RISK_REJECTED = "risk_rejected"
    EXECUTING = "executing"
    EXECUTED = "executed"
    FAILED = "failed"
    EXPIRED = "expired"


class PositionStatus(str, Enum):
    OPEN = "open"
    CLOSED_TP = "closed_tp"  # Closed by take-profit
    CLOSED_SL = "closed_sl"  # Closed by stop-loss
    CLOSED_TIME = "closed_time"  # Closed by time expiry
    CLOSED_MANUAL = "closed_manual"  # Closed manually / shutdown
