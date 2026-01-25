"""Kalshi API wrapper with async support, rate limiting, and auto-retry.

Supports both email/password and RSA key authentication (for Google OAuth users).
"""

import asyncio
import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import aiohttp
import structlog
from asyncio_throttle import Throttler
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = structlog.get_logger(__name__)

# Try to import cryptography for RSA signing (optional)
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False
    logger.warning("cryptography not installed - RSA key auth unavailable")


class KalshiAPIError(Exception):
    """Kalshi API error."""

    def __init__(self, status_code: int, message: str, response: Optional[Dict] = None):
        self.status_code = status_code
        self.message = message
        self.response = response
        super().__init__(f"Kalshi API error {status_code}: {message}")


class RateLimitError(KalshiAPIError):
    """Rate limit exceeded."""
    pass


class AuthenticationError(KalshiAPIError):
    """Authentication failed."""
    pass


@dataclass
class AuthToken:
    """Authentication token with expiry."""
    token: str
    member_id: str
    expires_at: datetime

    @property
    def is_expired(self) -> bool:
        """Check if token is expired or will expire soon."""
        # Consider expired if within 5 minutes of expiry
        return datetime.utcnow() >= (self.expires_at - timedelta(minutes=5))


@dataclass
class Market:
    """Kalshi market data."""
    ticker: str
    title: str
    subtitle: str
    category: str
    status: str
    close_time: Optional[datetime]
    expiration_time: Optional[datetime]
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last_price: float
    volume: float
    volume_24h: float
    open_interest: float
    result: Optional[str] = None

    @classmethod
    def from_api(cls, data: Dict) -> "Market":
        """Create Market from API response."""
        return cls(
            ticker=data.get("ticker", ""),
            title=data.get("title", ""),
            subtitle=data.get("subtitle", ""),
            category=data.get("category", ""),
            status=data.get("status", ""),
            close_time=datetime.fromisoformat(data["close_time"].replace("Z", "+00:00"))
            if data.get("close_time")
            else None,
            expiration_time=datetime.fromisoformat(data["expiration_time"].replace("Z", "+00:00"))
            if data.get("expiration_time")
            else None,
            yes_bid=data.get("yes_bid", 0) / 100,  # Convert cents to dollars
            yes_ask=data.get("yes_ask", 0) / 100,
            no_bid=data.get("no_bid", 0) / 100,
            no_ask=data.get("no_ask", 0) / 100,
            last_price=data.get("last_price", 0) / 100,
            volume=data.get("volume", 0),
            volume_24h=data.get("volume_24h", 0),
            open_interest=data.get("open_interest", 0),
            result=data.get("result"),
        )


@dataclass
class OrderbookLevel:
    """Single level in the orderbook."""
    price: float
    quantity: int


@dataclass
class Orderbook:
    """Market orderbook."""
    ticker: str
    timestamp: datetime
    yes_bids: List[OrderbookLevel]
    yes_asks: List[OrderbookLevel]

    @property
    def spread(self) -> float:
        """Calculate bid-ask spread."""
        if not self.yes_bids or not self.yes_asks:
            return 0.0
        return self.yes_asks[0].price - self.yes_bids[0].price

    @property
    def mid_price(self) -> float:
        """Calculate mid price."""
        if not self.yes_bids or not self.yes_asks:
            return 0.5
        return (self.yes_bids[0].price + self.yes_asks[0].price) / 2

    @property
    def bid_depth(self) -> int:
        """Total bid quantity."""
        return sum(level.quantity for level in self.yes_bids)

    @property
    def ask_depth(self) -> int:
        """Total ask quantity."""
        return sum(level.quantity for level in self.yes_asks)

    @classmethod
    def from_api(cls, ticker: str, data: Dict) -> "Orderbook":
        """Create Orderbook from API response."""
        yes_bids = [
            OrderbookLevel(price=level[0] / 100, quantity=level[1])
            for level in data.get("yes", {}).get("bids", [])
        ]
        yes_asks = [
            OrderbookLevel(price=level[0] / 100, quantity=level[1])
            for level in data.get("yes", {}).get("asks", [])
        ]
        return cls(
            ticker=ticker,
            timestamp=datetime.utcnow(),
            yes_bids=sorted(yes_bids, key=lambda x: x.price, reverse=True),
            yes_asks=sorted(yes_asks, key=lambda x: x.price),
        )


