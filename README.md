# polymarket-arb

A Polymarket arbitrage detection bot with paper mode across all strategies and guarded live execution for BTC 5-minute orderflow. It monitors prediction markets in real time for mispriced outcomes, detects opportunities across 9 strategies, and executes with position tracking and mark-to-market pricing.

## Features

- **9 detection strategies** -- from guaranteed-payout arbitrage to directional signal trading
- **Realistic paper trading** -- instant-settle strategies record profit immediately; directional strategies hold positions with mark-to-market, take-profit, stop-loss, and time expiry
- **Guarded live execution (BTC 5M only)** -- strict FOK limit orders, allowlist gating, and live notional/error caps
- **Real-time data** -- WebSocket order book streaming with delta updates
- **Rolling BTC 5M discovery** -- dynamic discovery and live subscription for `btc-updown-5m-*` markets
- **Live dashboard** -- React + TypeScript frontend with metrics, P&L charts, and trade history
- **Risk management** -- per-market limits, total exposure caps, daily loss kill switch
- **Event-driven architecture** -- async-first with decoupled components via an event bus

## Quick Start

```bash
# Clone and install
git clone <repo-url> && cd polymarket-arb
make install        # or: pip install -e ".[dev]"

# Configure
cp .env.example .env
# Edit .env with your Polymarket CLOB API credentials

# Run the bot (paper mode by default)
make run

# Open the dashboard
# http://localhost:8080
```

### Frontend (optional)

```bash
make frontend-install   # npm install
make frontend-dev       # Vite dev server with hot reload
make frontend-build     # production build → frontend/dist/
```

## Architecture

```
src/
├── bot.py              # Main orchestrator (PolymarketBot class)
├── api/                # Dashboard REST + WebSocket server, schemas
├── core/               # Models, enums, events, exceptions
├── data/               # Order book store, WebSocket streams, API clients
├── detection/          # 9 arbitrage detection strategies
├── execution/          # Order execution, fill simulation, position tracking
├── monitoring/         # Metrics collection, PnL tracking + trade journal
└── risk/               # Risk manager, kill switch

frontend/               # React + TypeScript dashboard (Vite + Recharts)
config/                 # Pydantic settings (env-driven)
tests/                  # Test suite (pytest + pytest-asyncio)
```

The bot runs as a single async process with concurrent tasks for WebSocket streaming, detection scanning, position management, metrics broadcasting, and the dashboard server.

## Detection Strategies

| Strategy | Settlement | Description |
|---|---|---|
| **SingleCondition** | Instant | Buys YES + NO tokens for combined cost < $1, guaranteed $1 payout |
| **NegRisk** | Instant | Buys complementary outcomes across a multi-market event for < $1 |
| **MarketMaking** | Instant | Captures bid-ask spread with simultaneous limit orders |
| **ExpiryConvergence** | Instant | Buys near-certain outcomes at discount before market resolution |
| **Momentum** | Deferred | Directional trades based on recent price trend signals |
| **CopyTrade** | Deferred | Follows high-performing whale wallets via Activity API |
| **LiquidityImbalance** | Deferred | Trades on order flow toxicity (buy/sell volume ratio) |
| **NewsDriven** | Deferred | LLM-powered headline analysis matched to active markets |
| **BTC5MOrderflow** | Deferred | BTC 5-minute directional trading via microprice + L1 imbalance + short-horizon return |

**Instant-settle** strategies produce guaranteed or near-guaranteed payouts and are recorded immediately.

**Deferred-settle** strategies open positions that are marked-to-market every 5 seconds against live order book midpoints. Positions close when they hit take-profit (5%), stop-loss (3%), or time expiry (5 min). This means the win rate is no longer 100% -- directional trades can and do produce losses.

## Dashboard

The bot serves a real-time dashboard at `http://localhost:8080` (configurable). It includes:

- Metrics cards (opportunities detected/executed, P&L, win rate, latency)
- Start/Stop trading button (pauses or resumes new trade execution)
- Runtime strategy controls (enable/disable strategies without restart)
- P&L chart over time
- Open positions with live unrealized P&L
- Trade history table
- Kill switch and risk status

When trading is stopped from the dashboard, the bot skips new entries but keeps position management active for existing deferred positions (TP/SL/time exits still run).

Data is pushed to the browser via WebSocket. The REST API also exposes `/api/metrics`, `/api/trades`, `/api/positions`, `/api/strategies`, and `/api/bot/control`.

## Configuration

All settings use the `POLY_` env prefix. Copy `.env.example` to `.env`:

### Credentials

| Variable | Description |
|---|---|
| `POLY_PRIVATE_KEY` | Polygon wallet private key |
| `POLY_API_KEY` | CLOB API key |
| `POLY_API_SECRET` | CLOB API secret |
| `POLY_API_PASSPHRASE` | CLOB API passphrase |

### Execution

