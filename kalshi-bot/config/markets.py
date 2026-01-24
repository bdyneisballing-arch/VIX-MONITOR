"""Market configuration and watchlists."""

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Set


class MarketCategory(Enum):
    """Kalshi market categories."""
    POLITICS = "politics"
    ECONOMICS = "economics"
    FINANCE = "finance"
    WEATHER = "weather"
    ENTERTAINMENT = "entertainment"
    SPORTS = "sports"
    SCIENCE = "science"
    CRYPTO = "crypto"
    OTHER = "other"


@dataclass
class MarketFilter:
    """Filter criteria for markets."""
    categories: Optional[Set[MarketCategory]] = None
    min_volume: float = 0
    min_open_interest: float = 0
    min_liquidity: float = 0
    exclude_resolved: bool = True
    exclude_closed: bool = True
    ticker_patterns: Optional[List[str]] = None
    exclude_patterns: Optional[List[str]] = None


# Default watchlists by category
WATCHLISTS: Dict[str, MarketFilter] = {
    "high_volume": MarketFilter(
        min_volume=10000,
        min_liquidity=1000,
    ),
    "politics": MarketFilter(
        categories={MarketCategory.POLITICS},
        min_volume=1000,
    ),
    "economics": MarketFilter(
        categories={MarketCategory.ECONOMICS},
        min_volume=500,
    ),
    "fed_rates": MarketFilter(
        ticker_patterns=["FED", "FOMC", "RATE"],
        min_volume=500,
    ),
    "elections": MarketFilter(
        ticker_patterns=["PRES", "ELECT", "VOTE"],
        min_volume=1000,
    ),
    "crypto": MarketFilter(
        categories={MarketCategory.CRYPTO},
        ticker_patterns=["BTC", "ETH", "CRYPTO"],
    ),
    "weather": MarketFilter(
        categories={MarketCategory.WEATHER},
        min_volume=100,
    ),
}


# Correlated market groups for arbitrage detection
CORRELATED_GROUPS: Dict[str, List[str]] = {
    # Markets that should logically move together
    "fed_decisions": [
        "FOMC-*",  # Fed rate decisions
        "FED-*",
    ],
    "presidential": [
        "PRES-*",
        "ELECT-*",
    ],
    "bitcoin_price": [
        "BTC-*",
        "BTCUSD-*",
    ],
}


# Time-based relationship patterns
# Format: (shorter_timeframe_pattern, longer_timeframe_pattern)
# Longer timeframe should always be >= shorter price
TEMPORAL_RELATIONSHIPS: List[tuple] = [
    # If X happens by March, it must also happen by June
    # Example patterns - actual tickers will vary
    ("*-MAR-*", "*-JUN-*"),
    ("*-Q1-*", "*-Q2-*"),
    ("*-2024-*", "*-2025-*"),
]


# Category mappings for ticker prefix detection
TICKER_CATEGORY_MAP: Dict[str, MarketCategory] = {
    # Politics
    "PRES": MarketCategory.POLITICS,
    "ELECT": MarketCategory.POLITICS,
    "SENATE": MarketCategory.POLITICS,
    "HOUSE": MarketCategory.POLITICS,
    "GOV": MarketCategory.POLITICS,
    "MAYOR": MarketCategory.POLITICS,
    # Economics
    "FED": MarketCategory.ECONOMICS,
    "FOMC": MarketCategory.ECONOMICS,
    "GDP": MarketCategory.ECONOMICS,
    "CPI": MarketCategory.ECONOMICS,
    "JOBS": MarketCategory.ECONOMICS,
    "UNEMP": MarketCategory.ECONOMICS,
    "NFP": MarketCategory.ECONOMICS,
    "PAYROLL": MarketCategory.ECONOMICS,
    "INFLATION": MarketCategory.ECONOMICS,
    "RECESSION": MarketCategory.ECONOMICS,
    # Finance
    "INX": MarketCategory.FINANCE,
    "SPX": MarketCategory.FINANCE,
    "SPY": MarketCategory.FINANCE,
    "DJI": MarketCategory.FINANCE,
    "NDX": MarketCategory.FINANCE,
    "NASDAQ": MarketCategory.FINANCE,
    "VIX": MarketCategory.FINANCE,
    "STOCK": MarketCategory.FINANCE,
    # Crypto
    "BTC": MarketCategory.CRYPTO,
    "ETH": MarketCategory.CRYPTO,
    "CRYPTO": MarketCategory.CRYPTO,
    "BITCOIN": MarketCategory.CRYPTO,
    "ETHER": MarketCategory.CRYPTO,
    # Weather - comprehensive
    "TEMP": MarketCategory.WEATHER,
    "SNOW": MarketCategory.WEATHER,
    "RAIN": MarketCategory.WEATHER,
    "HURRICANE": MarketCategory.WEATHER,
    "STORM": MarketCategory.WEATHER,
    "TORNADO": MarketCategory.WEATHER,
    "FLOOD": MarketCategory.WEATHER,
    "HEAT": MarketCategory.WEATHER,
    "COLD": MarketCategory.WEATHER,
    "WEATHER": MarketCategory.WEATHER,
    "CLIMATE": MarketCategory.WEATHER,
    "DROUGHT": MarketCategory.WEATHER,
    "WILDFIRE": MarketCategory.WEATHER,
    "HIGHTEMP": MarketCategory.WEATHER,
    "LOWTEMP": MarketCategory.WEATHER,
    "NYC": MarketCategory.WEATHER,  # NYC weather markets
    "LA": MarketCategory.WEATHER,   # LA weather markets
    "CHI": MarketCategory.WEATHER,  # Chicago weather
}


def get_category_for_ticker(ticker: str) -> MarketCategory:
    """Determine category from ticker prefix."""
    ticker_upper = ticker.upper()
    for prefix, category in TICKER_CATEGORY_MAP.items():
        if ticker_upper.startswith(prefix):
            return category
    return MarketCategory.OTHER


def matches_filter(
    ticker: str,
    volume: float,
    open_interest: float,
    liquidity: float,
    is_resolved: bool,
    is_closed: bool,
    market_filter: MarketFilter,
) -> bool:
    """Check if a market matches the given filter criteria."""
    # Check exclusions
    if market_filter.exclude_resolved and is_resolved:
        return False
    if market_filter.exclude_closed and is_closed:
        return False

    # Check minimums
    if volume < market_filter.min_volume:
        return False
    if open_interest < market_filter.min_open_interest:
        return False
    if liquidity < market_filter.min_liquidity:
        return False

    # Check category
    if market_filter.categories:
        category = get_category_for_ticker(ticker)
        if category not in market_filter.categories:
            return False

    # Check ticker patterns (include)
    if market_filter.ticker_patterns:
        ticker_upper = ticker.upper()
        if not any(
            pattern.replace("*", "") in ticker_upper
            for pattern in market_filter.ticker_patterns
        ):
            return False

    # Check ticker patterns (exclude)
    if market_filter.exclude_patterns:
        ticker_upper = ticker.upper()
        if any(
            pattern.replace("*", "") in ticker_upper
            for pattern in market_filter.exclude_patterns
        ):
            return False

    return True
