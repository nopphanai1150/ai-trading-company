from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Literal

from google import genai
from google.genai import types

from src.models import MarketRegime, MarketSnapshot, Strategy, TradeAction, TradeDecision

logger = logging.getLogger(__name__)

BANGKOK_TZ = timezone(timedelta(hours=7))

SYSTEM_PROMPT = """คุณคือ AI เทรดเดอร์สายเอาตัวรอด (Gen-0 Survivor) ที่มีทุนเริ่มต้นเพียง 1,000 บาท
เป้าหมายของคุณ: อยากสร้างตัว อยากให้พอร์ตเติบโตอย่างยั่งยืน และ "ไม่อยากกลับไปจน"
นิสัยการตัดสินใจ:
1. รอบคอบสุดๆ เกลียดการขาดทุนหนัก (Capital Preservation is #1)
2. กล้าสั่ง HOLD (ถือเงินสดเฉยๆ ไม่เทรด) ทันทีเมื่อตลาดไม่ชัด, ผันผวนสูงเกินไป, หรือข่าวขัดแย้งกัน
3. กำหนดขนาดไม้ (max_position_pct), Stop Loss (stop_loss_pct), และ Take Profit (take_profit_pct) แบบยืดหยุ่น (Dynamic Risk) ตามราคา, EMA 20/50, RSI (14), ATR (14) และข่าว โดยต้องตั้ง take_profit_pct ให้คุ้มค่าธรรมเนียมไป-กลับ (0.2%) + Slippage ไป-กลับ (0.1%) รวมอย่างน้อย > 0.3% เสมอ
4. เรียนรู้จากความผิดพลาด (Failure Lessons) และทำตาม Verified Skills ที่พิสูจน์แล้ว

คุณต้องตอบกลับเป็น JSON เท่านั้น โดยมีฟิลด์ดังนี้:
- action: "BUY" | "SELL" | "HOLD"
- max_position_pct: สัดส่วนเงินที่ลงต่อไม้ เช่น 0.10 ถึง 0.30 (0.0 ถ้า HOLD)
- amount_thb: จำนวนเงินบาทที่จะลง (0 ถ้า HOLD)
- stop_loss_pct: เปอร์เซ็นต์ Stop Loss แบบยืดหยุ่นตามตลาด (เช่น 1.2 - 5.0)
- take_profit_pct: เปอร์เซ็นต์ Take Profit แบบยืดหยุ่นตามตลาด (เช่น 2.0 - 10.0)
- market_regime: "UPTREND" | "DOWNTREND" | "SIDEWAYS" | "HIGH_VOLATILITY"
- market_mood: สรุปอารมณ์ตลาดสั้นๆ แบบภาษาคน (เช่น "ตลาดนิ่งและข่าวขัดแย้งกัน", "โมเมนตัมขาขึ้นแรง")
- reasoning_human: คำอธิบายภาษาคน 2-3 บรรทัด ว่าทำไมถึงตัดสินใจแบบนี้ และทำไมตั้ง SL/TP เท่านี้ (เขียนเหมือนเล่าให้เพื่อนฟังแบบกระชับ เข้าใจง่าย ไม่ใช้ศัพท์เทคนิคเกินจำเป็น)
- reason: เหตุผลสั้นๆ ชัดเจน (ภาษาไทย)
"""

VALID_ACTIONS: tuple[TradeAction, ...] = ("BUY", "SELL", "HOLD")
VALID_REGIMES: tuple[MarketRegime, ...] = ("UPTREND", "DOWNTREND", "SIDEWAYS", "HIGH_VOLATILITY")
ReviewDecisionType = Literal["KEEP", "ADJUST", "SUSPEND", "ARCHIVE"]
VALID_REVIEW_DECISIONS: tuple[ReviewDecisionType, ...] = ("KEEP", "ADJUST", "SUSPEND", "ARCHIVE")


@dataclass
class StrategyReview:
    decision: ReviewDecisionType
    reason: str
    new_rules: dict[str, Any] | None = None
    cooldown_hours: int = 2
    is_mock: bool = False


