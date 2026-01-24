"""ML feature snapshot collection for future model training."""

import asyncio
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import structlog
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import KalshiAPI, Market, Orderbook
from src.database import (
    DatabaseManager,
    Market as DBMarket,
    MLSnapshot,
    OrderbookSnapshot,
    PriceHistory,
    Trade,
    WhaleWallet,
)
from config.markets import get_category_for_ticker

logger = structlog.get_logger(__name__)


@dataclass
class DataCollectorConfig:
    """Data collection configuration."""
    snapshot_interval_sec: int = 300  # 5 minutes
    orderbook_depth: int = 5
    min_volume_for_snapshot: float = 100  # Minimum 24h volume
    backfill_hours: int = 24


class DataCollector:
    """Collects ML-ready feature snapshots from market data."""

    def __init__(
        self,
        api: KalshiAPI,
        db: DatabaseManager,
        config: Optional[DataCollectorConfig] = None,
    ):
        self.api = api
        self.db = db
        self.config = config or DataCollectorConfig()

        # Caches
        self._market_cache: Dict[str, Market] = {}
        self._price_history: Dict[str, List[tuple]] = defaultdict(list)  # ticker -> [(ts, price)]

        # Running state
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        """Start the data collector."""
        if self._running:
            return

        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Data collector started")

    async def stop(self) -> None:
        """Stop the data collector."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Data collector stopped")

    async def _run_loop(self) -> None:
        """Main collection loop."""
        while self._running:
            try:
                # Refresh market list
                markets = await self.api.get_all_markets(status="open")
                self._market_cache = {m.ticker: m for m in markets}

                # Filter to markets with minimum volume
                active_markets = [
                    m for m in markets
                    if m.volume_24h >= self.config.min_volume_for_snapshot
                ]

                logger.info(
                    "Collecting snapshots",
                    total_markets=len(markets),
                    active_markets=len(active_markets),
                )

                # Collect snapshots in batches to avoid rate limits
                batch_size = 10
                for i in range(0, len(active_markets), batch_size):
                    batch = active_markets[i:i + batch_size]
                    await asyncio.gather(
                        *[self._collect_market_snapshot(m) for m in batch],
                        return_exceptions=True,
                    )
                    await asyncio.sleep(1)  # Rate limit pause

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in data collection loop", error=str(e))

            await asyncio.sleep(self.config.snapshot_interval_sec)

    async def _collect_market_snapshot(self, market: Market) -> None:
        """Collect all features for a single market."""
        try:
            # Get orderbook
            orderbook = await self.api.get_orderbook(
                market.ticker,
                depth=self.config.orderbook_depth,
            )

            # Get recent trades for whale analysis
            recent_trades = await self.api.get_recent_trades(
                ticker=market.ticker,
                hours=1,
            )

            # Calculate features
            features = await self._calculate_features(market, orderbook, recent_trades)

            # Store snapshot
            await self._store_snapshot(market, features)

            # Update price history for velocity calculations
            self._update_price_history(market.ticker, market.last_price)

        except Exception as e:
            logger.warning(
                "Failed to collect snapshot",
                ticker=market.ticker,
                error=str(e),
            )

    async def _calculate_features(
        self,
        market: Market,
        orderbook: Orderbook,
        recent_trades: List[Any],
    ) -> Dict[str, Any]:
        """Calculate all ML features for a market."""
        now = datetime.utcnow()

        # Price features
        yes_price = market.yes_ask
        no_price = market.no_ask
        mid_price = (market.yes_bid + market.yes_ask) / 2
        spread = market.yes_ask - market.yes_bid

        # Orderbook features
        bid_depth_5 = sum(level.quantity for level in orderbook.yes_bids[:5])
        ask_depth_5 = sum(level.quantity for level in orderbook.yes_asks[:5])
        total_depth = bid_depth_5 + ask_depth_5
        imbalance = (bid_depth_5 - ask_depth_5) / total_depth if total_depth > 0 else 0

        # Volume features
        volume_1h = sum(t.volume for t in recent_trades)
        trade_count_1h = len(recent_trades)

        # Get historical volumes from DB
        async for session in self.db.get_session():
            volume_6h = await self._get_volume_window(session, market.ticker, hours=6)
            volume_24h = await self._get_volume_window(session, market.ticker, hours=24)

        # Whale features
        whale_trades = [t for t in recent_trades if t.volume >= 500]
        whale_count_1h = len(whale_trades)
        whale_volume_1h = sum(t.volume for t in whale_trades)
        whale_net_direction = sum(
            t.volume if t.taker_side == "buy" else -t.volume
            for t in whale_trades
        )

        # Time features
        hours_to_close = None
        hours_to_resolution = None
        if market.close_time:
            hours_to_close = (market.close_time - now).total_seconds() / 3600
        if market.expiration_time:
            hours_to_resolution = (market.expiration_time - now).total_seconds() / 3600

        # Velocity features (price change)
        velocity_1h = self._calculate_velocity(market.ticker, hours=1)
        velocity_6h = self._calculate_velocity(market.ticker, hours=6)
        velocity_24h = self._calculate_velocity(market.ticker, hours=24)

        return {
            # Price
            "yes_price": yes_price,
            "no_price": no_price,
            "spread": spread,
            "mid_price": mid_price,
            # Volume
            "volume_1h": volume_1h,
            "volume_6h": volume_6h,
            "volume_24h": volume_24h,
            "trade_count_1h": trade_count_1h,
            # Orderbook
            "bid_depth_5": bid_depth_5,
            "ask_depth_5": ask_depth_5,
            "imbalance": imbalance,
            # Whale
            "whale_count_1h": whale_count_1h,
            "whale_net_direction": whale_net_direction,
            "whale_volume_1h": whale_volume_1h,
            # Time
            "hours_to_close": hours_to_close,
            "hours_to_resolution": hours_to_resolution,
            # Velocity
            "velocity_1h": velocity_1h,
            "velocity_6h": velocity_6h,
            "velocity_24h": velocity_24h,
            # Category
            "category": str(get_category_for_ticker(market.ticker).value),
        }

    async def _get_volume_window(
        self,
        session: AsyncSession,
        ticker: str,
        hours: int,
    ) -> float:
        """Get total volume in a time window from database."""
        cutoff = datetime.utcnow() - timedelta(hours=hours)

        result = await session.execute(
            select(func.sum(Trade.volume))
            .join(DBMarket)
            .where(DBMarket.ticker == ticker)
            .where(Trade.timestamp >= cutoff)
        )
        total = result.scalar_one_or_none()
        return total or 0.0

    def _update_price_history(self, ticker: str, price: float) -> None:
        """Update in-memory price history."""
        now = datetime.utcnow()
        self._price_history[ticker].append((now, price))

        # Keep only last 24 hours
        cutoff = now - timedelta(hours=24)
        self._price_history[ticker] = [
            (ts, p) for ts, p in self._price_history[ticker]
            if ts >= cutoff
        ]

    def _calculate_velocity(self, ticker: str, hours: int) -> float:
        """Calculate price velocity (change) over time window."""
        history = self._price_history.get(ticker, [])
        if len(history) < 2:
            return 0.0

        now = datetime.utcnow()
        cutoff = now - timedelta(hours=hours)

        # Find oldest price in window
        prices_in_window = [(ts, p) for ts, p in history if ts >= cutoff]
        if len(prices_in_window) < 2:
            return 0.0

        old_price = prices_in_window[0][1]
        new_price = prices_in_window[-1][1]

        if old_price == 0:
            return 0.0

        return (new_price - old_price) / old_price

    async def _store_snapshot(self, market: Market, features: Dict[str, Any]) -> None:
        """Store ML snapshot to database."""
        async for session in self.db.get_session():
            # Get or create market
            db_market = await self.db.get_or_create_market(
                session,
                market.ticker,
                market.title,
                features["category"],
                market.close_time,
            )

            # Create ML snapshot
            snapshot = MLSnapshot(
                market_id=db_market.id,
                timestamp=datetime.utcnow(),
                yes_price=features["yes_price"],
                no_price=features["no_price"],
                spread=features["spread"],
                mid_price=features["mid_price"],
                volume_1h=features["volume_1h"],
                volume_6h=features["volume_6h"],
                volume_24h=features["volume_24h"],
                bid_depth_5=features["bid_depth_5"],
                ask_depth_5=features["ask_depth_5"],
                imbalance=features["imbalance"],
                whale_count_1h=features["whale_count_1h"],
                whale_net_direction=features["whale_net_direction"],
                whale_volume_1h=features["whale_volume_1h"],
                hours_to_close=features["hours_to_close"],
                hours_to_resolution=features["hours_to_resolution"],
                velocity_1h=features["velocity_1h"],
                velocity_6h=features["velocity_6h"],
                velocity_24h=features["velocity_24h"],
                category=features["category"],
            )
            session.add(snapshot)

            # Also store orderbook snapshot
            orderbook_snap = OrderbookSnapshot(
                market_id=db_market.id,
                timestamp=datetime.utcnow(),
                spread=features["spread"],
                mid_price=features["mid_price"],
                bid_depth=features["bid_depth_5"],
                ask_depth=features["ask_depth_5"],
            )
            session.add(orderbook_snap)

            # Store price history
            price_hist = PriceHistory(
                market_id=db_market.id,
                timestamp=datetime.utcnow(),
                yes_price=features["yes_price"],
                no_price=features["no_price"],
                volume_1h=features["volume_1h"],
                volume_24h=features["volume_24h"],
                trade_count_1h=features.get("trade_count_1h", 0),
            )
            session.add(price_hist)

    async def backfill_labels(self) -> int:
        """Backfill resolution labels for ML snapshots."""
        updated = 0

        async for session in self.db.get_session():
            # Find markets with results
            result = await session.execute(
                select(DBMarket).where(DBMarket.result.isnot(None))
            )
            resolved_markets = list(result.scalars().all())

            for market in resolved_markets:
                # Update snapshots for this market
                result = await session.execute(
                    select(MLSnapshot)
                    .where(MLSnapshot.market_id == market.id)
                    .where(MLSnapshot.resolution.is_(None))
                )
                snapshots = list(result.scalars().all())

                for snapshot in snapshots:
                    snapshot.resolution = market.result
                    updated += 1

        logger.info("Backfilled ML labels", count=updated)
        return updated

    async def backfill_price_labels(self) -> int:
        """Backfill future price labels for ML snapshots."""
        updated = 0

        async for session in self.db.get_session():
            # Get all snapshots without price labels
            result = await session.execute(
                select(MLSnapshot)
                .where(MLSnapshot.price_1h_later.is_(None))
                .order_by(MLSnapshot.timestamp.asc())
            )
            snapshots = list(result.scalars().all())

            for snapshot in snapshots:
                # Find prices at 1h, 6h, 24h later
                for hours, field in [(1, "price_1h_later"), (6, "price_6h_later"), (24, "price_24h_later")]:
                    target_time = snapshot.timestamp + timedelta(hours=hours)

                    # Find closest price snapshot
                    price_result = await session.execute(
                        select(PriceHistory)
                        .where(PriceHistory.market_id == snapshot.market_id)
                        .where(PriceHistory.timestamp >= target_time)
                        .order_by(PriceHistory.timestamp.asc())
                        .limit(1)
                    )
                    future_price = price_result.scalar_one_or_none()

                    if future_price:
                        setattr(snapshot, field, future_price.yes_price)
                        updated += 1

                # Calculate max favorable move
                max_price_result = await session.execute(
                    select(func.max(PriceHistory.yes_price))
                    .where(PriceHistory.market_id == snapshot.market_id)
                    .where(PriceHistory.timestamp > snapshot.timestamp)
                )
                max_price = max_price_result.scalar_one_or_none()

                if max_price and snapshot.yes_price:
                    snapshot.max_favorable_move = max_price - snapshot.yes_price

        logger.info("Backfilled price labels", count=updated)
        return updated

    async def export_training_data(self, output_path: str) -> int:
        """Export ML snapshots to CSV for training."""
        import csv

        async for session in self.db.get_session():
            result = await session.execute(
                select(MLSnapshot)
                .where(MLSnapshot.resolution.isnot(None))
                .order_by(MLSnapshot.timestamp.asc())
            )
            snapshots = list(result.scalars().all())

            if not snapshots:
                logger.warning("No labeled snapshots to export")
                return 0

            # Define columns
            columns = [
                "timestamp", "market_id", "yes_price", "no_price", "spread", "mid_price",
                "volume_1h", "volume_6h", "volume_24h", "bid_depth_5", "ask_depth_5",
                "imbalance", "whale_count_1h", "whale_net_direction", "whale_volume_1h",
                "hours_to_close", "hours_to_resolution", "velocity_1h", "velocity_6h",
                "velocity_24h", "category", "resolution", "price_1h_later", "price_6h_later",
                "price_24h_later", "max_favorable_move",
            ]

            with open(output_path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()

                for snapshot in snapshots:
                    row = {col: getattr(snapshot, col, None) for col in columns}
                    row["timestamp"] = snapshot.timestamp.isoformat()
                    writer.writerow(row)

            logger.info("Exported training data", path=output_path, rows=len(snapshots))
            return len(snapshots)

    async def get_stats(self) -> Dict[str, Any]:
        """Get data collection statistics."""
        async for session in self.db.get_session():
            # Count snapshots
            total_result = await session.execute(select(func.count(MLSnapshot.id)))
            total_snapshots = total_result.scalar_one()

            # Count labeled snapshots
            labeled_result = await session.execute(
                select(func.count(MLSnapshot.id))
                .where(MLSnapshot.resolution.isnot(None))
            )
            labeled_snapshots = labeled_result.scalar_one()

            # Count markets tracked
            markets_result = await session.execute(
                select(func.count(func.distinct(MLSnapshot.market_id)))
            )
            markets_tracked = markets_result.scalar_one()

            # Get date range
            oldest_result = await session.execute(
                select(func.min(MLSnapshot.timestamp))
            )
            oldest = oldest_result.scalar_one()

            newest_result = await session.execute(
                select(func.max(MLSnapshot.timestamp))
            )
            newest = newest_result.scalar_one()

            return {
                "total_snapshots": total_snapshots,
                "labeled_snapshots": labeled_snapshots,
                "label_rate": labeled_snapshots / total_snapshots if total_snapshots > 0 else 0,
                "markets_tracked": markets_tracked,
                "oldest_snapshot": oldest.isoformat() if oldest else None,
                "newest_snapshot": newest.isoformat() if newest else None,
                "snapshot_interval_sec": self.config.snapshot_interval_sec,
            }
