# Kalshi Trading Bot

A comprehensive Kalshi prediction market trading bot with whale tracking, arbitrage detection, and ML-ready data collection. Discord alerts for everything.

## Features

### Whale Tracking
- Real-time detection of large trades (>$500 single, >$2000 in 5 min)
- Pseudo-wallet identification based on trading patterns
- Whale scoring (0-100) based on historical accuracy
- Category preference analysis
- Contrarian vs momentum classification

### Arbitrage Detection
Three types of arbitrage opportunities:

1. **Spread Arbitrage**: YES + NO prices don't sum to ~$1.00
2. **Correlated Market Arbitrage**: Related markets that should move together
3. **Temporal Arbitrage**: Shorter timeframes priced higher than longer ones

Features:
- Real-time scanning
- Fee-adjusted edge calculation
- Position size recommendations based on liquidity
- Automatic deduplication

### Portfolio Tracking
- Automatic position sync from Kalshi API
- Real-time P&L calculation
- Risk metrics (max drawdown, VaR)
- Exposure by category
- Daily/weekly/monthly performance
- CLI dashboard

### Discord Alerts
Rich embeds for:
- 🐋 Whale activity (blue)
- 💰 Arbitrage opportunities (green)
- 📊 Position changes (yellow)
- ⏰ Resolution warnings (orange)
- 🚨 System alerts (red)
- 📈 Daily summaries (purple)

### ML Data Collection
Every 5 minutes, captures:
- Market prices and spreads
- Orderbook depth (5 levels)
- Whale activity metrics
- Time to resolution
- Price velocity (1h, 6h, 24h)
- Volume metrics

External signals:
- News headlines (NewsAPI)
- Economic calendar events
- Sentiment analysis

## Installation

```bash
# Clone the repository
git clone <repo-url>
cd kalshi-bot

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Copy and configure environment
cp .env.example .env
# Edit .env with your credentials
```

## Configuration

Create a `.env` file with:

```env
# Kalshi API (required)
KALSHI_EMAIL=your_email@example.com
KALSHI_PASSWORD=your_password

# Discord Webhooks (required for alerts)
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/xxx/yyy
DISCORD_WHALE_WEBHOOK=https://discord.com/api/webhooks/xxx/yyy  # Optional
DISCORD_ARB_WEBHOOK=https://discord.com/api/webhooks/xxx/yyy    # Optional

# External APIs (optional)
NEWS_API_KEY=your_newsapi_key

# Trading Mode
PAPER_TRADING=true  # Set to false for live trading

# Detection Thresholds
WHALE_THRESHOLD_SINGLE=500
WHALE_THRESHOLD_5MIN=2000
MIN_ARB_EDGE=0.03
```

## Quick Start

```bash
# Easy run script (handles venv, deps, everything)
./run.sh              # Start bot (paper trading)
./run.sh live         # Start bot (LIVE trading)
./run.sh dash         # Portfolio dashboard
./run.sh arb          # Arbitrage scan
./run.sh whale        # Whale statistics
./run.sh weather      # Weather market monitor
./run.sh help         # Show all commands
```

## Usage

### Run the Bot

```bash
# Paper trading mode (default)
python main.py

# Live trading mode
python main.py --live

# Show portfolio dashboard
python main.py --dashboard

# Run single arbitrage scan
python main.py --scan-arb

# Show whale statistics
python main.py --whale-stats
```

### Portfolio Dashboard (P&L Tracking)

```bash
# One-time snapshot
python scripts/dashboard.py

# Live updating (refreshes every 30s)
python scripts/dashboard.py --watch

# JSON output for integrations
python scripts/dashboard.py --json

# Group by category
python scripts/dashboard.py --category
```

### Weather Markets

```bash
# All weather markets
python scripts/weather_monitor.py

# Filter by city
python scripts/weather_monitor.py --city NYC
python scripts/weather_monitor.py --city LA
python scripts/weather_monitor.py --city CHI
```

### Utility Scripts

```bash
# Backfill historical data
python scripts/backfill_history.py --days 7
python scripts/backfill_history.py --days 30 --markets "TEMP-*"

# Analyze whale performance
python scripts/analyze_whales.py
python scripts/analyze_whales.py --export whale_report.csv
```

## Project Structure

```
kalshi-bot/
├── src/
│   ├── __init__.py
│   ├── api.py              # Kalshi API wrapper
│   ├── database.py         # SQLAlchemy models + helpers
│   ├── whale_tracker.py    # Whale detection + scoring
│   ├── arbitrage.py        # Arb detection + calculator
│   ├── portfolio.py        # Position tracking + P&L
│   ├── discord_alerts.py   # Webhook + embed formatting
│   ├── data_collector.py   # ML feature snapshots
│   └── external_signals.py # News/calendar scrapers
├── config/
│   ├── settings.py         # Load from .env
│   └── markets.py          # Watchlists, categories, weather
├── scripts/
│   ├── backfill_history.py # Historical data fetch
│   ├── analyze_whales.py   # Whale performance report
│   ├── dashboard.py        # Portfolio P&L dashboard
│   └── weather_monitor.py  # Weather markets monitor
├── main.py                 # Async orchestrator
├── run.sh                  # Quick start script
├── requirements.txt
├── .env.example
└── README.md
```

## Tech Stack

- **Python 3.11+**
- **aiohttp** + **asyncio** for concurrent API calls
- **SQLAlchemy** + **aiosqlite** (PostgreSQL-ready)
- **discord.py** for webhooks
- **APScheduler** for periodic tasks
- **pandas** for data manipulation
- **structlog** for logging
- **rich** for CLI output

## Database Schema

### Core Tables
- `markets` - Market metadata
- `orderbook_snapshots` - Point-in-time orderbooks
- `trades` - Individual trade records
- `price_history` - Historical prices

### Whale Tracking
- `whale_wallets` - Tracked whale profiles
- `whale_activity` - Aggregated activity windows

### Trading
- `arbitrage_opportunities` - Detected arbs
- `my_positions` - Current positions
- `portfolio_snapshots` - Equity curve data

### ML Features
- `ml_snapshots` - Feature vectors for training
- `external_signals` - News/calendar data

## Error Handling

- Exponential backoff on API errors
- Auto-restart main loop on crash
- Dead man's switch: Discord alert if no heartbeat for 5 min
- Graceful shutdown with state persistence

## Extending

### Add New Alert Types

```python
from src.discord_alerts import DiscordAlerter, AlertType, DiscordEmbed

alerter = DiscordAlerter(webhook_url="...")

embed = DiscordEmbed(
    title="Custom Alert",
    description="Your message here",
    color=0x00FF00,
    fields=[{"name": "Field", "value": "Value", "inline": True}],
)

await alerter.send_embed(AlertType.SYSTEM, embed)
```

### Add New Arb Detection

Extend `ArbitrageDetector` in `src/arbitrage.py`:

```python
async def _detect_custom_arbs(self) -> List[CustomArb]:
    opportunities = []
    # Your detection logic
    return opportunities
```

### Custom ML Features

Add fields to `MLSnapshot` model and update `DataCollector._calculate_features()`.

## Safety

- **Paper trading by default** - Must explicitly use `--live` flag
- All orders logged before execution
- Position limits configurable
- Emergency stop via Ctrl+C with graceful shutdown

## License

MIT

## Disclaimer

This software is for educational purposes only. Trading prediction markets involves risk. Past whale performance does not guarantee future results. Always do your own research.
