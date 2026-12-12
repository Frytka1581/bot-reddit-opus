# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from zernio import Zernio

from bot.config import BotConfig
from bot.publishers.base import BasePublisher, PublishResult, retry_call

logger = logging.getLogger("redditbot.zernio")


@dataclass
class ZernioAccount:
    account_id: str
    platform: str
    username: str
    display_name: str
    is_active: bool


def _extract_account_fields(raw: Any) -> Optional[ZernioAccount]:
    if isinstance(raw, dict):
        acc_id = str(raw.get("_id") or raw.get("id") or "").strip()
        platform = str(raw.get("platform") or "").strip().lower()
        username = str(raw.get("username") or "").strip()
        display_name = str(raw.get("displayName") or username).strip()
        is_active = bool(raw.get("isActive", True))
    else:
        acc_id = str(getattr(raw, "field_id", "") or getattr(raw, "_id", "") or getattr(raw, "id", "")).strip()
        plat_obj = getattr(raw, "platform", "")
        platform = str(getattr(plat_obj, "value", plat_obj) or "").strip().lower()
        username = str(getattr(raw, "username", "") or "").strip()
        display_name = str(getattr(raw, "display_name", "") or username).strip()
        is_active = bool(getattr(raw, "is_active", True))

    if not acc_id or not platform:
        return None
    return ZernioAccount(
        account_id=acc_id,
        platform=platform,
        username=username,
        display_name=display_name,
        is_active=is_active,
    )


