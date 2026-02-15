# CLAUDE.md

This file provides context for Claude Code (claude.ai/code) when working with this repository.

## Project Overview

**polymarket-arb** is a Polymarket arbitrage detection and paper trading bot. It monitors prediction markets for mispriced outcomes, detects arbitrage opportunities, and executes trades (paper or live). Directional strategies use realistic position tracking with mark-to-market pricing.

## Architecture

```
src/
├── bot.py              # Main orchestrator (PolymarketBot class)
├── api/                # Dashboard REST + WebSocket server, schemas
├── core/               # Models, enums, events, exceptions
├── data/               # Order book store, WebSocket streams, API clients
├── detection/          # Arbitrage detection strategies (8 strategies)
├── execution/          # Order execution, fill simulation, position tracking
├── monitoring/         # Metrics, PnL tracking
└── risk/               # Risk manager, kill switch

frontend/               # React + TypeScript dashboard (Vite)
config/                 # Pydantic settings
```

## Strategy Classification

Strategies are split into two settlement categories. This distinction drives how execution, P&L tracking, and risk management work.

**Instant-settle** — guaranteed payouts or captured spreads, recorded immediately:
- `SingleCondition` — Buys both YES + NO for < $1, guaranteed $1 payout
- `NegRisk` — Buys complementary outcomes across an event for < $1
- `MarketMaking` — Captures bid-ask spread with simultaneous orders
- `ExpiryConvergence` — Buys near-certain outcomes at a discount before resolution
- `Combinatorial` — Cross-market logical dependencies (placeholder, not yet implemented)

**Deferred-settle** — directional bets held as positions, marked-to-market, closed via TP/SL/time:
- `Momentum` — Signal-based directional trading on price trends
- `CopyTrade` — Follows whale wallet trades
- `LiquidityImbalance` — Trades on order flow toxicity signals
- `NewsDriven` — LLM-powered news sentiment analysis

The classification is defined in `PositionManager.DEFERRED_TYPES` (`src/execution/position_manager.py`). Deferred strategies open positions that are repriced every 5s against order book midpoints and close when hitting take-profit (5%), stop-loss (3%), or time expiry (5 min).

## Polymarket APIs

The bot integrates with three Polymarket APIs:

### CLOB REST API (`src/data/rest_client.py`)
- **Base URL**: `https://clob.polymarket.com`
- **Purpose**: Order book snapshots, market data, order execution
- **Key endpoints**:
  - `GET /markets` — Paginated list of markets
  - `GET /markets/{condition_id}` — Single market details
  - `GET /book?token_id={id}` — Order book snapshot (bids/asks)

### Gamma API (`src/data/gamma_client.py`)
- **Base URL**: `https://gamma-api.polymarket.com`
- **Purpose**: Higher-level market discovery and metadata
- **Key endpoints**:
  - `GET /events` — Fetch events (grouped markets)
  - `GET /markets` — Market metadata, NegRisk flags, descriptions

### WebSocket (`src/data/websocket_client.py`)
- **URL**: `wss://ws-subscriptions-clob.polymarket.com/ws/market`
- **Purpose**: Real-time order book updates and trades
- **Message types**: `book` (snapshot), `price_change` (delta), `last_trade_price`
- **Subscription format**: `{"assets_ids": ["token1", ...], "type": "market"}`

## Common Commands

```bash
# Install (with dev dependencies)
make install        # or: pip install -e ".[dev]"

# Run the bot
make run            # or: python -m src.bot

# Testing
make test           # or: pytest tests/ -v

# Linting
make lint           # runs ruff + mypy

# Frontend
make frontend-dev   # runs Vite dev server on frontend
```

## Configuration

All settings are loaded via environment variables with `POLY_` prefix. Copy `.env.example` to `.env`:

- `POLY_PRIVATE_KEY` - Polygon wallet private key
- `POLY_API_KEY`, `POLY_API_SECRET`, `POLY_API_PASSPHRASE` - CLOB API credentials
- `POLY_EXECUTION_MODE` - `paper` (default) or `live`
- `POLY_MIN_PROFIT_THRESHOLD` - Minimum profit in dollars ($0.05 default)
- `POLY_MAX_POSITION_PER_MARKET`, `POLY_MAX_TOTAL_EXPOSURE`, `POLY_DAILY_LOSS_LIMIT` - Risk limits
- `POLY_POSITION_HOLD_SECONDS` - How long to hold directional positions (300s default)
- `POLY_POSITION_TAKE_PROFIT_PCT` - Take-profit threshold as fraction of cost (0.05 default)
- `POLY_POSITION_STOP_LOSS_PCT` - Stop-loss threshold as fraction of cost (0.03 default)
- `POLY_POSITION_MTM_INTERVAL` - Mark-to-market repricing interval (5s default)

See `config/settings.py` for all options with descriptions.

## Key Patterns

- **Async-first**: All I/O uses asyncio. The bot runs concurrent tasks for detection, WebSocket streaming, position management, and status monitoring.
- **Pydantic models**: Data classes in `src/core/models.py` define `Market`, `OrderBook`, `Opportunity`, etc.
- **Event-driven**: `EventBus` in `src/core/events.py` for decoupled component communication.
- **Structured logging**: Uses `structlog` for JSON-formatted logs.
- **Paper trading**: Default mode simulates order fills without real execution.
- **Position tracking**: Directional strategies open positions that are marked-to-market against live order book midpoints and closed via TP/SL/time expiry (`src/execution/position_manager.py`).

## Testing

Tests use pytest with `pytest-asyncio` for async support (234 tests):

```bash
pytest tests/ -v                    # all tests
pytest tests/test_orderbook.py -v   # specific file
```

Key test files:
- `test_bot_integration.py` - Full bot lifecycle tests
- `test_orderbook.py` - Order book parsing and updates
- `test_risk_manager.py` - Risk limit validation
- `test_single_condition.py` - Arbitrage detection logic
- `test_position_manager.py` - Position lifecycle, mark-to-market, exit conditions
- `test_momentum.py` / `test_copy_trade.py` / `test_news.py` - Strategy-specific tests

## Code Style

- Python 3.11+, type hints required (`mypy --disallow-untyped-defs`)
- Line length: 100 characters (ruff)
- Import sorting: isort style via ruff
