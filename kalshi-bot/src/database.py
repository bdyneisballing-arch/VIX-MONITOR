"""Database models and helpers using SQLAlchemy with async support."""

import json
from datetime import datetime, timedelta
from typing import Any, AsyncGenerator, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    """Base class for all models."""
    pass


# =============================================================================
# MARKET MODELS
# =============================================================================

class Market(Base):
    """Kalshi market information."""
    __tablename__ = "markets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticker = Column(String(100), unique=True, nullable=False, index=True)
    title = Column(String(500), nullable=False)
    category = Column(String(100), index=True)
    close_time = Column(DateTime, index=True)
    expiration_time = Column(DateTime)
    result = Column(String(10))  # 'yes', 'no', or null if unresolved
    status = Column(String(50), default="active")  # active, closed, resolved
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    orderbook_snapshots = relationship("OrderbookSnapshot", back_populates="market")
    trades = relationship("Trade", back_populates="market")
    positions = relationship("Position", back_populates="market")
    price_history = relationship("PriceHistory", back_populates="market")

    __table_args__ = (
        Index("ix_markets_status_close_time", "status", "close_time"),
    )


class OrderbookSnapshot(Base):
    """Point-in-time orderbook snapshot for a market."""
    __tablename__ = "orderbook_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    market_id = Column(Integer, ForeignKey("markets.id"), nullable=False, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    bids_json = Column(Text)  # JSON array of [price, size] pairs
    asks_json = Column(Text)  # JSON array of [price, size] pairs
    spread = Column(Float)
    mid_price = Column(Float)
    bid_depth = Column(Float)  # Total bid volume
    ask_depth = Column(Float)  # Total ask volume

    market = relationship("Market", back_populates="orderbook_snapshots")

    __table_args__ = (
        Index("ix_orderbook_market_timestamp", "market_id", "timestamp"),
    )

    @property
    def bids(self) -> List[List[float]]:
        """Parse bids JSON."""
        return json.loads(self.bids_json) if self.bids_json else []

    @property
    def asks(self) -> List[List[float]]:
        """Parse asks JSON."""
        return json.loads(self.asks_json) if self.asks_json else []


class Trade(Base):
    """Individual trade record."""
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True, autoincrement=True)
    market_id = Column(Integer, ForeignKey("markets.id"), nullable=False, index=True)
    trade_id = Column(String(100), unique=True)  # Kalshi's trade ID
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    price = Column(Float, nullable=False)
    volume = Column(Float, nullable=False)  # In dollars
    count = Column(Integer, default=1)  # Number of contracts
    side = Column(String(10))  # 'yes' or 'no'
    taker_side = Column(String(10))  # 'buy' or 'sell'
    is_whale = Column(Boolean, default=False, index=True)
    whale_wallet_id = Column(Integer, ForeignKey("whale_wallets.id"), nullable=True)

    market = relationship("Market", back_populates="trades")
    whale_wallet = relationship("WhaleWallet", back_populates="trades")

    __table_args__ = (
        Index("ix_trades_market_timestamp", "market_id", "timestamp"),
        Index("ix_trades_is_whale_timestamp", "is_whale", "timestamp"),
    )


class PriceHistory(Base):
    """Historical price data for ML features."""
    __tablename__ = "price_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    market_id = Column(Integer, ForeignKey("markets.id"), nullable=False, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    yes_price = Column(Float)
    no_price = Column(Float)
    volume_1h = Column(Float, default=0)
    volume_24h = Column(Float, default=0)
    trade_count_1h = Column(Integer, default=0)
    open_interest = Column(Float, default=0)

    market = relationship("Market", back_populates="price_history")

    __table_args__ = (
        Index("ix_price_history_market_timestamp", "market_id", "timestamp"),
    )


# =============================================================================
# WHALE TRACKING MODELS
# =============================================================================

class WhaleWallet(Base):
    """Tracked whale wallet (pseudonymous by trading pattern)."""
    __tablename__ = "whale_wallets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    wallet_hash = Column(String(64), unique=True, nullable=False)  # Pattern-based ID
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    total_volume = Column(Float, default=0)
    total_trades = Column(Integer, default=0)
    win_count = Column(Integer, default=0)
    loss_count = Column(Integer, default=0)
    avg_position_size = Column(Float, default=0)
    avg_hold_time_hours = Column(Float)
    score = Column(Float, default=50)  # 0-100 whale score
    category_preferences = Column(Text)  # JSON of category -> volume
    is_contrarian = Column(Boolean, default=False)

    trades = relationship("Trade", back_populates="whale_wallet")

    @property
    def win_rate(self) -> float:
        """Calculate win rate."""
        total = self.win_count + self.loss_count
        return self.win_count / total if total > 0 else 0.0

    @property
    def preferences(self) -> Dict[str, float]:
        """Parse category preferences JSON."""
        return json.loads(self.category_preferences) if self.category_preferences else {}