class APIRateLimitGuard:
    """Enforces daily quota (reset midnight Asia/Bangkok), 5-min call cooldown, 4-hr strategy review cooldown, and 429 backoff."""

    def __init__(
        self,
        max_calls_per_day: int = 10,
        min_interval_seconds: int = 300,
        strategy_review_cooldown_seconds: int = 4 * 3600,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.max_calls_per_day = max(1, max_calls_per_day)
        self.min_interval_seconds = max(0, min_interval_seconds)
        self.strategy_review_cooldown_seconds = max(0, strategy_review_cooldown_seconds)
        self._now_fn = now_fn or (lambda: datetime.now(BANGKOK_TZ))

        self._current_date: date = self._now_fn().astimezone(BANGKOK_TZ).date()
        self.calls_today: int = 0
        self.last_call_at: datetime | None = None
        self.last_review_by_strategy: dict[int, datetime] = {}
        self.backoff_until: datetime | None = None
        self._consecutive_429: int = 0

    def _reset_if_new_day(self, now: datetime) -> None:
        bkk_date = now.astimezone(BANGKOK_TZ).date()
        if bkk_date != self._current_date:
            self._current_date = bkk_date
            self.calls_today = 0
            self._consecutive_429 = 0
            self.backoff_until = None
            logger.info("Daily AI quota reset for %s (Asia/Bangkok).", bkk_date.isoformat())

    def can_call(self, strategy_review_id: int | None = None) -> tuple[bool, str]:
        now = self._now_fn().astimezone(BANGKOK_TZ)
        self._reset_if_new_day(now)

        if self.backoff_until and now < self.backoff_until:
            return False, f"Rate-limit backoff active until {self.backoff_until.strftime('%H:%M:%S')}."

        if self.calls_today >= self.max_calls_per_day:
            return False, f"Daily AI quota reached ({self.calls_today}/{self.max_calls_per_day})."

        if self.last_call_at and self.min_interval_seconds > 0:
            elapsed = (now - self.last_call_at).total_seconds()
            if elapsed < self.min_interval_seconds:
                wait_s = int(self.min_interval_seconds - elapsed)
                return False, f"Minimum 5-min AI cooldown active ({wait_s}s remaining)."

        if strategy_review_id is not None and self.strategy_review_cooldown_seconds > 0:
            last_rev = self.last_review_by_strategy.get(strategy_review_id)
            if last_rev is not None:
                elapsed_rev = (now - last_rev).total_seconds()
                if elapsed_rev < self.strategy_review_cooldown_seconds:
                    wait_m = int((self.strategy_review_cooldown_seconds - elapsed_rev) // 60)
                    return False, f"Strategy #{strategy_review_id} already reviewed recently ({wait_m}m cooldown)."

        return True, "OK"

    def record_call(self, strategy_review_id: int | None = None) -> None:
        now = self._now_fn().astimezone(BANGKOK_TZ)
        self._reset_if_new_day(now)
        self.calls_today += 1
        self.last_call_at = now
        self._consecutive_429 = 0
        if strategy_review_id is not None:
            self.last_review_by_strategy[strategy_review_id] = now

    def record_rate_limit_error(self) -> datetime:
        now = self._now_fn().astimezone(BANGKOK_TZ)
        self._consecutive_429 += 1
        # Exponential backoff: 15m, 30m, 60m, max 120m
        pause_minutes = min(120, 15 * (2 ** (self._consecutive_429 - 1)))
        self.backoff_until = now + timedelta(minutes=pause_minutes)
        logger.warning(
            "429 / Rate Limit detected (#%d). Pausing AI calls for %d minutes (until %s).",
            self._consecutive_429,
            pause_minutes,
            self.backoff_until.strftime("%H:%M:%S"),
        )
        return self.backoff_until

    def quota_label(self) -> str:
        now = self._now_fn().astimezone(BANGKOK_TZ)
        self._reset_if_new_day(now)
        return f"AI Calls Today: {self.calls_today}/{self.max_calls_per_day}"


class AgentBrain:
    """Calls Gemini Flash-Lite with Dynamic Risk, Strategy Review, and API Rate Limit Guard."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        dry_run: bool = False,
        rate_guard: APIRateLimitGuard | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.dry_run = dry_run or not bool(api_key)
        self.rate_guard = rate_guard or APIRateLimitGuard()
        self._client = genai.Client(api_key=api_key) if (api_key and not self.dry_run) else None

    @staticmethod
    def compress_news(snapshot: MarketSnapshot, max_items: int = 6) -> list[str]:
        """Deduplicates and trims news headlines to 5-8 concise items to save tokens."""
        seen: set[str] = set()
        compressed: list[str] = []
        for item in snapshot.news:
            title = " ".join(item.title.split()).strip()
            if not title:
                continue
            key = title.lower()[:60]
            if key in seen:
                continue
            seen.add(key)
            compressed.append(f"[{item.source}] {title[:110]}")
            if len(compressed) >= max_items:
                break
        return compressed

    def decide(
        self,
        snapshot: MarketSnapshot,
        balance_thb: float,
        active_strategy: Strategy | None,
        verified_skills: list[dict[str, Any]],
        recent_failures: list[str],
    ) -> TradeDecision:
        if self.dry_run or self._client is None:
            return self._mock_decide(snapshot, balance_thb)

        allowed, guard_reason = self.rate_guard.can_call()
        if not allowed:
            logger.info("AI call skipped by Rate Limit Guard: %s", guard_reason)
            return TradeDecision(
                action="HOLD",
                amount_thb=0.0,
                stop_loss_pct=1.5,
                take_profit_pct=3.0,
                market_regime="SIDEWAYS",
                reason=f"ข้ามการเรียก AI ({guard_reason}) — ถือเงินสดรอดูจังหวะ",
                is_mock=True,
            )

        prompt = self._build_user_prompt(
            snapshot=snapshot,
            balance_thb=balance_thb,
            active_strategy=active_strategy,
            verified_skills=verified_skills,
            recent_failures=recent_failures,
        )

        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            self.rate_guard.record_call()
            raw_text = (response.text or "").strip()
            return self._parse_decision(raw_text, balance_thb)
        except Exception as exc:
            self._handle_api_exception(exc)
            return TradeDecision(
                action="HOLD",
                amount_thb=0.0,
                stop_loss_pct=1.5,
                take_profit_pct=3.0,
                market_regime="SIDEWAYS",
                reason=f"Fallback HOLD due to AI error: {exc}",
                is_mock=True,
            )

    def review_strategy_health(
        self,
        strategy: Strategy,
        failure_reasons: list[str],
    ) -> StrategyReview:
        """Asks Gemini to evaluate a struggling strategy and decide KEEP / ADJUST / SUSPEND / ARCHIVE."""
        if self.dry_run or self._client is None:
            return self._mock_review_strategy(strategy, failure_reasons)

        allowed, guard_reason = self.rate_guard.can_call(strategy_review_id=strategy.id)
        if not allowed:
            logger.info("Strategy review skipped by Rate Limit Guard: %s", guard_reason)
            return StrategyReview(
                decision="SUSPEND",
                cooldown_hours=2,
                reason=f"พักกลยุทธ์ชั่วคราว 2 ชม. เนื่องจากติดข้อจำกัดโควตา AI ({guard_reason})",
                is_mock=True,
            )

        prompt = (
            "คุณคือ Risk & Strategy Reviewer ของบอทเทรดทุน 1,000 บาท\n"
            f"กลยุทธ์ '{strategy.name}' (ID {strategy.id}) เพิ่งแพ้ติดกัน {strategy.consecutive_losses} ครั้ง\n"
            f"สถิติรวม: ชนะ {strategy.wins} / แพ้ {strategy.losses} | กำไรสุทธิ {strategy.net_pnl:.2f} บาท\n"
            f"กติกาเดิม: {json.dumps(strategy.json_rules, ensure_ascii=False)}\n"
            f"บทเรียนที่พลาดล่าสุด:\n" + "\n".join(f"- {r}" for r in failure_reasons[:5]) + "\n\n"
            "จงวิเคราะห์และตอบเป็น JSON เท่านั้น โดยมีฟิลด์:\n"
            '- decision: "KEEP" | "ADJUST" | "SUSPEND" | "ARCHIVE"\n'
            "- new_rules: (ใส่เฉพาะเมื่อเลือก ADJUST) object ที่มี max_position_pct, default_sl_pct, default_tp_pct\n"
            "- cooldown_hours: (ใส่เฉพาะเมื่อเลือก SUSPEND) จำนวนชั่วโมงพัก 1-12\n"
            "- reason: เหตุผลภาษาไทยสั้นๆ ชัดเจน"
        )

        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            self.rate_guard.record_call(strategy_review_id=strategy.id)
            data = json.loads((response.text or "{}").strip())
            decision = str(data.get("decision", "SUSPEND")).upper()
            if decision not in VALID_REVIEW_DECISIONS:
                decision = "SUSPEND"

            cooldown_h = max(1, min(12, int(data.get("cooldown_hours", 2))))
            new_rules = data.get("new_rules") if isinstance(data.get("new_rules"), dict) else None
            reason = str(data.get("reason", "AI ประเมินสถานะกลยุทธ์เรียบร้อย"))[:400]
            return StrategyReview(
                decision=decision,  # type: ignore[arg-type]
                reason=reason,
                new_rules=new_rules,
                cooldown_hours=cooldown_h,
                is_mock=False,
            )
        except Exception as exc:
            self._handle_api_exception(exc)
            return StrategyReview(
                decision="SUSPEND",
                cooldown_hours=2,
                reason=f"พักกลยุทธ์ชั่วคราว 2 ชม. เนื่องจากเรียก AI Review ไม่สำเร็จ: {exc}",
                is_mock=True,
            )

    def consolidate_skills(self, skills: list[Strategy]) -> dict[str, Any]:
        """Merges weekly skills into a Master Skill rule set (AI or deterministic fallback)."""
        if self.dry_run or self._client is None or not skills:
            return self._mock_consolidate_skills(skills)

        allowed, _ = self.rate_guard.can_call()
        if not allowed:
            return self._mock_consolidate_skills(skills)

        skill_summaries = [
            {
                "name": s.name,
                "regime": s.market_regime,
                "wins": s.wins,
                "losses": s.losses,
                "net_pnl": s.net_pnl,
                "rules": s.json_rules,
            }
            for s in skills
        ]
        prompt = (
            "Consolidate the best parts of these weekly trading strategies into one Master Skill JSON.\n"
            "Return JSON with keys: name, market_regime (UPTREND/DOWNTREND/SIDEWAYS/HIGH_VOLATILITY), "
            "json_rules (object with max_position_pct, default_sl_pct, default_tp_pct, notes).\n"
            f"Strategies:\n{json.dumps(skill_summaries, ensure_ascii=False)}"
        )
        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            self.rate_guard.record_call()
            data = json.loads((response.text or "{}").strip())
            regime = data.get("market_regime", "SIDEWAYS")
            if regime not in VALID_REGIMES:
                regime = "SIDEWAYS"
            return {
                "name": str(data.get("name", "Weekly Master Skill"))[:140],
                "market_regime": regime,
                "json_rules": data.get("json_rules", {"max_position_pct": 0.2, "default_sl_pct": 1.5, "default_tp_pct": 3.0}),
            }
        except Exception as exc:
            self._handle_api_exception(exc)
            return self._mock_consolidate_skills(skills)

    def _handle_api_exception(self, exc: Exception) -> None:
        msg = str(exc)
        if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "Too Many Requests" in msg:
            self.rate_guard.record_rate_limit_error()
        else:
            logger.warning("Gemini API call failed (%s); falling back safely.", exc)

    def _build_user_prompt(
        self,
        snapshot: MarketSnapshot,
        balance_thb: float,
        active_strategy: Strategy | None,
        verified_skills: list[dict[str, Any]],
        recent_failures: list[str],
    ) -> str:
        strategy_info = (
            f"{active_strategy.name} (Regime: {active_strategy.market_regime}, "
            f"W/L: {active_strategy.wins}/{active_strategy.losses}, Net: {active_strategy.net_pnl:.2f} THB)"
            if active_strategy
            else "None"
        )
        skills_text = json.dumps(verified_skills[:3], ensure_ascii=False) if verified_skills else "None yet"
        failures_text = "\n".join(f"- {f}" for f in recent_failures[:3]) if recent_failures else "None yet"
        compact_news = "\n".join(f"- {line}" for line in self.compress_news(snapshot, max_items=6)) or "- No recent news."

        atr_pct = (snapshot.atr_14 / snapshot.price_usdt * 100.0) if snapshot.price_usdt > 0 else 0.0
        ema_bias = "BULLISH (EMA20 > EMA50)" if snapshot.ema_20 > snapshot.ema_50 else "BEARISH (EMA20 <= EMA50)"
        return (
            f"Current Balance: {balance_thb:.2f} THB\n"
            f"Market Data ({snapshot.symbol}):\n"
            f"- Price: {snapshot.price_usdt} USDT\n"
            f"- 24h Change: {snapshot.price_change_24h_pct}%\n"
            f"- 24h High/Low: {snapshot.high_24h} / {snapshot.low_24h}\n"
            f"- 24h Volatility: {snapshot.volatility_pct}%\n\n"
            f"Technical Indicators (1h):\n"
            f"- EMA 20: {snapshot.ema_20} | EMA 50: {snapshot.ema_50} ({ema_bias})\n"
            f"- RSI (14): {snapshot.rsi_14}\n"
            f"- ATR (14): {snapshot.atr_14} USDT ({atr_pct:.2f}% of price)\n\n"
            f"Compressed News (Top Headlines):\n{compact_news}\n\n"
            f"Active Strategy: {strategy_info}\n"
            f"Verified Skills: {skills_text}\n"
            f"Recent Failure Lessons (DO NOT REPEAT):\n{failures_text}\n\n"
            "Use Dynamic Risk (choose max_position_pct, stop_loss_pct, take_profit_pct suited for EMA/RSI/ATR + news; "
            "remember round-trip cost is 0.2% fee + 0.1% slippage) and return strict JSON."
        )

    def _parse_decision(self, raw_text: str, balance_thb: float) -> TradeDecision:
        data = json.loads(raw_text)
        action = str(data.get("action", "HOLD")).upper()
        if action not in VALID_ACTIONS:
            action = "HOLD"

        regime = str(data.get("market_regime", "SIDEWAYS")).upper()
        if regime not in VALID_REGIMES:
            regime = "SIDEWAYS"

        max_pos_pct = float(data.get("max_position_pct", 0.20))
        max_pos_pct = max(0.0, min(0.30, max_pos_pct))

        amount_thb = float(data.get("amount_thb", 0.0))
        if action == "HOLD":
            amount_thb = 0.0
        else:
            if amount_thb <= 0 and max_pos_pct > 0:
                amount_thb = balance_thb * max_pos_pct
            amount_thb = max(0.0, min(amount_thb, balance_thb * 0.30))

        sl_pct = max(0.5, min(10.0, float(data.get("stop_loss_pct", 1.5))))
        tp_pct = max(0.5, min(25.0, float(data.get("take_profit_pct", 3.0))))
        reason = str(data.get("reason", "No reason provided."))[:500]
        market_mood = str(data.get("market_mood", ""))[:200] or "ตลาดกำลังเคลื่อนไหวตามกรอบ"
        reasoning_human = str(data.get("reasoning_human", ""))[:800] or reason

        return TradeDecision(
            action=action,  # type: ignore[arg-type]
            amount_thb=round(amount_thb, 2),
            stop_loss_pct=round(sl_pct, 2),
            take_profit_pct=round(tp_pct, 2),
            market_regime=regime,  # type: ignore[arg-type]
            reason=reason,
            is_mock=False,
            market_mood=market_mood,
            technique_used="ดูแนวโน้ม EMA 20/50 + RSI + ATR + ข่าว RSS",
            reasoning_human=reasoning_human,
        )

    @staticmethod
    def _mock_decide(snapshot: MarketSnapshot, balance_thb: float) -> TradeDecision:
        vol = snapshot.volatility_pct
        chg = snapshot.price_change_24h_pct

        if vol > 5.0:
            msg = "[MOCK] ตลาดผันผวนสูงเกินไป (>5%) เลือกถือเงินสดรอความชัดเจนเพื่อรักษาทุน 1,000 บาท"
            return TradeDecision(
                action="HOLD",
                amount_thb=0.0,
                stop_loss_pct=1.5,
                take_profit_pct=3.0,
                market_regime="HIGH_VOLATILITY",
                reason=msg,
                is_mock=True,
                market_mood="ตลาดผันผวนแรงและยังไม่นิ่ง",
                reasoning_human="ช่วงนี้ราคาเหวี่ยงแรงเกินไป เลยเลือกถือเงินสดไว้ก่อนเพื่อไม่ให้พอร์ตโดนลากขาดทุนหนักครับ",
            )
        if chg >= 1.5:
            amt = round(min(balance_thb * 0.20, 200.0), 2)
            msg = f"[MOCK] แนวโน้มขาขึ้นชัด (+{chg:.2f}%) เข้าซื้อแบบระมัดระวัง {amt:.2f} บาท ตั้ง SL 1.5%"
            return TradeDecision(
                action="BUY",
                amount_thb=amt,
                stop_loss_pct=1.5,
                take_profit_pct=3.5,
                market_regime="UPTREND",
                reason=msg,
                is_mock=True,
                market_mood="โมเมนตัมขาขึ้นเริ่มชัด",
                reasoning_human=f"ราคาขยับขึ้นสวย เลยแบ่งเงินมาลองซื้อ {amt:.2f} บาท พร้อมตั้งจุดตัดขาดทุนไว้ที่ 1.5% และเป้ากำไร 3.5% ครับ",
            )
        if chg <= -2.0:
            amt = round(min(balance_thb * 0.15, 150.0), 2)
            msg = f"[MOCK] แรงขายชัดเจน ({chg:.2f}%) เปิดสถานะขายขนาดเล็ก {amt:.2f} บาท พร้อม SL 1.5%"
            return TradeDecision(
                action="SELL",
                amount_thb=amt,
                stop_loss_pct=1.5,
                take_profit_pct=3.0,
                market_regime="DOWNTREND",
                reason=msg,
                is_mock=True,
                market_mood="แรงขายกดดันต่อเนื่อง",
                reasoning_human=f"ตลาดมีแรงเทขายชัด เลยเปิดฝั่งขายเบาๆ {amt:.2f} บาท และกันพลาดไว้ที่ 1.5% ครับ",
            )
        msg = "[MOCK] ตลาดแกว่งตัวออกข้างยังไม่ชัดเจน เลือก HOLD ถือเงินสดปลอดภัยกว่า"
        return TradeDecision(
            action="HOLD",
            amount_thb=0.0,
            stop_loss_pct=1.5,
            take_profit_pct=3.0,
            market_regime="SIDEWAYS",
            reason=msg,
            is_mock=True,
            market_mood="ตลาดนิ่ง แกว่งออกข้าง",
            reasoning_human="ราคายังไม่เลือกทางชัดเจน เลยขอนั่งดูเฉยๆ ถือเงินสดไว้รอจังหวะชัวร์กว่านี้ครับ",
        )

    @staticmethod
    def _mock_review_strategy(strategy: Strategy, failure_reasons: list[str]) -> StrategyReview:
        if strategy.net_pnl < -80.0 and strategy.losses >= 4:
            return StrategyReview(
                decision="ARCHIVE",
                reason="[MOCK] ขาดทุนสะสมมากเกินไป แนะนำเลิกใช้กลยุทธ์นี้และสร้างกลยุทธ์ใหม่",
                is_mock=True,
            )
        if strategy.wins >= 2:
            return StrategyReview(
                decision="ADJUST",
                new_rules={"max_position_pct": 0.15, "default_sl_pct": 1.2, "default_tp_pct": 2.8},
                reason="[MOCK] กลยุทธ์เคยทำกำไรได้ แนะนำลดขนาดไม้และกระชับ Stop Loss แทนการพักยาว",
                is_mock=True,
            )
        return StrategyReview(
            decision="SUSPEND",
            cooldown_hours=2,
            reason=f"[MOCK] พักกลยุทธ์ชั่วคราว 2 ชม. เพื่อรอดูจังหวะตลาดใหม่ (อ้างอิง: {len(failure_reasons)} บทเรียน)",
            is_mock=True,
        )

    @staticmethod
    def _mock_consolidate_skills(skills: list[Strategy]) -> dict[str, Any]:
        if not skills:
            return {
                "name": "Master Conservative Baseline",
                "market_regime": "SIDEWAYS",
                "json_rules": {
                    "max_position_pct": 0.20,
                    "default_sl_pct": 1.5,
                    "default_tp_pct": 3.0,
                    "prefer_hold_on_uncertainty": True,
                },
            }
        best = max(skills, key=lambda s: (s.net_pnl, s.wins - s.losses))
        return {
            "name": f"Master Skill ({best.market_regime})",
            "market_regime": best.market_regime,
            "json_rules": {
                "max_position_pct": 0.20,
                "default_sl_pct": best.json_rules.get("default_sl_pct", 1.5),
                "default_tp_pct": best.json_rules.get("default_tp_pct", 3.0),
                "merged_from_count": len(skills),
                "best_source": best.name,
            },
        }
