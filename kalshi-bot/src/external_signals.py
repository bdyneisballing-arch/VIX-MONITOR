"""External signal collection: news, economic calendar, and related data."""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

import aiohttp
import structlog

from src.database import DatabaseManager, ExternalSignal

logger = structlog.get_logger(__name__)


@dataclass
class SignalConfig:
    """External signal collection configuration."""
    news_api_key: Optional[str] = None
    news_poll_interval_sec: int = 300  # 5 minutes
    max_headlines_per_poll: int = 50
    relevance_keywords: List[str] = None

    def __post_init__(self):
        if self.relevance_keywords is None:
            self.relevance_keywords = [
                # Politics
                "election", "president", "congress", "senate", "vote", "poll",
                "biden", "trump", "republican", "democrat",
                # Economics
                "fed", "fomc", "interest rate", "inflation", "cpi", "gdp",
                "jobs report", "unemployment", "recession", "economy",
                # Finance
                "stock market", "s&p", "dow jones", "nasdaq", "bitcoin", "crypto",
                "earnings", "ipo",
                # Weather
                "hurricane", "tornado", "earthquake", "flood", "drought",
                "climate", "temperature",
            ]


@dataclass
class NewsSignal:
    """News article signal."""
    title: str
    description: str
    source: str
    url: str
    published_at: datetime
    relevance_score: float
    keywords: List[str]
    sentiment: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "description": self.description,
            "source": self.source,
            "url": self.url,
            "published_at": self.published_at.isoformat(),
            "relevance_score": self.relevance_score,
            "keywords": self.keywords,
            "sentiment": self.sentiment,
        }


@dataclass
class EconomicEvent:
    """Economic calendar event."""
    name: str
    datetime_utc: datetime
    impact: str  # low, medium, high
    actual: Optional[str]
    forecast: Optional[str]
    previous: Optional[str]
    country: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "datetime_utc": self.datetime_utc.isoformat(),
            "impact": self.impact,
            "actual": self.actual,
            "forecast": self.forecast,
            "previous": self.previous,
            "country": self.country,
        }


