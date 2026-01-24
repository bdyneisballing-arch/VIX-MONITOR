"""Discord webhook alerts with rich embeds."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

import aiohttp
import structlog

from src.arbitrage import ArbOpportunity, CorrelatedArb, SpreadArb, TemporalArb
from src.portfolio import PortfolioSummary, PositionAlert
from src.whale_tracker import WhaleAlert

logger = structlog.get_logger(__name__)


class AlertType(Enum):
    """Discord alert types with associated colors."""
    WHALE = ("WHALE ALERT", 0x3498DB, "whale")       # Blue
    ARBITRAGE = ("ARB ALERT", 0x2ECC71, "arb")       # Green
    POSITION = ("POSITION ALERT", 0xF1C40F, "pos")   # Yellow
    RESOLUTION = ("RESOLUTION ALERT", 0xE67E22, "res")  # Orange
    SYSTEM = ("SYSTEM ALERT", 0xE74C3C, "sys")       # Red
    DAILY_SUMMARY = ("DAILY SUMMARY", 0x9B59B6, "sum")  # Purple

    def __init__(self, title: str, color: int, short_code: str):
        self.alert_title = title
        self.color = color
        self.short_code = short_code


@dataclass
class DiscordEmbed:
    """Discord embed structure."""
    title: str
    description: str
    color: int
    fields: List[Dict[str, Any]]
    footer: Optional[str] = None
    thumbnail_url: Optional[str] = None
    timestamp: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to Discord API format."""
        embed = {
            "title": self.title,
            "description": self.description,
            "color": self.color,
            "fields": self.fields,
        }

        if self.footer:
            embed["footer"] = {"text": self.footer}

        if self.thumbnail_url:
            embed["thumbnail"] = {"url": self.thumbnail_url}

        if self.timestamp:
            embed["timestamp"] = self.timestamp

        return embed


