from __future__ import annotations

import logging
import os

import requests

logger = logging.getLogger(__name__)

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


def _get_secret(name: str) -> str:
    val = os.getenv(name, "").strip()
    if val:
        return val
    try:
        import streamlit as st

        return str(st.secrets.get(name, "")).strip()
    except Exception:
        return ""


def send_alert(message: str, level: str = "INFO") -> bool:
    """
    Sends an alert to Discord Webhook and/or Telegram Bot if configured via env vars or Streamlit secrets.
    Never raises on network/config errors so trading loop stays resilient.
    """
    level_upper = level.upper()
    prefix = {"ERROR": "🚨 [ERROR]", "WARNING": "⚠️ [WARNING]", "SUCCESS": "✅ [SUCCESS]"}.get(
        level_upper, "ℹ️ [INFO]"
    )
    formatted = f"{prefix} {message}"

    discord_url = _get_secret("DISCORD_WEBHOOK_URL")
    tg_token = _get_secret("TELEGRAM_BOT_TOKEN")
    tg_chat_id = _get_secret("TELEGRAM_CHAT_ID")
    dry_run = _get_secret("DRY_RUN").lower() in ("1", "true", "yes")

    if dry_run and not (discord_url or (tg_token and tg_chat_id)):
        logger.info("[ALERT MOCK] %s", formatted)
        return True

    sent_any = False
    if discord_url:
        try:
            resp = requests.post(discord_url, json={"content": formatted[:1950]}, timeout=8)
            resp.raise_for_status()
            sent_any = True
        except Exception as exc:
            logger.warning("Discord alert failed: %s", exc)

    if tg_token and tg_chat_id:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat_id, "text": formatted[:4000]},
                timeout=8,
            )
            resp.raise_for_status()
            sent_any = True
        except Exception as exc:
            logger.warning("Telegram alert failed: %s", exc)

    if not discord_url and not (tg_token and tg_chat_id):
        logger.debug("No Discord/Telegram alert channel configured; logged locally: %s", formatted)

    return sent_any


class LineNotifier:
    """Sends daily summary messages via LINE Messaging API, or logs in Dry-Run mode."""

    def __init__(self, channel_access_token: str, user_id: str, dry_run: bool = False) -> None:
        self.token = channel_access_token
        self.user_id = user_id
        self.dry_run = dry_run or not (channel_access_token and user_id)

    def send_message(self, text: str) -> bool:
        if self.dry_run:
            logger.info("[LINE MOCK] Daily Report:\n%s", text)
            return True

        try:
            resp = requests.post(
                LINE_PUSH_URL,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
                json={
                    "to": self.user_id,
                    "messages": [{"type": "text", "text": text[:4900]}],
                },
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.error("Failed to send LINE message: %s", exc)
            return False
