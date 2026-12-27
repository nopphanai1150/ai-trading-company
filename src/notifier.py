from __future__ import annotations

import logging
import requests

logger = logging.getLogger(__name__)

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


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