class ZernioPublisher(BasePublisher):
    """Publikuje wideo przez zunifikowane API Zernio (Instagram Reels, TikTok i opcjonalnie inne)."""

    platform_name = "zernio"

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    def is_enabled(self) -> bool:
        return bool(self.cfg.platforms.zernio.enabled)

    def _client(self) -> Zernio:
        api_key = self.cfg.platforms.zernio.api_key.strip()
        if not api_key:
            raise RuntimeError("Brak ZERNIO_API_KEY w pliku klucze.env / .env")
        return Zernio(api_key=api_key, timeout=60.0)

    def list_connected_accounts(self) -> List[ZernioAccount]:
        client = self._client()
        resp = client.accounts.list_accounts()
        raw_accounts = resp.get("accounts", []) if isinstance(resp, dict) else getattr(resp, "accounts", [])
        accounts: List[ZernioAccount] = []
        for item in raw_accounts:
            parsed = _extract_account_fields(item)
            if parsed is not None:
                accounts.append(parsed)
        return accounts

    def _select_target_accounts(self, accounts: List[ZernioAccount]) -> List[ZernioAccount]:
        zn = self.cfg.platforms.zernio
        active = [a for a in accounts if a.is_active]

        if zn.account_ids:
            wanted_ids = set(zn.account_ids)
            return [a for a in active if a.account_id in wanted_ids]

        if zn.target_platforms:
            wanted_plats = {p.strip().lower() for p in zn.target_platforms if p.strip()}
            return [a for a in active if a.platform in wanted_plats]

        return active

    def _upload_video_presigned(self, client: Zernio, video_path: Path) -> str:
        file_size = video_path.stat().st_size
        presigned = retry_call(
            lambda: client.media.get_media_presigned_url(
                filename=video_path.name,
                content_type="video/mp4",
                size=file_size,
            ),
            attempts=3,
            base_delay=2.0,
            label="zernio.presign",
        )
        upload_url = str(presigned["uploadUrl"])
        public_url = str(presigned["publicUrl"])

        # Bez nagłówka Authorization — R2/S3 presigned URL ma podpis w query string
        def _put_stream() -> None:
            with open(video_path, "rb") as vf:
                put_resp = requests.put(
                    upload_url,
                    data=vf,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(file_size),
                    },
                    timeout=300,
                )
            put_resp.raise_for_status()

        retry_call(_put_stream, attempts=3, base_delay=3.0, label="zernio.put_video")
        logger.info("Wysłano wideo do storage Zernio: %s", public_url)
        return public_url

    def _build_platform_entries(
        self,
        accounts: List[ZernioAccount],
        story_row: Dict[str, Any],
    ) -> tuple[str, List[Dict[str, Any]]]:
        zn = self.cfg.platforms.zernio
        meta = story_row.get("metadata") or {}
        hook = str(story_row.get("hook") or story_row.get("title") or "").strip()
        pinned = str(meta.get("pinned_comment") or "").strip()

        ig_tags = " ".join(f"#{str(t).lstrip('#')}" for t in (meta.get("ig_hashtags") or ["redditstories", "reels", "storytime"])[:8])
        ig_caption = f"{meta.get('ig_caption') or hook}\n\n{ig_tags}".strip()[:2200]

        tt_tags = " ".join(f"#{str(t).lstrip('#')}" for t in (meta.get("tiktok_hashtags") or ["redditstories", "storytime", "fyp"])[:5])
        tt_caption = f"{meta.get('tiktok_caption') or hook} {tt_tags}".strip()[:2200]

        yt_title = str(meta.get("yt_title") or story_row.get("title") or "Reddit Story #shorts")[:95]
        yt_desc = str(meta.get("yt_description") or hook).strip()

        entries: List[Dict[str, Any]] = []
        for acc in accounts:
            if acc.platform == "instagram":
                ig_data: Dict[str, Any] = {"shareToFeed": zn.instagram_share_to_feed}
                if zn.instagram_post_first_comment and pinned:
                    ig_data["firstComment"] = pinned
                entries.append(
                    {
                        "platform": "instagram",
                        "accountId": acc.account_id,
                        "customContent": ig_caption,
                        "platformSpecificData": ig_data,
                    }
                )
            elif acc.platform == "tiktok":
                entries.append(
                    {
                        "platform": "tiktok",
                        "accountId": acc.account_id,
                        "customContent": tt_caption,
                        "platformSpecificData": {
                            "tiktokSettings": {
                                "privacy_level": zn.tiktok_privacy_level,
                                "allow_comment": zn.tiktok_allow_comment,
                                "allow_duet": zn.tiktok_allow_duet,
                                "allow_stitch": zn.tiktok_allow_stitch,
                                "content_preview_confirmed": True,
                                "express_consent_given": True,
                                "video_cover_timestamp_ms": 1000,
                                "draft": zn.tiktok_draft,
                            }
                        },
                    }
                )
            elif acc.platform == "youtube":
                entries.append(
                    {
                        "platform": "youtube",
                        "accountId": acc.account_id,
                        "customContent": yt_desc,
                        "platformSpecificData": {
                            "title": yt_title,
                            "visibility": "public",
                        },
                    }
                )
            else:
                entries.append(
                    {
                        "platform": acc.platform,
                        "accountId": acc.account_id,
                        "customContent": ig_caption or hook,
                    }
                )

        default_content = tt_caption or ig_caption or hook
        return default_content, entries

    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        if not self.is_enabled():
            return PublishResult(self.platform_name, "skipped")

        try:
            client = self._client()
            accounts = self.list_connected_accounts()
            targets = self._select_target_accounts(accounts)
            if not targets:
                return PublishResult(
                    self.platform_name,
                    "failed",
                    error="Brak aktywnych kont docelowych w Zernio pasujących do konfiguracji.",
                )

            public_url = self._upload_video_presigned(client, video_path)
            default_content, platform_entries = self._build_platform_entries(targets, story_row)

            zn = self.cfg.platforms.zernio
            story_id = story_row.get("id") or uuid.uuid4().hex[:8]
            req_id = f"redditbot-{story_id}-{video_path.stem}"[:64]

            created = retry_call(
                lambda: client.posts.create_post(
                    x_request_id=req_id,
                    content=default_content,
                    media_items=[{"url": public_url, "type": "video"}],
                    platforms=platform_entries,
                    publish_now=zn.publish_now,
                    is_draft=not zn.publish_now,
                ),
                attempts=3,
                base_delay=3.0,
                label="zernio.create_post",
            )

            post_obj = created.get("post", {}) if isinstance(created, dict) else {}
            post_id = str(post_obj.get("_id") or "")
            post_status_raw = str(post_obj.get("status") or "").lower()

            urls: List[str] = []
            for p_item in post_obj.get("platforms", []) or []:
                if isinstance(p_item, dict) and p_item.get("platformPostUrl"):
                    urls.append(f"{p_item.get('platform')}: {p_item['platformPostUrl']}")

            if post_status_raw == "failed":
                return PublishResult(
                    self.platform_name,
                    "failed",
                    external_id=post_id or None,
                    error=f"Zernio zwróciło status=failed: {post_obj}",
                )

            out_status = "draft" if (not zn.publish_now or zn.tiktok_draft and len(targets) == 1 and targets[0].platform == "tiktok") else "published"
            logger.info(
                "Zernio utworzyło post (%s, status=%s) dla %s",
                post_id,
                post_status_raw or out_status,
                [f"{t.platform}:@{t.username}" for t in targets],
            )
            return PublishResult(
                self.platform_name,
                out_status,
                external_id=post_id or None,
                external_url=" | ".join(urls) if urls else None,
            )
        except Exception as exc:
            logger.error("Błąd publikacji Zernio: %s", exc)
            return PublishResult(self.platform_name, "failed", error=str(exc))
