#!/usr/bin/env python3
"""
Backfill historical data from Kalshi API.

This script fetches historical trades and market data to populate
the database for backtesting and ML training.

Usage:
    python scripts/backfill_history.py --days 7
    python scripts/backfill_history.py --days 30 --markets "PRES-*"
"""

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

import click
from rich.console import Console
from rich.progress import Progress, TaskID

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from config.settings import get_settings
from src.api import KalshiAPI
from src.database import DatabaseManager
from src.data_collector import DataCollector

console = Console()


async def backfill_trades(
    api: KalshiAPI,
    db: DatabaseManager,
    days: int,
    market_pattern: str | None,
    progress: Progress,
) -> int:
    """Backfill historical trades."""
    total_trades = 0

    # Get markets
    markets = await api.get_all_markets()

    if market_pattern:
        import fnmatch
        markets = [m for m in markets if fnmatch.fnmatch(m.ticker.upper(), market_pattern.upper())]

    task = progress.add_task("[cyan]Backfilling trades...", total=len(markets))

    for market in markets:
        try:
            # Fetch trades for this market
            trades = await api.get_recent_trades(
                ticker=market.ticker,
                hours=days * 24,
            )

            # Store trades
            async for session in db.get_session():
                db_market = await db.get_or_create_market(
                    session,
                    market.ticker,
                    market.title,
                    market.category,
                    market.close_time,
                )

                for trade in trades:
                    try:
                        await db.record_trade(
                            session,
                            db_market.id,
                            trade.trade_id,
                            trade.price,
                            trade.volume,
                            "yes" if trade.taker_side == "buy" else "no",
                            trade.taker_side,
                            trade.timestamp,
                            is_whale=trade.volume >= 500,
                        )
                        total_trades += 1
                    except Exception:
                        # Likely duplicate, skip
                        pass

            progress.update(task, advance=1)

            # Rate limit
            await asyncio.sleep(0.2)

        except Exception as e:
            console.print(f"[yellow]Error for {market.ticker}: {e}[/yellow]")

    return total_trades


async def backfill_market_data(
    api: KalshiAPI,
    db: DatabaseManager,
    progress: Progress,
) -> int:
    """Backfill current market data."""
    markets = await api.get_all_markets()

    task = progress.add_task("[cyan]Updating market data...", total=len(markets))
    updated = 0

    for market in markets:
        try:
            async for session in db.get_session():
                db_market = await db.get_or_create_market(
                    session,
                    market.ticker,
                    market.title,
                    market.category,
                    market.close_time,
                )

                # Update market info
                db_market.status = market.status
                db_market.result = market.result

                updated += 1

            progress.update(task, advance=1)

        except Exception as e:
            console.print(f"[yellow]Error for {market.ticker}: {e}[/yellow]")

    return updated


async def run_backfill(days: int, market_pattern: str | None) -> None:
    """Run the backfill process."""
    settings = get_settings()

    db = DatabaseManager(settings.data.database_url)
    api = KalshiAPI(
        email=settings.kalshi.email,
        password=settings.kalshi.password,
        paper_trading=True,
    )

    await db.init_db()
    await api.connect()

    try:
        with Progress() as progress:
            console.print(f"\n[bold]Backfilling {days} days of history[/bold]\n")

            # Backfill market data
            markets_updated = await backfill_market_data(api, db, progress)
            console.print(f"[green]Updated {markets_updated} markets[/green]")

            # Backfill trades
            trades_added = await backfill_trades(api, db, days, market_pattern, progress)
            console.print(f"[green]Added {trades_added} trades[/green]")

            # Backfill ML labels
            console.print("\n[cyan]Backfilling ML labels...[/cyan]")
            collector = DataCollector(api, db)
            labels_updated = await collector.backfill_labels()
            price_labels = await collector.backfill_price_labels()
            console.print(f"[green]Updated {labels_updated} resolution labels[/green]")
            console.print(f"[green]Updated {price_labels} price labels[/green]")

        console.print("\n[bold green]Backfill complete![/bold green]\n")

    finally:
        await api.close()
        await db.close()


@click.command()
@click.option("--days", default=7, help="Number of days to backfill")
@click.option("--markets", default=None, help="Market pattern to filter (e.g., 'PRES-*')")
def main(days: int, markets: str | None) -> None:
    """Backfill historical data from Kalshi API."""
    asyncio.run(run_backfill(days, markets))


if __name__ == "__main__":
    main()