class WhaleActivity(Base):
    """Aggregated whale activity for time windows."""
    __tablename__ = "whale_activity"

    id = Column(Integer, primary_key=True, autoincrement=True)
    wallet_id = Column(Integer, ForeignKey("whale_wallets.id"), nullable=False, index=True)
    window_start = Column(DateTime, nullable=False, index=True)
    window_minutes = Column(Integer, default=5)
    total_volume = Column(Float, default=0)
    net_direction = Column(Float, default=0)  # Positive = buying YES, negative = buying NO
    markets_traded = Column(Integer, default=0)
    max_single_trade = Column(Float, default=0)

    __table_args__ = (
        Index("ix_whale_activity_wallet_window", "wallet_id", "window_start"),
    )


# =============================================================================
# ARBITRAGE MODELS
# =============================================================================

class ArbitrageOpportunity(Base):
    """Detected arbitrage opportunity."""
    __tablename__ = "arbitrage_opportunities"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    arb_type = Column(String(50), nullable=False)  # spread, correlated, temporal
    market_ticker_1 = Column(String(100), nullable=False)
    market_ticker_2 = Column(String(100))  # For multi-market arbs
    edge_percent = Column(Float, nullable=False)
    edge_after_fees = Column(Float)
    recommended_size = Column(Float)
    details_json = Column(Text)  # Additional arb details
    captured = Column(Boolean, default=False)
    capture_price = Column(Float)
    capture_time = Column(DateTime)
    resolved = Column(Boolean, default=False)
    profit_loss = Column(Float)

    __table_args__ = (
        Index("ix_arb_type_timestamp", "arb_type", "timestamp"),
    )

    @property
    def details(self) -> Dict[str, Any]:
        """Parse details JSON."""
        return json.loads(self.details_json) if self.details_json else {}


# =============================================================================
# PORTFOLIO MODELS
# =============================================================================

class Position(Base):
    """Current position in a market."""
    __tablename__ = "my_positions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    market_id = Column(Integer, ForeignKey("markets.id"), nullable=False, index=True)
    side = Column(String(10), nullable=False)  # 'yes' or 'no'
    entry_price = Column(Float, nullable=False)
    entry_time = Column(DateTime, default=datetime.utcnow)
    size = Column(Float, nullable=False)  # Number of contracts
    cost_basis = Column(Float)  # Total cost
    current_price = Column(Float)
    current_value = Column(Float)
    unrealized_pnl = Column(Float)
    unrealized_pnl_percent = Column(Float)
    is_paper = Column(Boolean, default=True)
    closed = Column(Boolean, default=False)
    close_time = Column(DateTime)
    close_price = Column(Float)
    realized_pnl = Column(Float)

    market = relationship("Market", back_populates="positions")

    __table_args__ = (
        Index("ix_positions_closed", "closed"),
    )


class PortfolioSnapshot(Base):
    """Point-in-time portfolio snapshot."""
    __tablename__ = "portfolio_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    total_value = Column(Float, nullable=False)
    cash_balance = Column(Float, default=0)
    positions_value = Column(Float, default=0)
    total_pnl = Column(Float, default=0)
    daily_pnl = Column(Float, default=0)
    position_count = Column(Integer, default=0)
    exposure_by_category = Column(Text)  # JSON of category -> exposure
    max_drawdown = Column(Float, default=0)
    var_95 = Column(Float)  # 95% Value at Risk

    @property
    def category_exposure(self) -> Dict[str, float]:
        """Parse category exposure JSON."""
        return json.loads(self.exposure_by_category) if self.exposure_by_category else {}


# =============================================================================
# ML DATA MODELS
# =============================================================================

