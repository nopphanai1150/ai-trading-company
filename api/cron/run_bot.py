from __future__ import annotations

import hmac
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from main import build_orchestrator  # noqa: E402

BANGKOK_TZ = timezone(timedelta(hours=7))


def _is_authorized(headers: dict[str, str], cron_secret: str) -> bool:
    if not cron_secret:
        return False
    auth_header = ""
    for key, val in headers.items():
        if key.lower() == "authorization":
            auth_header = val.strip()
            break
    expected = f"Bearer {cron_secret}"
    return hmac.compare_digest(auth_header, expected)


def execute_cron_request(
    headers: dict[str, str],
    force_mock: bool = False,
    force_sqlite: bool = False,
) -> tuple[int, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    cron_secret = os.getenv("CRON_SECRET", "").strip()

    if not cron_secret:
        return 500, {
            "status": "ERROR",
            "message": "CRON_SECRET is not configured",
            "timestamp": now.isoformat(),
        }

    if not _is_authorized(headers, cron_secret):
        return 401, {
            "status": "ERROR",
            "message": "Unauthorized",
            "timestamp": now.isoformat(),
        }

    orchestrator = build_orchestrator(force_mock=force_mock, force_sqlite=force_sqlite)
    storage = orchestrator.storage
    log_id = storage.create_scheduler_log(
        job_name="run_bot",
        status="RUNNING",
        message="Cron job started",
    )

    try:
        active_runner = storage.get_active_runner()
        if active_runner != "server":
            skip_reason = f"active_runner ไม่ตรงกับฝั่งที่รัน (active_runner={active_runner}, runner=server)"
            storage.add_decision_log(
                action="ข้ามการเรียก AI (RUNNER)",
                market_mood="-",
                technique_used="Dual-Mode Runner Guard",
                reasoning_human=skip_reason,
                pnl_thb=None,
                skip_reason=skip_reason,
            )
            storage.finish_scheduler_log(log_id, status="SKIPPED", message=skip_reason)
            return 200, {
                "status": "SKIPPED",
                "message": skip_reason,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        _, next_run_at = storage.get_schedule_settings()
        if next_run_at is not None and now < next_run_at:
            remaining = next_run_at - now
            mins = max(1, int(remaining.total_seconds() // 60))
            next_bkk = next_run_at.astimezone(BANGKOK_TZ).strftime("%Y-%m-%d %H:%M +07")
            skip_reason = f"ยังไม่ถึงเวลาเทรดรอบถัดไปที่ตั้งไว้ ({next_bkk}, เหลืออีก {mins} นาที)"
            storage.add_decision_log(
                action="ข้ามการเรียก AI (SCHEDULE)",
                market_mood="-",
                technique_used="Custom Schedule Guard",
                reasoning_human=skip_reason,
                pnl_thb=None,
                skip_reason=skip_reason,
            )
            storage.finish_scheduler_log(log_id, status="SKIPPED", message=skip_reason)
            return 200, {
                "status": "SKIPPED",
                "message": skip_reason,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        result_msg = orchestrator.analyze_and_trade_job()
        orchestrator.check_tp_sl_job()

        is_skipped = (
            result_msg.startswith("Skipped")
            or "COOLDOWN_HOURS" in result_msg
            or "Monthly Max Drawdown" in result_msg
        )
        final_status = "SKIPPED" if is_skipped else "SUCCESS"
        storage.finish_scheduler_log(log_id, status=final_status, message=result_msg)
        return 200, {
            "status": final_status,
            "message": result_msg,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        err_detail = traceback.format_exc()
        storage.finish_scheduler_log(
            log_id,
            status="ERROR",
            message=str(exc),
            error_detail=err_detail,
        )
        return 500, {
            "status": "ERROR",
            "message": str(exc),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


class handler(BaseHTTPRequestHandler):
    """Vercel Python Serverless Function entrypoint."""

    def _handle(self) -> None:
        headers = {k: v for k, v in self.headers.items()}
        status_code, payload = execute_cron_request(headers=headers)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()
