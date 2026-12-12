# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import pickle
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from bot.config import BotConfig
from bot.publishers.base import BasePublisher, PublishResult, retry_call

logger = logging.getLogger("redditbot.youtube")

SCOPES_FULL = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


class YouTubePublisher(BasePublisher):
    platform_name = "youtube"

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    def is_enabled(self) -> bool:
        return bool(self.cfg.platforms.youtube.enabled)

    def _token_path(self) -> Path:
        return self.cfg.resolve_path(self.cfg.platforms.youtube.token_file)

    def _legacy_pickle_path(self) -> Path:
        return self.cfg.resolve_path(self.cfg.platforms.youtube.legacy_pickle_file)

    def _secrets_path(self) -> Path:
        return self.cfg.resolve_path(self.cfg.platforms.youtube.client_secrets_file)

    def load_credentials(self) -> Optional[Credentials]:
        token_path = self._token_path()
        creds: Optional[Credentials] = None

        if token_path.exists():
            # Nie wymuszamy SCOPES_FULL, aby zmigrowane tokeny z samym youtube.upload odświeżały się poprawnie
            creds = Credentials.from_authorized_user_file(str(token_path))
        elif self._legacy_pickle_path().exists():
            try:
                with open(self._legacy_pickle_path(), "rb") as f:
                    legacy_creds = pickle.load(f)
                if isinstance(legacy_creds, Credentials):
                    creds = legacy_creds
                    token_path.write_text(creds.to_json(), encoding="utf-8")
                    logger.info("Zmigrowano token YouTube z token.pickle -> token.json")
            except Exception as exc:
                logger.warning("Nie udało się zmigrować token.pickle: %s", exc)

        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), encoding="utf-8")
            logger.info("Odświeżono token YouTube OAuth2.")

        return creds if (creds and creds.valid) else None

    def authorize_interactive(self, headless: bool = False) -> Path:
        secrets_path = self._secrets_path()
        if not secrets_path.exists():
            raise FileNotFoundError(f"Brak pliku {secrets_path} z Google Cloud Console.")

        flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), SCOPES_FULL)
        if headless:
            flow.redirect_uri = "urn:ietf:wg:oauth:2.0:oob"
            auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")
            print("\nOtwórz ten link w przeglądarce i wklej kod autoryzacji:\n" + auth_url)
            code = input("\nKod autoryzacji: ").strip()
            flow.fetch_token(code=code)
            creds = flow.credentials
        else:
            creds = flow.run_local_server(port=0)

        token_path = self._token_path()
        token_path.write_text(creds.to_json(), encoding="utf-8")
        return token_path

    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        if not self.is_enabled():
            return PublishResult(self.platform_name, "skipped")

        try:
            creds = self.load_credentials()
            if creds is None:
                raise RuntimeError(
                    "Brak ważnego tokena YouTube (token.json). Uruchom: python run_bot.py auth youtube"
                )

            youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
            meta = story_row.get("metadata") or {}
            title = str(meta.get("yt_title") or story_row.get("title") or "Reddit Story #shorts")[:95]
            if "#shorts" not in title.lower():
                title = f"{title[:86]} #shorts".strip()

            tags: List[str] = list(meta.get("yt_tags") or ["shorts", "redditstories", "storytime"])
            description = str(meta.get("yt_description") or story_row.get("hook") or "").strip()

            media = MediaFileUpload(str(video_path), chunksize=4 * 1024 * 1024, resumable=True)
            request = youtube.videos().insert(
                part="snippet,status",
                body={
                    "snippet": {
                        "title": title,
                        "description": description,
                        "tags": tags[:15],
                        "categoryId": str(self.cfg.platforms.youtube.category_id),
                    },
                    "status": {
                        "privacyStatus": self.cfg.platforms.youtube.privacy_status,
                        "selfDeclaredMadeForKids": False,
                    },
                },
                media_body=media,
            )

            response = retry_call(request.execute, attempts=3, base_delay=3.0, label="youtube.upload")
            video_id = str(response["id"])
            url = f"https://youtube.com/shorts/{video_id}"
            logger.info("Opublikowano na YouTube Shorts: %s", url)

            # Pierwszy komentarz napędzający dyskusję i retencję
            pinned = str(meta.get("pinned_comment") or "").strip()
            if self.cfg.platforms.youtube.post_pinned_comment and pinned:
                try:
                    youtube.commentThreads().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "videoId": video_id,
                                "topLevelComment": {"snippet": {"textOriginal": pinned}},
                            }
                        },
                    ).execute()
                    logger.info("Dodano komentarz startowy pod YouTube Short %s", video_id)
                except Exception as exc:
                    logger.warning("Nie udało się dodać komentarza YT (sprawdź scope youtube.force-ssl): %s", exc)

            return PublishResult(self.platform_name, "published", external_id=video_id, external_url=url)
        except Exception as exc:
            logger.error("Błąd publikacji YouTube: %s", exc)
            return PublishResult(self.platform_name, "failed", error=str(exc))
