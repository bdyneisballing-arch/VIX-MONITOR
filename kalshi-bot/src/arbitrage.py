"""Arbitrage detection and calculation system."""

import asyncio
import fnmatch
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import KalshiAPI, Market, Orderbook
from src.database import ArbitrageOpportunity, DatabaseManager

logger = structlog.get_logger(__name__)


@dataclass
class ArbConfig:
    """Arbitrage detection configuration."""
    # Spread arbitrage
    min_spread_edge: float = 0.04  # YES + NO should sum to ~1.00
    max_spread_edge: float = 0.96  # Flag if sum < 0.96 or > 1.04

    # Minimum edge after fees
    min_edge_after_fees: float = 0.03  # 3%

    # Fee structure
    fee_per_contract: float = 0.01  # $0.01 per contract
    withdrawal_fee_percent: float = 0.01  # 1%

    # Size limits
    min_liquidity_for_size: float = 100  # Minimum liquidity to recommend size
    max_position_percent: float = 0.10  # Max 10% of liquidity

    # Correlated market similarity threshold
    correlation_threshold: float = 0.8

    # Scan interval
    scan_interval_sec: int = 30


@dataclass
class SpreadArb:
    """Spread arbitrage opportunity (YES + NO != 1.00)."""
    ticker: str
    timestamp: datetime
    yes_ask: float
    no_ask: float
    sum_asks: float
    edge_raw: float
    edge_after_fees: float
    recommended_size: int
    liquidity: float
    market_title: str = ""

    @property
    def arb_type(self) -> str:
        return "spread"

    @property
    def is_profitable(self) -> bool:
        return self.edge_after_fees > 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "type": self.arb_type,
            "ticker": self.ticker,
            "market_title": self.market_title,
            "timestamp": self.timestamp.isoformat(),
            "yes_ask": round(self.yes_ask, 3),
            "no_ask": round(self.no_ask, 3),
            "sum_asks": round(self.sum_asks, 3),
            "edge_raw": round(self.edge_raw * 100, 2),
            "edge_after_fees": round(self.edge_after_fees * 100, 2),
            "recommended_size": self.recommended_size,
            "liquidity": round(self.liquidity, 2),
        }


@dataclass
class CorrelatedArb:
    """Correlated market arbitrage opportunity."""
    ticker_1: str
    ticker_2: str
    timestamp: datetime
    price_1: float
    price_2: float
    expected_relationship: str  # "equal", "ticker_1 >= ticker_2", etc.
    actual_diff: float
    edge_raw: float
    edge_after_fees: float
    recommended_action: str
    reason: str
    market_title_1: str = ""
    market_title_2: str = ""

    @property
    def arb_type(self) -> str:
        return "correlated"

    @property
    def is_profitable(self) -> bool:
        return self.edge_after_fees > 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "type": self.arb_type,
            "ticker_1": self.ticker_1,
            "ticker_2": self.ticker_2,
            "market_title_1": self.market_title_1,
            "market_title_2": self.market_title_2,
            "timestamp": self.timestamp.isoformat(),
            "price_1": round(self.price_1, 3),
            "price_2": round(self.price_2, 3),
            "expected_relationship": self.expected_relationship,
            "actual_diff": round(self.actual_diff, 3),
            "edge_raw": round(self.edge_raw * 100, 2),
            "edge_after_fees": round(self.edge_after_fees * 100, 2),
            "recommended_action": self.recommended_action,
            "reason": self.reason,
        }


@dataclass
class TemporalArb:
    """Temporal arbitrage (shorter timeframe > longer timeframe)."""
    shorter_ticker: str
    longer_ticker: str
    timestamp: datetime
    shorter_price: float
    longer_price: float
    edge_raw: float
    edge_after_fees: float
    recommended_action: str
    shorter_title: str = ""
    longer_title: str = ""

    @property
    def arb_type(self) -> str:
        return "temporal"

    @property
    def is_profitable(self) -> bool:
        return self.edge_after_fees > 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "type": self.arb_type,
            "shorter_ticker": self.shorter_ticker,
            "longer_ticker": self.longer_ticker,
            "shorter_title": self.shorter_title,
            "longer_title": self.longer_title,
            "timestamp": self.timestamp.isoformat(),
            "shorter_price": round(self.shorter_price, 3),
            "longer_price": round(self.longer_price, 3),
            "edge_raw": round(self.edge_raw * 100, 2),
            "edge_after_fees": round(self.edge_after_fees * 100, 2),
            "recommended_action": self.recommended_action,
        }


