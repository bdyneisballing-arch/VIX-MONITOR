"""Whale detection and tracking system."""

import asyncio
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Set

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import KalshiAPI, Trade
from src.database import (
    DatabaseManager,
    Market,
    Trade as DBTrade,
    WhaleActivity,
    WhaleWallet,
)

logger = structlog.get_logger(__name__)


@dataclass
class WhaleConfig:
    """Whale detection configuration."""
    # Single trade thresholds
    single_trade_threshold: float = 500.0  # $500+
    large_trade_threshold: float = 1000.0  # $1000+ for enhanced tracking

    # Rolling window thresholds
    window_minutes: int = 5
    window_volume_threshold: float = 2000.0  # $2000 in 5 min

    # Market liquidity threshold
    liquidity_percent_threshold: float = 0.05  # 5% of market liquidity

    # Alert thresholds
    alert_score_threshold: int = 70
    alert_size_threshold: float = 1000.0

    # Score decay
    score_decay_days: int = 30


@dataclass
class TradingSession:
    """Tracks trading activity for a pseudo-wallet in a time window."""
    wallet_hash: str
    window_start: datetime
    trades: List[Trade] = field(default_factory=list)
    total_volume: float = 0.0
    net_direction: float = 0.0  # Positive = buying YES
    markets_traded: Set[str] = field(default_factory=set)

    def add_trade(self, trade: Trade) -> None:
        """Add a trade to the session."""
        self.trades.append(trade)
        self.total_volume += trade.volume
        self.markets_traded.add(trade.ticker)

        # Track direction
        if trade.taker_side == "buy":
            self.net_direction += trade.volume
        else:
            self.net_direction -= trade.volume

    @property
    def max_single_trade(self) -> float:
        """Get largest single trade."""
        return max((t.volume for t in self.trades), default=0)


@dataclass
class WhaleAlert:
    """Whale activity alert."""
    timestamp: datetime
    wallet_hash: str
    wallet_score: float
    trade: Trade
    session_volume: float
    session_direction: str
    trigger_reason: str
    market_title: str = ""
    category: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON/Discord."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "wallet_hash": self.wallet_hash[:12],  # Truncate for display
            "wallet_score": round(self.wallet_score, 1),
            "ticker": self.trade.ticker,
            "market_title": self.market_title,
            "category": self.category,
            "price": round(self.trade.price, 2),
            "volume": round(self.trade.volume, 2),
            "count": self.trade.count,
            "side": "YES" if self.trade.taker_side == "buy" else "NO",
            "session_volume": round(self.session_volume, 2),
            "session_direction": self.session_direction,
            "trigger_reason": self.trigger_reason,
        }


