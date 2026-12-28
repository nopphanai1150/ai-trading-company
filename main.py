from __future__ import annotations

import argparse
import logging
import sys

from src.agent_brain import AgentBrain, APIRateLimitGuard
from src.config import load_settings
from src.market_fetcher import MarketAndNewsFetcher
from src.notifier import LineNotifier
from src.risk_engine import RiskEngine
from src.scheduler import TradingOrchestrator, start_scheduler
from src.storage import PostgresStorage, QdrantSkillStore, SQLiteStorage, StorageBackend


def build_orchestrator(force_mock: bool = False, force_sqlite: bool = False) -> TradingOrchestrator:
    settings = load_settings(force_dry_run=True if force_mock else None, force_sqlite=force_sqlite)

    storage: StorageBackend
    if settings.use_sqlite:
        storage = SQLiteStorage(db_path=settings.sqlite_path, initial_capital_thb=settings.initial_capital_thb)
    elif settings.database_url:
        storage = PostgresStorage(settings.database_url, initial_capital_thb=settings.initial_capital_thb)
    else:
        try:
            storage = PostgresStorage(settings.postgres_dsn, initial_capital_thb=settings.initial_capital_thb)
            storage.get_active_agent()
        except Exception as exc:
            if settings.dry_run:
                logging.warning("PostgreSQL unavailable (%s); using SQLite fallback for Dry-Run.", exc)
                storage = SQLiteStorage(db_path=settings.sqlite_path, initial_capital_thb=settings.initial_capital_thb)
            else:
                raise

    skill_store = QdrantSkillStore(
        host=settings.qdrant_host,
        port=settings.qdrant_port,
        collection=settings.qdrant_collection,
        dry_run=settings.dry_run,
    )
    fetcher = MarketAndNewsFetcher(
        base_url=settings.binance_base_url,
        symbol=settings.symbol,
        dry_run=settings.dry_run,
    )
    rate_guard = APIRateLimitGuard(max_calls_per_day=settings.max_ai_calls_per_day)
    brain = AgentBrain(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        dry_run=settings.dry_run,
        rate_guard=rate_guard,
    )
    risk_engine = RiskEngine(
        storage=storage,
        skill_store=skill_store,
        initial_capital_thb=settings.initial_capital_thb,
        cooldown_hours=settings.cooldown_hours,
        brain=brain,
        slippage_pct=settings.slippage_pct,
    )
    notifier = LineNotifier(
        channel_access_token=settings.line_channel_access_token,
        user_id=settings.line_user_id,
        dry_run=settings.dry_run,
    )

    return TradingOrchestrator(
        fetcher=fetcher,
        brain=brain,
        risk_engine=risk_engine,
        storage=storage,
        skill_store=skill_store,
        notifier=notifier,
        min_price_change_pct_to_call_ai=settings.min_price_change_pct_to_call_ai,
    )


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Self-Improving Multi-Agent Paper Trading System")
    parser.add_argument(
        "command",
        choices=["run", "once", "check-tpsl", "daily-report", "consolidate", "weekly-review"],
        help="Action to execute",
    )
    parser.add_argument("--mock", action="store_true", help="Force Mock/Dry-run mode without external APIs")
    parser.add_argument("--sqlite", action="store_true", help="Use local SQLite instead of PostgreSQL/Supabase")
    parser.add_argument(
        "--mode",
        choices=["local", "server"],
        default=None,
        help="Runner mode ('local' or 'server'); defaults to RUNNER_MODE env var",
    )
    args = parser.parse_args()

    settings = load_settings(force_dry_run=True if args.mock else None, force_sqlite=args.sqlite)
    runner_mode = args.mode or (settings.runner_mode if settings.runner_mode in ("local", "server") else "local")

    orchestrator = build_orchestrator(force_mock=args.mock, force_sqlite=args.sqlite)

    active_runner = orchestrator.storage.get_active_runner()
    if active_runner != runner_mode:
        msg = f"Skipped: active_runner is {active_runner}"
        skip_reason = f"active_runner ไม่ตรงกับฝั่งที่รัน (active_runner={active_runner}, runner={runner_mode})"
        try:
            orchestrator.storage.add_decision_log(
                action="ข้ามการเรียก AI (RUNNER)",
                market_mood="-",
                technique_used="Dual-Mode Runner Guard",
                reasoning_human=skip_reason,
                pnl_thb=None,
                skip_reason=skip_reason,
            )
        except Exception as exc:
            logging.warning("Failed to write runner skip_reason to decision_logs: %s", exc)
        logging.info("%s (current runner=%s). Exiting cleanly.", msg, runner_mode)
        print(msg)
        return 0

    if args.command == "run":
        start_scheduler(orchestrator)
    elif args.command == "once":
        print(orchestrator.analyze_and_trade_job())
        orchestrator.check_tp_sl_job()
        print(orchestrator.daily_line_summary_job())
    elif args.command == "check-tpsl":
        orchestrator.check_tp_sl_job()
    elif args.command == "daily-report":
        print(orchestrator.daily_line_summary_job())
    elif args.command == "consolidate":
        print(orchestrator.weekly_skill_consolidation_job())
    elif args.command == "weekly-review":
        from weekly_review import run_weekly_review
        res = run_weekly_review(
            storage=orchestrator.storage,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            dry_run=settings.dry_run,
        )
        print(res["summary_text"])

    return 0


if __name__ == "__main__":
    sys.exit(main())
