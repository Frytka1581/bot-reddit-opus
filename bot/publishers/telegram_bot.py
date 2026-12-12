# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List

import requests

from bot.config import BotConfig
from bot.publishers.base import PublishResult

logger = logging.getLogger("redditbot.telegram")


class TelegramNotifier:
    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    @property
    def enabled(self) -> bool:
        tg = self.cfg.platforms.telegram
        return bool(tg.enabled and tg.bot_token and tg.chat_id)

    def send_message(self, text: str) -> None:
        if not self.enabled:
            return
        tg = self.cfg.platforms.telegram
        try:
            requests.post(
                f"https://api.telegram.org/bot{tg.bot_token}/sendMessage",
                data={"chat_id": tg.chat_id, "text": text[:4000]},
                timeout=20,
            )
        except Exception as exc:
            logger.warning("Nie udało się wysłać wiadomości Telegram: %s", exc)

    def send_run_report(
        self,
        *,
        video_path: Path,
        duration_sec: float,
        story_row: Dict[str, Any],
        results: List[PublishResult],
    ) -> None:
        if not self.enabled:
            return
        tg = self.cfg.platforms.telegram
        status_lines = [f"- {r.platform}: {r.status}" + (f" ({r.external_url or r.external_id})" if (r.external_url or r.external_id) else "") + (f" [ERR: {r.error}]" if r.error else "") for r in results]
        meta = story_row.get("metadata") or {}
        tt_tags = " ".join(f"#{t}" for t in meta.get("tiktok_hashtags", []))
        msg = (
            f"🎬 Nowe wideo gotowe ({duration_sec:.1f}s)\n"
            f"Nisza: {story_row.get('niche')} | Part {story_row.get('part_number', 1)}\n"
            f"Tytuł: {story_row.get('title')}\n\n"
            f"Wyniki publikacji:\n" + ("\n".join(status_lines) if status_lines else "- Brak włączonych platform (tryb draft)")
            + f"\n\n📋 TikTok/IG Caption:\n{meta.get('tiktok_caption', '')} {tt_tags}"
            + f"\n💬 Pinned comment:\n{meta.get('pinned_comment', '')}"
        )

        # Wysyłamy plik MP4 (do 50 MB limit Telegram Bot API) jeśli użytkownik potrzebuje draftu na telefon
        size_mb = video_path.stat().st_size / (1024 * 1024) if video_path.exists() else 999
        if tg.send_video_on_draft and video_path.exists() and size_mb <= 49.0:
            try:
                with open(video_path, "rb") as vf:
                    resp = requests.post(
                        f"https://api.telegram.org/bot{tg.bot_token}/sendVideo",
                        data={"chat_id": tg.chat_id, "caption": msg[:1000]},
                        files={"video": (video_path.name, vf, "video/mp4")},
                        timeout=120,
                    )
                if resp.status_code == 200:
                    if len(msg) > 1000:
                        self.send_message(msg)
                    return
            except Exception as exc:
                logger.warning("Nie udało się wysłać wideo na Telegram: %s", exc)

        self.send_message(msg)
