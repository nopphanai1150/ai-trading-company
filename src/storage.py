from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Protocol

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from src.models import Agent, FailureLesson, MarketRegime, Strategy, StrategyStatus, Trade

logger = logging.getLogger(__name__)


def _parse_dt(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(val).replace("Z", "+00:00"))


class StorageBackend(Protocol):
    def get_active_agent(self) -> Agent: ...
    def update_agent_balance(self, agent_id: int, new_balance_thb: float) -> None: ...
    def get_strategy_for_regime(self, regime: MarketRegime) -> Strategy | None: ...
    def get_strategy(self, strategy_id: int) -> Strategy | None: ...
    def create_strategy(self, name: str, market_regime: MarketRegime, json_rules: dict[str, Any], status: StrategyStatus = "TESTING") -> Strategy: ...
    def update_strategy_stats(self, strategy_id: int, wins: int, losses: int, consecutive_losses: int, net_pnl: float, status: StrategyStatus, cooldown_until: datetime | None) -> None: ...
    def update_strategy_rules(self, strategy_id: int, json_rules: dict[str, Any]) -> None: ...
    def archive_weekly_strategies(self, exclude_id: int) -> int: ...
    def list_active_week_strategies(self) -> list[Strategy]: ...
    def create_trade(self, agent_id: int, strategy_id: int | None, symbol: str, side: str, entry_price: float, amount_thb: float, fee_thb: float, stop_loss_pct: float, take_profit_pct: float) -> Trade: ...
    def get_open_trades(self) -> list[Trade]: ...
    def close_trade(self, trade_id: int, exit_price: float, fee_thb: float, pnl_thb: float) -> Trade: ...
    def update_trade_stop_loss(self, trade_id: int, stop_loss_pct: float) -> None: ...
    def get_monthly_realized_pnl(self, year: int, month: int) -> float: ...
    def get_today_trades_summary(self) -> dict[str, Any]: ...
    def add_failure_lesson(self, strategy_id: int | None, market_context: dict[str, Any], news_snapshot: str, reason_failed: str) -> FailureLesson: ...
    def get_recent_failure_reasons(self, limit: int = 5) -> list[str]: ...
    def add_decision_log(self, action: str, market_mood: str, technique_used: str, reasoning_human: str, pnl_thb: float | None = None, skip_reason: str | None = None) -> None: ...
    def get_active_runner(self) -> str: ...
    def get_active_runner_info(self) -> tuple[str, datetime | None]: ...
    def set_active_runner(self, mode: str) -> None: ...
    def get_schedule_settings(self) -> tuple[float, datetime | None]: ...
    def set_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None: ...
    def update_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None: ...
    def add_manual_action_log(
        self,
        action_type: str,
        symbol: str | None = None,
        price: float | None = None,
        amount_thb: float | None = None,
        stop_loss_price: float | None = None,
        old_interval_hours: float | None = None,
        new_interval_hours: float | None = None,
        reason: str | None = None,
        reason_status: str = "PENDING",
    ) -> int: ...
    def update_manual_action_reason(self, log_id: int, reason: str) -> None: ...
    def get_pending_manual_actions(self) -> list[dict[str, Any]]: ...
    def get_manual_actions_since(self, since: datetime) -> list[dict[str, Any]]: ...
    def get_trades_since(self, since: datetime) -> list[dict[str, Any]]: ...
    def get_decision_logs_since(self, since: datetime) -> list[dict[str, Any]]: ...
    def save_weekly_review(
        self,
        week_start: datetime,
        week_end: datetime,
        summary_text: str,
        balance_findings: str,
        total_manual_actions: int,
        excluded_test_count: int,
    ) -> int: ...
    def get_weekly_reviews(self, limit: int = 10) -> list[dict[str, Any]]: ...
    def create_scheduler_log(self, job_name: str, status: str = "RUNNING", message: str | None = None, error_detail: str | None = None) -> int: ...
    def finish_scheduler_log(self, log_id: int, status: str, message: str | None = None, error_detail: str | None = None) -> None: ...
    def get_scheduler_logs(self, limit: int = 20) -> list[dict[str, Any]]: ...
    def cleanup_old_hold_logs(self, days: int = 60) -> int: ...


class _Pg8000CursorWrapper:
    def __init__(self, cur: Any) -> None:
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount or 0)

    def execute(self, sql: str, params: tuple | list | None = None) -> None:
        if params is None:
            self._cur.execute(sql)
        else:
            self._cur.execute(sql, tuple(params))

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        if row is None or not self._cur.description:
            return None
        cols = [d[0] for d in self._cur.description]
        return dict(zip(cols, row))

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cur.fetchall()
        if not rows or not self._cur.description:
            return []
        cols = [d[0] for d in self._cur.description]
        return [dict(zip(cols, r)) for r in rows]

    def __enter__(self) -> _Pg8000CursorWrapper:
        return self

    def __exit__(self, *args: Any) -> None:
        self._cur.close()


class _Pg8000ConnWrapper:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def cursor(self) -> _Pg8000CursorWrapper:
        return _Pg8000CursorWrapper(self._conn.cursor())

    def commit(self) -> None:
        self._conn.commit()

    def __enter__(self) -> _Pg8000ConnWrapper:
        return self

    def __exit__(self, exc_type: Any, *args: Any) -> None:
        if exc_type is not None:
            self._conn.rollback()
        self._conn.close()


def _connect_pg8000(dsn: str) -> _Pg8000ConnWrapper:
    import ssl
    import urllib.parse
    import pg8000.dbapi

    if dsn.startswith(("postgres://", "postgresql://")):
        u = urllib.parse.urlparse(dsn)
        host = u.hostname or "localhost"
        port = u.port or 5432
        database = u.path.lstrip("/") or "postgres"
        user = urllib.parse.unquote(u.username or "postgres")
        password = urllib.parse.unquote(u.password or "")
    else:
        kv = dict(part.split("=", 1) for part in dsn.split() if "=" in part)
        host = kv.get("host", "localhost")
        port = int(kv.get("port", "5432"))
        database = kv.get("dbname", "postgres")
        user = kv.get("user", "postgres")
        password = kv.get("password", "")

    ssl_ctx = None
    if host not in ("localhost", "127.0.0.1"):
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

    raw = pg8000.dbapi.connect(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        ssl_context=ssl_ctx,
        timeout=10,
    )
    return _Pg8000ConnWrapper(raw)


