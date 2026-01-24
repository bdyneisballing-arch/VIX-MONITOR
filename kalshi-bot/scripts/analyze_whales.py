#!/usr/bin/env python3
"""
Analyze whale trading performance.

This script generates reports on whale wallet performance,
including win rates, profitability, and trading patterns.

Usage:
    python scripts/analyze_whales.py
    python scripts/analyze_whales.py --export whale_report.csv
"""

import asyncio
import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

import click
from rich.console import Console
from rich.table import Table
from sqlalchemy import select, func

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from config.settings import get_settings
from src.database import DatabaseManager, WhaleWallet, Trade, Market

console = Console()


async def get_whale_performance(db: DatabaseManager) -> List[Dict[str, Any]]:
    """Get detailed whale performance data."""
    results = []

    async for session in db.get_session():
        # Get all whales with significant activity
        whale_result = await session.execute(
            select(WhaleWallet)
            .where(WhaleWallet.total_trades >= 5)
            .order_by(WhaleWallet.score.desc())
        )
        whales = list(whale_result.scalars().all())

        for whale in whales:
            # Get trades with resolved markets
            trade_result = await session.execute(
                select(Trade, Market)
                .join(Market)
                .where(Trade.whale_wallet_id == whale.id)
                .where(Market.result.isnot(None))
            )
            resolved_trades = list(trade_result.all())

            # Calculate performance metrics
            wins = 0
            losses = 0
            total_profit = 0.0
            categories = {}

            for trade, market in resolved_trades:
                is_win = (
                    (trade.side == "yes" and market.result == "yes") or
                    (trade.side == "no" and market.result == "no")
                )

                if is_win:
                    wins += 1
                    profit = (1.0 - trade.price) * trade.volume
                else:
                    losses += 1
                    profit = -trade.price * trade.volume

                total_profit += profit

                cat = market.category or "other"
                if cat not in categories:
                    categories[cat] = {"count": 0, "volume": 0}
                categories[cat]["count"] += 1
                categories[cat]["volume"] += trade.volume

            # Calculate time-based metrics
            recent_trades = [t for t, m in resolved_trades
                           if t.timestamp >= datetime.utcnow() - timedelta(days=30)]

            results.append({
                "wallet_hash": whale.wallet_hash[:12],
                "score": whale.score,
                "total_trades": whale.total_trades,
                "resolved_trades": len(resolved_trades),
                "wins": wins,
                "losses": losses,
                "win_rate": wins / (wins + losses) if (wins + losses) > 0 else 0,
                "total_volume": whale.total_volume,
                "total_profit": total_profit,
                "roi": total_profit / whale.total_volume if whale.total_volume > 0 else 0,
                "avg_position": whale.avg_position_size,
                "top_category": max(categories.items(), key=lambda x: x[1]["volume"])[0]
                              if categories else "N/A",
                "recent_activity": len(recent_trades),
                "first_seen": whale.first_seen,
                "last_seen": whale.last_seen,
            })

    return sorted(results, key=lambda x: x["score"], reverse=True)


async def get_category_analysis(db: DatabaseManager) -> Dict[str, Dict[str, Any]]:
    """Analyze whale performance by market category."""
    categories = {}

    async for session in db.get_session():
        result = await session.execute(
            select(Trade, Market, WhaleWallet)
            .join(Market)
            .join(WhaleWallet)
            .where(Trade.is_whale == True)
            .where(Market.result.isnot(None))
        )
        trades = list(result.all())

        for trade, market, whale in trades:
            cat = market.category or "other"

            if cat not in categories:
                categories[cat] = {
                    "total_volume": 0,
                    "trade_count": 0,
                    "wins": 0,
                    "losses": 0,
                    "unique_whales": set(),
                }

            categories[cat]["total_volume"] += trade.volume
            categories[cat]["trade_count"] += 1
            categories[cat]["unique_whales"].add(whale.wallet_hash)

            is_win = (
                (trade.side == "yes" and market.result == "yes") or
                (trade.side == "no" and market.result == "no")
            )
            if is_win:
                categories[cat]["wins"] += 1
            else:
                categories[cat]["losses"] += 1

    # Calculate win rates and convert sets
    for cat in categories:
        wins = categories[cat]["wins"]
        losses = categories[cat]["losses"]
        categories[cat]["win_rate"] = wins / (wins + losses) if (wins + losses) > 0 else 0
        categories[cat]["unique_whales"] = len(categories[cat]["unique_whales"])

    return categories


