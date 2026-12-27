from __future__ import annotations

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from src.agent_brain import AgentBrain
from src.market_fetcher import MarketAndNewsFetcher
from src.notifier import LineNotifier, send_alert
from src.risk_engine import RiskEngine
from src.storage import QdrantSkillStore, StorageBackend

logger = logging.getLogger(__name__)


class TradingOrchestrator:
    """Coordinates the 4 scheduled jobs without mixing AI logic into Risk Engine."""

    def __init__(
        self,
        fetcher: MarketAndNewsFetcher,
        brain: AgentBrain,
        risk_engine: RiskEngine,
        storage: StorageBackend,
        skill_store: QdrantSkillStore,
        notifier: LineNotifier,
        min_price_change_pct_to_call_ai: float = 0.5,
    ) -> None:
        self.fetcher = fetcher
        self.brain = brain
        self.risk_engine = risk_engine
        self.storage = storage
        self.skill_store = skill_store
        self.notifier = notifier
        self.min_price_change_pct_to_call_ai = max(0.0, min_price_change_pct_to_call_ai)
        self._last_analyzed_price: float | None = None
        self._last_news_titles: set[str] = set()

    def check_tp_sl_job(self) -> None:
        """Runs every 1 minute. Never calls Gemini API."""
        open_trades = self.storage.get_open_trades()
        if not open_trades:
            logger.debug("1m TP/SL check: no open trades.")
            return

        price = self.fetcher.fetch_price_only()
        closed = self.risk_engine.check_open_trades_tp_sl(current_price=price)
        if closed:
            logger.info("1m TP/SL check closed %d trade(s) @ %.2f USDT.", len(closed), price)

    def analyze_and_trade_job(self) -> str:
        """Runs every 4 hours. Fetches market/news, consults Gemini Brain, validates via Risk Engine."""
        try:
            return self._run_analyze_and_trade()
        except Exception as exc:
            logger.exception("Trading cycle error: %s", exc)
            send_alert(f"Trading cycle error: {exc}", level="ERROR")
            raise

    def _run_analyze_and_trade(self) -> str:
        breached, dd_pct = self.risk_engine.is_monthly_drawdown_breached()
        if breached:
            msg = f"Monthly Max Drawdown breached ({dd_pct:.2f}%). Skipping AI analysis for this month."
            logger.warning(msg)
            return msg

        snapshot = self.fetcher.fetch_snapshot()
        current_news_titles = {n.title.strip().lower() for n in snapshot.news if n.title.strip()}
        if self._last_analyzed_price is not None and self._last_analyzed_price > 0:
            move_pct = abs(snapshot.price_usdt - self._last_analyzed_price) / self._last_analyzed_price * 100.0
            has_new_news = bool(current_news_titles - self._last_news_titles)
            if move_pct < self.min_price_change_pct_to_call_ai and not has_new_news:
                msg = (
                    f"Skipped AI call: price move {move_pct:.2f}% < {self.min_price_change_pct_to_call_ai:.2f}% "
                    f"and no new news. ({self.brain.rate_guard.quota_label()})"
                )
                logger.info(msg)
                return msg

        self._last_analyzed_price = snapshot.price_usdt
        self._last_news_titles = current_news_titles

        agent = self.storage.get_active_agent()
        verified_skills = self.skill_store.search_skills(
            query_text=f"{snapshot.symbol} change {snapshot.price_change_24h_pct}% vol {snapshot.volatility_pct}%",
            limit=3,
        )
        recent_failures = self.storage.get_recent_failure_reasons(limit=5)
        strategy = self.storage.get_strategy_for_regime("SIDEWAYS")

        decision = self.brain.decide(
            snapshot=snapshot,
            balance_thb=agent.balance_thb,
            active_strategy=strategy,
            verified_skills=verified_skills,
            recent_failures=recent_failures,
        )

        # Match strategy to AI-detected regime if available
        regime_strategy = self.storage.get_strategy_for_regime(decision.market_regime) or strategy
        result = self.risk_engine.execute_decision(
            decision=decision,
            snapshot=snapshot,
            strategy=regime_strategy,
        )

        action_map = {
            "BUY": "เปิดไม้ซื้อ (BUY)",
            "SELL": "เปิดไม้ขาย (SELL)",
            "HOLD": "รอดูจังหวะ (HOLD)",
        }
        self.storage.add_decision_log(
            action=action_map.get(decision.action, decision.action),
            market_mood=decision.market_mood or decision.market_regime,
            technique_used=decision.technique_used or "ดูแนวโน้ม EMA 20/50 + RSI + ATR + ข่าว RSS",
            reasoning_human=decision.reasoning_human or decision.reason,
            pnl_thb=None,
        )
        logger.info(
            "4h Decision [%s | %s | mock=%s | EMA20=%.2f EMA50=%.2f RSI14=%.1f ATR14=%.2f | amount=%.2f THB | SL=%.2f%% | TP=%.2f%% | %s | reason=%s]: %s",
            decision.action,
            decision.market_regime,
            decision.is_mock,
            snapshot.ema_20,
            snapshot.ema_50,
            snapshot.rsi_14,
            snapshot.atr_14,
            decision.amount_thb,
            decision.stop_loss_pct,
            decision.take_profit_pct,
            self.brain.rate_guard.quota_label(),
            decision.reason,
            result.message,
        )
        deleted_logs = self.storage.cleanup_old_hold_logs(days=60)
        if deleted_logs > 0:
            logger.info("Auto-cleanup removed %d old HOLD log(s) (>60 days).", deleted_logs)
        send_alert(
            f"สรุปรอบวิเคราะห์: {decision.action} ({decision.market_regime}) | {result.message}",
            level="INFO",
        )
        return result.message

    def daily_line_summary_job(self) -> str:
        """Runs daily at 21:00. Sends 1 detailed summary message to LINE."""
        agent = self.storage.get_active_agent()
        summary = self.storage.get_today_trades_summary()
        breached, dd_pct = self.risk_engine.is_monthly_drawdown_breached()
        strategies = self.storage.list_active_week_strategies()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        lines = [
            f"📊 AI Trading Daily Report ({now_str})",
            f"🤖 Agent: {agent.name} (Gen-{agent.generation})",
            f"💰 Balance: {agent.balance_thb:,.2f} THB",
            f"📉 Monthly PnL%: {dd_pct:+.2f}% {'[HALTED]' if breached else '[ACTIVE]'}",
            f"📈 Today: Opened {summary['opened_today']} | Closed {summary['closed_today']} | Open {summary['open_positions']}",
            f"💵 Today Realized PnL: {summary['pnl_today']:+,.2f} THB",
            f"🧠 Active/Verified Strategies: {len(strategies)}",
        ]
        if strategies:
            top = strategies[0]
            lines.append(f"⭐ Top Skill: {top.name} ({top.status}, W/L {top.wins}/{top.losses}, Net {top.net_pnl:+,.2f} THB)")

        message = "\n".join(lines)
        self.notifier.send_message(message)
        return message

    def weekly_skill_consolidation_job(self) -> str:
        """Runs every Sunday at 23:00. Consolidates weekly skills into a Master Skill & archives old ones."""
        skills = self.storage.list_active_week_strategies()
        if not skills:
            msg = "Weekly Consolidation: No active skills to consolidate."
            logger.info(msg)
            return msg

        merged = self.brain.consolidate_skills(skills)
        master = self.storage.create_strategy(
            name=f"Master: {merged['name']}",
            market_regime=merged["market_regime"],
            json_rules=merged["json_rules"],
            status="VERIFIED_SKILL",
        )
        self.skill_store.upsert_verified_skill(master)
        archived_count = self.storage.archive_weekly_strategies(exclude_id=master.id)

        msg = f"Weekly Consolidation complete: Created '{master.name}' (id={master.id}) and archived {archived_count} old skill(s)."
        logger.info(msg)
        return msg