class WhaleTracker:
    """Tracks whale activity and generates alerts."""

    def __init__(
        self,
        api: KalshiAPI,
        db: DatabaseManager,
        config: Optional[WhaleConfig] = None,
        alert_callback: Optional[Callable[[WhaleAlert], None]] = None,
    ):
        self.api = api
        self.db = db
        self.config = config or WhaleConfig()
        self.alert_callback = alert_callback

        # In-memory tracking for active sessions
        self._active_sessions: Dict[str, TradingSession] = {}
        self._session_lock = asyncio.Lock()

        # Recent trade dedup
        self._seen_trade_ids: Set[str] = set()
        self._seen_trade_ids_lock = asyncio.Lock()

        # Market info cache
        self._market_cache: Dict[str, Dict[str, Any]] = {}

        # Running state
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        """Start the whale tracker."""
        if self._running:
            return

        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Whale tracker started")

    async def stop(self) -> None:
        """Stop the whale tracker."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Whale tracker stopped")

    async def _run_loop(self) -> None:
        """Main tracking loop."""
        while self._running:
            try:
                # Fetch recent trades across all markets
                trades = await self.api.get_recent_trades(hours=0.1)  # ~6 min

                for trade in trades:
                    await self._process_trade(trade)

                # Clean up old sessions
                await self._cleanup_old_sessions()

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in whale tracking loop", error=str(e))

            await asyncio.sleep(1.0)  # Poll every second

    async def _process_trade(self, trade: Trade) -> None:
        """Process a single trade for whale detection."""
        # Dedup
        async with self._seen_trade_ids_lock:
            if trade.trade_id in self._seen_trade_ids:
                return
            self._seen_trade_ids.add(trade.trade_id)

            # Keep set bounded
            if len(self._seen_trade_ids) > 10000:
                self._seen_trade_ids = set(list(self._seen_trade_ids)[-5000:])

        # Generate pseudo-wallet hash based on trading pattern
        wallet_hash = self._generate_wallet_hash(trade)

        # Get/create session
        session = await self._get_or_create_session(wallet_hash)
        session.add_trade(trade)

        # Check whale criteria
        is_whale, reasons = await self._check_whale_criteria(trade, session)

        if is_whale:
            await self._handle_whale_activity(trade, session, reasons)

    def _generate_wallet_hash(self, trade: Trade) -> str:
        """
        Generate a pseudo-wallet hash based on trading patterns.

        Since Kalshi doesn't expose wallet IDs, we use heuristics:
        - Trades on same market within seconds likely same wallet
        - Similar trade sizes suggest same trader
        - This is approximate and may group multiple traders
        """
        # Use trade characteristics to create a pattern-based ID
        # This is imperfect but provides some grouping
        pattern = f"{trade.ticker}:{trade.count}:{int(trade.timestamp.timestamp() // 60)}"
        return hashlib.sha256(pattern.encode()).hexdigest()

    async def _get_or_create_session(self, wallet_hash: str) -> TradingSession:
        """Get or create a trading session for a wallet."""
        async with self._session_lock:
            now = datetime.utcnow()

            if wallet_hash in self._active_sessions:
                session = self._active_sessions[wallet_hash]
                # Check if session is still valid
                window_end = session.window_start + timedelta(minutes=self.config.window_minutes)
                if now <= window_end:
                    return session

            # Create new session
            session = TradingSession(
                wallet_hash=wallet_hash,
                window_start=now,
            )
            self._active_sessions[wallet_hash] = session
            return session

    async def _cleanup_old_sessions(self) -> None:
        """Remove expired trading sessions."""
        async with self._session_lock:
            now = datetime.utcnow()
            cutoff = now - timedelta(minutes=self.config.window_minutes * 2)

            expired = [
                wallet_hash
                for wallet_hash, session in self._active_sessions.items()
                if session.window_start < cutoff
            ]

            for wallet_hash in expired:
                del self._active_sessions[wallet_hash]

    async def _check_whale_criteria(
        self,
        trade: Trade,
        session: TradingSession,
    ) -> tuple[bool, List[str]]:
        """Check if trade/session meets whale criteria."""
        reasons = []

        # Check single trade size
        if trade.volume >= self.config.single_trade_threshold:
            reasons.append(f"Single trade ${trade.volume:.0f}")

        # Check session volume
        if session.total_volume >= self.config.window_volume_threshold:
            reasons.append(f"5-min volume ${session.total_volume:.0f}")

        # Check against market liquidity
        market_liquidity = await self._get_market_liquidity(trade.ticker)
        if market_liquidity > 0:
            position_percent = trade.volume / market_liquidity
            if position_percent >= self.config.liquidity_percent_threshold:
                reasons.append(f"{position_percent:.1%} of liquidity")

        return len(reasons) > 0, reasons

    async def _get_market_liquidity(self, ticker: str) -> float:
        """Get market liquidity (cached)."""
        if ticker in self._market_cache:
            cache_entry = self._market_cache[ticker]
            if cache_entry["expires"] > datetime.utcnow():
                return cache_entry["liquidity"]

        try:
            orderbook = await self.api.get_orderbook(ticker)
            liquidity = (orderbook.bid_depth + orderbook.ask_depth) * orderbook.mid_price

            self._market_cache[ticker] = {
                "liquidity": liquidity,
                "expires": datetime.utcnow() + timedelta(minutes=5),
            }

            return liquidity
        except Exception as e:
            logger.warning("Failed to get market liquidity", ticker=ticker, error=str(e))
            return 0

    async def _handle_whale_activity(
        self,
        trade: Trade,
        session: TradingSession,
        reasons: List[str],
    ) -> None:
        """Handle detected whale activity."""
        # Get/update whale wallet in DB
        async for db_session in self.db.get_session():
            whale = await self.db.get_or_create_whale(db_session, session.wallet_hash)

            # Update whale stats
            whale.last_seen = datetime.utcnow()
            whale.total_volume += trade.volume
            whale.total_trades += 1
            whale.avg_position_size = (
                (whale.avg_position_size * (whale.total_trades - 1) + trade.volume)
                / whale.total_trades
            )

            # Get market info
            market_info = await self._get_market_info(trade.ticker)

            # Record trade
            market = await self.db.get_or_create_market(
                db_session,
                trade.ticker,
                market_info.get("title", trade.ticker),
                market_info.get("category"),
            )

            db_trade = await self.db.record_trade(
                db_session,
                market.id,
                trade.trade_id,
                trade.price,
                trade.volume,
                "yes" if trade.taker_side == "buy" else "no",
                trade.taker_side,
                trade.timestamp,
                is_whale=True,
                whale_wallet_id=whale.id,
            )

            # Check if we should alert
            direction = "LONG YES" if session.net_direction > 0 else "SHORT YES (LONG NO)"
            should_alert = (
                whale.score >= self.config.alert_score_threshold
                and trade.volume >= self.config.alert_size_threshold
            ) or trade.volume >= self.config.large_trade_threshold

            if should_alert and self.alert_callback:
                alert = WhaleAlert(
                    timestamp=datetime.utcnow(),
                    wallet_hash=session.wallet_hash,
                    wallet_score=whale.score,
                    trade=trade,
                    session_volume=session.total_volume,
                    session_direction=direction,
                    trigger_reason=", ".join(reasons),
                    market_title=market_info.get("title", ""),
                    category=market_info.get("category", ""),
                )

                try:
                    await self.alert_callback(alert)
                except Exception as e:
                    logger.error("Failed to send whale alert", error=str(e))

            logger.info(
                "Whale activity detected",
                wallet=session.wallet_hash[:12],
                ticker=trade.ticker,
                volume=trade.volume,
                score=whale.score,
                reasons=reasons,
            )

    async def _get_market_info(self, ticker: str) -> Dict[str, Any]:
        """Get market info (cached)."""
        if ticker in self._market_cache and "title" in self._market_cache[ticker]:
            return self._market_cache[ticker]

        try:
            market = await self.api.get_market(ticker)
            info = {
                "title": market.title,
                "category": market.category,
                "close_time": market.close_time,
            }

            if ticker not in self._market_cache:
                self._market_cache[ticker] = {}
            self._market_cache[ticker].update(info)

            return info
        except Exception as e:
            logger.warning("Failed to get market info", ticker=ticker, error=str(e))
            return {}

    async def update_whale_scores(self) -> None:
        """Update whale scores based on resolved markets."""
        logger.info("Updating whale scores")

        async for session in self.db.get_session():
            # Get all whales with trades in recently resolved markets
            # This is a simplified version - production would be more sophisticated
            whales = await self.db.get_top_whales(session, min_score=0, limit=1000)

            for whale in whales:
                # Calculate new score based on win/loss ratio and recency
                base_score = 50.0

                # Win rate component (0-30 points)
                if whale.win_count + whale.loss_count > 0:
                    win_rate = whale.win_count / (whale.win_count + whale.loss_count)
                    win_score = win_rate * 30
                else:
                    win_score = 15  # Neutral for no resolved trades

                # Volume component (0-20 points)
                volume_score = min(20, whale.total_volume / 10000 * 20)

                # Consistency component (0-20 points)
                consistency_score = min(20, whale.total_trades / 50 * 20)

                # Recency decay
                if whale.last_seen:
                    days_inactive = (datetime.utcnow() - whale.last_seen).days
                    recency_factor = max(0, 1 - days_inactive / self.config.score_decay_days)
                else:
                    recency_factor = 0.5

                # Calculate final score
                new_score = (base_score + win_score + volume_score + consistency_score) * recency_factor
                whale.score = min(100, max(0, new_score))

            logger.info("Whale scores updated", count=len(whales))

    async def get_whale_stats(self) -> Dict[str, Any]:
        """Get aggregated whale statistics."""
        async for session in self.db.get_session():
            top_whales = await self.db.get_top_whales(session, min_score=0, limit=100)

            if not top_whales:
                return {
                    "total_whales": 0,
                    "high_score_whales": 0,
                    "total_whale_volume": 0,
                    "avg_score": 0,
                }

            high_score = [w for w in top_whales if w.score >= 70]

            return {
                "total_whales": len(top_whales),
                "high_score_whales": len(high_score),
                "total_whale_volume": sum(w.total_volume for w in top_whales),
                "avg_score": sum(w.score for w in top_whales) / len(top_whales),
                "top_5_whales": [
                    {
                        "hash": w.wallet_hash[:12],
                        "score": round(w.score, 1),
                        "volume": round(w.total_volume, 2),
                        "win_rate": round(w.win_rate * 100, 1),
                        "trades": w.total_trades,
                    }
                    for w in sorted(top_whales, key=lambda x: x.score, reverse=True)[:5]
                ],
            }

    async def get_recent_whale_activity(
        self,
        hours: int = 24,
        min_volume: float = 500,
    ) -> List[Dict[str, Any]]:
        """Get recent whale trades."""
        async for session in self.db.get_session():
            trades = await session.execute(
                """
                SELECT t.*, m.ticker, m.title, w.score, w.wallet_hash
                FROM trades t
                JOIN markets m ON t.market_id = m.id
                LEFT JOIN whale_wallets w ON t.whale_wallet_id = w.id
                WHERE t.is_whale = 1
                AND t.timestamp >= datetime('now', ?)
                AND t.volume >= ?
                ORDER BY t.timestamp DESC
                LIMIT 100
                """,
                (f"-{hours} hours", min_volume),
            )

            return [
                {
                    "timestamp": row.timestamp.isoformat(),
                    "ticker": row.ticker,
                    "title": row.title,
                    "volume": round(row.volume, 2),
                    "price": round(row.price, 2),
                    "side": row.side,
                    "whale_score": round(row.score, 1) if row.score else None,
                    "wallet_hash": row.wallet_hash[:12] if row.wallet_hash else None,
                }
                for row in trades
            ]
