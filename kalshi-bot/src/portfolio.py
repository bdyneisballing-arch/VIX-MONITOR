"""Portfolio tracking, P&L calculation, and risk metrics."""

import asyncio
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import KalshiAPI, Market, Position as APIPosition
from src.database import (
    DatabaseManager,
    Market as DBMarket,
    PortfolioSnapshot,
    Position,
)
from config.markets import get_category_for_ticker

logger = structlog.get_logger(__name__)


@dataclass
class PortfolioConfig:
    """Portfolio tracking configuration."""
    sync_interval_sec: int = 60
    snapshot_interval_sec: int = 300  # 5 minutes
    position_alert_threshold: float = 0.10  # 10% move
    resolution_alert_hours: int = 24


@dataclass
class PositionSummary:
    """Summary of a single position."""
    ticker: str
    market_title: str
    category: str
    side: str  # 'yes' or 'no'
    size: int
    entry_price: float
    current_price: float
    cost_basis: float
    current_value: float
    unrealized_pnl: float
    unrealized_pnl_percent: float
    hours_to_resolution: Optional[float]
    is_paper: bool

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "ticker": self.ticker,
            "market_title": self.market_title,
            "category": self.category,
            "side": self.side,
            "size": self.size,
            "entry_price": round(self.entry_price, 3),
            "current_price": round(self.current_price, 3),
            "cost_basis": round(self.cost_basis, 2),
            "current_value": round(self.current_value, 2),
            "unrealized_pnl": round(self.unrealized_pnl, 2),
            "unrealized_pnl_percent": round(self.unrealized_pnl_percent * 100, 2),
            "hours_to_resolution": round(self.hours_to_resolution, 1) if self.hours_to_resolution else None,
            "is_paper": self.is_paper,
        }


@dataclass
class PortfolioSummary:
    """Complete portfolio summary."""
    timestamp: datetime
    cash_balance: float
    positions_value: float
    total_value: float
    total_unrealized_pnl: float
    total_realized_pnl: float
    daily_pnl: float
    weekly_pnl: float
    monthly_pnl: float
    position_count: int
    exposure_by_category: Dict[str, float]
    max_drawdown: float
    var_95: float
    positions: List[PositionSummary]

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "cash_balance": round(self.cash_balance, 2),
            "positions_value": round(self.positions_value, 2),
            "total_value": round(self.total_value, 2),
            "total_unrealized_pnl": round(self.total_unrealized_pnl, 2),
            "total_realized_pnl": round(self.total_realized_pnl, 2),
            "daily_pnl": round(self.daily_pnl, 2),
            "weekly_pnl": round(self.weekly_pnl, 2),
            "monthly_pnl": round(self.monthly_pnl, 2),
            "position_count": self.position_count,
            "exposure_by_category": {k: round(v, 2) for k, v in self.exposure_by_category.items()},
            "max_drawdown": round(self.max_drawdown * 100, 2),
            "var_95": round(self.var_95, 2),
            "positions": [p.to_dict() for p in self.positions],
        }


@dataclass
class PositionAlert:
    """Alert for position changes."""
    timestamp: datetime
    alert_type: str  # 'pnl_move', 'resolution_soon', 'resolved'
    position: PositionSummary
    details: str

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "alert_type": self.alert_type,
            "position": self.position.to_dict(),
            "details": self.details,
        }