async def run_analysis(export_path: str | None) -> None:
    """Run whale analysis."""
    settings = get_settings()
    db = DatabaseManager(settings.data.database_url)

    await db.init_db()

    try:
        console.print("\n[bold]WHALE PERFORMANCE ANALYSIS[/bold]\n")

        # Get performance data
        whale_data = await get_whale_performance(db)

        if not whale_data:
            console.print("[yellow]No whale data found. Run the bot first to collect data.[/yellow]")
            return

        # Display top whales
        table = Table(title="Top 20 Whales by Score")
        table.add_column("Wallet")
        table.add_column("Score")
        table.add_column("Win Rate")
        table.add_column("Trades")
        table.add_column("Volume")
        table.add_column("Profit")
        table.add_column("ROI")
        table.add_column("Category")

        for whale in whale_data[:20]:
            win_rate_color = "green" if whale["win_rate"] >= 0.55 else "red" if whale["win_rate"] < 0.45 else "yellow"
            profit_color = "green" if whale["total_profit"] >= 0 else "red"

            table.add_row(
                whale["wallet_hash"],
                f"{whale['score']:.1f}",
                f"[{win_rate_color}]{whale['win_rate']*100:.1f}%[/]",
                str(whale["total_trades"]),
                f"${whale['total_volume']:,.0f}",
                f"[{profit_color}]${whale['total_profit']:,.0f}[/]",
                f"{whale['roi']*100:.1f}%",
                whale["top_category"],
            )

        console.print(table)

        # Category analysis
        console.print("\n[bold]WHALE PERFORMANCE BY CATEGORY[/bold]\n")
        category_data = await get_category_analysis(db)

        cat_table = Table()
        cat_table.add_column("Category")
        cat_table.add_column("Volume")
        cat_table.add_column("Trades")
        cat_table.add_column("Win Rate")
        cat_table.add_column("Whales")

        for cat, data in sorted(category_data.items(), key=lambda x: x[1]["total_volume"], reverse=True):
            win_rate_color = "green" if data["win_rate"] >= 0.55 else "red" if data["win_rate"] < 0.45 else "yellow"

            cat_table.add_row(
                cat,
                f"${data['total_volume']:,.0f}",
                str(data["trade_count"]),
                f"[{win_rate_color}]{data['win_rate']*100:.1f}%[/]",
                str(data["unique_whales"]),
            )

        console.print(cat_table)

        # Summary stats
        console.print("\n[bold]SUMMARY STATISTICS[/bold]\n")

        profitable_whales = [w for w in whale_data if w["total_profit"] > 0]
        high_win_rate = [w for w in whale_data if w["win_rate"] >= 0.55]

        summary = Table.grid()
        summary.add_column()
        summary.add_column()
        summary.add_row("Total Whales Analyzed:", str(len(whale_data)))
        summary.add_row("Profitable Whales:", f"{len(profitable_whales)} ({len(profitable_whales)/len(whale_data)*100:.1f}%)")
        summary.add_row("High Win Rate (55%+):", f"{len(high_win_rate)} ({len(high_win_rate)/len(whale_data)*100:.1f}%)")
        summary.add_row("Avg Win Rate:", f"{sum(w['win_rate'] for w in whale_data)/len(whale_data)*100:.1f}%")
        summary.add_row("Total Whale Volume:", f"${sum(w['total_volume'] for w in whale_data):,.0f}")

        console.print(summary)

        # Export if requested
        if export_path:
            columns = list(whale_data[0].keys())

            with open(export_path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()
                for whale in whale_data:
                    row = {k: v for k, v in whale.items()}
                    row["first_seen"] = row["first_seen"].isoformat() if row["first_seen"] else ""
                    row["last_seen"] = row["last_seen"].isoformat() if row["last_seen"] else ""
                    writer.writerow(row)

            console.print(f"\n[green]Exported to {export_path}[/green]")

    finally:
        await db.close()


@click.command()
@click.option("--export", "export_path", default=None, help="Export to CSV file")
def main(export_path: str | None) -> None:
    """Analyze whale trading performance."""
    asyncio.run(run_analysis(export_path))


if __name__ == "__main__":
    main()
