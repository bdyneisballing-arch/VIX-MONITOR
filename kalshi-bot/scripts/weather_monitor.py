#!/usr/bin/env python3
"""
Weather Market Monitor - Track weather prediction markets.

Usage:
    python scripts/weather_monitor.py
    python scripts/weather_monitor.py --alerts     # Enable Discord alerts for weather
    python scripts/weather_monitor.py --city NYC   # Filter by city
"""

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import click
from rich.console import Console
from rich.table import Table
from rich.text import Text

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from config.settings import get_settings
from config.markets import MarketCategory, TICKER_CATEGORY_MAP
from src.api import KalshiAPI, Market
from src.database import DatabaseManager

console = Console()


# Weather-specific ticker patterns
WEATHER_PATTERNS = [
    "TEMP", "SNOW", "RAIN", "HURRICANE", "STORM", "TORNADO",
    "FLOOD", "HEAT", "COLD", "WEATHER", "HIGHTEMP", "LOWTEMP",
    "DROUGHT", "WILDFIRE", "CLIMATE"
]

# City patterns for weather markets
CITY_PATTERNS = {
    "NYC": ["NYC", "NEWYORK", "NY-"],
    "LA": ["LA-", "LOSANGELES", "LAX"],
    "CHI": ["CHI", "CHICAGO"],
    "MIA": ["MIA", "MIAMI"],
    "DEN": ["DEN", "DENVER"],
    "SEA": ["SEA", "SEATTLE"],
    "PHX": ["PHX", "PHOENIX"],
    "DFW": ["DFW", "DALLAS"],
}


def is_weather_market(ticker: str) -> bool:
    """Check if ticker is a weather market."""
    ticker_upper = ticker.upper()
    return any(pattern in ticker_upper for pattern in WEATHER_PATTERNS)


def get_city(ticker: str) -> Optional[str]:
    """Extract city from ticker."""
    ticker_upper = ticker.upper()
    for city, patterns in CITY_PATTERNS.items():
        if any(pattern in ticker_upper for pattern in patterns):
            return city
    return None


def extract_weather_type(ticker: str) -> str:
    """Extract weather event type from ticker."""
    ticker_upper = ticker.upper()
    if "TEMP" in ticker_upper or "HIGHTEMP" in ticker_upper or "LOWTEMP" in ticker_upper:
        return "Temperature"
    if "SNOW" in ticker_upper:
        return "Snow"
    if "RAIN" in ticker_upper:
        return "Rain"
    if "HURRICANE" in ticker_upper:
        return "Hurricane"
    if "STORM" in ticker_upper:
        return "Storm"
    if "TORNADO" in ticker_upper:
        return "Tornado"
    if "FLOOD" in ticker_upper:
        return "Flood"
    if "HEAT" in ticker_upper:
        return "Heat"
    if "COLD" in ticker_upper:
        return "Cold"
    if "DROUGHT" in ticker_upper:
        return "Drought"
    if "WILDFIRE" in ticker_upper:
        return "Wildfire"
    return "Other"


async def fetch_weather_markets(api: KalshiAPI, city_filter: Optional[str] = None) -> List[Market]:
    """Fetch all weather-related markets."""
    all_markets = await api.get_all_markets(status="open")

    weather_markets = []
    for market in all_markets:
        if is_weather_market(market.ticker):
            if city_filter:
                market_city = get_city(market.ticker)
                if market_city and market_city.upper() == city_filter.upper():
                    weather_markets.append(market)
            else:
                weather_markets.append(market)

    return weather_markets


def create_weather_table(markets: List[Market]) -> Table:
    """Create weather markets table."""
    table = Table(title="Weather Markets", expand=True)

    table.add_column("Ticker", style="cyan", no_wrap=True)
    table.add_column("Type", style="yellow")
    table.add_column("City")
    table.add_column("YES Bid", justify="right")
    table.add_column("YES Ask", justify="right")
    table.add_column("Spread", justify="right")
    table.add_column("Volume 24h", justify="right")
    table.add_column("Closes", justify="right")

    # Sort by volume
    markets_sorted = sorted(markets, key=lambda m: m.volume_24h, reverse=True)

    for market in markets_sorted:
        city = get_city(market.ticker) or "-"
        weather_type = extract_weather_type(market.ticker)
        spread = market.yes_ask - market.yes_bid

        # Format close time
        if market.close_time:
            hours_to_close = (market.close_time - datetime.utcnow()).total_seconds() / 3600
            if hours_to_close < 24:
                close_str = f"{hours_to_close:.0f}h"
                close_style = "red" if hours_to_close < 6 else "yellow"
            else:
                close_str = f"{hours_to_close/24:.0f}d"
                close_style = ""
        else:
            close_str = "-"
            close_style = ""

        table.add_row(
            market.ticker[:25],
            weather_type,
            city,
            f"${market.yes_bid:.2f}",
            f"${market.yes_ask:.2f}",
            f"${spread:.2f}",
            f"${market.volume_24h:,.0f}",
            Text(close_str, style=close_style) if close_style else close_str,
        )

    return table