class PortfolioTracker:
    """Tracks portfolio positions and calculates P&L."""

    def __init__(
        self,
        api: KalshiAPI,
        db: DatabaseManager,
        config: Optional[PortfolioConfig] = None,
        alert_callback: Optional[Callable[[PositionAlert], None]] = None,
    ):
        self.api = api
        self.db = db
        self.config = config or PortfolioConfig()
        self.alert_callback = alert_callback

        # Caches
        self._positions: Dict[str, Position] = {}
        self._market_prices: Dict[str, float] = {}
        self._market_info: Dict[str, Market] = {}
        self._last_prices: Dict[str, float] = {}  # For change detection
        self._portfolio_history: List[Tuple[datetime, float]] = []

        # Running state
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._last_snapshot: Optional[datetime] = None

    async def start(self) -> None:
        """Start the portfolio tracker."""
        if self._running:
            return

        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Portfolio tracker started")

    async def stop(self) -> None:
        """Stop the portfolio tracker."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Portfolio tracker stopped")

    async def _run_loop(self) -> None:
        """Main tracking loop."""
        while self._running:
            try:
                # Sync positions from Kalshi
                await self._sync_positions()

                # Update market prices
                await self._update_prices()

                # Check for alerts
                await self._check_alerts()

                # Take snapshot if needed
                if self._should_snapshot():
                    await self._take_snapshot()

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in portfolio tracking loop", error=str(e))

            await asyncio.sleep(self.config.sync_interval_sec)

    async def _sync_positions(self) -> None:
        """Sync positions from Kalshi API."""
        try:
            # Get positions from API
            api_positions = await self.api.get_positions()

            # Update database and cache
            async for session in self.db.get_session():
                for api_pos in api_positions:
                    # Get or create market
                    market = await self.db.get_or_create_market(
                        session,
                        api_pos.ticker,
                        api_pos.ticker,  # Title will be updated later
                    )

                    # Find existing position
                    result = await session.execute(
                        select(Position)
                        .where(Position.market_id == market.id)
                        .where(Position.closed == False)
                    )
                    db_pos = result.scalar_one_or_none()

                    side = "yes" if api_pos.position > 0 else "no"
                    size = abs(api_pos.position)

                    if db_pos:
                        # Update existing position
                        db_pos.size = size
                        db_pos.cost_basis = api_pos.avg_cost
                    else:
                        # Create new position
                        db_pos = Position(
                            market_id=market.id,
                            side=side,
                            entry_price=api_pos.avg_cost / size if size > 0 else 0,
                            size=size,
                            cost_basis=api_pos.avg_cost,
                            is_paper=self.api.paper_trading,
                        )
                        session.add(db_pos)

                    self._positions[api_pos.ticker] = db_pos

            logger.debug("Positions synced", count=len(api_positions))

        except Exception as e:
            logger.error("Failed to sync positions", error=str(e))

    async def _update_prices(self) -> None:
        """Update current market prices."""
        if not self._positions:
            return

        try:
            for ticker in self._positions.keys():
                try:
                    market = await self.api.get_market(ticker)
                    self._market_info[ticker] = market
                    self._market_prices[ticker] = (market.yes_bid + market.yes_ask) / 2
                except Exception as e:
                    logger.warning("Failed to get price", ticker=ticker, error=str(e))

        except Exception as e:
            logger.error("Failed to update prices", error=str(e))

    async def _check_alerts(self) -> None:
        """Check for position alerts."""
        if not self.alert_callback:
            return

        for ticker, position in self._positions.items():
            if ticker not in self._market_prices:
                continue

            current_price = self._market_prices[ticker]
            market = self._market_info.get(ticker)

            # Calculate current P&L
            if position.side == "yes":
                pnl = (current_price - position.entry_price) * position.size
            else:
                pnl = (position.entry_price - current_price) * position.size

            pnl_percent = pnl / position.cost_basis if position.cost_basis > 0 else 0

            # Check for significant move
            if ticker in self._last_prices:
                last_price = self._last_prices[ticker]
                price_change = abs(current_price - last_price) / last_price if last_price > 0 else 0

                if price_change >= self.config.position_alert_threshold:
                    pos_summary = self._create_position_summary(ticker, position, current_price, market)
                    alert = PositionAlert(
                        timestamp=datetime.utcnow(),
                        alert_type="pnl_move",
                        position=pos_summary,
                        details=f"Position moved {price_change*100:.1f}% (P&L: ${pnl:.2f})",
                    )
                    try:
                        await self.alert_callback(alert)
                    except Exception as e:
                        logger.error("Failed to send position alert", error=str(e))

            self._last_prices[ticker] = current_price

            # Check for resolution soon
            if market and market.close_time:
                hours_to_close = (market.close_time - datetime.utcnow()).total_seconds() / 3600
                if 0 < hours_to_close <= self.config.resolution_alert_hours:
                    pos_summary = self._create_position_summary(ticker, position, current_price, market)
                    alert = PositionAlert(
                        timestamp=datetime.utcnow(),
                        alert_type="resolution_soon",
                        position=pos_summary,
                        details=f"Market resolving in {hours_to_close:.1f} hours",
                    )
                    try:
                        await self.alert_callback(alert)
                    except Exception as e:
                        logger.error("Failed to send resolution alert", error=str(e))

    def _should_snapshot(self) -> bool:
        """Check if we should take a portfolio snapshot."""
        if self._last_snapshot is None:
            return True

        elapsed = (datetime.utcnow() - self._last_snapshot).total_seconds()
        return elapsed >= self.config.snapshot_interval_sec

    async def _take_snapshot(self) -> None:
        """Take a portfolio snapshot."""
        summary = await self.get_summary()

        async for session in self.db.get_session():
            await self.db.record_portfolio_snapshot(
                session,
                total_value=summary.total_value,
                cash_balance=summary.cash_balance,
                positions_value=summary.positions_value,
                total_pnl=summary.total_unrealized_pnl + summary.total_realized_pnl,
                daily_pnl=summary.daily_pnl,
                position_count=summary.position_count,
                category_exposure=summary.exposure_by_category,
                max_drawdown=summary.max_drawdown,
                var_95=summary.var_95,
            )

        # Update history for drawdown calculation
        self._portfolio_history.append((datetime.utcnow(), summary.total_value))
        # Keep only last 30 days
        cutoff = datetime.utcnow() - timedelta(days=30)
        self._portfolio_history = [
            (ts, val) for ts, val in self._portfolio_history if ts >= cutoff
        ]

        self._last_snapshot = datetime.utcnow()
        logger.debug("Portfolio snapshot taken", total_value=summary.total_value)

    def _create_position_summary(
        self,
        ticker: str,
        position: Position,
        current_price: float,
        market: Optional[Market],
    ) -> PositionSummary:
        """Create a position summary."""
        if position.side == "yes":
            pnl = (current_price - position.entry_price) * position.size
        else:
            pnl = (position.entry_price - current_price) * position.size

        pnl_percent = pnl / position.cost_basis if position.cost_basis > 0 else 0
        current_value = current_price * position.size

        hours_to_resolution = None
        if market and market.close_time:
            hours_to_resolution = (market.close_time - datetime.utcnow()).total_seconds() / 3600

        return PositionSummary(
            ticker=ticker,
            market_title=market.title if market else ticker,
            category=str(get_category_for_ticker(ticker).value),
            side=position.side,
            size=position.size,
            entry_price=position.entry_price,
            current_price=current_price,
            cost_basis=position.cost_basis,
            current_value=current_value,
            unrealized_pnl=pnl,
            unrealized_pnl_percent=pnl_percent,
            hours_to_resolution=hours_to_resolution,
            is_paper=position.is_paper,
        )

    def _calculate_max_drawdown(self) -> float:
        """Calculate maximum drawdown from history."""
        if len(self._portfolio_history) < 2:
            return 0.0

        peak = self._portfolio_history[0][1]
        max_drawdown = 0.0

        for _, value in self._portfolio_history:
            if value > peak:
                peak = value
            drawdown = (peak - value) / peak if peak > 0 else 0
            max_drawdown = max(max_drawdown, drawdown)

        return max_drawdown

    def _calculate_var_95(self, positions_value: float) -> float:
        """
        Calculate 95% Value at Risk.

        Simplified calculation - assumes each position can go to 0 or 1.
        """
        # For binary markets, worst case is all positions go to 0
        # 95% VaR is typically a bit more conservative
        return positions_value * 0.5  # Assume 50% loss as rough VaR

    async def get_summary(self) -> PortfolioSummary:
        """Get complete portfolio summary."""
        # Get cash balance
        try:
            balance = await self.api.get_balance()
            cash_balance = balance["available"]
        except Exception as e:
            logger.warning("Failed to get balance", error=str(e))
            cash_balance = 0

        # Calculate position values
        position_summaries = []
        total_unrealized_pnl = 0
        total_realized_pnl = 0
        positions_value = 0
        exposure_by_category: Dict[str, float] = defaultdict(float)

        for ticker, position in self._positions.items():
            current_price = self._market_prices.get(ticker, position.entry_price)
            market = self._market_info.get(ticker)

            summary = self._create_position_summary(ticker, position, current_price, market)
            position_summaries.append(summary)

            total_unrealized_pnl += summary.unrealized_pnl
            positions_value += summary.current_value
            exposure_by_category[summary.category] += summary.current_value

        # Get historical P&L
        daily_pnl, weekly_pnl, monthly_pnl = await self._get_historical_pnl()

        # Calculate risk metrics
        max_drawdown = self._calculate_max_drawdown()
        var_95 = self._calculate_var_95(positions_value)

        return PortfolioSummary(
            timestamp=datetime.utcnow(),
            cash_balance=cash_balance,
            positions_value=positions_value,
            total_value=cash_balance + positions_value,
            total_unrealized_pnl=total_unrealized_pnl,
            total_realized_pnl=total_realized_pnl,
            daily_pnl=daily_pnl,
            weekly_pnl=weekly_pnl,
            monthly_pnl=monthly_pnl,
            position_count=len(position_summaries),
            exposure_by_category=dict(exposure_by_category),
            max_drawdown=max_drawdown,
            var_95=var_95,
            positions=position_summaries,
        )

    async def _get_historical_pnl(self) -> Tuple[float, float, float]:
        """Get daily, weekly, and monthly P&L from snapshots."""
        now = datetime.utcnow()

        async for session in self.db.get_session():
            # Get snapshots
            day_ago = now - timedelta(days=1)
            week_ago = now - timedelta(weeks=1)
            month_ago = now - timedelta(days=30)

            result = await session.execute(
                select(PortfolioSnapshot)
                .where(PortfolioSnapshot.timestamp >= month_ago)
                .order_by(PortfolioSnapshot.timestamp.asc())
            )
            snapshots = list(result.scalars().all())

            if not snapshots:
                return 0, 0, 0

            current_value = snapshots[-1].total_value

            # Find closest snapshots to each time period
            daily_pnl = 0
            weekly_pnl = 0
            monthly_pnl = 0

            for snapshot in snapshots:
                if snapshot.timestamp <= day_ago:
                    daily_pnl = current_value - snapshot.total_value
                if snapshot.timestamp <= week_ago:
                    weekly_pnl = current_value - snapshot.total_value
                if snapshot.timestamp <= month_ago:
                    monthly_pnl = current_value - snapshot.total_value

            return daily_pnl, weekly_pnl, monthly_pnl

    def format_cli_table(self, summary: PortfolioSummary) -> str:
        """Format portfolio summary as CLI table."""
        lines = []
        lines.append("=" * 80)
        lines.append(f"PORTFOLIO SUMMARY - {summary.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        lines.append("=" * 80)
        lines.append("")
        lines.append(f"{'Cash Balance:':<25} ${summary.cash_balance:>12,.2f}")
        lines.append(f"{'Positions Value:':<25} ${summary.positions_value:>12,.2f}")
        lines.append(f"{'Total Value:':<25} ${summary.total_value:>12,.2f}")
        lines.append("")
        lines.append(f"{'Unrealized P&L:':<25} ${summary.total_unrealized_pnl:>12,.2f}")
        lines.append(f"{'Daily P&L:':<25} ${summary.daily_pnl:>12,.2f}")
        lines.append(f"{'Weekly P&L:':<25} ${summary.weekly_pnl:>12,.2f}")
        lines.append(f"{'Monthly P&L:':<25} ${summary.monthly_pnl:>12,.2f}")
        lines.append("")
        lines.append(f"{'Max Drawdown:':<25} {summary.max_drawdown:>12.2f}%")
        lines.append(f"{'VaR (95%):':<25} ${summary.var_95:>12,.2f}")
        lines.append("")

        if summary.positions:
            lines.append("-" * 80)
            lines.append("POSITIONS")
            lines.append("-" * 80)
            lines.append(
                f"{'Ticker':<20} {'Side':<6} {'Size':<8} {'Entry':<8} {'Current':<8} {'P&L':<12} {'%':<8}"
            )
            lines.append("-" * 80)

            for pos in summary.positions:
                pnl_str = f"${pos.unrealized_pnl:,.2f}"
                pct_str = f"{pos.unrealized_pnl_percent:.1f}%"
                lines.append(
                    f"{pos.ticker:<20} {pos.side.upper():<6} {pos.size:<8} "
                    f"${pos.entry_price:<7.2f} ${pos.current_price:<7.2f} "
                    f"{pnl_str:<12} {pct_str:<8}"
                )

        lines.append("=" * 80)

        return "\n".join(lines)

    async def export_json(self) -> str:
        """Export portfolio summary as JSON."""
        summary = await self.get_summary()
        return json.dumps(summary.to_dict(), indent=2)