class ExternalSignalCollector:
    """Collects external signals for ML features."""

    def __init__(
        self,
        db: DatabaseManager,
        config: Optional[SignalConfig] = None,
    ):
        self.db = db
        self.config = config or SignalConfig()

        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._seen_urls: Set[str] = set()

    async def start(self) -> None:
        """Start the signal collector."""
        if self._running:
            return

        if self._session is None:
            self._session = aiohttp.ClientSession()

        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("External signal collector started")

    async def stop(self) -> None:
        """Stop the signal collector."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

        if self._session:
            await self._session.close()
            self._session = None

        logger.info("External signal collector stopped")

    async def _run_loop(self) -> None:
        """Main collection loop."""
        while self._running:
            try:
                # Collect news
                if self.config.news_api_key:
                    await self._collect_news()

                # Collect economic calendar
                await self._collect_economic_calendar()

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error in signal collection loop", error=str(e))

            await asyncio.sleep(self.config.news_poll_interval_sec)

    # =========================================================================
    # NEWS COLLECTION
    # =========================================================================

    async def _collect_news(self) -> None:
        """Collect news headlines from NewsAPI."""
        if not self.config.news_api_key:
            return

        url = "https://newsapi.org/v2/top-headlines"
        params = {
            "apiKey": self.config.news_api_key,
            "country": "us",
            "pageSize": self.config.max_headlines_per_poll,
        }

        try:
            async with self._session.get(url, params=params) as response:
                if response.status != 200:
                    logger.warning("NewsAPI request failed", status=response.status)
                    return

                data = await response.json()
                articles = data.get("articles", [])

                signals = []
                for article in articles:
                    signal = self._process_news_article(article)
                    if signal and signal.url not in self._seen_urls:
                        signals.append(signal)
                        self._seen_urls.add(signal.url)

                        # Keep seen_urls bounded
                        if len(self._seen_urls) > 10000:
                            self._seen_urls = set(list(self._seen_urls)[-5000:])

                # Store signals
                if signals:
                    await self._store_news_signals(signals)
                    logger.info("Collected news signals", count=len(signals))

        except Exception as e:
            logger.error("Failed to collect news", error=str(e))

    def _process_news_article(self, article: Dict) -> Optional[NewsSignal]:
        """Process a news article and extract signal."""
        title = article.get("title", "")
        description = article.get("description", "")
        url = article.get("url", "")

        if not title or not url:
            return None

        # Calculate relevance and extract keywords
        text = f"{title} {description}".lower()
        found_keywords = []
        relevance_score = 0.0

        for keyword in self.config.relevance_keywords:
            if keyword.lower() in text:
                found_keywords.append(keyword)
                relevance_score += 1.0

        # Normalize relevance score
        if found_keywords:
            relevance_score = min(1.0, relevance_score / 5.0)
        else:
            # Still store but with low relevance
            relevance_score = 0.1

        # Parse published date
        published_str = article.get("publishedAt", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            published_at = datetime.utcnow()

        # Simple sentiment analysis (placeholder - would use NLP in production)
        sentiment = self._simple_sentiment(text)

        return NewsSignal(
            title=title,
            description=description or "",
            source=article.get("source", {}).get("name", "Unknown"),
            url=url,
            published_at=published_at,
            relevance_score=relevance_score,
            keywords=found_keywords,
            sentiment=sentiment,
        )

    def _simple_sentiment(self, text: str) -> float:
        """Simple keyword-based sentiment analysis."""
        positive_words = [
            "gain", "rise", "increase", "growth", "surge", "rally", "up",
            "positive", "strong", "beat", "exceed", "win", "success",
        ]
        negative_words = [
            "loss", "fall", "decrease", "decline", "drop", "plunge", "down",
            "negative", "weak", "miss", "fail", "crisis", "crash", "risk",
        ]

        text_lower = text.lower()
        positive_count = sum(1 for word in positive_words if word in text_lower)
        negative_count = sum(1 for word in negative_words if word in text_lower)

        total = positive_count + negative_count
        if total == 0:
            return 0.0

        return (positive_count - negative_count) / total

    async def _store_news_signals(self, signals: List[NewsSignal]) -> None:
        """Store news signals to database."""
        async for session in self.db.get_session():
            for signal in signals:
                db_signal = ExternalSignal(
                    timestamp=signal.published_at,
                    source="newsapi",
                    signal_type="headline",
                    content=signal.title,
                    url=signal.url,
                    relevance_score=signal.relevance_score,
                    sentiment=signal.sentiment,
                    keywords=json.dumps(signal.keywords),
                )
                session.add(db_signal)

    # =========================================================================
    # ECONOMIC CALENDAR
    # =========================================================================

    async def _collect_economic_calendar(self) -> None:
        """Collect economic calendar events."""
        # Using a free economic calendar API
        # Note: In production, you'd use a more reliable source
        url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

        try:
            async with self._session.get(url) as response:
                if response.status != 200:
                    logger.warning("Economic calendar request failed", status=response.status)
                    return

                data = await response.json()
                events = self._process_economic_events(data)

                if events:
                    await self._store_economic_events(events)
                    logger.info("Collected economic events", count=len(events))

        except Exception as e:
            logger.error("Failed to collect economic calendar", error=str(e))

    def _process_economic_events(self, data: List[Dict]) -> List[EconomicEvent]:
        """Process economic calendar data."""
        events = []

        for item in data:
            try:
                # Parse datetime
                date_str = item.get("date", "")
                time_str = item.get("time", "")

                if date_str and time_str and time_str != "All Day":
                    dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
                elif date_str:
                    dt = datetime.strptime(date_str, "%Y-%m-%d")
                else:
                    continue

                # Filter to USD events
                country = item.get("country", "")
                if country != "USD":
                    continue

                event = EconomicEvent(
                    name=item.get("title", ""),
                    datetime_utc=dt,
                    impact=item.get("impact", "low"),
                    actual=item.get("actual"),
                    forecast=item.get("forecast"),
                    previous=item.get("previous"),
                    country=country,
                )
                events.append(event)

            except (ValueError, KeyError) as e:
                logger.warning("Failed to parse economic event", error=str(e))
                continue

        return events

    async def _store_economic_events(self, events: List[EconomicEvent]) -> None:
        """Store economic events to database."""
        async for session in self.db.get_session():
            for event in events:
                # Check if we already have this event
                existing = await session.execute(
                    f"""
                    SELECT id FROM external_signals
                    WHERE source = 'economic_calendar'
                    AND content = :content
                    AND timestamp = :timestamp
                    """,
                    {"content": event.name, "timestamp": event.datetime_utc},
                )

                if existing.scalar_one_or_none():
                    continue

                # Determine relevance based on impact
                relevance_map = {"high": 1.0, "medium": 0.6, "low": 0.3}
                relevance = relevance_map.get(event.impact.lower(), 0.3)

                db_signal = ExternalSignal(
                    timestamp=event.datetime_utc,
                    source="economic_calendar",
                    signal_type="event",
                    content=event.name,
                    relevance_score=relevance,
                    keywords=json.dumps([event.country, event.impact]),
                )
                session.add(db_signal)

    # =========================================================================
    # QUERY METHODS
    # =========================================================================

    async def get_recent_signals(
        self,
        hours: int = 24,
        source: Optional[str] = None,
        min_relevance: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """Get recent signals from database."""
        async for session in self.db.get_session():
            cutoff = datetime.utcnow() - timedelta(hours=hours)

            query = f"""
                SELECT * FROM external_signals
                WHERE timestamp >= :cutoff
                AND relevance_score >= :min_relevance
                {"AND source = :source" if source else ""}
                ORDER BY timestamp DESC
                LIMIT 100
            """

            params = {"cutoff": cutoff, "min_relevance": min_relevance}
            if source:
                params["source"] = source

            result = await session.execute(query, params)
            rows = result.fetchall()

            return [
                {
                    "id": row.id,
                    "timestamp": row.timestamp.isoformat(),
                    "source": row.source,
                    "signal_type": row.signal_type,
                    "content": row.content,
                    "url": row.url,
                    "relevance_score": row.relevance_score,
                    "sentiment": row.sentiment,
                    "keywords": json.loads(row.keywords) if row.keywords else [],
                }
                for row in rows
            ]

    async def get_signals_for_market(
        self,
        ticker: str,
        hours: int = 24,
    ) -> List[Dict[str, Any]]:
        """Get signals relevant to a specific market ticker."""
        # Extract keywords from ticker
        keywords = self._extract_keywords_from_ticker(ticker)

        if not keywords:
            return []

        async for session in self.db.get_session():
            cutoff = datetime.utcnow() - timedelta(hours=hours)

            # Build keyword search
            keyword_conditions = " OR ".join(
                f"LOWER(content) LIKE '%{kw.lower()}%'"
                for kw in keywords
            )

            query = f"""
                SELECT * FROM external_signals
                WHERE timestamp >= :cutoff
                AND ({keyword_conditions})
                ORDER BY relevance_score DESC, timestamp DESC
                LIMIT 50
            """

            result = await session.execute(query, {"cutoff": cutoff})
            rows = result.fetchall()

            return [
                {
                    "id": row.id,
                    "timestamp": row.timestamp.isoformat(),
                    "source": row.source,
                    "content": row.content,
                    "relevance_score": row.relevance_score,
                    "sentiment": row.sentiment,
                }
                for row in rows
            ]

    def _extract_keywords_from_ticker(self, ticker: str) -> List[str]:
        """Extract searchable keywords from a ticker."""
        keywords = []

        # Common ticker patterns
        patterns = {
            "PRES": ["president", "election"],
            "FED": ["federal reserve", "fed", "interest rate"],
            "FOMC": ["fomc", "fed", "interest rate"],
            "CPI": ["inflation", "cpi", "consumer price"],
            "GDP": ["gdp", "economy", "growth"],
            "BTC": ["bitcoin", "btc", "crypto"],
            "ETH": ["ethereum", "eth", "crypto"],
            "SPX": ["s&p", "stock market"],
            "TEMP": ["temperature", "weather"],
            "HURRICANE": ["hurricane", "storm"],
        }

        ticker_upper = ticker.upper()
        for prefix, kws in patterns.items():
            if prefix in ticker_upper:
                keywords.extend(kws)

        return keywords

    async def get_stats(self) -> Dict[str, Any]:
        """Get signal collection statistics."""
        async for session in self.db.get_session():
            # Count by source
            result = await session.execute("""
                SELECT source, COUNT(*) as count
                FROM external_signals
                GROUP BY source
            """)
            by_source = {row.source: row.count for row in result.fetchall()}

            # Count recent signals
            cutoff_24h = datetime.utcnow() - timedelta(hours=24)
            result = await session.execute(
                "SELECT COUNT(*) FROM external_signals WHERE timestamp >= :cutoff",
                {"cutoff": cutoff_24h},
            )
            recent_24h = result.scalar_one()

            # Average relevance
            result = await session.execute(
                "SELECT AVG(relevance_score) FROM external_signals WHERE relevance_score > 0"
            )
            avg_relevance = result.scalar_one() or 0

            return {
                "total_by_source": by_source,
                "signals_24h": recent_24h,
                "avg_relevance": round(avg_relevance, 3),
                "news_api_configured": self.config.news_api_key is not None,
            }
