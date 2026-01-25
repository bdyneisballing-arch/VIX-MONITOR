#!/usr/bin/env python3
"""
Kalshi Trading Bot - Main Orchestrator

Whale tracking, arbitrage detection, and ML-ready data collection.
Discord alerts for everything.

Usage:
    python main.py              # Run in paper trading mode (default)
    python main.py --live       # Run in live trading mode
    python main.py --dashboard  # Show portfolio dashboard only
"""

import asyncio
import signal
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import click
import structlog
from rich.console import Console
from rich.table import Table

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

from config.settings import Settings, get_settings
from src.api import KalshiAPI
from src.arbitrage import ArbitrageDetector, ArbConfig, ArbOpportunity
from src.data_collector import DataCollector, DataCollectorConfig
from src.database import DatabaseManager
from src.discord_alerts import DiscordAlerter
from src.external_signals import ExternalSignalCollector, SignalConfig
from src.portfolio import PortfolioTracker, PortfolioConfig, PositionAlert
from src.whale_tracker import WhaleTracker, WhaleConfig, WhaleAlert

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.dev.ConsoleRenderer() if sys.stderr.isatty() else structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger(__name__)
console = Console()


class KalshiBot:
    """Main bot orchestrator."""

    def __init__(self, settings: Settings, live_mode: bool = False):
        self.settings = settings
        self.live_mode = live_mode

        # Override paper trading based on CLI flag
        paper_trading = not live_mode

        # Initialize components
        self.db = DatabaseManager(settings.data.database_url)

        self.api = KalshiAPI(
            email=settings.kalshi.email,
            password=settings.kalshi.password,
            api_key_id=settings.kalshi.api_key_id,
            private_key_path=settings.kalshi.private_key_path,
            api_base=settings.kalshi.api_base,
            rate_limit=settings.rate_limit.rate_limit,
            rate_period=settings.rate_limit.rate_period,
            paper_trading=paper_trading,
        )

        self.discord = DiscordAlerter(
            main_webhook=settings.discord.main_webhook,
            whale_webhook=settings.discord.whale_webhook,
            arb_webhook=settings.discord.arb_webhook,
            position_webhook=settings.discord.position_webhook,
            system_webhook=settings.discord.system_webhook,
        )

        # Whale tracker with alert callback
        whale_config = WhaleConfig(
            single_trade_threshold=settings.trading.whale_threshold_single,
            window_volume_threshold=settings.trading.whale_threshold_5min,
            alert_score_threshold=settings.trading.whale_alert_score,
            alert_size_threshold=settings.trading.whale_alert_size,
        )
        self.whale_tracker = WhaleTracker(
            api=self.api,
            db=self.db,
            config=whale_config,
            alert_callback=self._on_whale_alert,
        )

        # Arbitrage detector with alert callback
        arb_config = ArbConfig(
            min_edge_after_fees=settings.trading.min_arb_edge,
        )
        self.arb_detector = ArbitrageDetector(
            api=self.api,
            db=self.db,
            config=arb_config,
            alert_callback=self._on_arb_alert,
        )

        # Portfolio tracker with alert callback
        portfolio_config = PortfolioConfig()
        self.portfolio_tracker = PortfolioTracker(
            api=self.api,
            db=self.db,
            config=portfolio_config,
            alert_callback=self._on_position_alert,
        )

        # Data collector
        data_config = DataCollectorConfig(
            snapshot_interval_sec=settings.data.snapshot_interval_sec,
            orderbook_depth=settings.data.orderbook_depth,
        )
        self.data_collector = DataCollector(
            api=self.api,
            db=self.db,
            config=data_config,
        )

        # External signals collector
        signal_config = SignalConfig(
            news_api_key=settings.news_api_key,
        )
        self.signal_collector = ExternalSignalCollector(
            db=self.db,
            config=signal_config,
        )

        # State
        self._running = False
        self._tasks = []
        self._last_heartbeat: Optional[datetime] = None

    async def _on_whale_alert(self, alert: WhaleAlert) -> None:
        """Handle whale alert."""
        await self.discord.send_whale_alert(alert)

    async def _on_arb_alert(self, arb: ArbOpportunity) -> None:
        """Handle arbitrage alert."""
        await self.discord.send_arb_alert(arb)

    async def _on_position_alert(self, alert: PositionAlert) -> None:
        """Handle position alert."""
        await self.discord.send_position_alert(alert)

    async def start(self) -> None:
        """Start all bot components."""
        logger.info(
            "Starting Kalshi Bot",
            live_mode=self.live_mode,
            paper_trading=not self.live_mode,
        )

        # Initialize database
        await self.db.init_db()
        logger.info("Database initialized")

        # Connect to Kalshi API
        await self.api.connect()
        logger.info("Connected to Kalshi API")

        # Start Discord alerter
        await self.discord.start()

        # Send startup notification
        await self.discord.send_system_alert(
            title="Bot Started",
            message=f"Kalshi Bot started in {'LIVE' if self.live_mode else 'PAPER'} trading mode",
            severity="info",
            details={
                "Mode": "LIVE" if self.live_mode else "PAPER",
                "Whale Threshold": f"${self.settings.trading.whale_threshold_single}",
                "Min Arb Edge": f"{self.settings.trading.min_arb_edge * 100}%",
            },
        )

        # Start all components
        self._running = True

        self._tasks = [
            asyncio.create_task(self.whale_tracker.start()),
            asyncio.create_task(self.arb_detector.start()),
            asyncio.create_task(self.portfolio_tracker.start()),
            asyncio.create_task(self.data_collector.start()),
            asyncio.create_task(self.signal_collector.start()),
            asyncio.create_task(self._heartbeat_loop()),
            asyncio.create_task(self._daily_summary_loop()),
        ]

        logger.info("All components started")

    async def stop(self) -> None:
        """Stop all bot components gracefully."""
        logger.info("Stopping Kalshi Bot")
        self._running = False

        # Stop all components
        await self.whale_tracker.stop()
        await self.arb_detector.stop()
        await self.portfolio_tracker.stop()
        await self.data_collector.stop()
        await self.signal_collector.stop()

        # Cancel remaining tasks
        for task in self._tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        # Send shutdown notification
        try:
            await self.discord.send_system_alert(
                title="Bot Stopped",
                message="Kalshi Bot has been shut down",
                severity="warning",
            )
        except Exception:
            pass

        # Close connections
        await self.discord.stop()
        await self.api.close()
        await self.db.close()

        logger.info("Kalshi Bot stopped")

    async def _heartbeat_loop(self) -> None:
        """Send periodic heartbeats and check for dead components."""
        while self._running:
            try:
                self._last_heartbeat = datetime.utcnow()

                # Record heartbeat
                async for session in self.db.get_session():
                    await self.db.record_heartbeat(
                        session,
                        component="main",
                        status="healthy",
                        metrics={
                            "uptime_hours": (datetime.utcnow() - self._last_heartbeat).total_seconds() / 3600
                            if self._last_heartbeat else 0,
                        },
                    )

                # Check for component timeouts
                for component in ["whale_tracker", "arb_detector", "portfolio_tracker"]:
                    async for session in self.db.get_session():
                        timed_out = await self.db.check_heartbeat_timeout(
                            session,
                            component,
                            timeout_seconds=self.settings.system.heartbeat_timeout_sec,
                        )
                        if timed_out:
                            heartbeat = await self.db.get_last_heartbeat(session, component)
                            if heartbeat:
                                await self.discord.send_heartbeat_timeout(
                                    component,
                                    heartbeat.timestamp,
                                )

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in heartbeat loop", error=str(e))

            await asyncio.sleep(self.settings.system.heartbeat_interval_sec)

    async def _daily_summary_loop(self) -> None:
        """Send daily portfolio summary."""
        while self._running:
            try:
                now = datetime.utcnow()

                # Send summary at 00:00 UTC
                if now.hour == 0 and now.minute < 5:
                    summary = await self.portfolio_tracker.get_summary()
                    await self.discord.send_daily_summary(summary)
                    await asyncio.sleep(300)  # Wait 5 min to avoid duplicate

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in daily summary loop", error=str(e))

            await asyncio.sleep(60)  # Check every minute

    async def run_forever(self) -> None:
        """Run the bot until interrupted."""
        await self.start()

        logger.info("Bot running, press Ctrl+C to stop")

        # Windows-compatible: just wait for tasks or KeyboardInterrupt
        try:
            while self._running:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass

        await self.stop()

    async def show_dashboard(self) -> None:
        """Show portfolio dashboard."""
        await self.db.init_db()
        await self.api.connect()

        try:
            summary = await self.portfolio_tracker.get_summary()
            print(self.portfolio_tracker.format_cli_table(summary))
        finally:
            await self.api.close()
            await self.db.close()

    async def scan_arbitrage(self) -> None:
        """Run a single arbitrage scan."""
        await self.db.init_db()
        await self.api.connect()

        try:
            results = await self.arb_detector.scan_all()

            console.print("\n[bold]ARBITRAGE SCAN RESULTS[/bold]\n")

            for arb_type, opportunities in results.items():
                if opportunities:
                    table = Table(title=f"{arb_type.upper()} Arbitrage")
                    table.add_column("Market(s)")
                    table.add_column("Edge")
                    table.add_column("After Fees")
                    table.add_column("Action")

                    for opp in opportunities:
                        data = opp.to_dict()
                        markets = data.get("ticker", f"{data.get('ticker_1', '')} / {data.get('ticker_2', '')}")
                        table.add_row(
                            markets,
                            f"{data['edge_raw']:.2f}%",
                            f"{data['edge_after_fees']:.2f}%",
                            data.get("recommended_action", "Buy YES + NO"),
                        )

                    console.print(table)
                    console.print()

            if not any(results.values()):
                console.print("[yellow]No arbitrage opportunities found[/yellow]")

        finally:
            await self.api.close()
            await self.db.close()

    async def show_whale_stats(self) -> None:
        """Show whale tracking statistics."""
        await self.db.init_db()
        await self.api.connect()

        try:
            stats = await self.whale_tracker.get_whale_stats()

            console.print("\n[bold]WHALE TRACKING STATS[/bold]\n")

            table = Table()
            table.add_column("Metric")
            table.add_column("Value")

            table.add_row("Total Whales Tracked", str(stats["total_whales"]))
            table.add_row("High Score Whales (70+)", str(stats["high_score_whales"]))
            table.add_row("Total Whale Volume", f"${stats['total_whale_volume']:,.0f}")
            table.add_row("Average Score", f"{stats['avg_score']:.1f}")

            console.print(table)

            if stats.get("top_5_whales"):
                console.print("\n[bold]TOP 5 WHALES[/bold]\n")
                whale_table = Table()
                whale_table.add_column("Wallet")
                whale_table.add_column("Score")
                whale_table.add_column("Volume")
                whale_table.add_column("Win Rate")
                whale_table.add_column("Trades")

                for whale in stats["top_5_whales"]:
                    whale_table.add_row(
                        whale["hash"],
                        f"{whale['score']:.1f}",
                        f"${whale['volume']:,.0f}",
                        f"{whale['win_rate']}%",
                        str(whale["trades"]),
                    )

                console.print(whale_table)

        finally:
            await self.api.close()
            await self.db.close()