ArbOpportunity = SpreadArb | CorrelatedArb | TemporalArb


class ArbitrageDetector:
    """Detects arbitrage opportunities across Kalshi markets."""

    # Temporal relationship patterns (shorter, longer)
    TEMPORAL_PATTERNS = [
        (r"(.+)-JAN-(\d{4})", r"\1-FEB-\2"),
        (r"(.+)-FEB-(\d{4})", r"\1-MAR-\2"),
        (r"(.+)-MAR-(\d{4})", r"\1-APR-\2"),
        (r"(.+)-APR-(\d{4})", r"\1-MAY-\2"),
        (r"(.+)-MAY-(\d{4})", r"\1-JUN-\2"),
        (r"(.+)-JUN-(\d{4})", r"\1-JUL-\2"),
        (r"(.+)-JUL-(\d{4})", r"\1-AUG-\2"),
        (r"(.+)-AUG-(\d{4})", r"\1-SEP-\2"),
        (r"(.+)-SEP-(\d{4})", r"\1-OCT-\2"),
        (r"(.+)-OCT-(\d{4})", r"\1-NOV-\2"),
        (r"(.+)-NOV-(\d{4})", r"\1-DEC-\2"),
        (r"(.+)-Q1-(\d{4})", r"\1-Q2-\2"),
        (r"(.+)-Q2-(\d{4})", r"\1-Q3-\2"),
        (r"(.+)-Q3-(\d{4})", r"\1-Q4-\2"),
        (r"(.+)-(\d{4})", r"\1-(\d{4})"),  # Year-based
    ]

    # Correlated market groups
    CORRELATED_GROUPS = {
        "fed_rates": [
            "FOMC-*",
            "FED-*",
            "FEDRATE-*",
        ],
        "presidential": [
            "PRES-*",
            "PRESIDENT-*",
        ],
        "bitcoin": [
            "BTC-*",
            "BTCUSD-*",
            "BITCOIN-*",
        ],
    }

    def __init__(
        self,
        api: KalshiAPI,
        db: DatabaseManager,
        config: Optional[ArbConfig] = None,
        alert_callback: Optional[Callable[[ArbOpportunity], None]] = None,
    ):
        self.api = api
        self.db = db
        self.config = config or ArbConfig()
        self.alert_callback = alert_callback

        # Cache for markets and orderbooks
        self._market_cache: Dict[str, Market] = {}
        self._orderbook_cache: Dict[str, Tuple[Orderbook, datetime]] = {}

        # Running state
        self._running = False
        self._task: Optional[asyncio.Task] = None

        # Dedup recent alerts
        self._recent_alerts: Dict[str, datetime] = {}
        self._alert_cooldown_sec = 300  # 5 minutes between same alerts

    async def start(self) -> None:
        """Start the arbitrage detector."""
        if self._running:
            return

        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Arbitrage detector started")

    async def stop(self) -> None:
        """Stop the arbitrage detector."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Arbitrage detector stopped")

    async def _run_loop(self) -> None:
        """Main detection loop."""
        while self._running:
            try:
                # Refresh market list
                await self._refresh_markets()

                # Run all detectors in parallel
                spread_arbs, correlated_arbs, temporal_arbs = await asyncio.gather(
                    self._detect_spread_arbs(),
                    self._detect_correlated_arbs(),
                    self._detect_temporal_arbs(),
                )

                # Process all opportunities
                all_arbs = spread_arbs + correlated_arbs + temporal_arbs

                for arb in all_arbs:
                    if arb.is_profitable:
                        await self._handle_opportunity(arb)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in arbitrage detection loop", error=str(e))

            await asyncio.sleep(self.config.scan_interval_sec)

    async def _refresh_markets(self) -> None:
        """Refresh the market cache."""
        try:
            markets = await self.api.get_all_markets(status="open")
            self._market_cache = {m.ticker: m for m in markets}
            logger.debug("Market cache refreshed", count=len(self._market_cache))
        except Exception as e:
            logger.error("Failed to refresh markets", error=str(e))

    async def _get_orderbook(self, ticker: str) -> Optional[Orderbook]:
        """Get orderbook with caching."""
        # Check cache (5 second TTL)
        if ticker in self._orderbook_cache:
            orderbook, cached_at = self._orderbook_cache[ticker]
            if (datetime.utcnow() - cached_at).total_seconds() < 5:
                return orderbook

        try:
            orderbook = await self.api.get_orderbook(ticker)
            self._orderbook_cache[ticker] = (orderbook, datetime.utcnow())
            return orderbook
        except Exception as e:
            logger.warning("Failed to get orderbook", ticker=ticker, error=str(e))
            return None

    # =========================================================================
    # SPREAD ARBITRAGE DETECTION
    # =========================================================================

    async def _detect_spread_arbs(self) -> List[SpreadArb]:
        """Detect spread arbitrage (YES + NO != 1.00)."""
        opportunities = []

        for ticker, market in self._market_cache.items():
            if market.status != "open":
                continue

            # Check if YES + NO asks sum to something other than ~1.00
            sum_asks = market.yes_ask + market.no_ask

            if sum_asks < self.config.max_spread_edge or sum_asks > (2 - self.config.max_spread_edge):
                # Calculate edge
                edge_raw = abs(1.0 - sum_asks)

                # Calculate fees
                # To capture spread arb: buy 1 YES and 1 NO = guaranteed $1 payout
                # Cost = yes_ask + no_ask + 2 * fee_per_contract
                # Profit = 1.00 - cost - withdrawal_fee
                total_cost = sum_asks + 2 * self.config.fee_per_contract
                payout_after_withdrawal = 1.0 * (1 - self.config.withdrawal_fee_percent)
                edge_after_fees = payout_after_withdrawal - total_cost

                if edge_after_fees >= self.config.min_edge_after_fees:
                    # Calculate recommended size
                    orderbook = await self._get_orderbook(ticker)
                    liquidity = 0
                    recommended_size = 0

                    if orderbook:
                        liquidity = min(orderbook.bid_depth, orderbook.ask_depth) * orderbook.mid_price
                        if liquidity >= self.config.min_liquidity_for_size:
                            max_contracts = int(liquidity * self.config.max_position_percent)
                            recommended_size = max(1, max_contracts)

                    arb = SpreadArb(
                        ticker=ticker,
                        timestamp=datetime.utcnow(),
                        yes_ask=market.yes_ask,
                        no_ask=market.no_ask,
                        sum_asks=sum_asks,
                        edge_raw=edge_raw,
                        edge_after_fees=edge_after_fees,
                        recommended_size=recommended_size,
                        liquidity=liquidity,
                        market_title=market.title,
                    )
                    opportunities.append(arb)

        return opportunities

    # =========================================================================
    # CORRELATED MARKET ARBITRAGE DETECTION
    # =========================================================================

    async def _detect_correlated_arbs(self) -> List[CorrelatedArb]:
        """Detect correlated market arbitrage."""
        opportunities = []

        for group_name, patterns in self.CORRELATED_GROUPS.items():
            # Find markets matching this group
            matching_markets = []

            for ticker, market in self._market_cache.items():
                for pattern in patterns:
                    if fnmatch.fnmatch(ticker.upper(), pattern.upper()):
                        matching_markets.append(market)
                        break

            # Check pairs within the group
            for i, market1 in enumerate(matching_markets):
                for market2 in matching_markets[i + 1:]:
                    arb = await self._check_correlated_pair(market1, market2, group_name)
                    if arb:
                        opportunities.append(arb)

        return opportunities

    async def _check_correlated_pair(
        self,
        market1: Market,
        market2: Market,
        group_name: str,
    ) -> Optional[CorrelatedArb]:
        """Check if two correlated markets have an arbitrage opportunity."""
        # Skip if either is not actively trading
        if market1.status != "open" or market2.status != "open":
            return None

        # Use mid prices
        price1 = (market1.yes_bid + market1.yes_ask) / 2
        price2 = (market2.yes_bid + market2.yes_ask) / 2

        # Determine expected relationship based on close times
        if market1.close_time and market2.close_time:
            if market1.close_time < market2.close_time:
                # Market1 closes first - longer timeframe (market2) should be >= shorter
                if price1 > price2 + self.config.min_edge_after_fees:
                    edge = price1 - price2
                    return CorrelatedArb(
                        ticker_1=market1.ticker,
                        ticker_2=market2.ticker,
                        timestamp=datetime.utcnow(),
                        price_1=price1,
                        price_2=price2,
                        expected_relationship=f"{market2.ticker} >= {market1.ticker}",
                        actual_diff=edge,
                        edge_raw=edge,
                        edge_after_fees=edge - 2 * self.config.fee_per_contract,
                        recommended_action=f"Buy {market2.ticker} YES, Sell {market1.ticker} YES",
                        reason=f"Correlated markets in {group_name} group",
                        market_title_1=market1.title,
                        market_title_2=market2.title,
                    )
            elif market2.close_time < market1.close_time:
                # Market2 closes first
                if price2 > price1 + self.config.min_edge_after_fees:
                    edge = price2 - price1
                    return CorrelatedArb(
                        ticker_1=market1.ticker,
                        ticker_2=market2.ticker,
                        timestamp=datetime.utcnow(),
                        price_1=price1,
                        price_2=price2,
                        expected_relationship=f"{market1.ticker} >= {market2.ticker}",
                        actual_diff=edge,
                        edge_raw=edge,
                        edge_after_fees=edge - 2 * self.config.fee_per_contract,
                        recommended_action=f"Buy {market1.ticker} YES, Sell {market2.ticker} YES",
                        reason=f"Correlated markets in {group_name} group",
                        market_title_1=market1.title,
                        market_title_2=market2.title,
                    )

        return None

    # =========================================================================
    # TEMPORAL ARBITRAGE DETECTION
    # =========================================================================

    async def _detect_temporal_arbs(self) -> List[TemporalArb]:
        """Detect temporal arbitrage (shorter timeframe priced higher than longer)."""
        opportunities = []

        # Build index of markets by base ticker
        market_groups: Dict[str, List[Market]] = {}

        for ticker, market in self._market_cache.items():
            # Extract base ticker (remove date/month suffixes)
            base = self._extract_base_ticker(ticker)
            if base:
                if base not in market_groups:
                    market_groups[base] = []
                market_groups[base].append(market)

        # Check each group for temporal relationships
        for base, markets in market_groups.items():
            # Sort by close time
            markets_with_time = [m for m in markets if m.close_time]
            markets_with_time.sort(key=lambda m: m.close_time)

            # Check consecutive pairs
            for i in range(len(markets_with_time) - 1):
                shorter = markets_with_time[i]
                longer = markets_with_time[i + 1]

                arb = self._check_temporal_pair(shorter, longer)
                if arb:
                    opportunities.append(arb)

        return opportunities

    def _extract_base_ticker(self, ticker: str) -> Optional[str]:
        """Extract base ticker without date suffixes."""
        # Common patterns to remove
        patterns = [
            r"-\d{4}-\d{2}-\d{2}$",  # -YYYY-MM-DD
            r"-[A-Z]{3}-\d{4}$",     # -MON-YYYY
            r"-Q[1-4]-\d{4}$",       # -Q1-YYYY
            r"-\d{4}$",              # -YYYY
        ]

        base = ticker
        for pattern in patterns:
            base = re.sub(pattern, "", base)

        return base if base != ticker else None

    def _check_temporal_pair(
        self,
        shorter: Market,
        longer: Market,
    ) -> Optional[TemporalArb]:
        """Check if shorter timeframe is incorrectly priced higher than longer."""
        if shorter.status != "open" or longer.status != "open":
            return None

        shorter_price = (shorter.yes_bid + shorter.yes_ask) / 2
        longer_price = (longer.yes_bid + longer.yes_ask) / 2

        # Shorter timeframe should never be priced HIGHER than longer
        # (If X happens by March, it must also happen by June, so June >= March)
        if shorter_price > longer_price + self.config.min_edge_after_fees:
            edge = shorter_price - longer_price
            edge_after_fees = edge - 2 * self.config.fee_per_contract

            if edge_after_fees >= self.config.min_edge_after_fees:
                return TemporalArb(
                    shorter_ticker=shorter.ticker,
                    longer_ticker=longer.ticker,
                    timestamp=datetime.utcnow(),
                    shorter_price=shorter_price,
                    longer_price=longer_price,
                    edge_raw=edge,
                    edge_after_fees=edge_after_fees,
                    recommended_action=f"Buy {longer.ticker} YES, Sell {shorter.ticker} YES",
                    shorter_title=shorter.title,
                    longer_title=longer.title,
                )

        return None

    # =========================================================================
    # OPPORTUNITY HANDLING
    # =========================================================================

    async def _handle_opportunity(self, arb: ArbOpportunity) -> None:
        """Handle detected arbitrage opportunity."""
        # Create alert key for dedup
        if isinstance(arb, SpreadArb):
            alert_key = f"spread:{arb.ticker}"
        elif isinstance(arb, CorrelatedArb):
            alert_key = f"correlated:{arb.ticker_1}:{arb.ticker_2}"
        elif isinstance(arb, TemporalArb):
            alert_key = f"temporal:{arb.shorter_ticker}:{arb.longer_ticker}"
        else:
            alert_key = f"unknown:{datetime.utcnow().timestamp()}"

        # Check cooldown
        if alert_key in self._recent_alerts:
            last_alert = self._recent_alerts[alert_key]
            if (datetime.utcnow() - last_alert).total_seconds() < self._alert_cooldown_sec:
                return

        self._recent_alerts[alert_key] = datetime.utcnow()

        # Record in database
        async for session in self.db.get_session():
            ticker_1 = arb.ticker if isinstance(arb, SpreadArb) else (
                arb.ticker_1 if isinstance(arb, CorrelatedArb) else arb.shorter_ticker
            )
            ticker_2 = None if isinstance(arb, SpreadArb) else (
                arb.ticker_2 if isinstance(arb, CorrelatedArb) else arb.longer_ticker
            )

            await self.db.record_arb_opportunity(
                session,
                arb_type=arb.arb_type,
                ticker_1=ticker_1,
                ticker_2=ticker_2,
                edge_percent=arb.edge_raw,
                edge_after_fees=arb.edge_after_fees,
                recommended_size=arb.recommended_size if isinstance(arb, SpreadArb) else None,
                details=arb.to_dict(),
            )

        # Send alert
        if self.alert_callback:
            try:
                await self.alert_callback(arb)
            except Exception as e:
                logger.error("Failed to send arb alert", error=str(e))

        logger.info(
            "Arbitrage opportunity detected",
            type=arb.arb_type,
            edge_raw=f"{arb.edge_raw * 100:.2f}%",
            edge_after_fees=f"{arb.edge_after_fees * 100:.2f}%",
            details=arb.to_dict(),
        )

    # =========================================================================
    # MANUAL SCANNING
    # =========================================================================

    async def scan_all(self) -> Dict[str, List[ArbOpportunity]]:
        """Run a full scan and return all opportunities."""
        await self._refresh_markets()

        spread_arbs, correlated_arbs, temporal_arbs = await asyncio.gather(
            self._detect_spread_arbs(),
            self._detect_correlated_arbs(),
            self._detect_temporal_arbs(),
        )

        return {
            "spread": [a for a in spread_arbs if a.is_profitable],
            "correlated": [a for a in correlated_arbs if a.is_profitable],
            "temporal": [a for a in temporal_arbs if a.is_profitable],
        }

    async def get_stats(self) -> Dict[str, Any]:
        """Get arbitrage detection statistics."""
        async for session in self.db.get_session():
            recent_arbs = await self.db.get_recent_arbs(session, hours=24)

            by_type = {"spread": 0, "correlated": 0, "temporal": 0}
            total_edge = 0
            captured = 0

            for arb in recent_arbs:
                by_type[arb.arb_type] = by_type.get(arb.arb_type, 0) + 1
                total_edge += arb.edge_percent
                if arb.captured:
                    captured += 1

            return {
                "total_24h": len(recent_arbs),
                "by_type": by_type,
                "avg_edge": total_edge / len(recent_arbs) if recent_arbs else 0,
                "captured": captured,
                "capture_rate": captured / len(recent_arbs) if recent_arbs else 0,
                "markets_scanned": len(self._market_cache),
            }

    def calculate_expected_value(
        self,
        arb: ArbOpportunity,
        position_size: int,
    ) -> Dict[str, float]:
        """Calculate expected value for a position size."""
        # Cost to enter
        fee_cost = position_size * 2 * self.config.fee_per_contract  # Buy both sides

        if isinstance(arb, SpreadArb):
            entry_cost = position_size * arb.sum_asks
            payout = position_size * 1.0  # Guaranteed $1 per contract
        else:
            # For other arb types, use the edge as expected profit
            entry_cost = position_size * 0.5  # Approximate
            payout = position_size * (0.5 + arb.edge_after_fees)

        # Withdrawal fee on profit
        gross_profit = payout - entry_cost - fee_cost
        withdrawal_fee = max(0, gross_profit) * self.config.withdrawal_fee_percent
        net_profit = gross_profit - withdrawal_fee

        return {
            "position_size": position_size,
            "entry_cost": round(entry_cost, 2),
            "fee_cost": round(fee_cost, 2),
            "expected_payout": round(payout, 2),
            "gross_profit": round(gross_profit, 2),
            "withdrawal_fee": round(withdrawal_fee, 2),
            "net_profit": round(net_profit, 2),
            "roi": round(net_profit / entry_cost * 100, 2) if entry_cost > 0 else 0,
        }
