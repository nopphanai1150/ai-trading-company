from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from google import genai
from google.genai import types

from src.storage import StorageBackend

logger = logging.getLogger(__name__)

TEST_KEYWORDS = ("test", "ทดสอบ")


def _contains_test_keyword(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.lower()
    return any(kw in lowered for kw in TEST_KEYWORDS)


def filter_manual_actions(actions: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Filters manual_action_logs for weekly review:
    - Excludes any row whose reason contains 'test' or 'ทดสอบ' (case-insensitive) and counts them in excluded_test_count.
    - Separates rows where reason is NULL/empty (pending) without sending empty reasons for reasoning analysis.
    """
    valid_actions: list[dict[str, Any]] = []
    excluded_test_count = 0
    pending_reason_count = 0

    for row in actions:
        reason = row.get("reason")
        reason_str = str(reason).strip() if reason is not None else ""
        if reason_str and _contains_test_keyword(reason_str):
            excluded_test_count += 1
            continue
        if not reason_str:
            pending_reason_count += 1
            continue
        valid_actions.append(row)

    return {
        "valid_actions": valid_actions,
        "excluded_test_count": excluded_test_count,
        "pending_reason_count": pending_reason_count,
        "total_manual_actions": len(valid_actions),
    }


def _serialize_rows(rows: list[dict[str, Any]], limit: int = 40) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows[:limit]:
        clean: dict[str, Any] = {}
        for k, v in r.items():
            if isinstance(v, datetime):
                clean[k] = v.isoformat()
            else:
                clean[k] = v
        out.append(clean)
    return out


def _build_mock_review(
    filtered: dict[str, Any],
    trades: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
) -> tuple[str, str]:
    valid_actions = filtered["valid_actions"]
    closed_trades = [t for t in trades if t.get("status") == "CLOSED"]
    total_pnl = sum(float(t.get("pnl_thb") or 0.0) for t in closed_trades)
    skip_count = sum(1 for d in decisions if d.get("skip_reason"))

    summary_text = (
        f"สรุปผลรอบ 7 วันล่าสุด: มีการกระทำของคนที่มีเหตุผลครบ {len(valid_actions)} รายการ "
        f"(ตัดรายการทดสอบออก {filtered['excluded_test_count']} รายการ, รอกรอกเหตุผล {filtered['pending_reason_count']} รายการ), "
        f"เทรดทั้งหมด {len(trades)} ไม้ (ปิดแล้ว {len(closed_trades)} ไม้, กำไร/ขาดทุนรวม {total_pnl:+,.2f} บาท), "
        f"และบอทข้ามรอบ/HOLD {skip_count} ครั้ง"
    )
    balance_findings = (
        "จุดสมดุลที่แนะนำ: ให้บอทเฝ้า TP/SL และกรองตลาดอัตโนมัติเป็นหลัก "
        "ส่วนคนควรแทรกแซงเฉพาะช่วงข่าวแรงหรือปรับกรอบเวลาเมื่อตลาดเปลี่ยนสภาวะชัดเจน พร้อมบันทึกเหตุผลทุกครั้ง"
    )
    return summary_text, balance_findings


def run_weekly_review(
    storage: StorageBackend,
    api_key: str = "",
    model: str = "gemini-2.5-flash",
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    week_end = now or datetime.now(timezone.utc)
    week_start = week_end - timedelta(days=7)

    manual_actions = storage.get_manual_actions_since(week_start)
    trades = storage.get_trades_since(week_start)
    decisions = storage.get_decision_logs_since(week_start)

    filtered = filter_manual_actions(manual_actions)

    summary_text = ""
    balance_findings = ""

    if dry_run or not api_key.strip():
        summary_text, balance_findings = _build_mock_review(filtered, trades, decisions)
    else:
        prompt = (
            "คุณคือ AI โค้ชการเทรดและนักวิเคราะห์พฤติกรรม Human-in-the-Loop\n"
            "วิเคราะห์ข้อมูลรอบ 7 วันล่าสุดต่อไปนี้เป็นภาษาไทยที่กระชับ ชัดเจน และนำไปปรับปรุงได้จริง:\n"
            "1. พฤติกรรมการเทรดเองของคน vs การตัดสินใจของ AI\n"
            "2. ความแม่นยำของการเปลี่ยนเวลาเทรด (CHANGE_SCHEDULE) และจุด Stop Loss (SET_STOP_LOSS / CLOSE_STOP_LOSS)\n"
            "3. ข้อเสนอแนะเพื่อพัฒนาและหาจุดสมดุลระหว่างบอทกับคน\n\n"
            f"ข้อมูลการกระทำของคน (ที่ผ่านการกรองแล้ว, ตัด test/ทดสอบ ออก {filtered['excluded_test_count']} รายการ, "
            f"รอกรอกเหตุผล {filtered['pending_reason_count']} รายการ):\n"
            f"{json.dumps(_serialize_rows(filtered['valid_actions']), ensure_ascii=False)}\n\n"
            f"รายการเทรดในรอบ 7 วัน:\n{json.dumps(_serialize_rows(trades), ensure_ascii=False)}\n\n"
            f"บันทึกการตัดสินใจ AI และ skip_reason:\n{json.dumps(_serialize_rows(decisions), ensure_ascii=False)}\n\n"
            'ตอบกลับเป็น JSON เท่านั้น: {"summary_text": "...", "balance_findings": "..."}'
        )
        try:
            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.3,
                    response_mime_type="application/json",
                ),
            )
            payload = json.loads((resp.text or "{}").strip())
            summary_text = str(payload.get("summary_text", "")).strip()
            balance_findings = str(payload.get("balance_findings", "")).strip()
        except Exception as exc:
            logger.warning("Gemini weekly review failed (%s); falling back to deterministic summary.", exc)

        if not summary_text:
            summary_text, balance_findings = _build_mock_review(filtered, trades, decisions)

    review_id = storage.save_weekly_review(
        week_start=week_start,
        week_end=week_end,
        summary_text=summary_text,
        balance_findings=balance_findings,
        total_manual_actions=filtered["total_manual_actions"],
        excluded_test_count=filtered["excluded_test_count"],
    )
    return {
        "id": review_id,
        "week_start": week_start,
        "week_end": week_end,
        "summary_text": summary_text,
        "balance_findings": balance_findings,
        "total_manual_actions": filtered["total_manual_actions"],
        "excluded_test_count": filtered["excluded_test_count"],
        "pending_reason_count": filtered["pending_reason_count"],
    }
