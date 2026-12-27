from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

MarketRegime = Literal["UPTREND", "DOWNTREND", "SIDEWAYS", "HIGH_VOLATILITY"]
TradeAction = Literal["BUY", "SELL", "HOLD"]
StrategyStatus = Literal["TESTING", "VERIFIED_SKILL", "SUSPENDED", "ARCHIVED"]
TradeStatus = Literal["OPEN", "CLOSED"]


@dataclass
class NewsItem:
    title: str
    source: str
    published: str
    link: str = ""


@dataclass
class MarketSnapshot:
    symbol: str
    price_usdt: float
    price_change_24h_pct: float
    high_24h: float
    low_24h: float
    volume_24h: float
    volatility_pct: float
    fetched_at: datetime
    ema_20: float = 0.0
    ema_50: float = 0.0
    rsi_14: float = 50.0
    atr_14: float = 0.0
    is_mock: bool = False
    news: list[NewsItem] = field(default_factory=list)

    def to_context_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "price_usdt": self.price_usdt,
            "price_change_24h_pct": self.price_change_24h_pct,
            "high_24h": self.high_24h,
            "low_24h": self.low_24h,
            "volume_24h": self.volume_24h,
            "volatility_pct": self.volatility_pct,
            "ema_20": self.ema_20,
            "ema_50": self.ema_50,
            "rsi_14": self.rsi_14,
            "atr_14": self.atr_14,
            "fetched_at": self.fetched_at.isoformat(),
            "is_mock": self.is_mock,
        }

    def news_summary_text(self, limit: int = 5) -> str:
        if not self.news:
            return "No recent news available."
        return "\n".join(f"- [{n.source}] {n.title}" for n in self.news[:limit])


@dataclass
class TradeDecision:
    action: TradeAction
    amount_thb: float
    stop_loss_pct: float
    take_profit_pct: float
    market_regime: MarketRegime
    reason: str
    is_mock: bool = False
    market_mood: str = ""
    technique_used: str = "ดูแนวโน้ม EMA 20/50 + RSI + ATR + ข่าว RSS"
    reasoning_human: str = ""


@dataclass
class Agent:
    id: int
    name: str
    generation: int
    parent_id: int | None
    balance_thb: float
    status: str


@dataclass
class Strategy:
    id: int
    name: str
    market_regime: MarketRegime
    json_rules: dict[str, Any]
    wins: int
    losses: int
    consecutive_losses: int
    net_pnl: float
    status: StrategyStatus
    cooldown_until: datetime | None = None


@dataclass
class Trade:
    id: int
    agent_id: int
    strategy_id: int | None
    symbol: str
    side: Literal["BUY", "SELL"]
    entry_price: float
    exit_price: float | None
    amount_thb: float
    fee_thb: float
    pnl_thb: float | None
    stop_loss_pct: float
    take_profit_pct: float
    status: TradeStatus
    opened_at: datetime
    closed_at: datetime | None = None


@dataclass
class FailureLesson:
    id: int
    strategy_id: int | None
    market_context: dict[str, Any]
    news_snapshot: str
    reason_failed: str
    created_at: datetime
