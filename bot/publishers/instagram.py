# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List

import requests

from bot.config import BotConfig
from bot.publishers.base import BasePublisher, PublishResult, retry_call
from bot.publishers.staging import VideoStagingManager

logger = logging.getLogger("redditbot.instagram")


class InstagramPublisher(BasePublisher):
    platform_name = "instagram"

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg
        self.staging = VideoStagingManager(cfg)

    def is_enabled(self) -> bool:
        return bool(self.cfg.platforms.instagram.enabled)

    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        if not self.is_enabled():
            return PublishResult(self.platform_name, "skipped")

        ig_cfg = self.cfg.platforms.instagram
        if not ig_cfg.ig_user_id or not ig_cfg.ig_access_token:
            return PublishResult(
                self.platform_name,
                "failed",
                error="Brak IG_USER_ID lub IG_ACCESS_TOKEN w .env",
            )

        staged = None
        try:
            staged = self.staging.stage_file(video_path)
            base_api = f"https://graph.facebook.com/{ig_cfg.graph_api_version}"

            meta = story_row.get("metadata") or {}
            ig_tags: List[str] = list(meta.get("ig_hashtags") or ["redditstories", "reels", "storytime"])
            hashtags_str = " ".join(f"#{t.lstrip('#')}" for t in ig_tags[:8])
            caption = f"{meta.get('ig_caption') or story_row.get('hook') or ''}\n\n{hashtags_str}".strip()

            # Krok 1: Utwórz kontener Reels
            def _create_container() -> str:
                resp = requests.post(
                    f"{base_api}/{ig_cfg.ig_user_id}/media",
                    data={
                        "media_type": "REELS",
                        "video_url": staged.public_url,
                        "caption": caption[:2200],
                        "share_to_feed": "true" if ig_cfg.share_to_feed else "false",
                        "access_token": ig_cfg.ig_access_token,
                    },
                    timeout=45,
                )
                resp.raise_for_status()
                payload = resp.json()
                if "id" not in payload:
                    raise RuntimeError(f"Brak container_id z Meta API: {payload}")
                return str(payload["id"])

            container_id = retry_call(_create_container, attempts=3, base_delay=3.0, label="ig.create_container")

            # Krok 2: Polling statusu przetwarzania przez Meta
            deadline = time.time() + 240
            while time.time() < deadline:
                status_resp = requests.get(
                    f"{base_api}/{container_id}",
                    params={"fields": "status_code,status", "access_token": ig_cfg.ig_access_token},
                    timeout=20,
                )
                status_resp.raise_for_status()
                s_data = status_resp.json()
                code = s_data.get("status_code")
                if code == "FINISHED":
                    break
                if code in {"ERROR", "EXPIRED"}:
                    raise RuntimeError(f"Błąd przetwarzania Reels przez Meta: {s_data}")
                time.sleep(6)
            else:
                raise TimeoutError("Przekroczono czas oczekiwania na przetworzenie Instagram Reels.")

            # Krok 3: Publikacja
            pub_resp = requests.post(
                f"{base_api}/{ig_cfg.ig_user_id}/media_publish",
                data={"creation_id": container_id, "access_token": ig_cfg.ig_access_token},
                timeout=45,
            )
            pub_resp.raise_for_status()
            media_id = str(pub_resp.json()["id"])
            logger.info("Opublikowano Instagram Reel: media_id=%s", media_id)

            # Krok 4: Opcjonalny pierwszy komentarz
            pinned = str(meta.get("pinned_comment") or "").strip()
            if ig_cfg.post_first_comment and pinned:
                try:
                    requests.post(
                        f"{base_api}/{media_id}/comments",
                        data={"message": pinned, "access_token": ig_cfg.ig_access_token},
                        timeout=20,
                    )
                except Exception as exc:
                    logger.warning("Nie dodano komentarza IG: %s", exc)

            return PublishResult(self.platform_name, "published", external_id=media_id)
        except Exception as exc:
            logger.error("Błąd publikacji Instagram Reels: %s", exc)
            return PublishResult(self.platform_name, "failed", error=str(exc))
        finally:
            if staged is not None:
                self.staging.cleanup_staged(staged)
