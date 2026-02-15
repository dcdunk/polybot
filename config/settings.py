from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

from src.core.enums import ExecutionMode


class Settings(BaseSettings):
    """Application configuration loaded from environment variables.

    All env vars are prefixed with POLY_ (e.g., POLY_PRIVATE_KEY).
    """

    # Polymarket credentials
    private_key: str = ""
    api_key: str = ""
    api_secret: str = ""
    api_passphrase: str = ""

    # Network
    chain_id: int = 137  # Polygon mainnet
    clob_url: str = "https://clob.polymarket.com"
    gamma_url: str = "https://gamma-api.polymarket.com"
    ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

    # Execution
    execution_mode: ExecutionMode = ExecutionMode.PAPER
    live_enable: bool = Field(
        default=False,
        description=(
            "Explicit live execution arm switch. Must be true (with execution_mode=live) "
            "before real orders can be submitted."
        ),
    )
    live_require_explicit_enable: bool = Field(
        default=True,
        description="Require POLY_LIVE_ENABLE=true before submitting live orders",
    )
    live_enabled_strategies: str = Field(
        default="btc_5m_orderflow",
        description="Comma-separated strategy ids allowed in live mode",
    )
    live_order_type: str = Field(
        default="FOK",
        description="Live order type for real execution (v1 supports FOK only)",
    )
    live_price_protection_bps: int = Field(
        default=25,
        description="Additional bps above detector limit for protected live BUY orders",
    )
    live_max_notional_per_order: float = Field(
        default=10.0,
        description="Maximum dollar notional allowed per live order",
    )
    live_max_daily_notional: float = Field(
        default=100.0,
        description="Maximum aggregate dollar notional for live orders per day",
    )
    live_max_consecutive_order_errors: int = Field(
        default=3,
        description="Kill switch engages after this many consecutive live order failures",
    )
    live_max_fills: int = Field(
        default=0,
        description="Max successful live fills before kill switch engages (0 disables cap)",
    )
    live_order_reconcile_timeout_seconds: float = Field(
        default=3.0,
        description="Max seconds to poll order status for live fill reconciliation",
    )
    live_btc5m_order_size_cap: float = Field(
        default=5.0,
        description="Hard max share size for live BTC 5m entries",
    )
    live_allow_api_derive: bool = Field(
        default=False,
        description="Allow deriving CLOB API creds from private key when key/secret/passphrase are unset",
    )
    min_profit_threshold: float = Field(
        default=0.05,
        description="Minimum profit in dollars to consider an opportunity ($0.05)",
    )
    max_slippage_bps: int = Field(
        default=50,
        description="Maximum acceptable slippage in basis points (50 = 0.5%)",
    )
    order_timeout_seconds: float = 5.0

    # Risk limits
    max_position_per_market: float = Field(
        default=5000.0,
        description="Maximum position size per market in dollars",
    )
    max_total_exposure: float = Field(
        default=50000.0,
        description="Maximum total exposure across all markets in dollars",
    )
    daily_loss_limit: float = Field(
        default=1000.0,
        description="Maximum daily loss before kill switch engages",
    )

    # Detection
    scan_interval_seconds: float = Field(
        default=1.0,
        description="How often to run detection scans (seconds)",
    )
    min_liquidity: float = Field(
        default=10.0,
        description="Minimum liquidity in dollars to consider an opportunity",
    )

    # Market discovery
    max_markets: int = Field(
        default=50,
        description="Maximum number of markets to monitor",
    )
    http_timeout_seconds: float = Field(
        default=15.0,
        description="HTTP request timeout in seconds for REST API calls",
    )

    # Strategy toggles
    enable_single_condition: bool = Field(
        default=True, description="Enable single-condition arbitrage detection",
    )
    enable_negrisk: bool = Field(
        default=True, description="Enable NegRisk cross-market arbitrage detection",
    )
    enable_market_making: bool = Field(
        default=True, description="Enable market making / spread capture strategy",
    )
    enable_momentum: bool = Field(
        default=True, description="Enable momentum / signal-based trading strategy",
    )
    enable_btc_5m_orderflow: bool = Field(
        default=False,
        description="Enable BTC 5-minute orderflow + microprice strategy",
    )

    # NegRisk settings
    negrisk_min_profit: float = Field(
        default=0.02, description="Minimum profit threshold for NegRisk opportunities ($)",
    )

    # Market Making settings
    mm_min_spread: float = Field(
        default=0.03, description="Minimum bid-ask spread ($) to consider for market making",
    )
    mm_order_size: float = Field(
        default=50.0, description="Default order size for market making (shares)",
    )
    mm_max_position: float = Field(
        default=100.0, description="Max position per token for market making (shares)",
    )

    # Momentum settings
    momentum_window_size: int = Field(
        default=30, description="Number of recent trades to track for momentum signals",
    )
    momentum_price_change_threshold: float = Field(
        default=0.05, description="Minimum price change ($) over window to trigger signal",
    )
    momentum_order_size: float = Field(
        default=50.0, description="Default order size for momentum trades (shares)",
    )
    momentum_min_volume: int = Field(
        default=10, description="Min number of trades in window for momentum signal",
    )

    # BTC 5-Minute Orderflow settings
    btc5m_refresh_seconds: float = Field(
        default=10.0,
        description="How often to refresh active BTC 5M market discovery (seconds)",
    )
    btc5m_order_size: float = Field(
        default=50.0,
        description="Order size for BTC 5M directional trades (shares)",
    )
    btc5m_min_trades: int = Field(
        default=6,
        description="Minimum trade prints required before generating BTC 5M signals",
    )
    btc5m_trade_window_size: int = Field(
        default=20,
        description="Number of recent trade prints to use for short return signal",
    )
    btc5m_entry_delay_seconds: float = Field(
        default=20.0,
        description="Seconds after market start before allowing entries",
    )
    btc5m_no_entry_before_close_seconds: float = Field(
        default=45.0,
        description="Do not enter new BTC 5M trades this many seconds before close",
    )
    btc5m_edge_threshold: float = Field(
        default=0.015,
        description="Absolute edge threshold required to trigger BTC 5M trade",
    )
    btc5m_edge_cap: float = Field(
        default=0.05,
        description="Cap for BTC 5M expected edge used in profit estimate",
    )
    btc5m_weight_microprice: float = Field(
        default=0.50,
        description="Weight for microprice component in BTC 5M edge",
    )
    btc5m_weight_imbalance: float = Field(
        default=0.35,
        description="Weight for L1 imbalance component in BTC 5M edge",
    )
    btc5m_weight_return: float = Field(
        default=0.15,
        description="Weight for short return component in BTC 5M edge",
    )

    # Copy Trade settings
    enable_copy_trade: bool = Field(
        default=False, description="Enable wallet copy trading strategy",
    )
    copy_trade_wallets: list[str] = Field(
        default_factory=list, description="Wallet addresses to track and copy",
    )
    copy_trade_size_pct: float = Field(
        default=0.5, description="Fraction of whale's trade size to copy (0.5 = 50%)",
    )
    copy_trade_min_trade_size: float = Field(
        default=50.0, description="Minimum whale trade size in shares to consider copying",
    )
    copy_trade_poll_interval: float = Field(
        default=10.0, description="How often to poll Activity API per wallet (seconds)",
    )
    copy_trade_cooldown: float = Field(
        default=300.0, description="Cooldown per wallet+market before copying again (seconds)",
    )

    # Wallet Discovery settings
    enable_wallet_discovery: bool = Field(
        default=False,
        description="Auto-discover top wallets from Polymarket leaderboard",
    )
    discovery_wallet_count: int = Field(
        default=10,
        description="Number of top wallets to track from leaderboard",
    )
    discovery_refresh_hours: float = Field(
        default=6.0,
        description="How often to refresh wallet rankings (hours)",
    )
    discovery_min_pnl: float = Field(
        default=1000.0,
        description="Minimum PnL ($) across any period to consider a wallet",
    )

    # Liquidity Imbalance settings
    enable_liquidity_imbalance: bool = Field(
        default=True,
        description="Enable liquidity imbalance / order flow toxicity strategy",
    )
    imbalance_window_seconds: float = Field(
        default=120.0,
        description="Time window for measuring buy/sell ratio (seconds)",
    )
    imbalance_threshold: float = Field(
        default=0.75,
        description="Min fraction of volume on one side to trigger (0.75 = 75%)",
    )
    imbalance_min_volume: float = Field(
        default=500.0,
        description="Min total volume (shares) in window to consider signal valid",
    )
    imbalance_order_size: float = Field(
        default=50.0,
        description="Order size for imbalance trades (shares)",
    )

    # News/Event-Driven settings
    enable_news_trading: bool = Field(
        default=False,
        description="Enable LLM-powered news/event-driven trading strategy",
    )
    anthropic_api_key: str = Field(
        default="",
        description="Anthropic API key for Claude LLM headline analysis",
    )
    news_poll_interval: float = Field(
        default=300.0,
        description="How often to poll news feeds in seconds (default 5 minutes)",
    )
    news_llm_model: str = Field(
        default="claude-sonnet-4-20250514",
        description="Claude model to use for headline analysis",
    )
    news_max_headlines: int = Field(
        default=20,
        description="Max headlines to analyze per poll cycle",
    )
    news_min_confidence: float = Field(
        default=0.7,
        description="Minimum LLM confidence (0-1) to generate a trade signal",
    )
    news_min_sentiment: float = Field(
        default=0.6,
        description="Minimum absolute sentiment strength (0-1) to trade",
    )
    news_order_size: float = Field(
        default=50.0,
        description="Order size for news-driven trades (shares)",
    )
    news_cooldown: float = Field(
        default=600.0,
        description="Cooldown per market before another news trade (seconds)",
    )
    news_search_queries: list[str] = Field(
        default_factory=list,
        description="Additional keyword queries for Google News RSS (beyond market titles)",
    )

    # Expiry Convergence settings
    enable_expiry_convergence: bool = Field(
        default=True,
        description="Enable expiry convergence strategy (buy near-certain outcomes near resolution)",
    )
    expiry_max_days: float = Field(
        default=3.0,
        description="Maximum days until expiry to consider a market (3.0 = within 3 days)",
    )
    expiry_min_price: float = Field(
        default=0.90,
        description="Minimum price to consider an outcome near-certain (0.90 = 90 cents)",
    )
    expiry_max_price: float = Field(
        default=0.99,
        description="Maximum price — don't buy at 0.99 (not enough profit margin)",
    )
    expiry_order_size: float = Field(
        default=100.0,
        description="Default order size for expiry convergence trades (shares)",
    )
    expiry_min_profit_per_share: float = Field(
        default=0.01,
        description="Minimum profit per share to consider trade worthwhile ($0.01)",
    )

    # Position Management (directional strategies)
    position_hold_seconds: float = Field(
        default=300.0,
        description="How long to hold directional positions before closing (seconds)",
    )
    position_take_profit_pct: float = Field(
        default=0.05,
        description="Close position when unrealized profit exceeds this fraction of cost (5%)",
    )
    position_stop_loss_pct: float = Field(
        default=0.03,
        description="Close position when unrealized loss exceeds this fraction of cost (3%)",
    )
    position_mtm_interval: float = Field(
        default=5.0,
        description="How often to mark-to-market open positions (seconds)",
    )

    # Dashboard
    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8080
    dashboard_admin_token: str = Field(
        default="",
        description="Deprecated no-op (reserved for future dashboard auth controls)",
    )
    strategy_state_path: str = Field(
        default="config/strategy_state.json",
        description="Path for persisted runtime strategy toggle state",
    )

    # Logging
    log_level: str = "INFO"
    trade_journal_path: str = "trades/"

    model_config = {
        "env_prefix": "POLY_",
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }

    @field_validator("live_order_type", mode="before")
    @classmethod
    def _normalize_live_order_type(cls, value: str) -> str:
        if value is None:
            return "FOK"
        normalized = str(value).upper().strip()
        if normalized != "FOK":
            raise ValueError("POLY_LIVE_ORDER_TYPE must be FOK in this release")
        return normalized

    def live_enabled_strategy_set(self) -> set[str]:
        raw = self.live_enabled_strategies or ""
        parsed = {
            token.strip().lower()
            for token in raw.split(",")
            if token.strip()
        }
        return parsed or {"btc_5m_orderflow"}
