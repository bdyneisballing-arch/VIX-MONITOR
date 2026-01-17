# CLAUDE.md - VIX Monitor AI Assistant Guide

## Project Overview

**Name:** rq-vix-monitor
**Version:** 1.0.0
**Purpose:** Real-time market volatility monitoring application for algorithmic trading

This application continuously monitors the CBOE VIX (Volatility Index) and determines trading mode based on market conditions. It sends Discord notifications when volatility crosses configurable thresholds, helping trading systems switch between aggressive and conservative strategies.

## Quick Start

```bash
# Install dependencies
npm install

# Start the server
npm start

# Server runs on http://localhost:3000
```

## Project Structure

```
VIX-MONITOR/
├── package.json     # Dependencies and scripts (Node 18.x required)
├── server.js        # Main application (~150 lines, single-file architecture)
├── CLAUDE.md        # This file - AI assistant documentation
└── .git/            # Git repository
```

## Architecture

### Single-File Design
The entire application is contained in `server.js` with these sections:

| Section | Lines | Purpose |
|---------|-------|---------|
| Configuration | 1-12 | Express setup, config/state objects |
| VIX Fetching | 16-47 | Dual-source data retrieval (Yahoo/CNBC) |
| Processing | 49-60 | Mode calculation and change detection |
| Discord | 62-89 | Webhook notifications with rich embeds |
| API Routes | 115-124 | REST endpoints |
| Dashboard UI | 126-141 | Embedded HTML frontend |
| Startup | 143-150 | Initialization and polling loop |

### State Management
In-memory state object (resets on restart):
- `currentVix` - Latest VIX value
- `priceChange` - Price change percentage
- `mode` - Current trading mode (AGGRESSIVE/CONSERVATIVE)
- `lastUpdate` - Timestamp of last fetch
- `dataSource` - Which API provided the data
- `error` - Error message if fetch failed

## Tech Stack

- **Runtime:** Node.js 18.x
- **Framework:** Express 4.18.2
- **HTTP Client:** node-fetch 2.7.0
- **Frontend:** Vanilla HTML/CSS/JS (embedded)
- **Notifications:** Discord Webhooks

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | Web dashboard UI |
| GET | `/api/vix` | Current VIX state and config |
| GET | `/api/refresh` | Manually trigger VIX fetch |
| POST | `/api/config` | Update webhook URL and threshold |
| POST | `/api/test` | Test Discord webhook connectivity |
| GET | `/health` | Health check endpoint |

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | 3000 | Server port |
| `DISCORD_WEBHOOK` | (none) | Discord webhook URL for notifications |
| `VIX_THRESHOLD` | 20 | VIX level for mode switching |

## Trading Modes

| Mode | Condition | Indicator |
|------|-----------|-----------|
| `AGGRESSIVE` | VIX < threshold | Low volatility - favorable for risk-taking |
| `CONSERVATIVE` | VIX >= threshold | High volatility - protect capital |

## External Data Sources

1. **Primary:** Yahoo Finance API (`query1.finance.yahoo.com`)
2. **Fallback:** CNBC API (`quote.cnbc.com`)

The application automatically falls back to CNBC if Yahoo fails.

## Code Conventions

### Naming
- `camelCase` for variables and functions
- `SCREAMING_SNAKE_CASE` for constants/modes
- Descriptive names preferred (`fetchVix`, `processVix`, `sendDiscordAlert`)

### Patterns
- Async/await for all asynchronous operations
- Try-catch blocks around network calls
- RESTful API design (GET for reads, POST for writes)
- Console logging with timestamps for debugging

### Formatting
- 2-space indentation
- VIX values displayed with `toFixed(2)`
- ISO timestamps for logging

## Development Workflow

### Making Changes to server.js

1. **Configuration changes:** Modify the `config` object (lines 7-10)
2. **State changes:** Update the `state` object structure (lines 12+)
3. **New endpoints:** Add routes after line 124
4. **UI changes:** Modify the HTML string in the root route handler

### Testing

```bash
# Health check
curl http://localhost:3000/health

# Get current VIX data
curl http://localhost:3000/api/vix

# Force refresh
curl http://localhost:3000/api/refresh

# Update configuration
curl -X POST http://localhost:3000/api/config \
  -H "Content-Type: application/json" \
  -d '{"webhook": "YOUR_URL", "threshold": 18}'

# Test webhook
curl -X POST http://localhost:3000/api/test
```

### Adding New Features

When extending functionality:
1. Keep the single-file architecture unless complexity demands splitting
2. Add new state properties to the `state` object
3. Follow existing error handling patterns (try-catch with fallbacks)
4. Log important events with timestamps
5. Update API endpoints to expose new functionality

## Key Business Logic

### VIX Threshold Behavior
- Default threshold: 20
- Below threshold = AGGRESSIVE mode (market calm, take risks)
- At or above threshold = CONSERVATIVE mode (market volatile, protect capital)
- Mode changes trigger immediate Discord notifications

### Polling Interval
- VIX data fetched every 60 seconds
- UI auto-refreshes every 60 seconds
- Manual refresh available via `/api/refresh`

## Security Considerations

- No authentication on API endpoints (designed for internal/trusted use)
- Discord webhook URL stored in environment variable (not in code)
- Client-side localStorage persists webhook URL (browser only)
- Consider adding API authentication for production deployment

## Deployment Notes

- Requires Node.js 18.x
- Stateless design (no database required)
- Single instance deployment sufficient
- Compatible with Heroku, Railway, AWS, etc.
- Set environment variables before starting

## Common Tasks for AI Assistants

### Modifying the VIX Threshold Logic
Edit the `processVix()` function around line 49-60

### Adding a New Data Source
Add a new fetch attempt in the `fetchVix()` function with try-catch

### Changing Discord Notification Format
Modify the embed structure in `sendDiscordAlert()` around line 62-89

### Adding New API Endpoints
Add Express routes after line 124, following existing patterns

### UI Modifications
Edit the HTML template string in the `app.get('/')` handler (line 126+)

## Refresh Rate

| Component | Interval |
|-----------|----------|
| Server VIX fetch | 60 seconds |
| Client UI refresh | 60 seconds |
| Discord notifications | On mode change only |

---

*This documentation is designed to help AI assistants understand and work with the VIX Monitor codebase effectively.*