@click.command()
@click.option("--live", is_flag=True, help="Run in live trading mode (default: paper)")
@click.option("--dashboard", is_flag=True, help="Show portfolio dashboard only")
@click.option("--scan-arb", is_flag=True, help="Run single arbitrage scan")
@click.option("--whale-stats", is_flag=True, help="Show whale tracking stats")
def main(live: bool, dashboard: bool, scan_arb: bool, whale_stats: bool) -> None:
    """Kalshi Trading Bot - Whale tracking, arbitrage detection, ML data collection."""
    settings = get_settings()

    # Validate settings - need either email/password OR api_key/private_key
    has_password_auth = settings.kalshi.email and settings.kalshi.password
    has_api_key_auth = settings.kalshi.api_key_id and settings.kalshi.private_key_path

    if not has_password_auth and not has_api_key_auth:
        console.print("[red]Error: Authentication required![/red]")
        console.print("\nOption 1 (direct account): Set KALSHI_EMAIL and KALSHI_PASSWORD")
        console.print("\nOption 2 (Google OAuth): Set KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH")
        console.print("  -> Get API keys at: https://kalshi.com/account/api")
        sys.exit(1)

    if live and settings.trading.paper_trading:
        console.print("[yellow]Warning: --live flag overrides PAPER_TRADING=true in .env[/yellow]")

    bot = KalshiBot(settings, live_mode=live)

    if dashboard:
        asyncio.run(bot.show_dashboard())
    elif scan_arb:
        asyncio.run(bot.scan_arbitrage())
    elif whale_stats:
        asyncio.run(bot.show_whale_stats())
    else:
        # Run the full bot
        mode = "LIVE" if live else "PAPER"
        console.print(f"\n[bold green]Starting Kalshi Bot in {mode} mode[/bold green]\n")
        try:
            asyncio.run(bot.run_forever())
        except KeyboardInterrupt:
            console.print("\n[yellow]Shutting down...[/yellow]")
            asyncio.run(bot.stop())


if __name__ == "__main__":
    main()