class DiscordAlerter:
    """Sends alerts to Discord via webhooks."""

    # Category icons (emoji or image URLs)
    CATEGORY_ICONS = {
        "politics": "https://example.com/icons/politics.png",
        "economics": "https://example.com/icons/economics.png",
        "finance": "https://example.com/icons/finance.png",
        "crypto": "https://example.com/icons/crypto.png",
        "weather": "https://example.com/icons/weather.png",
        "default": "https://example.com/icons/default.png",
    }

    BOT_VERSION = "0.1.0"

    def __init__(
        self,
        main_webhook: Optional[str] = None,
        whale_webhook: Optional[str] = None,
        arb_webhook: Optional[str] = None,
        position_webhook: Optional[str] = None,
        system_webhook: Optional[str] = None,
    ):
        self.webhooks = {
            "main": main_webhook,
            "whale": whale_webhook or main_webhook,
            "arb": arb_webhook or main_webhook,
            "position": position_webhook or main_webhook,
            "system": system_webhook or main_webhook,
        }

        self._session: Optional[aiohttp.ClientSession] = None
        self._rate_limit_remaining = 5
        self._rate_limit_reset: Optional[datetime] = None
        self._queue: asyncio.Queue = asyncio.Queue()
        self._worker_task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        """Start the alerter."""
        if self._session is None:
            self._session = aiohttp.ClientSession()
        self._worker_task = asyncio.create_task(self._process_queue())
        logger.info("Discord alerter started")

    async def stop(self) -> None:
        """Stop the alerter."""
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

        if self._session:
            await self._session.close()
            self._session = None

        logger.info("Discord alerter stopped")

    async def _process_queue(self) -> None:
        """Process queued alerts with rate limiting."""
        while True:
            try:
                webhook_url, payload = await self._queue.get()

                # Check rate limit
                if self._rate_limit_remaining <= 0 and self._rate_limit_reset:
                    wait_time = (self._rate_limit_reset - datetime.utcnow()).total_seconds()
                    if wait_time > 0:
                        logger.debug("Rate limited, waiting", wait_time=wait_time)
                        await asyncio.sleep(wait_time)

                await self._send_webhook(webhook_url, payload)
                self._queue.task_done()

                # Small delay between messages
                await asyncio.sleep(0.5)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Error processing alert queue", error=str(e))
                await asyncio.sleep(1)

    async def _send_webhook(self, url: str, payload: Dict[str, Any]) -> bool:
        """Send a webhook request."""
        if not url:
            logger.warning("No webhook URL configured")
            return False

        try:
            async with self._session.post(url, json=payload) as response:
                # Update rate limit info
                self._rate_limit_remaining = int(
                    response.headers.get("X-RateLimit-Remaining", 5)
                )
                reset_after = response.headers.get("X-RateLimit-Reset-After")
                if reset_after:
                    self._rate_limit_reset = datetime.utcnow()

                if response.status == 204:
                    return True
                elif response.status == 429:
                    retry_after = int(response.headers.get("Retry-After", 5))
                    logger.warning("Discord rate limited", retry_after=retry_after)
                    await asyncio.sleep(retry_after)
                    return await self._send_webhook(url, payload)
                else:
                    text = await response.text()
                    logger.error(
                        "Discord webhook failed",
                        status=response.status,
                        response=text,
                    )
                    return False

        except Exception as e:
            logger.error("Failed to send Discord webhook", error=str(e))
            return False

    def _get_footer(self) -> str:
        """Get standard footer text."""
        return f"Kalshi Bot v{self.BOT_VERSION}"

    def _get_webhook_for_type(self, alert_type: AlertType) -> Optional[str]:
        """Get the appropriate webhook URL for an alert type."""
        mapping = {
            AlertType.WHALE: "whale",
            AlertType.ARBITRAGE: "arb",
            AlertType.POSITION: "position",
            AlertType.RESOLUTION: "position",
            AlertType.SYSTEM: "system",
            AlertType.DAILY_SUMMARY: "main",
        }
        key = mapping.get(alert_type, "main")
        return self.webhooks.get(key) or self.webhooks.get("main")

    async def send_embed(
        self,
        alert_type: AlertType,
        embed: DiscordEmbed,
        content: Optional[str] = None,
    ) -> None:
        """Queue an embed to be sent."""
        webhook_url = self._get_webhook_for_type(alert_type)
        if not webhook_url:
            return

        payload = {"embeds": [embed.to_dict()]}
        if content:
            payload["content"] = content

        await self._queue.put((webhook_url, payload))

    # =========================================================================
    # WHALE ALERTS
    # =========================================================================

    async def send_whale_alert(self, alert: WhaleAlert) -> None:
        """Send a whale activity alert."""
        # Determine side color
        side_emoji = "+" if "LONG YES" in alert.session_direction else "-"

        embed = DiscordEmbed(
            title=f"WHALE ALERT - {alert.trade.ticker}",
            description=f"**{alert.market_title}**\n{alert.trigger_reason}",
            color=AlertType.WHALE.color,
            fields=[
                {
                    "name": "Direction",
                    "value": f"{side_emoji} {alert.session_direction}",
                    "inline": True,
                },
                {
                    "name": "Trade Size",
                    "value": f"${alert.trade.volume:,.0f} ({alert.trade.count} contracts)",
                    "inline": True,
                },
                {
                    "name": "Price",
                    "value": f"${alert.trade.price:.2f}",
                    "inline": True,
                },
                {
                    "name": "Whale Score",
                    "value": f"{alert.wallet_score:.0f}/100",
                    "inline": True,
                },
                {
                    "name": "Session Volume",
                    "value": f"${alert.session_volume:,.0f}",
                    "inline": True,
                },
                {
                    "name": "Wallet",
                    "value": f"`{alert.wallet_hash[:12]}...`",
                    "inline": True,
                },
            ],
            footer=self._get_footer(),
            timestamp=alert.timestamp.isoformat(),
            thumbnail_url=self.CATEGORY_ICONS.get(
                alert.category.lower(),
                self.CATEGORY_ICONS["default"],
            ),
        )

        await self.send_embed(AlertType.WHALE, embed)
        logger.info("Whale alert sent", ticker=alert.trade.ticker)

    # =========================================================================
    # ARBITRAGE ALERTS
    # =========================================================================

    async def send_arb_alert(self, arb: ArbOpportunity) -> None:
        """Send an arbitrage opportunity alert."""
        if isinstance(arb, SpreadArb):
            await self._send_spread_arb_alert(arb)
        elif isinstance(arb, CorrelatedArb):
            await self._send_correlated_arb_alert(arb)
        elif isinstance(arb, TemporalArb):
            await self._send_temporal_arb_alert(arb)

    async def _send_spread_arb_alert(self, arb: SpreadArb) -> None:
        """Send spread arbitrage alert."""
        embed = DiscordEmbed(
            title=f"SPREAD ARB - {arb.ticker}",
            description=f"**{arb.market_title}**\nYES + NO prices don't sum to $1.00",
            color=AlertType.ARBITRAGE.color,
            fields=[
                {
                    "name": "YES Ask",
                    "value": f"${arb.yes_ask:.3f}",
                    "inline": True,
                },
                {
                    "name": "NO Ask",
                    "value": f"${arb.no_ask:.3f}",
                    "inline": True,
                },
                {
                    "name": "Sum",
                    "value": f"${arb.sum_asks:.3f}",
                    "inline": True,
                },
                {
                    "name": "Raw Edge",
                    "value": f"{arb.edge_raw * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Edge After Fees",
                    "value": f"{arb.edge_after_fees * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Recommended Size",
                    "value": f"{arb.recommended_size} contracts",
                    "inline": True,
                },
                {
                    "name": "Liquidity",
                    "value": f"${arb.liquidity:,.0f}",
                    "inline": True,
                },
            ],
            footer=self._get_footer(),
            timestamp=arb.timestamp.isoformat(),
        )

        await self.send_embed(AlertType.ARBITRAGE, embed)
        logger.info("Spread arb alert sent", ticker=arb.ticker)

    async def _send_correlated_arb_alert(self, arb: CorrelatedArb) -> None:
        """Send correlated market arbitrage alert."""
        embed = DiscordEmbed(
            title=f"CORRELATED ARB",
            description=f"**{arb.market_title_1}**\nvs\n**{arb.market_title_2}**\n\n{arb.reason}",
            color=AlertType.ARBITRAGE.color,
            fields=[
                {
                    "name": arb.ticker_1,
                    "value": f"${arb.price_1:.3f}",
                    "inline": True,
                },
                {
                    "name": arb.ticker_2,
                    "value": f"${arb.price_2:.3f}",
                    "inline": True,
                },
                {
                    "name": "Expected",
                    "value": arb.expected_relationship,
                    "inline": False,
                },
                {
                    "name": "Raw Edge",
                    "value": f"{arb.edge_raw * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Edge After Fees",
                    "value": f"{arb.edge_after_fees * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Action",
                    "value": arb.recommended_action,
                    "inline": False,
                },
            ],
            footer=self._get_footer(),
            timestamp=arb.timestamp.isoformat(),
        )

        await self.send_embed(AlertType.ARBITRAGE, embed)
        logger.info("Correlated arb alert sent", tickers=[arb.ticker_1, arb.ticker_2])

    async def _send_temporal_arb_alert(self, arb: TemporalArb) -> None:
        """Send temporal arbitrage alert."""
        embed = DiscordEmbed(
            title=f"TEMPORAL ARB",
            description=f"Shorter timeframe priced higher than longer!\n\n**Shorter:** {arb.shorter_title}\n**Longer:** {arb.longer_title}",
            color=AlertType.ARBITRAGE.color,
            fields=[
                {
                    "name": f"{arb.shorter_ticker} (Shorter)",
                    "value": f"${arb.shorter_price:.3f}",
                    "inline": True,
                },
                {
                    "name": f"{arb.longer_ticker} (Longer)",
                    "value": f"${arb.longer_price:.3f}",
                    "inline": True,
                },
                {
                    "name": "Raw Edge",
                    "value": f"{arb.edge_raw * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Edge After Fees",
                    "value": f"{arb.edge_after_fees * 100:.2f}%",
                    "inline": True,
                },
                {
                    "name": "Action",
                    "value": arb.recommended_action,
                    "inline": False,
                },
            ],
            footer=self._get_footer(),
            timestamp=arb.timestamp.isoformat(),
        )

        await self.send_embed(AlertType.ARBITRAGE, embed)
        logger.info("Temporal arb alert sent", tickers=[arb.shorter_ticker, arb.longer_ticker])

    # =========================================================================
    # POSITION ALERTS
    # =========================================================================

    async def send_position_alert(self, alert: PositionAlert) -> None:
        """Send a position alert."""
        pos = alert.position

        # Determine alert type and emoji
        if alert.alert_type == "pnl_move":
            alert_type = AlertType.POSITION
            emoji = "+" if pos.unrealized_pnl > 0 else ""
        elif alert.alert_type == "resolution_soon":
            alert_type = AlertType.RESOLUTION
            emoji = ""
        else:
            alert_type = AlertType.POSITION
            emoji = ""

        embed = DiscordEmbed(
            title=f"{alert_type.alert_title} - {pos.ticker}",
            description=f"**{pos.market_title}**\n{alert.details}",
            color=alert_type.color,
            fields=[
                {
                    "name": "Position",
                    "value": f"{pos.size} {pos.side.upper()}",
                    "inline": True,
                },
                {
                    "name": "Entry",
                    "value": f"${pos.entry_price:.2f}",
                    "inline": True,
                },
                {
                    "name": "Current",
                    "value": f"${pos.current_price:.2f}",
                    "inline": True,
                },
                {
                    "name": "Unrealized P&L",
                    "value": f"{emoji}${pos.unrealized_pnl:,.2f} ({pos.unrealized_pnl_percent:.1f}%)",
                    "inline": True,
                },
                {
                    "name": "Time to Resolution",
                    "value": f"{pos.hours_to_resolution:.1f}h" if pos.hours_to_resolution else "N/A",
                    "inline": True,
                },
                {
                    "name": "Paper",
                    "value": "Yes" if pos.is_paper else "No",
                    "inline": True,
                },
            ],
            footer=self._get_footer(),
            timestamp=alert.timestamp.isoformat(),
        )

        await self.send_embed(alert_type, embed)
        logger.info("Position alert sent", ticker=pos.ticker, type=alert.alert_type)

    # =========================================================================
    # SYSTEM ALERTS
    # =========================================================================

    async def send_system_alert(
        self,
        title: str,
        message: str,
        severity: str = "info",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send a system alert."""
        # Map severity to color
        colors = {
            "info": 0x3498DB,
            "warning": 0xF1C40F,
            "error": 0xE74C3C,
            "critical": 0x8B0000,
        }
        color = colors.get(severity, colors["info"])

        fields = []
        if details:
            for key, value in details.items():
                fields.append({
                    "name": key,
                    "value": str(value),
                    "inline": True,
                })

        embed = DiscordEmbed(
            title=f"SYSTEM ALERT - {title}",
            description=message,
            color=color,
            fields=fields,
            footer=self._get_footer(),
            timestamp=datetime.utcnow().isoformat(),
        )

        await self.send_embed(AlertType.SYSTEM, embed)
        logger.info("System alert sent", title=title, severity=severity)

    async def send_heartbeat_timeout(self, component: str, last_seen: datetime) -> None:
        """Send heartbeat timeout alert."""
        age_minutes = (datetime.utcnow() - last_seen).total_seconds() / 60

        await self.send_system_alert(
            title="Heartbeat Timeout",
            message=f"Component `{component}` has not sent a heartbeat in {age_minutes:.1f} minutes!",
            severity="critical",
            details={
                "Component": component,
                "Last Seen": last_seen.isoformat(),
                "Age (minutes)": f"{age_minutes:.1f}",
            },
        )

    # =========================================================================
    # DAILY SUMMARY
    # =========================================================================

    async def send_daily_summary(self, summary: PortfolioSummary) -> None:
        """Send daily portfolio summary."""
        # Determine P&L color
        pnl_emoji = "+" if summary.daily_pnl >= 0 else ""

        # Top positions by P&L
        sorted_positions = sorted(
            summary.positions,
            key=lambda p: p.unrealized_pnl,
            reverse=True,
        )
        top_positions = sorted_positions[:5]
        bottom_positions = sorted_positions[-5:] if len(sorted_positions) > 5 else []

        fields = [
            {
                "name": "Total Value",
                "value": f"${summary.total_value:,.2f}",
                "inline": True,
            },
            {
                "name": "Cash",
                "value": f"${summary.cash_balance:,.2f}",
                "inline": True,
            },
            {
                "name": "Positions",
                "value": f"${summary.positions_value:,.2f} ({summary.position_count})",
                "inline": True,
            },
            {
                "name": "Daily P&L",
                "value": f"{pnl_emoji}${summary.daily_pnl:,.2f}",
                "inline": True,
            },
            {
                "name": "Weekly P&L",
                "value": f"${summary.weekly_pnl:,.2f}",
                "inline": True,
            },
            {
                "name": "Monthly P&L",
                "value": f"${summary.monthly_pnl:,.2f}",
                "inline": True,
            },
            {
                "name": "Max Drawdown",
                "value": f"{summary.max_drawdown:.2f}%",
                "inline": True,
            },
            {
                "name": "VaR (95%)",
                "value": f"${summary.var_95:,.2f}",
                "inline": True,
            },
        ]

        # Add category exposure
        if summary.exposure_by_category:
            exposure_str = "\n".join(
                f"{cat}: ${val:,.0f}"
                for cat, val in sorted(
                    summary.exposure_by_category.items(),
                    key=lambda x: x[1],
                    reverse=True,
                )[:5]
            )
            fields.append({
                "name": "Exposure by Category",
                "value": f"```{exposure_str}```",
                "inline": False,
            })

        # Add top performers
        if top_positions:
            top_str = "\n".join(
                f"{p.ticker}: {'+' if p.unrealized_pnl >= 0 else ''}${p.unrealized_pnl:.2f}"
                for p in top_positions
            )
            fields.append({
                "name": "Top Performers",
                "value": f"```{top_str}```",
                "inline": True,
            })

        # Add bottom performers
        if bottom_positions and bottom_positions[0].unrealized_pnl < 0:
            bottom_str = "\n".join(
                f"{p.ticker}: ${p.unrealized_pnl:.2f}"
                for p in bottom_positions
                if p.unrealized_pnl < 0
            )
            if bottom_str:
                fields.append({
                    "name": "Underperformers",
                    "value": f"```{bottom_str}```",
                    "inline": True,
                })

        embed = DiscordEmbed(
            title="DAILY PORTFOLIO SUMMARY",
            description=f"Summary for {summary.timestamp.strftime('%Y-%m-%d')}",
            color=AlertType.DAILY_SUMMARY.color,
            fields=fields,
            footer=self._get_footer(),
            timestamp=summary.timestamp.isoformat(),
        )

        await self.send_embed(AlertType.DAILY_SUMMARY, embed)
        logger.info("Daily summary sent")