class MLSnapshot(Base):
    """Feature snapshot for ML training."""
    __tablename__ = "ml_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    market_id = Column(Integer, ForeignKey("markets.id"), nullable=False, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

    # Price features
    yes_price = Column(Float)
    no_price = Column(Float)
    spread = Column(Float)
    mid_price = Column(Float)

    # Volume features
    volume_1h = Column(Float, default=0)
    volume_6h = Column(Float, default=0)
    volume_24h = Column(Float, default=0)

    # Orderbook features
    bid_depth_5 = Column(Float)  # 5-level bid depth
    ask_depth_5 = Column(Float)  # 5-level ask depth
    imbalance = Column(Float)  # (bid - ask) / (bid + ask)

    # Whale features
    whale_count_1h = Column(Integer, default=0)
    whale_net_direction = Column(Float, default=0)
    whale_volume_1h = Column(Float, default=0)

    # Time features
    hours_to_close = Column(Float)
    hours_to_resolution = Column(Float)

    # Velocity features (price change)
    velocity_1h = Column(Float)  # Price change in last hour
    velocity_6h = Column(Float)
    velocity_24h = Column(Float)

    # Category (one-hot encoded in training)
    category = Column(String(50))

    # Labels (filled in after resolution)
    resolution = Column(String(10))  # 'yes' or 'no'
    price_1h_later = Column(Float)
    price_6h_later = Column(Float)
    price_24h_later = Column(Float)
    max_favorable_move = Column(Float)

    __table_args__ = (
        Index("ix_ml_snapshot_market_timestamp", "market_id", "timestamp"),
    )


class ExternalSignal(Base):
    """External signal for ML features."""
    __tablename__ = "external_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    source = Column(String(50), nullable=False)  # newsapi, twitter, economic_calendar
    signal_type = Column(String(50))  # headline, tweet, event
    content = Column(Text)
    url = Column(String(500))
    relevance_score = Column(Float)  # How relevant to our markets
    sentiment = Column(Float)  # -1 to 1
    keywords = Column(Text)  # JSON array of keywords
    related_tickers = Column(Text)  # JSON array of related market tickers
    embedding = Column(Text)  # JSON array of embedding vector

    __table_args__ = (
        Index("ix_external_signal_source_timestamp", "source", "timestamp"),
    )


# =============================================================================
# SYSTEM MODELS
# =============================================================================

class SystemHeartbeat(Base):
    """System heartbeat for dead man's switch."""
    __tablename__ = "system_heartbeats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    component = Column(String(50), nullable=False)  # main, whale_tracker, arb_detector, etc.
    status = Column(String(20), default="healthy")  # healthy, degraded, error
    message = Column(String(500))
    metrics_json = Column(Text)  # Component-specific metrics


# =============================================================================
# DATABASE MANAGER
# =============================================================================