| Variable | Default | Description |
|---|---|---|
| `POLY_EXECUTION_MODE` | `paper` | `paper` or `live` |
| `POLY_LIVE_ENABLE` | `false` | Explicit arm switch for live execution |
| `POLY_LIVE_REQUIRE_EXPLICIT_ENABLE` | `true` | Require `POLY_LIVE_ENABLE=true` before any live order |
| `POLY_LIVE_ENABLED_STRATEGIES` | `btc_5m_orderflow` | Comma-separated strategy allowlist for live mode |
| `POLY_LIVE_ORDER_TYPE` | `FOK` | Live order type, fixed to FOK in current release |
| `POLY_LIVE_PRICE_PROTECTION_BPS` | `25` | Limit-price protection band on live BUY submissions |
| `POLY_LIVE_MAX_NOTIONAL_PER_ORDER` | `10.0` | Hard max notional per live order ($) |
| `POLY_LIVE_MAX_DAILY_NOTIONAL` | `100.0` | Hard max aggregate live notional per day ($) |
| `POLY_LIVE_MAX_CONSECUTIVE_ORDER_ERRORS` | `3` | Kill switch threshold for consecutive live order failures |
| `POLY_LIVE_MAX_FILLS` | `0` | Kill switch fill cap for live pilot sessions (`0` disables cap) |
| `POLY_LIVE_ORDER_RECONCILE_TIMEOUT_SECONDS` | `3.0` | Max reconciliation window for post-submit fill lookup |
| `POLY_LIVE_ALLOW_API_DERIVE` | `false` | Allow deriving API credentials when key/secret/passphrase are unset |
| `POLY_MIN_PROFIT_THRESHOLD` | `0.05` | Minimum profit ($) to consider an opportunity |
| `POLY_MAX_SLIPPAGE_BPS` | `50` | Maximum slippage in basis points |

### Risk Limits

| Variable | Default | Description |
|---|---|---|
| `POLY_MAX_POSITION_PER_MARKET` | `5000` | Max position per market ($) |
| `POLY_MAX_TOTAL_EXPOSURE` | `50000` | Max total exposure ($) |
| `POLY_DAILY_LOSS_LIMIT` | `1000` | Daily loss limit before kill switch ($) |

### Position Management

| Variable | Default | Description |
|---|---|---|
| `POLY_POSITION_HOLD_SECONDS` | `300` | Max hold time for directional positions (seconds) |
| `POLY_POSITION_TAKE_PROFIT_PCT` | `0.05` | Take-profit threshold (fraction of cost) |
| `POLY_POSITION_STOP_LOSS_PCT` | `0.03` | Stop-loss threshold (fraction of cost) |
| `POLY_POSITION_MTM_INTERVAL` | `5.0` | Mark-to-market interval (seconds) |

### Strategy Toggles

Individual strategies can be enabled/disabled via `POLY_ENABLE_SINGLE_CONDITION`, `POLY_ENABLE_NEGRISK`, `POLY_ENABLE_MARKET_MAKING`, `POLY_ENABLE_MOMENTUM`, `POLY_ENABLE_BTC_5M_ORDERFLOW`, `POLY_ENABLE_COPY_TRADE`, `POLY_ENABLE_LIQUIDITY_IMBALANCE`, `POLY_ENABLE_NEWS_TRADING`, `POLY_ENABLE_EXPIRY_CONVERGENCE`.

Dashboard runtime toggles persist to disk and override startup defaults on subsequent runs.

| Variable | Default | Description |
|---|---|---|
| `POLY_DASHBOARD_ADMIN_TOKEN` | `\"\"` | Deprecated no-op (reserved for future auth) |
| `POLY_STRATEGY_STATE_PATH` | `config/strategy_state.json` | Strategy runtime toggle state file |

### BTC 5M Orderflow Strategy

The BTC 5M strategy is disabled by default and uses rolling market discovery instead of startup volume ranking. Every discovery cycle, the bot checks:

- `btc-updown-5m-{bucket}`
- `btc-updown-5m-{bucket-300}`
- `btc-updown-5m-{bucket+300}`

Where `bucket = floor(now_epoch / 300) * 300`.

Only markets that are active, open, orderbook-enabled, accepting orders, and currently live (`eventStartTime <= now < endDate`) are traded.

| Variable | Default | Description |
|---|---|---|
| `POLY_ENABLE_BTC_5M_ORDERFLOW` | `false` | Enable BTC 5-minute orderflow + microprice strategy |
| `POLY_BTC5M_REFRESH_SECONDS` | `10.0` | Rolling market discovery refresh interval |
| `POLY_BTC5M_ORDER_SIZE` | `50.0` | Target shares per BTC 5M entry |
| `POLY_BTC5M_MIN_TRADES` | `6` | Minimum tape prints before signal generation |
| `POLY_BTC5M_TRADE_WINDOW_SIZE` | `20` | Number of recent prints for short return |
| `POLY_BTC5M_ENTRY_DELAY_SECONDS` | `20.0` | Delay after market start before entries |
| `POLY_BTC5M_NO_ENTRY_BEFORE_CLOSE_SECONDS` | `45.0` | Block new entries near market close |
| `POLY_BTC5M_EDGE_THRESHOLD` | `0.015` | Minimum absolute edge to trigger |
| `POLY_BTC5M_EDGE_CAP` | `0.05` | Cap applied to edge in expected profit estimate |
| `POLY_BTC5M_WEIGHT_MICROPRICE` | `0.50` | Weight for microprice component |
| `POLY_BTC5M_WEIGHT_IMBALANCE` | `0.35` | Weight for L1 imbalance component |
| `POLY_BTC5M_WEIGHT_RETURN` | `0.15` | Weight for short return component |
| `POLY_LIVE_BTC5M_ORDER_SIZE_CAP` | `5.0` | Hard share cap applied to emitted BTC5M live entries |

