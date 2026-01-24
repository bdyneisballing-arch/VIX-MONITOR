#!/bin/bash
# Kalshi Trading Bot - Quick Start Script

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Get script directory
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

# Check Python version
PYTHON_VERSION=$(python3 --version 2>&1 | cut -d' ' -f2 | cut -d'.' -f1,2)
REQUIRED_VERSION="3.11"

echo -e "${BLUE}========================================${NC}"
echo -e "${BLUE}    KALSHI TRADING BOT${NC}"
echo -e "${BLUE}========================================${NC}"
echo ""

# Check if .env exists
if [ ! -f ".env" ]; then
    echo -e "${YELLOW}Warning: .env file not found${NC}"
    echo -e "Creating from .env.example..."
    cp .env.example .env
    echo -e "${RED}Please edit .env with your credentials before running${NC}"
    exit 1
fi

# Check if venv exists
if [ ! -d "venv" ]; then
    echo -e "${YELLOW}Creating virtual environment...${NC}"
    python3 -m venv venv
fi

# Activate venv
source venv/bin/activate

# Install dependencies if needed
if [ ! -f "venv/.installed" ]; then
    echo -e "${YELLOW}Installing dependencies...${NC}"
    pip install -q -r requirements.txt
    touch venv/.installed
fi

# Create data directory
mkdir -p data

# Parse command line arguments
case "${1:-bot}" in
    bot|run)
        echo -e "${GREEN}Starting bot in PAPER trading mode...${NC}"
        echo -e "${YELLOW}Use --live flag for real trading${NC}"
        echo ""
        python main.py "${@:2}"
        ;;
    live)
        echo -e "${RED}Starting bot in LIVE trading mode!${NC}"
        echo ""
        python main.py --live "${@:2}"
        ;;
    dash|dashboard)
        echo -e "${GREEN}Opening portfolio dashboard...${NC}"
        python scripts/dashboard.py "${@:2}"
        ;;
    arb|arbitrage)
        echo -e "${GREEN}Scanning for arbitrage opportunities...${NC}"
        python main.py --scan-arb
        ;;
    whale|whales)
        echo -e "${GREEN}Showing whale statistics...${NC}"
        python main.py --whale-stats
        ;;
    weather)
        echo -e "${GREEN}Monitoring weather markets...${NC}"
        python scripts/weather_monitor.py "${@:2}"
        ;;
    analyze)
        echo -e "${GREEN}Analyzing whale performance...${NC}"
        python scripts/analyze_whales.py "${@:2}"
        ;;
    backfill)
        echo -e "${GREEN}Backfilling historical data...${NC}"
        python scripts/backfill_history.py "${@:2}"
        ;;
    help|--help|-h)
        echo "Usage: ./run.sh [command] [options]"
        echo ""
        echo "Commands:"
        echo "  bot, run      Start the bot (paper trading, default)"
        echo "  live          Start the bot (LIVE trading)"
        echo "  dash          Show portfolio dashboard"
        echo "  arb           Scan for arbitrage opportunities"
        echo "  whale         Show whale tracking statistics"
        echo "  weather       Monitor weather markets"
        echo "  analyze       Analyze whale performance"
        echo "  backfill      Backfill historical data"
        echo "  help          Show this help message"
        echo ""
        echo "Examples:"
        echo "  ./run.sh                    # Start bot (paper)"
        echo "  ./run.sh dash --watch       # Live updating dashboard"
        echo "  ./run.sh weather --city NYC # NYC weather markets"
        echo "  ./run.sh backfill --days 7  # Backfill 7 days"
        ;;
    *)
        echo -e "${RED}Unknown command: $1${NC}"
        echo "Run './run.sh help' for usage"
        exit 1
        ;;
esac
