#!/usr/bin/env python3
"""
Portfolio Dashboard - Real-time P&L and position tracking.

Usage:
    python scripts/dashboard.py
    python scripts/dashboard.py --watch          # Auto-refresh every 30s
    python scripts/dashboard.py --json           # Output as JSON
    python scripts/dashboard.py --category       # Group by category
"""

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import click
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from config.settings import get_settings
from src.api import KalshiAPI
from src.database import DatabaseManager
from src.portfolio import PortfolioTracker, PortfolioSummary

console = Console()


def create_summary_panel(summary: PortfolioSummary) -> Panel:
    """Create the portfolio summary panel."""
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column(justify="right")

    # P&L colors
    daily_color = "green" if summary.daily_pnl >= 0 else "red"
    weekly_color = "green" if summary.weekly_pnl >= 0 else "red"
    monthly_color = "green" if summary.monthly_pnl >= 0 else "red"
    unrealized_color = "green" if summary.total_unrealized_pnl >= 0 else "red"

    table.add_row("Total Value:", f"${summary.total_value:,.2f}")
    table.add_row("Cash:", f"${summary.cash_balance:,.2f}")
    table.add_row("Positions:", f"${summary.positions_value:,.2f}")
    table.add_row("", "")
    table.add_row("Unrealized P&L:", Text(f"${summary.total_unrealized_pnl:+,.2f}", style=unrealized_color))
    table.add_row("Daily P&L:", Text(f"${summary.daily_pnl:+,.2f}", style=daily_color))
    table.add_row("Weekly P&L:", Text(f"${summary.weekly_pnl:+,.2f}", style=weekly_color))
    table.add_row("Monthly P&L:", Text(f"${summary.monthly_pnl:+,.2f}", style=monthly_color))
    table.add_row("", "")
    table.add_row("Max Drawdown:", f"{summary.max_drawdown:.2f}%")
    table.add_row("VaR (95%):", f"${summary.var_95:,.2f}")

    return Panel(table, title="Portfolio Summary", border_style="blue")


def create_positions_table(summary: PortfolioSummary) -> Table:
    """Create the positions table."""
    table = Table(title="Open Positions", expand=True)

    table.add_column("Ticker", style="cyan", no_wrap=True)
    table.add_column("Side", justify="center")
    table.add_column("Size", justify="right")
    table.add_column("Entry", justify="right")
    table.add_column("Current", justify="right")
    table.add_column("P&L", justify="right")
    table.add_column("P&L %", justify="right")
    table.add_column("Resolution", justify="right")

    # Sort by P&L
    sorted_positions = sorted(
        summary.positions,
        key=lambda p: p.unrealized_pnl,
        reverse=True
    )

    for pos in sorted_positions:
        pnl_color = "green" if pos.unrealized_pnl >= 0 else "red"
        side_color = "green" if pos.side == "yes" else "red"

        resolution = f"{pos.hours_to_resolution:.0f}h" if pos.hours_to_resolution else "-"

        table.add_row(
            pos.ticker[:20],
            Text(pos.side.upper(), style=side_color),
            str(pos.size),
            f"${pos.entry_price:.2f}",
            f"${pos.current_price:.2f}",
            Text(f"${pos.unrealized_pnl:+,.2f}", style=pnl_color),
            Text(f"{pos.unrealized_pnl_percent:+.1f}%", style=pnl_color),
            resolution,
        )

    if not summary.positions:
        table.add_row("No open positions", "", "", "", "", "", "", "")

    return table


def create_category_table(summary: PortfolioSummary) -> Table:
    """Create category exposure table."""
    table = Table(title="Exposure by Category", expand=True)

    table.add_column("Category", style="cyan")
    table.add_column("Exposure", justify="right")
    table.add_column("% of Portfolio", justify="right")

    total = sum(summary.exposure_by_category.values()) or 1

    for category, exposure in sorted(
        summary.exposure_by_category.items(),
        key=lambda x: x[1],
        reverse=True
    ):
        pct = (exposure / total) * 100
        table.add_row(
            category.title(),
            f"${exposure:,.2f}",
            f"{pct:.1f}%",
        )

    return table