@dataclass
class Trade:
    """Trade record."""
    trade_id: str
    ticker: str
    timestamp: datetime
    price: float
    count: int
    taker_side: str
    yes_price: float
    no_price: float

    @property
    def volume(self) -> float:
        """Calculate trade volume in dollars."""
        return self.count * self.price

    @classmethod
    def from_api(cls, data: Dict) -> "Trade":
        """Create Trade from API response."""
        return cls(
            trade_id=data.get("trade_id", ""),
            ticker=data.get("ticker", ""),
            timestamp=datetime.fromisoformat(data["created_time"].replace("Z", "+00:00"))
            if data.get("created_time")
            else datetime.utcnow(),
            price=data.get("yes_price", 0) / 100,
            count=data.get("count", 0),
            taker_side=data.get("taker_side", ""),
            yes_price=data.get("yes_price", 0) / 100,
            no_price=data.get("no_price", 0) / 100,
        )


@dataclass
class Position:
    """Portfolio position."""
    ticker: str
    market_id: str
    position: int  # Positive = YES, negative = NO
    avg_cost: float
    realized_pnl: float

    @classmethod
    def from_api(cls, data: Dict) -> "Position":
        """Create Position from API response."""
        return cls(
            ticker=data.get("ticker", ""),
            market_id=data.get("market_id", ""),
            position=data.get("position", 0),
            avg_cost=data.get("market_exposure", 0) / 100,
            realized_pnl=data.get("realized_pnl", 0) / 100,
        )


@dataclass
class Order:
    """Order details."""
    order_id: str
    ticker: str
    side: str
    type: str
    status: str
    price: float
    size: int
    filled_size: int
    created_time: datetime

    @classmethod
    def from_api(cls, data: Dict) -> "Order":
        """Create Order from API response."""
        return cls(
            order_id=data.get("order_id", ""),
            ticker=data.get("ticker", ""),
            side=data.get("side", ""),
            type=data.get("type", ""),
            status=data.get("status", ""),
            price=data.get("yes_price", data.get("no_price", 0)) / 100,
            size=data.get("count", 0),
            filled_size=data.get("remaining_count", 0),
            created_time=datetime.fromisoformat(data["created_time"].replace("Z", "+00:00"))
            if data.get("created_time")
            else datetime.utcnow(),
        )