class PostgresStorage:
    """PostgreSQL / Supabase repository with automatic schema initialization."""

    def __init__(self, dsn: str, initial_capital_thb: float = 1000.0) -> None:
        self._psycopg = None
        self._dict_row = None
        try:
            import psycopg
            from psycopg.rows import dict_row

            self._psycopg = psycopg
            self._dict_row = dict_row
        except ImportError:
            logger.info("psycopg native binary unavailable; using pure-Python pg8000 driver.")

        self.dsn = dsn
        self._init_schema(initial_capital_thb)

    def _conn(self):
        if self._psycopg is not None:
            return self._psycopg.connect(self.dsn, row_factory=self._dict_row)
        return _connect_pg8000(self.dsn)

    def _init_schema(self, initial_capital_thb: float) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS agents (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    generation INT NOT NULL DEFAULT 0,
                    parent_id INT REFERENCES agents(id) ON DELETE SET NULL,
                    balance_thb NUMERIC(14, 2) NOT NULL DEFAULT {initial_capital_thb:.2f},
                    status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS strategies (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(150) NOT NULL,
                    market_regime VARCHAR(32) NOT NULL,
                    json_rules JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    wins INT NOT NULL DEFAULT 0,
                    losses INT NOT NULL DEFAULT 0,
                    consecutive_losses INT NOT NULL DEFAULT 0,
                    net_pnl NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
                    status VARCHAR(32) NOT NULL DEFAULT 'TESTING',
                    cooldown_until TIMESTAMP WITH TIME ZONE,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS trades (
                    id SERIAL PRIMARY KEY,
                    agent_id INT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
                    strategy_id INT REFERENCES strategies(id) ON DELETE SET NULL,
                    symbol VARCHAR(20) NOT NULL DEFAULT 'BTCUSDT',
                    side VARCHAR(10) NOT NULL,
                    entry_price NUMERIC(18, 8) NOT NULL,
                    exit_price NUMERIC(18, 8),
                    amount_thb NUMERIC(14, 2) NOT NULL,
                    fee_thb NUMERIC(14, 4) NOT NULL DEFAULT 0.0000,
                    pnl_thb NUMERIC(14, 2),
                    stop_loss_pct NUMERIC(6, 3) NOT NULL DEFAULT 2.000,
                    take_profit_pct NUMERIC(6, 3) NOT NULL DEFAULT 4.000,
                    status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
                    opened_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
                    closed_at TIMESTAMP WITH TIME ZONE
                );
                CREATE TABLE IF NOT EXISTS failure_lessons (
                    id SERIAL PRIMARY KEY,
                    strategy_id INT REFERENCES strategies(id) ON DELETE CASCADE,
                    market_context JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    news_snapshot TEXT NOT NULL DEFAULT '',
                    reason_failed TEXT NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS decision_logs (
                    id SERIAL PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    action VARCHAR(64) NOT NULL,
                    market_mood TEXT NOT NULL DEFAULT '',
                    technique_used TEXT NOT NULL DEFAULT '',
                    reasoning_human TEXT NOT NULL DEFAULT '',
                    pnl_thb NUMERIC(14, 2),
                    skip_reason TEXT,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key VARCHAR(64) PRIMARY KEY,
                    value TEXT NOT NULL,
                    next_run_interval_hours NUMERIC NOT NULL DEFAULT 4,
                    next_run_at TIMESTAMP WITH TIME ZONE,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS manual_action_logs (
                    id SERIAL PRIMARY KEY,
                    action_type TEXT NOT NULL,
                    symbol TEXT,
                    price NUMERIC(18, 8),
                    amount_thb NUMERIC(14, 2),
                    stop_loss_price NUMERIC(18, 8),
                    old_interval_hours NUMERIC(8, 2),
                    new_interval_hours NUMERIC(8, 2),
                    reason TEXT,
                    reason_status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS weekly_reviews (
                    id SERIAL PRIMARY KEY,
                    week_start TIMESTAMP WITH TIME ZONE NOT NULL,
                    week_end TIMESTAMP WITH TIME ZONE NOT NULL,
                    summary_text TEXT NOT NULL,
                    balance_findings TEXT NOT NULL DEFAULT '',
                    total_manual_actions INT NOT NULL DEFAULT 0,
                    excluded_test_count INT NOT NULL DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS scheduler_logs (
                    id SERIAL PRIMARY KEY,
                    job_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    finished_at TIMESTAMP WITH TIME ZONE,
                    message TEXT,
                    error_detail TEXT
                );
                ALTER TABLE decision_logs ADD COLUMN IF NOT EXISTS skip_reason TEXT;
                ALTER TABLE bot_settings ADD COLUMN IF NOT EXISTS next_run_interval_hours NUMERIC NOT NULL DEFAULT 4;
                ALTER TABLE bot_settings ADD COLUMN IF NOT EXISTS next_run_at TIMESTAMP WITH TIME ZONE;
                """
            )
            cur.execute("SELECT COUNT(*) AS cnt FROM agents")
            if cur.fetchone()["cnt"] == 0:
                cur.execute(
                    "INSERT INTO agents (name, generation, parent_id, balance_thb, status) VALUES (%s, %s, %s, %s, %s)",
                    ("Gen-0 Survivor", 0, None, initial_capital_thb, "ACTIVE"),
                )
            cur.execute("SELECT COUNT(*) AS cnt FROM strategies")
            if cur.fetchone()["cnt"] == 0:
                cur.execute(
                    "INSERT INTO strategies (name, market_regime, json_rules, status) VALUES (%s, %s, %s::jsonb, %s)",
                    (
                        "Gen-0 Conservative Momentum",
                        "SIDEWAYS",
                        json.dumps({"max_position_pct": 0.25, "default_sl_pct": 1.5, "default_tp_pct": 3.0}),
                        "TESTING",
                    ),
                )
            cur.execute(
                """
                INSERT INTO bot_settings (key, value)
                VALUES ('active_runner', 'server')
                ON CONFLICT (key) DO NOTHING
                """
            )
            conn.commit()

    def get_active_agent(self) -> Agent:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM agents WHERE status = 'ACTIVE' ORDER BY id ASC LIMIT 1")
            row = cur.fetchone()
            if not row:
                raise RuntimeError("No ACTIVE agent found in database. Run init.sql first.")
            return Agent(
                id=row["id"],
                name=row["name"],
                generation=row["generation"],
                parent_id=row["parent_id"],
                balance_thb=float(row["balance_thb"]),
                status=row["status"],
            )

    def update_agent_balance(self, agent_id: int, new_balance_thb: float) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE agents SET balance_thb = %s, updated_at = NOW() WHERE id = %s",
                (round(new_balance_thb, 2), agent_id),
            )
            conn.commit()

    def get_strategy_for_regime(self, regime: MarketRegime) -> Strategy | None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM strategies
                WHERE status IN ('VERIFIED_SKILL', 'TESTING', 'SUSPENDED')
                ORDER BY
                    CASE WHEN market_regime = %s THEN 0 ELSE 1 END,
                    CASE status WHEN 'VERIFIED_SKILL' THEN 0 WHEN 'TESTING' THEN 1 ELSE 2 END,
                    net_pnl DESC, id ASC
                LIMIT 1
                """,
                (regime,),
            )
            row = cur.fetchone()
            return self._row_to_strategy(row) if row else None

    def get_strategy(self, strategy_id: int) -> Strategy | None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM strategies WHERE id = %s", (strategy_id,))
            row = cur.fetchone()
            return self._row_to_strategy(row) if row else None

    def create_strategy(
        self,
        name: str,
        market_regime: MarketRegime,
        json_rules: dict[str, Any],
        status: StrategyStatus = "TESTING",
    ) -> Strategy:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO strategies (name, market_regime, json_rules, status)
                VALUES (%s, %s, %s::jsonb, %s)
                RETURNING *
                """,
                (name, market_regime, json.dumps(json_rules), status),
            )
            row = cur.fetchone()
            conn.commit()
            return self._row_to_strategy(row)

    def update_strategy_stats(
        self,
        strategy_id: int,
        wins: int,
        losses: int,
        consecutive_losses: int,
        net_pnl: float,
        status: StrategyStatus,
        cooldown_until: datetime | None,
    ) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE strategies
                SET wins = %s, losses = %s, consecutive_losses = %s,
                    net_pnl = %s, status = %s, cooldown_until = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (wins, losses, consecutive_losses, round(net_pnl, 2), status, cooldown_until, strategy_id),
            )
            conn.commit()

    def update_strategy_rules(self, strategy_id: int, json_rules: dict[str, Any]) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE strategies SET json_rules = %s::jsonb, updated_at = NOW() WHERE id = %s",
                (json.dumps(json_rules), strategy_id),
            )
            conn.commit()

    def archive_weekly_strategies(self, exclude_id: int) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE strategies
                SET status = 'ARCHIVED', updated_at = NOW()
                WHERE id <> %s AND status IN ('TESTING', 'VERIFIED_SKILL', 'SUSPENDED')
                """,
                (exclude_id,),
            )
            count = cur.rowcount
            conn.commit()
            return count

    def list_active_week_strategies(self) -> list[Strategy]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM strategies
                WHERE status IN ('TESTING', 'VERIFIED_SKILL')
                ORDER BY net_pnl DESC, wins DESC
                """
            )
            return [self._row_to_strategy(r) for r in cur.fetchall()]

    def create_trade(
        self,
        agent_id: int,
        strategy_id: int | None,
        symbol: str,
        side: str,
        entry_price: float,
        amount_thb: float,
        fee_thb: float,
        stop_loss_pct: float,
        take_profit_pct: float,
    ) -> Trade:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO trades (agent_id, strategy_id, symbol, side, entry_price, amount_thb, fee_thb, stop_loss_pct, take_profit_pct, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'OPEN')
                RETURNING *
                """,
                (agent_id, strategy_id, symbol, side, entry_price, round(amount_thb, 2), round(fee_thb, 4), stop_loss_pct, take_profit_pct),
            )
            row = cur.fetchone()
            conn.commit()
            return self._row_to_trade(row)

    def get_open_trades(self) -> list[Trade]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY opened_at ASC")
            return [self._row_to_trade(r) for r in cur.fetchall()]

    def close_trade(self, trade_id: int, exit_price: float, fee_thb: float, pnl_thb: float) -> Trade:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE trades
                SET exit_price = %s, fee_thb = fee_thb + %s, pnl_thb = %s, status = 'CLOSED', closed_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (exit_price, round(fee_thb, 4), round(pnl_thb, 2), trade_id),
            )
            row = cur.fetchone()
            conn.commit()
            return self._row_to_trade(row)

    def update_trade_stop_loss(self, trade_id: int, stop_loss_pct: float) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE trades SET stop_loss_pct = %s WHERE id = %s AND status = 'OPEN'",
                (round(stop_loss_pct, 3), trade_id),
            )
            conn.commit()

    def get_monthly_realized_pnl(self, year: int, month: int) -> float:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(SUM(pnl_thb), 0) AS total_pnl
                FROM trades
                WHERE status = 'CLOSED'
                  AND EXTRACT(YEAR FROM closed_at) = %s
                  AND EXTRACT(MONTH FROM closed_at) = %s
                """,
                (year, month),
            )
            row = cur.fetchone()
            return float(row["total_pnl"]) if row else 0.0

    def get_today_trades_summary(self) -> dict[str, Any]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE opened_at::date = CURRENT_DATE) AS opened_today,
                    COUNT(*) FILTER (WHERE closed_at::date = CURRENT_DATE) AS closed_today,
                    COALESCE(SUM(pnl_thb) FILTER (WHERE closed_at::date = CURRENT_DATE), 0) AS pnl_today,
                    COUNT(*) FILTER (WHERE status = 'OPEN') AS open_positions
                FROM trades
                """
            )
            row = cur.fetchone()
            return {
                "opened_today": int(row["opened_today"]),
                "closed_today": int(row["closed_today"]),
                "pnl_today": float(row["pnl_today"]),
                "open_positions": int(row["open_positions"]),
            }

    def add_failure_lesson(
        self,
        strategy_id: int | None,
        market_context: dict[str, Any],
        news_snapshot: str,
        reason_failed: str,
    ) -> FailureLesson:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO failure_lessons (strategy_id, market_context, news_snapshot, reason_failed)
                VALUES (%s, %s::jsonb, %s, %s)
                RETURNING *
                """,
                (strategy_id, json.dumps(market_context), news_snapshot, reason_failed),
            )
            row = cur.fetchone()
            conn.commit()
            return FailureLesson(
                id=row["id"],
                strategy_id=row["strategy_id"],
                market_context=row["market_context"] if isinstance(row["market_context"], dict) else json.loads(row["market_context"]),
                news_snapshot=row["news_snapshot"],
                reason_failed=row["reason_failed"],
                created_at=_parse_dt(row["created_at"]) or datetime.now(timezone.utc),
            )

    def get_recent_failure_reasons(self, limit: int = 5) -> list[str]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT reason_failed FROM failure_lessons ORDER BY created_at DESC LIMIT %s", (limit,))
            return [r["reason_failed"] for r in cur.fetchall()]

    def add_decision_log(
        self,
        action: str,
        market_mood: str,
        technique_used: str,
        reasoning_human: str,
        pnl_thb: float | None = None,
        skip_reason: str | None = None,
    ) -> None:
        from datetime import timedelta
        bkk_now = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S +07")
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO decision_logs (timestamp, action, market_mood, technique_used, reasoning_human, pnl_thb, skip_reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    bkk_now,
                    action,
                    market_mood,
                    technique_used,
                    reasoning_human,
                    round(pnl_thb, 2) if pnl_thb is not None else None,
                    skip_reason,
                ),
            )
            conn.commit()

    def get_active_runner(self) -> str:
        mode, _ = self.get_active_runner_info()
        return mode

    def get_active_runner_info(self) -> tuple[str, datetime | None]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT value, updated_at FROM bot_settings WHERE key = 'active_runner'")
            row = cur.fetchone()
            if not row:
                return "server", None
            val = str(row["value"]).strip().lower()
            return (val if val in ("local", "server") else "server"), _parse_dt(row["updated_at"])

    def set_active_runner(self, mode: str) -> None:
        clean = mode.strip().lower()
        if clean not in ("local", "server"):
            raise ValueError("active_runner must be 'local' or 'server'")
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bot_settings (key, value, updated_at)
                VALUES ('active_runner', %s, NOW())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                """,
                (clean,),
            )
            conn.commit()

    def get_schedule_settings(self) -> tuple[float, datetime | None]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT next_run_interval_hours, next_run_at FROM bot_settings WHERE key = 'active_runner'"
            )
            row = cur.fetchone()
            if not row:
                return 4.0, None
            interval = float(row["next_run_interval_hours"]) if row.get("next_run_interval_hours") is not None else 4.0
            return interval, _parse_dt(row.get("next_run_at"))

    def set_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bot_settings (key, value, next_run_interval_hours, next_run_at, updated_at)
                VALUES ('active_runner', 'server', %s, %s, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    next_run_interval_hours = EXCLUDED.next_run_interval_hours,
                    next_run_at = EXCLUDED.next_run_at,
                    updated_at = NOW()
                """,
                (round(float(interval_hours), 4), next_run_at),
            )
            conn.commit()

    def update_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None:
        self.set_schedule_settings(interval_hours=interval_hours, next_run_at=next_run_at)

    def add_manual_action_log(
        self,
        action_type: str,
        symbol: str | None = None,
        price: float | None = None,
        amount_thb: float | None = None,
        stop_loss_price: float | None = None,
        old_interval_hours: float | None = None,
        new_interval_hours: float | None = None,
        reason: str | None = None,
        reason_status: str = "PENDING",
    ) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO manual_action_logs (
                    action_type, symbol, price, amount_thb, stop_loss_price,
                    old_interval_hours, new_interval_hours, reason, reason_status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    action_type,
                    symbol,
                    price,
                    round(amount_thb, 2) if amount_thb is not None else None,
                    stop_loss_price,
                    old_interval_hours,
                    new_interval_hours,
                    reason,
                    reason_status,
                ),
            )
            row = cur.fetchone()
            conn.commit()
            return int(row["id"])

    def update_manual_action_reason(self, log_id: int, reason: str) -> None:
        clean = reason.strip()
        if not clean:
            raise ValueError("Reason cannot be empty.")
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE manual_action_logs SET reason = %s, reason_status = 'COMPLETED' WHERE id = %s",
                (clean, log_id),
            )
            conn.commit()

    def get_pending_manual_actions(self) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM manual_action_logs
                WHERE reason IS NULL OR reason_status = 'PENDING'
                ORDER BY created_at DESC, id DESC
                """
            )
            return list(cur.fetchall())

    def get_manual_actions_since(self, since: datetime) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM manual_action_logs WHERE created_at >= %s ORDER BY created_at DESC, id DESC",
                (since,),
            )
            return list(cur.fetchall())

    def get_trades_since(self, since: datetime) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM trades WHERE opened_at >= %s ORDER BY opened_at DESC, id DESC",
                (since,),
            )
            return list(cur.fetchall())

    def get_decision_logs_since(self, since: datetime) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM decision_logs WHERE created_at >= %s ORDER BY created_at DESC, id DESC",
                (since,),
            )
            return list(cur.fetchall())

    def save_weekly_review(
        self,
        week_start: datetime,
        week_end: datetime,
        summary_text: str,
        balance_findings: str,
        total_manual_actions: int,
        excluded_test_count: int,
    ) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO weekly_reviews (
                    week_start, week_end, summary_text, balance_findings,
                    total_manual_actions, excluded_test_count
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (week_start, week_end, summary_text, balance_findings, total_manual_actions, excluded_test_count),
            )
            row = cur.fetchone()
            conn.commit()
            return int(row["id"])

    def get_weekly_reviews(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM weekly_reviews ORDER BY created_at DESC, id DESC LIMIT %s", (limit,))
            return list(cur.fetchall())

    def create_scheduler_log(
        self,
        job_name: str,
        status: str = "RUNNING",
        message: str | None = None,
        error_detail: str | None = None,
    ) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO scheduler_logs (job_name, status, started_at, message, error_detail)
                VALUES (%s, %s, NOW(), %s, %s)
                RETURNING id
                """,
                (job_name, status, message, error_detail),
            )
            row = cur.fetchone()
            conn.commit()
            return int(row["id"])

    def finish_scheduler_log(
        self,
        log_id: int,
        status: str,
        message: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE scheduler_logs
                SET status = %s, finished_at = NOW(), message = %s, error_detail = %s
                WHERE id = %s
                """,
                (status, message, error_detail, log_id),
            )
            conn.commit()

    def get_scheduler_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM scheduler_logs ORDER BY started_at DESC, id DESC LIMIT %s", (limit,))
            return list(cur.fetchall())

    def cleanup_old_hold_logs(self, days: int = 60) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM decision_logs
                WHERE POSITION('HOLD' IN action) > 0
                  AND created_at < NOW() - (%s * INTERVAL '1 day')
                """,
                (days,),
            )
            deleted = cur.rowcount
            conn.commit()
            return int(deleted or 0)

    @staticmethod
    def _row_to_strategy(row: dict[str, Any]) -> Strategy:
        rules = row["json_rules"]
        if isinstance(rules, str):
            rules = json.loads(rules)
        return Strategy(
            id=row["id"],
            name=row["name"],
            market_regime=row["market_regime"],
            json_rules=rules or {},
            wins=row["wins"],
            losses=row["losses"],
            consecutive_losses=row["consecutive_losses"],
            net_pnl=float(row["net_pnl"]),
            status=row["status"],
            cooldown_until=_parse_dt(row.get("cooldown_until")),
        )

    @staticmethod
    def _row_to_trade(row: dict[str, Any]) -> Trade:
        return Trade(
            id=row["id"],
            agent_id=row["agent_id"],
            strategy_id=row["strategy_id"],
            symbol=row["symbol"],
            side=row["side"],
            entry_price=float(row["entry_price"]),
            exit_price=float(row["exit_price"]) if row["exit_price"] is not None else None,
            amount_thb=float(row["amount_thb"]),
            fee_thb=float(row["fee_thb"]),
            pnl_thb=float(row["pnl_thb"]) if row["pnl_thb"] is not None else None,
            stop_loss_pct=float(row["stop_loss_pct"]),
            take_profit_pct=float(row["take_profit_pct"]),
            status=row["status"],
            opened_at=_parse_dt(row["opened_at"]) or datetime.now(timezone.utc),
            closed_at=_parse_dt(row.get("closed_at")),
        )


class SQLiteStorage:
    """Zero-dependency SQLite repository for local Dry-Run / unit testing without Docker."""

    def __init__(self, db_path: str = "dry_run_trading.db", initial_capital_thb: float = 1000.0) -> None:
        self.db_path = db_path
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema(initial_capital_thb)

    def _init_schema(self, initial_capital_thb: float) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS agents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                generation INTEGER NOT NULL DEFAULT 0,
                parent_id INTEGER,
                balance_thb REAL NOT NULL DEFAULT {initial_capital_thb:.2f},
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS strategies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                market_regime TEXT NOT NULL,
                json_rules TEXT NOT NULL DEFAULT '{{}}',
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                consecutive_losses INTEGER NOT NULL DEFAULT 0,
                net_pnl REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'TESTING',
                cooldown_until TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id INTEGER NOT NULL,
                strategy_id INTEGER,
                symbol TEXT NOT NULL DEFAULT 'BTCUSDT',
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL,
                amount_thb REAL NOT NULL,
                fee_thb REAL NOT NULL DEFAULT 0.0,
                pnl_thb REAL,
                stop_loss_pct REAL NOT NULL DEFAULT 2.0,
                take_profit_pct REAL NOT NULL DEFAULT 4.0,
                status TEXT NOT NULL DEFAULT 'OPEN',
                opened_at TEXT NOT NULL,
                closed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS failure_lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id INTEGER,
                market_context TEXT NOT NULL DEFAULT '{{}}',
                news_snapshot TEXT NOT NULL DEFAULT '',
                reason_failed TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS decision_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                action TEXT NOT NULL,
                market_mood TEXT NOT NULL DEFAULT '',
                technique_used TEXT NOT NULL DEFAULT '',
                reasoning_human TEXT NOT NULL DEFAULT '',
                pnl_thb REAL,
                skip_reason TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                next_run_interval_hours REAL NOT NULL DEFAULT 4,
                next_run_at TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manual_action_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                symbol TEXT,
                price REAL,
                amount_thb REAL,
                stop_loss_price REAL,
                old_interval_hours REAL,
                new_interval_hours REAL,
                reason TEXT,
                reason_status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS weekly_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                week_start TEXT NOT NULL,
                week_end TEXT NOT NULL,
                summary_text TEXT NOT NULL,
                balance_findings TEXT NOT NULL DEFAULT '',
                total_manual_actions INTEGER NOT NULL DEFAULT 0,
                excluded_test_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scheduler_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_name TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                message TEXT,
                error_detail TEXT
            );
            """
        )
        # Safe migrations for existing SQLite databases
        dl_cols = {r[1] for r in cur.execute("PRAGMA table_info(decision_logs)").fetchall()}
        if "skip_reason" not in dl_cols:
            cur.execute("ALTER TABLE decision_logs ADD COLUMN skip_reason TEXT")
        bs_cols = {r[1] for r in cur.execute("PRAGMA table_info(bot_settings)").fetchall()}
        if "next_run_interval_hours" not in bs_cols:
            cur.execute("ALTER TABLE bot_settings ADD COLUMN next_run_interval_hours REAL NOT NULL DEFAULT 4")
        if "next_run_at" not in bs_cols:
            cur.execute("ALTER TABLE bot_settings ADD COLUMN next_run_at TEXT")
        now = datetime.now(timezone.utc).isoformat()
        cur.execute(
            "INSERT OR IGNORE INTO bot_settings (key, value, next_run_interval_hours, updated_at) VALUES ('active_runner', 'server', 4, ?)",
            (now,),
        )
        if cur.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO agents (name, generation, parent_id, balance_thb, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("Gen-0 Survivor", 0, None, initial_capital_thb, "ACTIVE", now, now),
            )
        if cur.execute("SELECT COUNT(*) FROM strategies").fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO strategies (name, market_regime, json_rules, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "Gen-0 Conservative Momentum",
                    "SIDEWAYS",
                    json.dumps({"max_position_pct": 0.25, "default_sl_pct": 1.5, "default_tp_pct": 3.0}),
                    "TESTING",
                    now,
                    now,
                ),
            )
        self._conn.commit()


    def get_active_agent(self) -> Agent:
        row = self._conn.execute("SELECT * FROM agents WHERE status = 'ACTIVE' ORDER BY id ASC LIMIT 1").fetchone()
        return Agent(row["id"], row["name"], row["generation"], row["parent_id"], float(row["balance_thb"]), row["status"])

    def update_agent_balance(self, agent_id: int, new_balance_thb: float) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            "UPDATE agents SET balance_thb = ?, updated_at = ? WHERE id = ?",
            (round(new_balance_thb, 2), now, agent_id),
        )
        self._conn.commit()


    def get_strategy_for_regime(self, regime: MarketRegime) -> Strategy | None:
        row = self._conn.execute(
            """
            SELECT * FROM strategies
            WHERE status IN ('VERIFIED_SKILL', 'TESTING', 'SUSPENDED')
            ORDER BY
                CASE WHEN market_regime = ? THEN 0 ELSE 1 END,
                CASE status WHEN 'VERIFIED_SKILL' THEN 0 WHEN 'TESTING' THEN 1 ELSE 2 END,
                net_pnl DESC, id ASC
            LIMIT 1
            """,
            (regime,),
        ).fetchone()
        return self._row_to_strategy(row) if row else None

    def get_strategy(self, strategy_id: int) -> Strategy | None:
        row = self._conn.execute("SELECT * FROM strategies WHERE id = ?", (strategy_id,)).fetchone()
        return self._row_to_strategy(row) if row else None

    def create_strategy(
        self,
        name: str,
        market_regime: MarketRegime,
        json_rules: dict[str, Any],
        status: StrategyStatus = "TESTING",
    ) -> Strategy:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            "INSERT INTO strategies (name, market_regime, json_rules, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (name, market_regime, json.dumps(json_rules), status, now, now),
        )
        self._conn.commit()

        return self.get_strategy(cur.lastrowid)  # type: ignore[return-value]

    def update_strategy_stats(
        self,
        strategy_id: int,
        wins: int,
        losses: int,
        consecutive_losses: int,
        net_pnl: float,
        status: StrategyStatus,
        cooldown_until: datetime | None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        cd_str = cooldown_until.isoformat() if cooldown_until else None
        self._conn.execute(
            """
            UPDATE strategies
            SET wins = ?, losses = ?, consecutive_losses = ?, net_pnl = ?, status = ?, cooldown_until = ?, updated_at = ?
            WHERE id = ?
            """,
            (wins, losses, consecutive_losses, round(net_pnl, 2), status, cd_str, now, strategy_id),
        )
        self._conn.commit()


    def update_strategy_rules(self, strategy_id: int, json_rules: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            "UPDATE strategies SET json_rules = ?, updated_at = ? WHERE id = ?",
            (json.dumps(json_rules), now, strategy_id),
        )
        self._conn.commit()


    def archive_weekly_strategies(self, exclude_id: int) -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            "UPDATE strategies SET status = 'ARCHIVED', updated_at = ? WHERE id <> ? AND status IN ('TESTING', 'VERIFIED_SKILL', 'SUSPENDED')",
            (now, exclude_id),
        )
        self._conn.commit()

        return cur.rowcount

    def list_active_week_strategies(self) -> list[Strategy]:
        rows = self._conn.execute(
            "SELECT * FROM strategies WHERE status IN ('TESTING', 'VERIFIED_SKILL') ORDER BY net_pnl DESC, wins DESC"
        ).fetchall()
        return [self._row_to_strategy(r) for r in rows]

    def create_trade(
        self,
        agent_id: int,
        strategy_id: int | None,
        symbol: str,
        side: str,
        entry_price: float,
        amount_thb: float,
        fee_thb: float,
        stop_loss_pct: float,
        take_profit_pct: float,
    ) -> Trade:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            INSERT INTO trades (agent_id, strategy_id, symbol, side, entry_price, amount_thb, fee_thb, stop_loss_pct, take_profit_pct, status, opened_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
            """,
            (agent_id, strategy_id, symbol, side, entry_price, round(amount_thb, 2), round(fee_thb, 4), stop_loss_pct, take_profit_pct, now),
        )
        self._conn.commit()

        row = self._conn.execute("SELECT * FROM trades WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._row_to_trade(row)

    def get_open_trades(self) -> list[Trade]:
        rows = self._conn.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY opened_at ASC").fetchall()
        return [self._row_to_trade(r) for r in rows]

    def close_trade(self, trade_id: int, exit_price: float, fee_thb: float, pnl_thb: float) -> Trade:
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            UPDATE trades
            SET exit_price = ?, fee_thb = fee_thb + ?, pnl_thb = ?, status = 'CLOSED', closed_at = ?
            WHERE id = ?
            """,
            (exit_price, round(fee_thb, 4), round(pnl_thb, 2), now, trade_id),
        )
        self._conn.commit()

        row = self._conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return self._row_to_trade(row)

    def update_trade_stop_loss(self, trade_id: int, stop_loss_pct: float) -> None:
        self._conn.execute(
            "UPDATE trades SET stop_loss_pct = ? WHERE id = ? AND status = 'OPEN'",
            (round(stop_loss_pct, 3), trade_id),
        )
        self._conn.commit()

    def get_monthly_realized_pnl(self, year: int, month: int) -> float:
        prefix = f"{year:04d}-{month:02d}-"
        row = self._conn.execute(
            "SELECT COALESCE(SUM(pnl_thb), 0) AS total_pnl FROM trades WHERE status = 'CLOSED' AND closed_at LIKE ?",
            (f"{prefix}%",),
        ).fetchone()
        return float(row["total_pnl"]) if row else 0.0

    def get_today_trades_summary(self) -> dict[str, Any]:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        opened = self._conn.execute("SELECT COUNT(*) FROM trades WHERE opened_at LIKE ?", (f"{today_prefix}%",)).fetchone()[0]
        closed = self._conn.execute("SELECT COUNT(*) FROM trades WHERE closed_at LIKE ?", (f"{today_prefix}%",)).fetchone()[0]
        pnl = self._conn.execute("SELECT COALESCE(SUM(pnl_thb), 0) FROM trades WHERE closed_at LIKE ?", (f"{today_prefix}%",)).fetchone()[0]
        open_pos = self._conn.execute("SELECT COUNT(*) FROM trades WHERE status = 'OPEN'").fetchone()[0]
        return {
            "opened_today": int(opened),
            "closed_today": int(closed),
            "pnl_today": float(pnl),
            "open_positions": int(open_pos),
        }

    def add_failure_lesson(
        self,
        strategy_id: int | None,
        market_context: dict[str, Any],
        news_snapshot: str,
        reason_failed: str,
    ) -> FailureLesson:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            "INSERT INTO failure_lessons (strategy_id, market_context, news_snapshot, reason_failed, created_at) VALUES (?, ?, ?, ?, ?)",
            (strategy_id, json.dumps(market_context), news_snapshot, reason_failed, now),
        )
        self._conn.commit()

        return FailureLesson(
            id=cur.lastrowid or 0,
            strategy_id=strategy_id,
            market_context=market_context,
            news_snapshot=news_snapshot,
            reason_failed=reason_failed,
            created_at=_parse_dt(now) or datetime.now(timezone.utc),
        )

    def get_recent_failure_reasons(self, limit: int = 5) -> list[str]:
        rows = self._conn.execute("SELECT reason_failed FROM failure_lessons ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [r["reason_failed"] for r in rows]

    def add_decision_log(
        self,
        action: str,
        market_mood: str,
        technique_used: str,
        reasoning_human: str,
        pnl_thb: float | None = None,
        skip_reason: str | None = None,
    ) -> None:
        from datetime import timedelta
        now_utc = datetime.now(timezone.utc)
        bkk_now = now_utc.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S +07")
        self._conn.execute(
            """
            INSERT INTO decision_logs (timestamp, action, market_mood, technique_used, reasoning_human, pnl_thb, skip_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bkk_now,
                action,
                market_mood,
                technique_used,
                reasoning_human,
                round(pnl_thb, 2) if pnl_thb is not None else None,
                skip_reason,
                now_utc.isoformat(),
            ),
        )
        self._conn.commit()


    def get_active_runner(self) -> str:
        mode, _ = self.get_active_runner_info()
        return mode

    def get_active_runner_info(self) -> tuple[str, datetime | None]:
        row = self._conn.execute("SELECT value, updated_at FROM bot_settings WHERE key = 'active_runner'").fetchone()
        if not row:
            return "server", None
        val = str(row["value"]).strip().lower()
        return (val if val in ("local", "server") else "server"), _parse_dt(row["updated_at"])

    def set_active_runner(self, mode: str) -> None:
        clean = mode.strip().lower()
        if clean not in ("local", "server"):
            raise ValueError("active_runner must be 'local' or 'server'")
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO bot_settings (key, value, updated_at)
            VALUES ('active_runner', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (clean, now),
        )
        self._conn.commit()

    def get_schedule_settings(self) -> tuple[float, datetime | None]:
        row = self._conn.execute(
            "SELECT next_run_interval_hours, next_run_at FROM bot_settings WHERE key = 'active_runner'"
        ).fetchone()
        if not row:
            return 4.0, None
        interval = float(row["next_run_interval_hours"]) if row["next_run_interval_hours"] is not None else 4.0
        return interval, _parse_dt(row["next_run_at"])

    def set_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        next_str = next_run_at.astimezone(timezone.utc).isoformat() if next_run_at else None
        self._conn.execute(
            """
            INSERT INTO bot_settings (key, value, next_run_interval_hours, next_run_at, updated_at)
            VALUES ('active_runner', 'server', ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                next_run_interval_hours = excluded.next_run_interval_hours,
                next_run_at = excluded.next_run_at,
                updated_at = excluded.updated_at
            """,
            (round(float(interval_hours), 4), next_str, now),
        )
        self._conn.commit()

    def update_schedule_settings(self, interval_hours: float, next_run_at: datetime | None) -> None:
        self.set_schedule_settings(interval_hours=interval_hours, next_run_at=next_run_at)

    def add_manual_action_log(
        self,
        action_type: str,
        symbol: str | None = None,
        price: float | None = None,
        amount_thb: float | None = None,
        stop_loss_price: float | None = None,
        old_interval_hours: float | None = None,
        new_interval_hours: float | None = None,
        reason: str | None = None,
        reason_status: str = "PENDING",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            INSERT INTO manual_action_logs (
                action_type, symbol, price, amount_thb, stop_loss_price,
                old_interval_hours, new_interval_hours, reason, reason_status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action_type,
                symbol,
                price,
                round(amount_thb, 2) if amount_thb is not None else None,
                stop_loss_price,
                old_interval_hours,
                new_interval_hours,
                reason,
                reason_status,
                now,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def update_manual_action_reason(self, log_id: int, reason: str) -> None:
        clean = reason.strip()
        if not clean:
            raise ValueError("Reason cannot be empty.")
        self._conn.execute(
            "UPDATE manual_action_logs SET reason = ?, reason_status = 'COMPLETED' WHERE id = ?",
            (clean, log_id),
        )
        self._conn.commit()

    def get_pending_manual_actions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM manual_action_logs
            WHERE reason IS NULL OR reason_status = 'PENDING'
            ORDER BY id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_manual_actions_since(self, since: datetime) -> list[dict[str, Any]]:
        since_str = since.astimezone(timezone.utc).isoformat()
        rows = self._conn.execute(
            "SELECT * FROM manual_action_logs WHERE created_at >= ? ORDER BY id DESC",
            (since_str,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_trades_since(self, since: datetime) -> list[dict[str, Any]]:
        since_str = since.astimezone(timezone.utc).isoformat()
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE opened_at >= ? ORDER BY id DESC",
            (since_str,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_decision_logs_since(self, since: datetime) -> list[dict[str, Any]]:
        since_str = since.astimezone(timezone.utc).isoformat()
        rows = self._conn.execute(
            "SELECT * FROM decision_logs WHERE created_at >= ? ORDER BY id DESC",
            (since_str,),
        ).fetchall()
        return [dict(r) for r in rows]

    def save_weekly_review(
        self,
        week_start: datetime,
        week_end: datetime,
        summary_text: str,
        balance_findings: str,
        total_manual_actions: int,
        excluded_test_count: int,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            INSERT INTO weekly_reviews (
                week_start, week_end, summary_text, balance_findings,
                total_manual_actions, excluded_test_count, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                week_start.astimezone(timezone.utc).isoformat(),
                week_end.astimezone(timezone.utc).isoformat(),
                summary_text,
                balance_findings,
                total_manual_actions,
                excluded_test_count,
                now,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def get_weekly_reviews(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM weekly_reviews ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def create_scheduler_log(
        self,
        job_name: str,
        status: str = "RUNNING",
        message: str | None = None,
        error_detail: str | None = None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            INSERT INTO scheduler_logs (job_name, status, started_at, message, error_detail)
            VALUES (?, ?, ?, ?, ?)
            """,
            (job_name, status, now, message, error_detail),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def finish_scheduler_log(
        self,
        log_id: int,
        status: str,
        message: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            UPDATE scheduler_logs
            SET status = ?, finished_at = ?, message = ?, error_detail = ?
            WHERE id = ?
            """,
            (status, now, message, error_detail, log_id),
        )
        self._conn.commit()

    def get_scheduler_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM scheduler_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def cleanup_old_hold_logs(self, days: int = 60) -> int:
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self._conn.execute(
            "DELETE FROM decision_logs WHERE instr(action, 'HOLD') > 0 AND created_at < ?",
            (cutoff,),
        )
        self._conn.commit()
        return int(cur.rowcount or 0)

    @staticmethod
    def _row_to_strategy(row: sqlite3.Row) -> Strategy:
        return Strategy(
            id=row["id"],
            name=row["name"],
            market_regime=row["market_regime"],
            json_rules=json.loads(row["json_rules"] or "{}"),
            wins=row["wins"],
            losses=row["losses"],
            consecutive_losses=row["consecutive_losses"],
            net_pnl=float(row["net_pnl"]),
            status=row["status"],
            cooldown_until=_parse_dt(row["cooldown_until"]),
        )

    @staticmethod
    def _row_to_trade(row: sqlite3.Row) -> Trade:
        return Trade(
            id=row["id"],
            agent_id=row["agent_id"],
            strategy_id=row["strategy_id"],
            symbol=row["symbol"],
            side=row["side"],
            entry_price=float(row["entry_price"]),
            exit_price=float(row["exit_price"]) if row["exit_price"] is not None else None,
            amount_thb=float(row["amount_thb"]),
            fee_thb=float(row["fee_thb"]),
            pnl_thb=float(row["pnl_thb"]) if row["pnl_thb"] is not None else None,
            stop_loss_pct=float(row["stop_loss_pct"]),
            take_profit_pct=float(row["take_profit_pct"]),
            status=row["status"],
            opened_at=_parse_dt(row["opened_at"]) or datetime.now(timezone.utc),
            closed_at=_parse_dt(row["closed_at"]),
        )


class QdrantSkillStore:
    """Stores and retrieves VERIFIED_SKILL embeddings in Qdrant (with in-memory fallback for dry-run)."""

    VECTOR_DIM = 64

    def __init__(self, host: str, port: int, collection: str, dry_run: bool = False) -> None:
        self.collection = collection
        self.dry_run = dry_run
        self._memory_skills: dict[int, dict[str, Any]] = {}
        self._client: QdrantClient | None = None

        if not dry_run:
            try:
                self._client = QdrantClient(host=host, port=port, timeout=5.0)
                existing = [c.name for c in self._client.get_collections().collections]
                if collection not in existing:
                    self._client.create_collection(
                        collection_name=collection,
                        vectors_config=VectorParams(size=self.VECTOR_DIM, distance=Distance.COSINE),
                    )
            except Exception as exc:
                logger.warning("Qdrant unavailable (%s); using in-memory skill store.", exc)
                self._client = None

    def upsert_verified_skill(self, strategy: Strategy) -> None:
        text = f"{strategy.name} {strategy.market_regime} {json.dumps(strategy.json_rules)}"
        vector = self._embed_text(text)
        payload = {
            "strategy_id": strategy.id,
            "name": strategy.name,
            "market_regime": strategy.market_regime,
            "wins": strategy.wins,
            "losses": strategy.losses,
            "net_pnl": strategy.net_pnl,
            "json_rules": strategy.json_rules,
        }
        self._memory_skills[strategy.id] = payload

        if self._client is not None:
            try:
                self._client.upsert(
                    collection_name=self.collection,
                    points=[PointStruct(id=strategy.id, vector=vector, payload=payload)],
                )
            except Exception as exc:
                logger.warning("Failed to upsert skill %s to Qdrant: %s", strategy.id, exc)

    def search_skills(self, query_text: str, limit: int = 3) -> list[dict[str, Any]]:
        if self._client is not None:
            try:
                vector = self._embed_text(query_text)
                hits = self._client.search(collection_name=self.collection, query_vector=vector, limit=limit)
                return [h.payload for h in hits if h.payload]
            except Exception as exc:
                logger.warning("Qdrant search failed (%s); using memory fallback.", exc)

        return list(self._memory_skills.values())[:limit]

    @classmethod
    def _embed_text(cls, text: str) -> list[float]:
        """Deterministic lightweight embedding vector (no extra API quota needed)."""
        vec = [0.0] * cls.VECTOR_DIM
        for token in text.lower().split():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = digest[0] % cls.VECTOR_DIM
            sign = 1.0 if digest[1] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = sum(v * v for v in vec) ** 0.5
        return [v / norm for v in vec] if norm > 0 else vec
