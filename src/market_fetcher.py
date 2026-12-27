from __future__ import annotations

import logging
import random
from datetime import datetime, timezone

import feedparser
import requests

from src.models import MarketSnapshot, NewsItem

logger = logging.getLogger(__name__)

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("GoogleNews-Crypto", "https://news.google.com/rss/search?q=Bitcoin+crypto+market&hl=en-US&gl=US&ceid=US:en"),
]


def compute_ema(closes: list[float], period: int) -> float:
    """Computes Exponential Moving Average (EMA) for the given period."""
    if not closes:
        return 0.0
    if len(closes) < period:
        return round(sum(closes) / len(closes), 2)
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    for price in closes[period:]:
        ema = price * k + ema * (1.0 - k)
    return round(ema, 2)


def compute_rsi(closes: list[float], period: int = 14) -> float:
    """Computes Wilder's Relative Strength Index (RSI)."""
    if len(closes) <= period:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(0.0, d) for d in deltas]
    losses = [max(0.0, -d) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    """Computes Average True Range (ATR)."""
    if len(closes) < 2:
        return round(highs[0] - lows[0], 2) if highs and lows else 0.0
    true_ranges: list[float] = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        true_ranges.append(tr)
    if len(true_ranges) < period:
        return round(sum(true_ranges) / len(true_ranges), 2)
    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period
    return round(atr, 2)


class MarketAndNewsFetcher:
    """Fetches BTCUSDT market data + 1h klines (EMA/RSI/ATR) from Binance Testnet and free RSS news."""

    def __init__(self, base_url: str, symbol: str = "BTCUSDT", dry_run: bool = False) -> None:
        self.base_url = base_url.rstrip("/")
        self.symbol = symbol.upper()
        self.dry_run = dry_run
        self._mock_price = 95000.0

    def fetch_price_only(self) -> float:
        """Lightweight price fetch for 1-minute TP/SL checks (no AI call)."""
        if self.dry_run:
            return self._next_mock_price()
        try:
            resp = requests.get(
                f"{self.base_url}/v3/ticker/price",
                params={"symbol": self.symbol},
                timeout=8,
            )
            resp.raise_for_status()
            return float(resp.json()["price"])
        except Exception as exc:
            logger.warning("Binance Testnet price fetch failed (%s); falling back to mock price.", exc)
            return self._next_mock_price()

    def fetch_klines_indicators(self, interval: str = "1h", limit: int = 60) -> tuple[float, float, float, float]:
        """Fetches 1h klines from Binance Testnet and computes (EMA20, EMA50, RSI14, ATR14)."""
        resp = requests.get(
            f"{self.base_url}/v3/klines",
            params={"symbol": self.symbol, "interval": interval, "limit": limit},
            timeout=10,
        )
        resp.raise_for_status()
        klines = resp.json()
        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]
        return (
            compute_ema(closes, 20),
            compute_ema(closes, 50),
            compute_rsi(closes, 14),
            compute_atr(highs, lows, closes, 14),
        )

    def fetch_snapshot(self) -> MarketSnapshot:
        """Fetches 24h ticker stats + 1h Technical Indicators + RSS news headlines."""
        if self.dry_run:
            return self._mock_snapshot()

        try:
            resp = requests.get(
                f"{self.base_url}/v3/ticker/24hr",
                params={"symbol": self.symbol},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            price = float(data["lastPrice"])
            high_24h = float(data["highPrice"])
            low_24h = float(data["lowPrice"])
            change_pct = float(data["priceChangePercent"])
            volume_24h = float(data["volume"])
            volatility_pct = ((high_24h - low_24h) / price * 100.0) if price > 0 else 0.0

            try:
                ema_20, ema_50, rsi_14, atr_14 = self.fetch_klines_indicators(interval="1h", limit=60)
            except Exception as kline_exc:
                logger.warning("Klines fetch failed (%s); estimating indicators from 24h stats.", kline_exc)
                ema_20 = round(price * 0.998, 2)
                ema_50 = round(price * 0.995, 2)
                rsi_14 = 50.0
                atr_14 = round((high_24h - low_24h) / 4.0, 2)

            news = self.fetch_news()
            return MarketSnapshot(
                symbol=self.symbol,
                price_usdt=round(price, 2),
                price_change_24h_pct=round(change_pct, 2),
                high_24h=round(high_24h, 2),
                low_24h=round(low_24h, 2),
                volume_24h=round(volume_24h, 2),
                volatility_pct=round(volatility_pct, 2),
                fetched_at=datetime.now(timezone.utc),
                ema_20=ema_20,
                ema_50=ema_50,
                rsi_14=rsi_14,
                atr_14=atr_14,
                is_mock=False,
                news=news,
            )
        except Exception as exc:
            logger.warning("Binance Testnet 24hr fetch failed (%s); using mock snapshot.", exc)
            return self._mock_snapshot()

    def fetch_news(self, max_items: int = 8) -> list[NewsItem]:
        """Fetches latest crypto headlines from free RSS feeds."""
        if self.dry_run:
            return self._mock_news()

        items: list[NewsItem] = []
        for source_name, url in RSS_FEEDS:
            try:
                parsed = feedparser.parse(url)
                for entry in parsed.entries[: max_items // len(RSS_FEEDS) + 2]:
                    items.append(
                        NewsItem(
                            title=getattr(entry, "title", "").strip(),
                            source=source_name,
                            published=getattr(entry, "published", ""),
                            link=getattr(entry, "link", ""),
                        )
                    )
            except Exception as exc:
                logger.warning("RSS feed %s failed: %s", source_name, exc)

        return items[:max_items] if items else self._mock_news()

    def _next_mock_price(self) -> float:
        delta_pct = random.uniform(-0.012, 0.012)
        self._mock_price = max(1000.0, round(self._mock_price * (1.0 + delta_pct), 2))
        return self._mock_price

    def _mock_snapshot(self) -> MarketSnapshot:
        price = self._next_mock_price()
        change_pct = round(random.uniform(-4.5, 4.5), 2)
        high_24h = round(price * random.uniform(1.01, 1.045), 2)
        low_24h = round(price * random.uniform(0.955, 0.99), 2)
        volatility_pct = round((high_24h - low_24h) / price * 100.0, 2)
        return MarketSnapshot(
            symbol=self.symbol,
            price_usdt=price,
            price_change_24h_pct=change_pct,
            high_24h=high_24h,
            low_24h=low_24h,
            volume_24h=round(random.uniform(1200.0, 4500.0), 2),
            volatility_pct=volatility_pct,
            fetched_at=datetime.now(timezone.utc),
            ema_20=round(price * random.uniform(0.992, 1.008), 2),
            ema_50=round(price * random.uniform(0.985, 1.015), 2),
            rsi_14=round(random.uniform(35.0, 68.0), 2),
            atr_14=round(price * random.uniform(0.008, 0.022), 2),
            is_mock=True,
            news=self._mock_news(),
        )

    @staticmethod
    def _mock_news() -> list[NewsItem]:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return [
            NewsItem(
                title="Bitcoin consolidates near key support as traders await macro data",
                source="MockRSS-CoinDesk",
                published=now_str,
            ),
            NewsItem(
                title="Institutional BTC ETF inflows remain steady despite intraday swings",
                source="MockRSS-GoogleNews",
                published=now_str,
            ),
            NewsItem(
                title="Crypto market volatility cools ahead of weekend liquidity session",
                source="MockRSS-CoinDesk",
                published=now_str,
            ),
        ]