class KalshiAPI:
    """Async Kalshi API client with rate limiting and auto-retry.

    Supports two authentication methods:
    1. Email/Password - for direct Kalshi accounts
    2. RSA API Keys - for Google/social OAuth accounts

    For Google OAuth users:
        1. Go to https://kalshi.com/account/api
        2. Create an API key
        3. Download the private key file
        4. Use api_key_id and private_key_path parameters
    """

    BASE_URL = "https://trading-api.kalshi.com/trade-api/v2"
    DEMO_URL = "https://demo-api.kalshi.co/trade-api/v2"

    def __init__(
        self,
        email: Optional[str] = None,
        password: Optional[str] = None,
        api_key_id: Optional[str] = None,
        private_key_path: Optional[str] = None,
        private_key_content: Optional[str] = None,
        api_base: Optional[str] = None,
        rate_limit: int = 10,
        rate_period: float = 1.0,
        paper_trading: bool = True,
    ):
        self.email = email
        self.password = password
        self.api_key_id = api_key_id
        self.private_key_path = private_key_path
        self.private_key_content = private_key_content
        self.api_base = api_base or (self.DEMO_URL if paper_trading else self.BASE_URL)
        self.paper_trading = paper_trading
        self._auth_token: Optional[AuthToken] = None
        self._private_key = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._throttler = Throttler(rate_limit=rate_limit, period=rate_period)
        self._lock = asyncio.Lock()

        # Determine auth method
        if api_key_id and (private_key_path or private_key_content):
            self._auth_method = "rsa"
            self._load_private_key()
        elif email and password:
            self._auth_method = "password"
        else:
            raise ValueError(
                "Must provide either (email, password) or (api_key_id, private_key_path/content)"
            )

    def _load_private_key(self) -> None:
        """Load RSA private key for API key authentication."""
        if not HAS_CRYPTO:
            raise ImportError(
                "cryptography package required for RSA auth. "
                "Install with: pip install cryptography"
            )

        if self.private_key_content:
            key_data = self.private_key_content.encode()
        elif self.private_key_path:
            with open(self.private_key_path, "rb") as f:
                key_data = f.read()
        else:
            raise ValueError("No private key provided")

        self._private_key = serialization.load_pem_private_key(key_data, password=None)
        logger.info("RSA private key loaded for API authentication")

    def _sign_request(self, method: str, path: str, timestamp: int) -> str:
        """Sign a request with RSA private key."""
        if not self._private_key:
            raise ValueError("Private key not loaded")

        # Create message to sign: timestamp + method + path
        message = f"{timestamp}{method}{path}".encode()

        # Sign with RSA-PSS (Kalshi's required algorithm)
        signature = self._private_key.sign(
            message,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.MAX_LENGTH
            ),
            hashes.SHA256()
        )

        return base64.b64encode(signature).decode()

    async def __aenter__(self) -> "KalshiAPI":
        """Enter async context."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Exit async context."""
        await self.close()

    async def connect(self) -> None:
        """Initialize HTTP session and authenticate."""
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            )
        await self._ensure_authenticated()

    async def close(self) -> None:
        """Close HTTP session."""
        if self._session:
            await self._session.close()
            self._session = None

    async def _ensure_authenticated(self) -> None:
        """Ensure we have a valid auth token (for password auth only)."""
        if self._auth_method == "rsa":
            # RSA auth signs each request, no token needed
            return

        async with self._lock:
            if self._auth_token is None or self._auth_token.is_expired:
                await self._authenticate()

    async def _authenticate(self) -> None:
        """Authenticate with email/password and get a token."""
        if self._auth_method == "rsa":
            # RSA auth doesn't use tokens
            logger.info("Using RSA key authentication")
            return

        url = f"{self.api_base}/login"
        payload = {"email": self.email, "password": self.password}

        logger.info("Authenticating with Kalshi API (email/password)")

        async with self._session.post(url, json=payload) as response:
            if response.status != 200:
                text = await response.text()
                raise AuthenticationError(
                    response.status,
                    f"Authentication failed: {text}. "
                    f"If you signed up with Google, you need to use API keys instead. "
                    f"Go to https://kalshi.com/account/api to generate keys.",
                )

            data = await response.json()
            self._auth_token = AuthToken(
                token=data["token"],
                member_id=data["member_id"],
                expires_at=datetime.utcnow() + timedelta(hours=23),  # Tokens last ~24h
            )
            logger.info("Authentication successful", member_id=self._auth_token.member_id)

    def _get_headers(self, method: str = "GET", path: str = "") -> Dict[str, str]:
        """Get request headers with appropriate auth."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        if self._auth_method == "rsa":
            # RSA key authentication - sign each request
            timestamp_ms = int(time.time() * 1000)
            # Kalshi expects the full path including /trade-api/v2
            full_path = f"/trade-api/v2{path}"
            signature = self._sign_request(method.upper(), full_path, timestamp_ms)
            headers["KALSHI-ACCESS-KEY"] = self.api_key_id
            headers["KALSHI-ACCESS-SIGNATURE"] = signature
            headers["KALSHI-ACCESS-TIMESTAMP"] = str(timestamp_ms)
        elif self._auth_token:
            # Password authentication - use bearer token
            headers["Authorization"] = f"Bearer {self._auth_token.token}"

        return headers

    @retry(
        retry=retry_if_exception_type((aiohttp.ClientError, RateLimitError)),
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=2, max=60),
    )
    async def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict] = None,
        json_data: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        """Make an API request with rate limiting and retry."""
        await self._ensure_authenticated()

        url = f"{self.api_base}{endpoint}"

        async with self._throttler:
            async with self._session.request(
                method,
                url,
                params=params,
                json=json_data,
                headers=self._get_headers(method, endpoint),
            ) as response:
                if response.status == 429:
                    logger.warning("Rate limited, will retry")
                    raise RateLimitError(429, "Rate limit exceeded")

                if response.status == 401:
                    # Token may have expired, clear and retry
                    self._auth_token = None
                    raise AuthenticationError(401, "Token expired")

                if response.status >= 500:
                    text = await response.text()
                    raise KalshiAPIError(response.status, f"Server error: {text}")

                if response.status >= 400:
                    text = await response.text()
                    raise KalshiAPIError(response.status, f"Client error: {text}")

                return await response.json()

    # =========================================================================
    # MARKET ENDPOINTS
    # =========================================================================

    async def get_markets(
        self,
        cursor: Optional[str] = None,
        limit: int = 200,
        status: Optional[str] = None,
        series_ticker: Optional[str] = None,
        min_close_ts: Optional[int] = None,
        max_close_ts: Optional[int] = None,
    ) -> tuple[List[Market], Optional[str]]:
        """
        Get markets with optional filters.

        Returns (markets, next_cursor) tuple.
        """
        params = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        if status:
            params["status"] = status
        if series_ticker:
            params["series_ticker"] = series_ticker
        if min_close_ts:
            params["min_close_ts"] = min_close_ts
        if max_close_ts:
            params["max_close_ts"] = max_close_ts

        data = await self._request("GET", "/markets", params=params)
        markets = [Market.from_api(m) for m in data.get("markets", [])]
        return markets, data.get("cursor")

    async def get_all_markets(
        self,
        status: Optional[str] = "open",
        **kwargs,
    ) -> List[Market]:
        """Get all markets (handles pagination)."""
        all_markets = []
        cursor = None

        while True:
            markets, cursor = await self.get_markets(
                cursor=cursor,
                status=status,
                **kwargs,
            )
            all_markets.extend(markets)

            if not cursor:
                break

        logger.info("Fetched all markets", count=len(all_markets))
        return all_markets

    async def get_market(self, ticker: str) -> Market:
        """Get a single market by ticker."""
        data = await self._request("GET", f"/markets/{ticker}")
        return Market.from_api(data.get("market", {}))

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        """Get market orderbook."""
        params = {"depth": depth}
        data = await self._request("GET", f"/markets/{ticker}/orderbook", params=params)
        return Orderbook.from_api(ticker, data.get("orderbook", {}))

    async def get_trades(
        self,
        ticker: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: int = 100,
        min_ts: Optional[int] = None,
        max_ts: Optional[int] = None,
    ) -> tuple[List[Trade], Optional[str]]:
        """
        Get trades for a market or all markets.

        Returns (trades, next_cursor) tuple.
        """
        params = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        if min_ts:
            params["min_ts"] = min_ts
        if max_ts:
            params["max_ts"] = max_ts

        endpoint = f"/markets/{ticker}/trades" if ticker else "/markets/trades"
        data = await self._request("GET", endpoint, params=params)
        trades = [Trade.from_api(t) for t in data.get("trades", [])]
        return trades, data.get("cursor")

    async def get_recent_trades(
        self,
        ticker: Optional[str] = None,
        hours: int = 1,
    ) -> List[Trade]:
        """Get recent trades (handles pagination)."""
        all_trades = []
        cursor = None
        min_ts = int((datetime.utcnow() - timedelta(hours=hours)).timestamp())

        while True:
            trades, cursor = await self.get_trades(
                ticker=ticker,
                cursor=cursor,
                min_ts=min_ts,
            )
            all_trades.extend(trades)

            if not cursor:
                break

        return all_trades

    # =========================================================================
    # PORTFOLIO ENDPOINTS
    # =========================================================================

    async def get_positions(self) -> List[Position]:
        """Get current portfolio positions."""
        data = await self._request("GET", "/portfolio/positions")
        return [Position.from_api(p) for p in data.get("market_positions", [])]

    async def get_balance(self) -> Dict[str, float]:
        """Get account balance."""
        data = await self._request("GET", "/portfolio/balance")
        balance = data.get("balance", {})
        return {
            "available": balance.get("available_balance", 0) / 100,
            "total": balance.get("balance", 0) / 100,
            "payout": balance.get("payout", 0) / 100,
        }

    # =========================================================================
    # ORDER ENDPOINTS
    # =========================================================================

    async def place_order(
        self,
        ticker: str,
        side: str,  # 'yes' or 'no'
        action: str,  # 'buy' or 'sell'
        count: int,
        price: float,  # In dollars, 0-1
        order_type: str = "limit",
        expiration_ts: Optional[int] = None,
    ) -> Order:
        """
        Place an order.

        NOTE: Set paper_trading=True to avoid real trades.
        """
        if self.paper_trading:
            logger.info(
                "Paper trading - order not placed",
                ticker=ticker,
                side=side,
                action=action,
                count=count,
                price=price,
            )
            # Return a mock order
            return Order(
                order_id=f"paper_{int(time.time())}",
                ticker=ticker,
                side=side,
                type=order_type,
                status="pending",
                price=price,
                size=count,
                filled_size=0,
                created_time=datetime.utcnow(),
            )

        payload = {
            "ticker": ticker,
            "side": side,
            "action": action,
            "count": count,
            "type": order_type,
        }

        if order_type == "limit":
            # Convert dollars to cents
            payload["yes_price" if side == "yes" else "no_price"] = int(price * 100)

        if expiration_ts:
            payload["expiration_ts"] = expiration_ts

        data = await self._request("POST", "/portfolio/orders", json_data=payload)
        return Order.from_api(data.get("order", {}))

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an order."""
        if self.paper_trading:
            logger.info("Paper trading - order cancel simulated", order_id=order_id)
            return True

        await self._request("DELETE", f"/portfolio/orders/{order_id}")
        return True

    async def get_orders(
        self,
        ticker: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Order]:
        """Get orders with optional filters."""
        params = {}
        if ticker:
            params["ticker"] = ticker
        if status:
            params["status"] = status

        data = await self._request("GET", "/portfolio/orders", params=params)
        return [Order.from_api(o) for o in data.get("orders", [])]

    # =========================================================================
    # STREAMING HELPERS
    # =========================================================================

    async def stream_trades(
        self,
        callback,
        ticker: Optional[str] = None,
        poll_interval: float = 1.0,
    ) -> None:
        """
        Poll for new trades and call callback for each.

        Kalshi doesn't have WebSocket for trades, so we poll.
        """
        last_trade_id = None

        while True:
            try:
                trades, _ = await self.get_trades(ticker=ticker, limit=50)

                for trade in reversed(trades):
                    if last_trade_id is None:
                        last_trade_id = trade.trade_id
                        continue

                    if trade.trade_id != last_trade_id:
                        await callback(trade)
                        last_trade_id = trade.trade_id

            except Exception as e:
                logger.error("Error streaming trades", error=str(e))

            await asyncio.sleep(poll_interval)

    async def stream_orderbooks(
        self,
        tickers: List[str],
        callback,
        poll_interval: float = 2.0,
    ) -> None:
        """Poll orderbooks for multiple markets."""
        while True:
            try:
                # Fetch all orderbooks concurrently
                tasks = [self.get_orderbook(ticker) for ticker in tickers]
                orderbooks = await asyncio.gather(*tasks, return_exceptions=True)

                for ticker, orderbook in zip(tickers, orderbooks):
                    if isinstance(orderbook, Exception):
                        logger.error(
                            "Error fetching orderbook",
                            ticker=ticker,
                            error=str(orderbook),
                        )
                        continue

                    await callback(orderbook)

            except Exception as e:
                logger.error("Error streaming orderbooks", error=str(e))

            await asyncio.sleep(poll_interval)