class DatabaseManager:
    """Async database connection manager."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self.engine = create_async_engine(
            database_url,
            echo=False,
            pool_pre_ping=True,
        )
        self.session_factory = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    async def init_db(self) -> None:
        """Create all tables."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """Get an async session."""
        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def close(self) -> None:
        """Close the database connection."""
        await self.engine.dispose()

    # ==========================================================================
    # MARKET HELPERS
    # ==========================================================================

    async def get_or_create_market(
        self,
        session: AsyncSession,
        ticker: str,
        title: str,
        category: Optional[str] = None,
        close_time: Optional[datetime] = None,
    ) -> Market:
        """Get existing market or create new one."""
        result = await session.execute(
            select(Market).where(Market.ticker == ticker)
        )
        market = result.scalar_one_or_none()

        if market is None:
            market = Market(
                ticker=ticker,
                title=title,
                category=category,
                close_time=close_time,
            )
            session.add(market)
            await session.flush()

        return market

    async def get_active_markets(self, session: AsyncSession) -> List[Market]:
        """Get all active (non-resolved) markets."""
        result = await session.execute(
            select(Market).where(Market.status == "active")
        )
        return list(result.scalars().all())

    # ==========================================================================
    # TRADE HELPERS
    # ==========================================================================

    async def record_trade(
        self,
        session: AsyncSession,
        market_id: int,
        trade_id: str,
        price: float,
        volume: float,
        side: str,
        taker_side: str,
        timestamp: Optional[datetime] = None,
        is_whale: bool = False,
        whale_wallet_id: Optional[int] = None,
    ) -> Trade:
        """Record a trade."""
        trade = Trade(
            market_id=market_id,
            trade_id=trade_id,
            timestamp=timestamp or datetime.utcnow(),
            price=price,
            volume=volume,
            side=side,
            taker_side=taker_side,
            is_whale=is_whale,
            whale_wallet_id=whale_wallet_id,
        )
        session.add(trade)
        return trade

    async def get_recent_trades(
        self,
        session: AsyncSession,
        market_id: int,
        hours: int = 24,
    ) -> List[Trade]:
        """Get recent trades for a market."""
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        result = await session.execute(
            select(Trade)
            .where(Trade.market_id == market_id)
            .where(Trade.timestamp >= cutoff)
            .order_by(Trade.timestamp.desc())
        )
        return list(result.scalars().all())

    # ==========================================================================
    # WHALE HELPERS
    # ==========================================================================

    async def get_or_create_whale(
        self,
        session: AsyncSession,
        wallet_hash: str,
    ) -> WhaleWallet:
        """Get existing whale wallet or create new one."""
        result = await session.execute(
            select(WhaleWallet).where(WhaleWallet.wallet_hash == wallet_hash)
        )
        whale = result.scalar_one_or_none()

        if whale is None:
            whale = WhaleWallet(wallet_hash=wallet_hash)
            session.add(whale)
            await session.flush()

        return whale

    async def get_top_whales(
        self,
        session: AsyncSession,
        min_score: float = 70,
        limit: int = 20,
    ) -> List[WhaleWallet]:
        """Get top-scoring whale wallets."""
        result = await session.execute(
            select(WhaleWallet)
            .where(WhaleWallet.score >= min_score)
            .order_by(WhaleWallet.score.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    # ==========================================================================
    # ARBITRAGE HELPERS
    # ==========================================================================

    async def record_arb_opportunity(
        self,
        session: AsyncSession,
        arb_type: str,
        ticker_1: str,
        edge_percent: float,
        ticker_2: Optional[str] = None,
        edge_after_fees: Optional[float] = None,
        recommended_size: Optional[float] = None,
        details: Optional[Dict] = None,
    ) -> ArbitrageOpportunity:
        """Record an arbitrage opportunity."""
        arb = ArbitrageOpportunity(
            arb_type=arb_type,
            market_ticker_1=ticker_1,
            market_ticker_2=ticker_2,
            edge_percent=edge_percent,
            edge_after_fees=edge_after_fees,
            recommended_size=recommended_size,
            details_json=json.dumps(details) if details else None,
        )
        session.add(arb)
        return arb

    async def get_recent_arbs(
        self,
        session: AsyncSession,
        hours: int = 24,
        arb_type: Optional[str] = None,
    ) -> List[ArbitrageOpportunity]:
        """Get recent arbitrage opportunities."""
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        query = select(ArbitrageOpportunity).where(
            ArbitrageOpportunity.timestamp >= cutoff
        )
        if arb_type:
            query = query.where(ArbitrageOpportunity.arb_type == arb_type)

        result = await session.execute(query.order_by(ArbitrageOpportunity.timestamp.desc()))
        return list(result.scalars().all())

    # ==========================================================================
    # POSITION HELPERS
    # ==========================================================================

    async def get_open_positions(self, session: AsyncSession) -> List[Position]:
        """Get all open positions."""
        result = await session.execute(
            select(Position).where(Position.closed == False)
        )
        return list(result.scalars().all())

    async def record_portfolio_snapshot(
        self,
        session: AsyncSession,
        total_value: float,
        cash_balance: float,
        positions_value: float,
        total_pnl: float,
        daily_pnl: float,
        position_count: int,
        category_exposure: Dict[str, float],
        max_drawdown: float = 0,
        var_95: Optional[float] = None,
    ) -> PortfolioSnapshot:
        """Record a portfolio snapshot."""
        snapshot = PortfolioSnapshot(
            total_value=total_value,
            cash_balance=cash_balance,
            positions_value=positions_value,
            total_pnl=total_pnl,
            daily_pnl=daily_pnl,
            position_count=position_count,
            exposure_by_category=json.dumps(category_exposure),
            max_drawdown=max_drawdown,
            var_95=var_95,
        )
        session.add(snapshot)
        return snapshot

    # ==========================================================================
    # HEARTBEAT HELPERS
    # ==========================================================================

    async def record_heartbeat(
        self,
        session: AsyncSession,
        component: str,
        status: str = "healthy",
        message: Optional[str] = None,
        metrics: Optional[Dict] = None,
    ) -> SystemHeartbeat:
        """Record a system heartbeat."""
        heartbeat = SystemHeartbeat(
            component=component,
            status=status,
            message=message,
            metrics_json=json.dumps(metrics) if metrics else None,
        )
        session.add(heartbeat)
        return heartbeat

    async def get_last_heartbeat(
        self,
        session: AsyncSession,
        component: str,
    ) -> Optional[SystemHeartbeat]:
        """Get the most recent heartbeat for a component."""
        result = await session.execute(
            select(SystemHeartbeat)
            .where(SystemHeartbeat.component == component)
            .order_by(SystemHeartbeat.timestamp.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def check_heartbeat_timeout(
        self,
        session: AsyncSession,
        component: str,
        timeout_seconds: int = 300,
    ) -> bool:
        """Check if a component's heartbeat has timed out."""
        heartbeat = await self.get_last_heartbeat(session, component)
        if heartbeat is None:
            return True

        age = (datetime.utcnow() - heartbeat.timestamp).total_seconds()
        return age > timeout_seconds