def start_scheduler(orchestrator: TradingOrchestrator) -> None:
    scheduler = BlockingScheduler(timezone="Asia/Bangkok")

    # 1. Every 1 minute: TP/SL check (no Gemini call)
    scheduler.add_job(
        orchestrator.check_tp_sl_job,
        trigger=IntervalTrigger(minutes=1),
        id="tp_sl_monitor",
        name="1m TP/SL Monitor",
    )

    # 2. Every 4 hours: Market/News + Gemini Brain + Risk Engine
    scheduler.add_job(
        orchestrator.analyze_and_trade_job,
        trigger=IntervalTrigger(hours=4),
        id="ai_trade_cycle",
        name="4h AI Analysis & Trade",
        next_run_time=datetime.now(timezone.utc),
    )

    # 3. Daily 21:00: LINE detailed summary
    scheduler.add_job(
        orchestrator.daily_line_summary_job,
        trigger=CronTrigger(hour=21, minute=0),
        id="daily_line_report",
        name="Daily 21:00 LINE Summary",
    )

    # 4. Weekly Sunday 23:00: Skill consolidation
    scheduler.add_job(
        orchestrator.weekly_skill_consolidation_job,
        trigger=CronTrigger(day_of_week="sun", hour=23, minute=0),
        id="weekly_skill_consolidation",
        name="Sunday 23:00 Skill Consolidation",
    )

    logger.info("Scheduler started (Asia/Bangkok). Press Ctrl+C to exit.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped cleanly.")
