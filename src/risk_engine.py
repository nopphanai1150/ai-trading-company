from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from src.models import MarketSnapshot, Strategy, Trade, TradeDecision
from src.notifier import send_alert
from src.risk_manager import DEFAULT_STOP_LOSS_PCT, calculate_stop_loss, check_risk_limits
from src.storage import QdrantSkillStore, StorageBackend

if TYPE_CHECKING:
    from src.agent_brain import AgentBrain

logger = logging.getLogger(__name__)

FEE_RATE = 0.001  # 0.1% per execution leg
MAX_MONTHLY_DRAWDOWN_PCT = -10.0  # -10% monthly stop


@dataclass
class RiskActionResult:
    executed: bool
    message: str
    trade: Trade | None = None


class RiskEngine:
    """
    Hard Safety Guardrails + Dynamic AI Strategy Review:
    - Hard Guardrails: 0.1% fee simulation, balance check, max 30% per trade, Monthly Max Drawdown <= -10%
    - Automatic TP/SL monitoring
    - 2 consecutive losses -> log failure_lessons + delegate to AgentBrain.review_strategy_health()
      (KEEP / ADJUST / SUSPEND / ARCHIVE)
    - wins > 3 and net_pnl > 0 -> VERIFIED_SKILL + Qdrant
    """

    def __init__(
        self,
        storage: StorageBackend,
        skill_store: QdrantSkillStore,
        initial_capital_thb: float = 1000.0,
        cooldown_hours: int = 2,
        brain: AgentBrain | None = None,
        slippage_pct: float = 0.05,
    ) -> None:
        self.storage = storage
        self.skill_store = skill_store
        self.initial_capital_thb = initial_capital_thb
        self.cooldown_hours = max(1, min(4, cooldown_hours))
        self.brain = brain
        self.slippage_rate = max(0.0, slippage_pct) / 100.0

    def is_monthly_drawdown_breached(self, now: datetime | None = None) -> tuple[bool, float]:
        now = now or datetime.now(timezone.utc)
        monthly_pnl = self.storage.get_monthly_realized_pnl(now.year, now.month)
        drawdown_pct = (monthly_pnl / self.initial_capital_thb) * 100.0 if self.initial_capital_thb > 0 else 0.0
        return drawdown_pct <= MAX_MONTHLY_DRAWDOWN_PCT, round(drawdown_pct, 2)

    def execute_decision(
        self,
        decision: TradeDecision,
        snapshot: MarketSnapshot,
        strategy: Strategy | None,
    ) -> RiskActionResult:
        now = datetime.now(timezone.utc)

        breached, dd_pct = self.is_monthly_drawdown_breached(now)
        if breached:
            return RiskActionResult(
                executed=False,
                message=f"HALTED: Monthly drawdown {dd_pct:.2f}% reached limit ({MAX_MONTHLY_DRAWDOWN_PCT}%).",
            )

        if decision.action == "HOLD" or decision.amount_thb <= 0:
            return RiskActionResult(executed=False, message=f"HOLD: {decision.reason}")

        if strategy is not None:
            if strategy.status == "ARCHIVED":
                return RiskActionResult(executed=False, message=f"Blocked: Strategy '{strategy.name}' is ARCHIVED.")
            if strategy.status == "SUSPENDED":
                if strategy.cooldown_until and now < strategy.cooldown_until:
                    return RiskActionResult(
                        executed=False,
                        message=f"Cooldown active for '{strategy.name}' until {strategy.cooldown_until.isoformat()}.",
                    )
                self.storage.update_strategy_stats(
                    strategy_id=strategy.id,
                    wins=strategy.wins,
                    losses=strategy.losses,
                    consecutive_losses=0,
                    net_pnl=strategy.net_pnl,
                    status="TESTING",
                    cooldown_until=None,
                )

        agent = self.storage.get_active_agent()
        daily_pnl = float(self.storage.get_today_trades_summary().get("pnl_today", 0.0))
        allowed, safe_amount, limit_reason = check_risk_limits(
            balance_thb=agent.balance_thb,
            daily_pnl_thb=daily_pnl,
            requested_amount_thb=decision.amount_thb,
            initial_capital_thb=self.initial_capital_thb,
        )
        if not allowed:
            send_alert(limit_reason, level="WARNING")
            return RiskActionResult(executed=False, message=limit_reason)

        entry_fee = round(safe_amount * FEE_RATE, 4)
        if agent.balance_thb < safe_amount + entry_fee:
            return RiskActionResult(executed=False, message="Rejected: Insufficient balance to cover trade + 0.1% fee.")

        slip_mult = (1.0 + self.slippage_rate) if decision.action == "BUY" else (1.0 - self.slippage_rate)
        effective_entry_price = round(snapshot.price_usdt * slip_mult, 2)
        sl_pct = decision.stop_loss_pct if decision.stop_loss_pct > 0 else DEFAULT_STOP_LOSS_PCT
        sl_price = calculate_stop_loss(effective_entry_price, decision.action, sl_pct)

        self.storage.update_agent_balance(agent.id, agent.balance_thb - safe_amount - entry_fee)
        trade = self.storage.create_trade(
            agent_id=agent.id,
            strategy_id=strategy.id if strategy else None,
            symbol=snapshot.symbol,
            side=decision.action,
            entry_price=effective_entry_price,
            amount_thb=safe_amount,
            fee_thb=entry_fee,
            stop_loss_pct=sl_pct,
            take_profit_pct=decision.take_profit_pct,
        )
        send_alert(
            f"เปิดออเดอร์ {trade.side} #{trade.id} ({snapshot.symbol}) @ {effective_entry_price:,.2f} USDT | "
            f"{safe_amount:.2f} THB | SL={sl_price:,.2f}",
            level="INFO",
        )
        return RiskActionResult(
            executed=True,
            message=f"Opened {trade.side} #{trade.id} @ {trade.entry_price} USDT ({safe_amount:.2f} THB, fee {entry_fee:.4f} THB)",
            trade=trade,
        )

    def check_open_trades_tp_sl(
        self,
        current_price: float,
        market_context: dict | None = None,
        news_snapshot: str = "",
    ) -> list[Trade]:
        """Checks all OPEN trades against SL/TP without calling AI for price checks."""
        open_trades = self.storage.get_open_trades()
        closed_trades: list[Trade] = []

        for trade in open_trades:
            if trade.entry_price <= 0:
                continue

            raw_move_pct = ((current_price - trade.entry_price) / trade.entry_price) * 100.0
            signed_move_pct = raw_move_pct if trade.side == "BUY" else -raw_move_pct

            hit_tp = signed_move_pct >= trade.take_profit_pct
            hit_sl = signed_move_pct <= -trade.stop_loss_pct

            if hit_tp or hit_sl:
                trigger = "TP" if hit_tp else "SL"
                closed = self._close_and_evaluate(
                    trade=trade,
                    exit_price=current_price,
                    signed_move_pct=signed_move_pct,
                    trigger=trigger,
                    market_context=market_context or {"price_usdt": current_price, "trigger": trigger},
                    news_snapshot=news_snapshot,
                )
                closed_trades.append(closed)

        return closed_trades

    def _close_and_evaluate(
        self,
        trade: Trade,
        exit_price: float,
        signed_move_pct: float,
        trigger: str,
        market_context: dict,
        news_snapshot: str,
    ) -> Trade:
        slip_mult = (1.0 - self.slippage_rate) if trade.side == "BUY" else (1.0 + self.slippage_rate)
        effective_exit_price = round(exit_price * slip_mult, 2)
        raw_move_pct = ((effective_exit_price - trade.entry_price) / trade.entry_price) * 100.0
        effective_signed_move = raw_move_pct if trade.side == "BUY" else -raw_move_pct

        gross_value = trade.amount_thb * (1.0 + effective_signed_move / 100.0)
        exit_fee = round(max(0.0, gross_value) * FEE_RATE, 4)
        net_pnl = round(gross_value - trade.amount_thb - trade.fee_thb - exit_fee, 2)

        closed = self.storage.close_trade(
            trade_id=trade.id,
            exit_price=effective_exit_price,
            fee_thb=exit_fee,
            pnl_thb=net_pnl,
        )

        agent = self.storage.get_active_agent()
        returned_thb = max(0.0, gross_value - exit_fee)
        self.storage.update_agent_balance(agent.id, agent.balance_thb + returned_thb)

        action_label = "ปิดทำกำไร (TP)" if trigger == "TP" else "ตัดขาดทุน (SL)"
        side_th = "ซื้อ" if trade.side == "BUY" else "ขาย"
        self.storage.add_decision_log(
            action=action_label,
            market_mood="ราคาวิ่งถึงจุดเป้าหมายอัตโนมัติ",
            technique_used="ระบบเฝ้าราคาอัตโนมัติ (TP/SL)",
            reasoning_human=(
                f"ปิดไม้{side_th} {trade.symbol} ที่ราคา {effective_exit_price:,.2f} (จากราคาเข้า {trade.entry_price:,.2f}) "
                f"สรุปผลสุทธิ {net_pnl:+,.2f} บาทหลังหักค่าธรรมเนียมและ Slippage ครับ"
            ),
            pnl_thb=net_pnl,
        )

        if trade.strategy_id is not None:
            self._update_strategy_after_trade(
                strategy_id=trade.strategy_id,
                pnl_thb=net_pnl,
                trigger=trigger,
                market_context=market_context,
                news_snapshot=news_snapshot,
            )

        logger.info("Closed Trade #%s (%s) @ %.2f | PnL: %.2f THB", trade.id, trigger, effective_exit_price, net_pnl)
        send_alert(
            f"ปิดออเดอร์ {trade.side} #{trade.id} ({trigger}) @ {effective_exit_price:,.2f} USDT | PnL: {net_pnl:+,.2f} THB",
            level="SUCCESS" if net_pnl >= 0 else "WARNING",
        )
        return closed

    def _update_strategy_after_trade(
        self,
        strategy_id: int,
        pnl_thb: float,
        trigger: str,
        market_context: dict,
        news_snapshot: str,
    ) -> None:
        strategy = self.storage.get_strategy(strategy_id)
        if strategy is None:
            return

        wins = strategy.wins
        losses = strategy.losses
        consecutive_losses = strategy.consecutive_losses
        net_pnl = round(strategy.net_pnl + pnl_thb, 2)
        status = strategy.status
        cooldown_until = strategy.cooldown_until

        if pnl_thb > 0:
            wins += 1
            consecutive_losses = 0
            if wins > 3 and net_pnl > 0 and status != "VERIFIED_SKILL":
                status = "VERIFIED_SKILL"
                updated = Strategy(
                    id=strategy.id,
                    name=strategy.name,
                    market_regime=strategy.market_regime,
                    json_rules=strategy.json_rules,
                    wins=wins,
                    losses=losses,
                    consecutive_losses=consecutive_losses,
                    net_pnl=net_pnl,
                    status=status,
                    cooldown_until=None,
                )
                self.skill_store.upsert_verified_skill(updated)
                logger.info("Strategy #%s '%s' promoted to VERIFIED_SKILL!", strategy.id, strategy.name)
        else:
            losses += 1
            consecutive_losses += 1
            if consecutive_losses >= 2:
                reason = f"Consecutive losses ({consecutive_losses}) triggered {trigger}; PnL {pnl_thb:.2f} THB."
                self.storage.add_failure_lesson(
                    strategy_id=strategy.id,
                    market_context=market_context,
                    news_snapshot=news_snapshot,
                    reason_failed=reason,
                )
                # Delegate decision to AI Strategy Review instead of hardcoding SUSPENDED
                if self.brain is not None:
                    recent_reasons = self.storage.get_recent_failure_reasons(limit=5)
                    updated_view = Strategy(
                        id=strategy.id,
                        name=strategy.name,
                        market_regime=strategy.market_regime,
                        json_rules=strategy.json_rules,
                        wins=wins,
                        losses=losses,
                        consecutive_losses=consecutive_losses,
                        net_pnl=net_pnl,
                        status=status,
                        cooldown_until=cooldown_until,
                    )
                    review = self.brain.review_strategy_health(updated_view, recent_reasons)
                    logger.info(
                        "AI Strategy Review for #%s: %s (%s)",
                        strategy.id,
                        review.decision,
                        review.reason,
                    )
                    if review.decision == "KEEP":
                        consecutive_losses = 0
                        cooldown_until = None
                    elif review.decision == "ADJUST":
                        consecutive_losses = 0
                        cooldown_until = None
                        if review.new_rules:
                            merged_rules = {**strategy.json_rules, **review.new_rules}
                            self.storage.update_strategy_rules(strategy.id, merged_rules)
                    elif review.decision == "SUSPEND":
                        status = "SUSPENDED"
                        cooldown_until = datetime.now(timezone.utc) + timedelta(hours=review.cooldown_hours)
                    elif review.decision == "ARCHIVE":
                        status = "ARCHIVED"
                        cooldown_until = None
                        self.storage.create_strategy(
                            name=f"Next-Gen Adaptive ({strategy.market_regime})",
                            market_regime=strategy.market_regime,
                            json_rules={"max_position_pct": 0.15, "default_sl_pct": 1.5, "default_tp_pct": 3.0},
                            status="TESTING",
                        )
                else:
                    status = "SUSPENDED"
                    cooldown_until = datetime.now(timezone.utc) + timedelta(hours=self.cooldown_hours)

        self.storage.update_strategy_stats(
            strategy_id=strategy.id,
            wins=wins,
            losses=losses,
            consecutive_losses=consecutive_losses,
            net_pnl=net_pnl,
            status=status,
            cooldown_until=cooldown_until,
        )