def create_dashboard(summary: PortfolioSummary) -> Layout:
    """Create the full dashboard layout."""
    layout = Layout()

    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="main"),
        Layout(name="footer", size=3),
    )

    # Header
    header_text = Text()
    header_text.append("KALSHI TRADING BOT", style="bold blue")
    header_text.append(" | ")
    header_text.append(f"Updated: {summary.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}", style="dim")
    layout["header"].update(Panel(header_text, style="on dark_blue"))

    # Main content
    layout["main"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=2),
    )

    layout["left"].split_column(
        Layout(create_summary_panel(summary)),
        Layout(create_category_table(summary)),
    )

    layout["right"].update(create_positions_table(summary))

    # Footer
    mode = "PAPER" if True else "LIVE"  # Would check actual mode
    footer = Text()
    footer.append(f"Mode: {mode}", style="yellow" if mode == "PAPER" else "red")
    footer.append(" | Press Ctrl+C to exit")
    layout["footer"].update(Panel(footer))

    return layout


async def get_portfolio_summary(settings) -> PortfolioSummary:
    """Fetch current portfolio summary."""
    db = DatabaseManager(settings.data.database_url)
    api = KalshiAPI(
        email=settings.kalshi.email,
        password=settings.kalshi.password,
        paper_trading=settings.trading.paper_trading,
    )

    await db.init_db()
    await api.connect()

    try:
        tracker = PortfolioTracker(api, db)
        # Force sync
        await tracker._sync_positions()
        await tracker._update_prices()
        return await tracker.get_summary()
    finally:
        await api.close()
        await db.close()


async def run_dashboard(watch: bool, json_output: bool, by_category: bool) -> None:
    """Run the dashboard."""
    settings = get_settings()

    if not settings.kalshi.email or not settings.kalshi.password:
        console.print("[red]Error: KALSHI_EMAIL and KALSHI_PASSWORD must be set[/red]")
        return

    if json_output:
        summary = await get_portfolio_summary(settings)
        print(json.dumps(summary.to_dict(), indent=2))
        return

    if watch:
        # Live updating dashboard
        with Live(console=console, refresh_per_second=0.1) as live:
            while True:
                try:
                    summary = await get_portfolio_summary(settings)
                    layout = create_dashboard(summary)
                    live.update(layout)
                    await asyncio.sleep(30)
                except KeyboardInterrupt:
                    break
                except Exception as e:
                    console.print(f"[red]Error: {e}[/red]")
                    await asyncio.sleep(5)
    else:
        # Single snapshot
        summary = await get_portfolio_summary(settings)

        if by_category:
            console.print(create_summary_panel(summary))
            console.print()
            console.print(create_category_table(summary))
            console.print()

            # Group positions by category
            by_cat: Dict[str, List] = {}
            for pos in summary.positions:
                cat = pos.category
                if cat not in by_cat:
                    by_cat[cat] = []
                by_cat[cat].append(pos)

            for cat, positions in sorted(by_cat.items()):
                table = Table(title=f"{cat.title()} Positions")
                table.add_column("Ticker")
                table.add_column("Side")
                table.add_column("P&L", justify="right")

                for pos in positions:
                    pnl_color = "green" if pos.unrealized_pnl >= 0 else "red"
                    table.add_row(
                        pos.ticker,
                        pos.side.upper(),
                        Text(f"${pos.unrealized_pnl:+,.2f}", style=pnl_color),
                    )
                console.print(table)
                console.print()
        else:
            layout = create_dashboard(summary)
            console.print(layout)


@click.command()
@click.option("--watch", "-w", is_flag=True, help="Auto-refresh every 30 seconds")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--category", "-c", "by_category", is_flag=True, help="Group by category")
def main(watch: bool, json_output: bool, by_category: bool) -> None:
    """Portfolio Dashboard - Real-time P&L tracking."""
    asyncio.run(run_dashboard(watch, json_output, by_category))


if __name__ == "__main__":
    main()
