"""Settings configuration loaded from environment variables."""

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


@dataclass
class KalshiConfig:
    """Kalshi API configuration.

    Supports two auth methods:
    1. email + password: For direct Kalshi accounts
    2. api_key_id + private_key_path: For Google OAuth accounts
    """
    email: Optional[str] = None
    password: Optional[str] = None
    api_key_id: Optional[str] = None
    private_key_path: Optional[str] = None
    api_base: str = "https://trading-api.kalshi.com/trade-api/v2"


@dataclass
class DiscordConfig:
    """Discord webhook configuration."""
    main_webhook: Optional[str] = None
    whale_webhook: Optional[str] = None
    arb_webhook: Optional[str] = None
    position_webhook: Optional[str] = None
    system_webhook: Optional[str] = None


@dataclass
class TradingConfig:
    """Trading parameters."""
    paper_trading: bool = True
    max_position_size: float = 100.0
    min_arb_edge: float = 0.03
    whale_threshold_single: float = 500.0
    whale_threshold_5min: float = 2000.0
    whale_alert_score: int = 70
    whale_alert_size: float = 1000.0


@dataclass
class DataConfig:
    """Data collection configuration."""
    snapshot_interval_sec: int = 300
    orderbook_depth: int = 5
    database_url: str = "sqlite+aiosqlite:///./data/kalshi_bot.db"


@dataclass
class RateLimitConfig:
    """API rate limiting configuration."""
    rate_limit: int = 10
    rate_period: float = 1.0


@dataclass
class SystemConfig:
    """System configuration."""
    log_level: str = "INFO"
    log_format: str = "json"
    heartbeat_interval_sec: int = 60
    heartbeat_timeout_sec: int = 300


@dataclass
class Settings:
    """Main settings container."""
    kalshi: KalshiConfig
    discord: DiscordConfig
    trading: TradingConfig
    data: DataConfig
    rate_limit: RateLimitConfig
    system: SystemConfig
    news_api_key: Optional[str] = None

    @classmethod
    def from_env(cls) -> "Settings":
        """Load settings from environment variables."""
        # Load .env file if it exists
        env_path = Path(__file__).parent.parent / ".env"
        if env_path.exists():
            load_dotenv(env_path)

        kalshi = KalshiConfig(
            email=os.getenv("KALSHI_EMAIL") or None,
            password=os.getenv("KALSHI_PASSWORD") or None,
            api_key_id=os.getenv("KALSHI_API_KEY_ID") or None,
            private_key_path=os.getenv("KALSHI_PRIVATE_KEY_PATH") or None,
            api_base=os.getenv("KALSHI_API_BASE", "https://trading-api.kalshi.com/trade-api/v2"),
        )

        discord = DiscordConfig(
            main_webhook=os.getenv("DISCORD_WEBHOOK_URL"),
            whale_webhook=os.getenv("DISCORD_WHALE_WEBHOOK"),
            arb_webhook=os.getenv("DISCORD_ARB_WEBHOOK"),
            position_webhook=os.getenv("DISCORD_POSITION_WEBHOOK"),
            system_webhook=os.getenv("DISCORD_SYSTEM_WEBHOOK"),
        )

        trading = TradingConfig(
            paper_trading=os.getenv("PAPER_TRADING", "true").lower() == "true",
            max_position_size=float(os.getenv("MAX_POSITION_SIZE", "100")),
            min_arb_edge=float(os.getenv("MIN_ARB_EDGE", "0.03")),
            whale_threshold_single=float(os.getenv("WHALE_THRESHOLD_SINGLE", "500")),
            whale_threshold_5min=float(os.getenv("WHALE_THRESHOLD_5MIN", "2000")),
            whale_alert_score=int(os.getenv("WHALE_ALERT_SCORE", "70")),
            whale_alert_size=float(os.getenv("WHALE_ALERT_SIZE", "1000")),
        )

        data = DataConfig(
            snapshot_interval_sec=int(os.getenv("SNAPSHOT_INTERVAL_SEC", "300")),
            orderbook_depth=int(os.getenv("ORDERBOOK_DEPTH", "5")),
            database_url=os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/kalshi_bot.db"),
        )

        rate_limit = RateLimitConfig(
            rate_limit=int(os.getenv("API_RATE_LIMIT", "10")),
            rate_period=float(os.getenv("API_RATE_PERIOD", "1.0")),
        )

        system = SystemConfig(
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            log_format=os.getenv("LOG_FORMAT", "json"),
            heartbeat_interval_sec=int(os.getenv("HEARTBEAT_INTERVAL_SEC", "60")),
            heartbeat_timeout_sec=int(os.getenv("HEARTBEAT_TIMEOUT_SEC", "300")),
        )

        return cls(
            kalshi=kalshi,
            discord=discord,
            trading=trading,
            data=data,
            rate_limit=rate_limit,
            system=system,
            news_api_key=os.getenv("NEWS_API_KEY"),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings.from_env()
