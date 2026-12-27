import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    binance_api_key: str
    binance_secret_key: str
    binance_base_url: str
    gemini_api_key: str
    gemini_model: str
    line_channel_access_token: str
    line_user_id: str
    initial_capital_thb: float
    thb_per_usdt: float
    symbol: str
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str
    qdrant_host: str
    qdrant_port: int
    qdrant_collection: str
    database_url: str
    runner_mode: str
    dry_run: bool
    cooldown_hours: int
    max_ai_calls_per_day: int
    min_price_change_pct_to_call_ai: float
    slippage_pct: float
    use_sqlite: bool
    sqlite_path: str

    @property
    def postgres_dsn(self) -> str:
        return (
            f"host={self.postgres_host} port={self.postgres_port} "
            f"dbname={self.postgres_db} user={self.postgres_user} "
            f"password={self.postgres_password}"
        )


def load_settings(
    force_dry_run: bool | None = None,
    force_sqlite: bool = False,
) -> Settings:
    dry_run_env = os.getenv("DRY_RUN", "true").strip().lower() in ("1", "true", "yes")
    cooldown_hours = max(1, min(4, int(os.getenv("COOLDOWN_HOURS", "2"))))

    return Settings(
        binance_api_key=os.getenv("BINANCE_API_KEY", "").strip(),
        binance_secret_key=os.getenv("BINANCE_SECRET_KEY", "").strip(),
        binance_base_url=os.getenv("BINANCE_BASE_URL", "https://testnet.binance.vision/api").rstrip("/"),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        line_channel_access_token=os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip(),
        line_user_id=os.getenv("LINE_USER_ID", "").strip(),
        initial_capital_thb=float(os.getenv("INITIAL_CAPITAL_THB", "1000")),
        thb_per_usdt=float(os.getenv("THB_PER_USDT", "34.50")),
        symbol=os.getenv("SYMBOL", "BTCUSDT").strip().upper(),
        postgres_host=os.getenv("POSTGRES_HOST", "localhost").strip(),
        postgres_port=int(os.getenv("POSTGRES_PORT", "5432")),
        postgres_db=os.getenv("POSTGRES_DB", "ai_trading").strip(),
        postgres_user=os.getenv("POSTGRES_USER", "trader").strip(),
        postgres_password=os.getenv("POSTGRES_PASSWORD", "trader_secret").strip(),
        qdrant_host=os.getenv("QDRANT_HOST", "localhost").strip(),
        qdrant_port=int(os.getenv("QDRANT_PORT", "6333")),
        qdrant_collection=os.getenv("QDRANT_COLLECTION", "verified_skills").strip(),
        database_url=os.getenv("DATABASE_URL", "").strip(),
        runner_mode=os.getenv("RUNNER_MODE", "local").strip().lower(),
        dry_run=dry_run_env if force_dry_run is None else force_dry_run,
        cooldown_hours=cooldown_hours,
        max_ai_calls_per_day=int(os.getenv("MAX_AI_CALLS_PER_DAY", "10")),
        min_price_change_pct_to_call_ai=float(os.getenv("MIN_PRICE_CHANGE_PCT_TO_CALL_AI", "0.5")),
        slippage_pct=float(os.getenv("SLIPPAGE_PCT", "0.05")),
        use_sqlite=force_sqlite or os.getenv("USE_SQLITE", "false").strip().lower() in ("1", "true", "yes"),
        sqlite_path=os.getenv("SQLITE_PATH", "dry_run_trading.db").strip(),
    )