def create_summary_stats(markets: List[Market]) -> Table:
    """Create summary statistics."""
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column(justify="right")

    total_volume = sum(m.volume_24h for m in markets)
    avg_spread = sum(m.yes_ask - m.yes_bid for m in markets) / len(markets) if markets else 0

    # Count by type
    by_type: Dict[str, int] = {}
    for m in markets:
        t = extract_weather_type(m.ticker)
        by_type[t] = by_type.get(t, 0) + 1

    # Count by city
    by_city: Dict[str, int] = {}
    for m in markets:
        c = get_city(m.ticker) or "Other"
        by_city[c] = by_city.get(c, 0) + 1

    table.add_row("Total Markets:", str(len(markets)))
    table.add_row("Total 24h Volume:", f"${total_volume:,.0f}")
    table.add_row("Avg Spread:", f"${avg_spread:.3f}")
    table.add_row("", "")
    table.add_row("By Type:", "")
    for t, count in sorted(by_type.items(), key=lambda x: x[1], reverse=True)[:5]:
        table.add_row(f"  {t}:", str(count))
    table.add_row("", "")
    table.add_row("By City:", "")
    for c, count in sorted(by_city.items(), key=lambda x: x[1], reverse=True)[:5]:
        table.add_row(f"  {c}:", str(count))

    return table


async def run_monitor(city: Optional[str], alerts: bool) -> None:
    """Run the weather monitor."""
    settings = get_settings()

    if not settings.kalshi.email or not settings.kalshi.password:
        console.print("[red]Error: KALSHI_EMAIL and KALSHI_PASSWORD must be set[/red]")
        return

    api = KalshiAPI(
        email=settings.kalshi.email,
        password=settings.kalshi.password,
        paper_trading=True,
    )

    await api.connect()

    try:
        console.print("\n[bold blue]WEATHER MARKET MONITOR[/bold blue]\n")

        markets = await fetch_weather_markets(api, city)

        if not markets:
            console.print("[yellow]No weather markets found[/yellow]")
            if city:
                console.print(f"[dim]Try without --city filter[/dim]")
            return

        # Show summary
        console.print(create_summary_stats(markets))
        console.print()

        # Show markets table
        console.print(create_weather_table(markets))

        # High probability events (YES > 70%)
        high_prob = [m for m in markets if m.yes_bid >= 0.70]
        if high_prob:
            console.print("\n[bold yellow]HIGH PROBABILITY EVENTS (YES > 70%)[/bold yellow]\n")
            for m in sorted(high_prob, key=lambda x: x.yes_bid, reverse=True)[:10]:
                console.print(f"  {m.ticker}: {m.yes_bid*100:.0f}% - {m.title[:60]}")

        # Low probability events (YES < 30%)
        low_prob = [m for m in markets if m.yes_ask <= 0.30]
        if low_prob:
            console.print("\n[bold green]LOW PROBABILITY EVENTS (YES < 30%)[/bold green]\n")
            for m in sorted(low_prob, key=lambda x: x.yes_ask)[:10]:
                console.print(f"  {m.ticker}: {m.yes_ask*100:.0f}% - {m.title[:60]}")

        # Markets closing soon
        closing_soon = [
            m for m in markets
            if m.close_time and (m.close_time - datetime.utcnow()).total_seconds() < 24 * 3600
        ]
        if closing_soon:
            console.print("\n[bold red]CLOSING WITHIN 24 HOURS[/bold red]\n")
            for m in sorted(closing_soon, key=lambda x: x.close_time):
                hours = (m.close_time - datetime.utcnow()).total_seconds() / 3600
                console.print(f"  {m.ticker}: {hours:.1f}h - YES: {m.yes_bid*100:.0f}%")

    finally:
        await api.close()


@click.command()
@click.option("--city", "-c", default=None, help="Filter by city (NYC, LA, CHI, etc.)")
@click.option("--alerts", "-a", is_flag=True, help="Enable Discord alerts")
def main(city: Optional[str], alerts: bool) -> None:
    """Weather Market Monitor."""
    asyncio.run(run_monitor(city, alerts))


if __name__ == "__main__":
    main()