### Live Pilot Guardrails

- Live execution is currently scoped to `btc_5m_orderflow` only.
- Live submissions are one-shot `FOK` limit orders on Polymarket CLOB.
- If `POLY_EXECUTION_MODE=live` and preflight fails, the bot engages kill switch and does not start trading loops.
- Optional pilot stop rule: set `POLY_LIVE_MAX_FILLS` to auto-stop after N successful live fills.
- Dashboard trade records include `execution_mode`, `order_id`, `venue`, `fill_price`, and `fill_size` so paper and live performance can be separated cleanly.

See `config/settings.py` for the full list of options with descriptions and defaults.

## Testing

```bash
make test                               # full test suite
pytest tests/test_position_manager.py   # specific file
pytest tests/ -k "momentum"            # by keyword
```

Tests cover detection logic, order book parsing, fill simulation, risk management, position lifecycle, mark-to-market pricing, and the full detection-to-execution pipeline.

## Project Structure

```
polymarket-arb/
├── config/
│   └── settings.py                 # Pydantic settings (env-driven)
├── frontend/
│   └── src/
│       ├── App.tsx                 # Main dashboard app
│       ├── components/             # MetricsCards, PnLChart, StatusBar, TradeTable
│       ├── hooks/useWebSocket.ts   # WebSocket connection hook
│       └── types/index.ts          # TypeScript interfaces
├── src/
│   ├── bot.py                      # Main orchestrator
│   ├── api/
│   │   ├── schemas.py              # Pydantic schemas for REST/WS
│   │   └── server.py               # FastAPI dashboard server
│   ├── core/
│   │   ├── enums.py                # ArbitrageType, Side, PositionStatus, etc.
│   │   ├── events.py               # Async EventBus (pub/sub)
│   │   └── models.py               # Market, OrderBook, Opportunity, etc.
│   ├── data/
│   │   ├── gamma_client.py         # Gamma API client (market discovery)
│   │   ├── market_store.py         # In-memory market + orderbook store
│   │   ├── news_fetcher.py         # Google News RSS fetcher
│   │   ├── orderbook.py            # LocalOrderBook (snapshot/delta)
│   │   ├── rest_client.py          # CLOB REST API client
│   │   ├── wallet_discovery.py     # Leaderboard-based wallet discovery
│   │   ├── wallet_tracker.py       # Activity API wallet polling
│   │   └── websocket_client.py     # CLOB WebSocket client
│   ├── detection/
│   │   ├── base.py                 # BaseDetector interface
│   │   ├── btc_5m_orderflow.py     # BTC 5M microprice + orderflow strategy
│   │   ├── copy_trade.py           # Whale copy trading
│   │   ├── expiry.py               # Expiry convergence
│   │   ├── liquidity_imbalance.py  # Order flow toxicity
│   │   ├── momentum.py             # Price momentum signals
│   │   ├── negrisk.py              # NegRisk cross-market arb
│   │   ├── news.py                 # LLM news analysis
│   │   ├── single_condition.py     # YES+NO < $1 arbitrage
│   │   └── spread.py               # Market making / spread capture
│   ├── execution/
│   │   ├── executor.py             # Paper/live execution engine
│   │   ├── fill_simulator.py       # Order book fill simulation
│   │   └── position_manager.py     # Position tracking + mark-to-market
│   ├── monitoring/
│   │   ├── metrics.py              # In-process metrics collection
│   │   └── pnl_tracker.py          # P&L tracking + JSONL trade journal
│   └── risk/
│       ├── kill_switch.py          # Emergency stop
│       └── risk_manager.py         # Risk evaluation gate
├── tests/                          # Test suite
├── .env.example
├── Makefile
└── pyproject.toml
```

## Tech Stack

- **Python 3.11+** -- asyncio, type hints, TaskGroups
- **FastAPI + uvicorn** -- dashboard REST API + WebSocket server
- **React 18 + TypeScript** -- dashboard frontend (Vite, Recharts)
- **Pydantic v2** -- settings, data validation, API schemas
- **structlog** -- structured JSON logging
- **pytest + pytest-asyncio** -- testing

## Status

This is an experimental/personal project. There is no license file. Use at your own risk. The bot defaults to paper mode. Live mode is intentionally narrow and guarded, and should be used with tiny funded limits first.
