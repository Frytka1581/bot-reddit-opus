# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict

import requests

from bot.config import BotConfig
from bot.publishers.base import BasePublisher, PublishResult, retry_call

logger = logging.getLogger("redditbot.webhook")


class WebhookPublisher(BasePublisher):
    """Uniwersalny bridge REST/Webhook dla Postiz, Upload-Post, n8n lub Make.com."""

    platform_name = "webhook"

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    def is_enabled(self) -> bool:
        return bool(self.cfg.platforms.webhook.enabled)

    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        if not self.is_enabled():
            return PublishResult(self.platform_name, "skipped")

        wh = self.cfg.platforms.webhook
        if not wh.url:
            return PublishResult(self.platform_name, "failed", error="Brak PUBLISH_WEBHOOK_URL w .env")

        meta = story_row.get("metadata") or {}
        payload = {
            "story_id": story_row.get("id"),
            "niche": story_row.get("niche"),
            "title": story_row.get("title"),
            "hook": story_row.get("hook"),
            "part_number": story_row.get("part_number", 1),
            "youtube": {
                "title": meta.get("yt_title"),
                "description": meta.get("yt_description"),
                "tags": meta.get("yt_tags", []),
            },
            "tiktok": {
                "caption": meta.get("tiktok_caption"),
                "hashtags": meta.get("tiktok_hashtags", []),
            },
            "instagram": {
                "caption": meta.get("ig_caption"),
                "hashtags": meta.get("ig_hashtags", []),
            },
            "pinned_comment": meta.get("pinned_comment"),
        }

        headers = {}
        if wh.token:
            headers["Authorization"] = f"Bearer {wh.token}"

        try:
            def _send() -> requests.Response:
                if wh.send_multipart_file:
                    with open(video_path, "rb") as vf:
                        resp = requests.post(
                            wh.url,
                            headers=headers,
                            data={"payload": json.dumps(payload, ensure_ascii=False)},
                            files={"video": (video_path.name, vf, "video/mp4")},
                            timeout=180,
                        )
                else:
                    resp = requests.post(wh.url, headers=headers, json=payload, timeout=60)
                resp.raise_for_status()
                return resp

            resp = retry_call(_send, attempts=3, base_delay=3.0, label="webhook.post")
            ext_id = None
            try:
                ext_id = str(resp.json().get("id") or "")
            except Exception:
                pass
            logger.info("Wysłano pakiet na Webhook (%s)", wh.url)
            return PublishResult(self.platform_name, "published", external_id=ext_id or None)
        except Exception as exc:
            logger.error("Błąd WebhookPublisher: %s", exc)
            return PublishResult(self.platform_name, "failed", error=str(exc))
