# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from typing import Any, Dict, List

import requests

from bot.config import BotConfig
from bot.publishers.base import BasePublisher, PublishResult

logger = logging.getLogger("redditbot.tiktok")

TIKTOK_API = "https://open.tiktokapis.com/v2"


class TikTokPublisher(BasePublisher):
    platform_name = "tiktok"

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    def is_enabled(self) -> bool:
        return bool(self.cfg.platforms.tiktok.enabled)

    def _load_tokens(self) -> Dict[str, str]:
        tt = self.cfg.platforms.tiktok
        token_file = self.cfg.resolve_path(tt.token_file)
        data: Dict[str, str] = {}
        if token_file.exists():
            try:
                data = json.loads(token_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "access_token": data.get("access_token") or tt.access_token,
            "refresh_token": data.get("refresh_token") or tt.refresh_token,
        }

    def _save_tokens(self, access_token: str, refresh_token: str) -> None:
        token_file = self.cfg.resolve_path(self.cfg.platforms.tiktok.token_file)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(
            json.dumps({"access_token": access_token, "refresh_token": refresh_token}, indent=2),
            encoding="utf-8",
        )

    def _refresh_access_token(self, refresh_token: str) -> str:
        tt = self.cfg.platforms.tiktok
        if not (tt.client_key and tt.client_secret and refresh_token):
            raise RuntimeError("Brak TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET / refresh_token do odświeżenia sesji.")
        resp = requests.post(
            f"{TIKTOK_API}/oauth/token/",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": tt.client_key,
                "client_secret": tt.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        new_access = payload.get("access_token")
        new_refresh = payload.get("refresh_token") or refresh_token
        if not new_access:
            raise RuntimeError(f"TikTok OAuth refresh nie zwrócił access_token: {payload}")
        self._save_tokens(new_access, new_refresh)
        return new_access

    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        if not self.is_enabled():
            return PublishResult(self.platform_name, "skipped")

        tt = self.cfg.platforms.tiktok
        tokens = self._load_tokens()
        access_token = tokens.get("access_token", "")
        refresh_token = tokens.get("refresh_token", "")

        if not access_token and refresh_token:
            access_token = self._refresh_access_token(refresh_token)
        if not access_token:
            return PublishResult(
                self.platform_name,
                "failed",
                error="Brak TIKTOK_ACCESS_TOKEN lub TIKTOK_REFRESH_TOKEN w .env",
            )

        try:
            file_size = video_path.stat().st_size
            chunk_size = min(10 * 1024 * 1024, file_size)
            total_chunks = max(1, math.ceil(file_size / chunk_size))

            meta = story_row.get("metadata") or {}
            tt_tags: List[str] = list(meta.get("tiktok_hashtags") or ["redditstories", "storytime", "fyp"])
            hashtags = " ".join(f"#{t.lstrip('#')}" for t in tt_tags[:5])
            caption = f"{meta.get('tiktok_caption') or story_row.get('hook') or ''} {hashtags}".strip()[:2200]

            mode = tt.publish_mode.lower()
            if mode == "direct":
                init_url = f"{TIKTOK_API}/post/publish/video/init/"
                body: Dict[str, Any] = {
                    "post_info": {
                        "title": caption,
                        "privacy_level": tt.privacy_level,
                        "disable_duet": tt.disable_duet,
                        "disable_stitch": tt.disable_stitch,
                        "disable_comment": tt.disable_comment,
                        "video_cover_timestamp_ms": 1000,
                    },
                    "source_info": {
                        "source": "FILE_UPLOAD",
                        "video_size": file_size,
                        "chunk_size": chunk_size,
                        "total_chunk_count": total_chunks,
                    },
                }
            else:
                # Tryb "inbox" wysyła wideo jako szkic w aplikacji TikTok (nie wymaga audytu Direct Post)
                init_url = f"{TIKTOK_API}/post/publish/inbox/video/init/"
                body = {
                    "source_info": {
                        "source": "FILE_UPLOAD",
                        "video_size": file_size,
                        "chunk_size": chunk_size,
                        "total_chunk_count": total_chunks,
                    }
                }

            headers = {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            }
            init_resp = requests.post(init_url, headers=headers, json=body, timeout=30)
            if init_resp.status_code == 401 and refresh_token:
                access_token = self._refresh_access_token(refresh_token)
                headers["Authorization"] = f"Bearer {access_token}"
                init_resp = requests.post(init_url, headers=headers, json=body, timeout=30)

            init_resp.raise_for_status()
            init_data = init_resp.json().get("data", {})
            publish_id = init_data.get("publish_id")
            upload_url = init_data.get("upload_url")
            if not publish_id or not upload_url:
                raise RuntimeError(f"Nieprawidłowa odpowiedź TikTok init: {init_resp.text}")

            # Upload kawałków (chunked upload)
            with open(video_path, "rb") as f:
                for idx in range(total_chunks):
                    start = idx * chunk_size
                    chunk = f.read(chunk_size)
                    end = start + len(chunk) - 1
                    up_headers = {
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end}/{file_size}",
                    }
                    up_resp = requests.put(upload_url, headers=up_headers, data=chunk, timeout=180)
                    up_resp.raise_for_status()

            # Sprawdzenie statusu
            final_status = "draft" if mode != "direct" else "published"
            for _ in range(15):
                st_resp = requests.post(
                    f"{TIKTOK_API}/post/publish/status/fetch/",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json; charset=UTF-8",
                    },
                    json={"publish_id": publish_id},
                    timeout=20,
                )
                if st_resp.status_code == 200:
                    st_val = st_resp.json().get("data", {}).get("status")
                    if st_val in {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"}:
                        break
                    if st_val == "FAILED":
                        raise RuntimeError(f"TikTok zgłosił błąd publikacji: {st_resp.text}")
                time.sleep(4)

            logger.info("TikTok upload zakończony (%s): publish_id=%s", final_status, publish_id)
            return PublishResult(self.platform_name, final_status, external_id=str(publish_id))
        except Exception as exc:
            logger.error("Błąd publikacji TikTok: %s", exc)
            return PublishResult(self.platform_name, "failed", error=str(exc))
