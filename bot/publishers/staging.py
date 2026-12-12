# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import hmac
import logging
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import quote

import requests

from bot.config import BotConfig

logger = logging.getLogger("redditbot.staging")


@dataclass
class StagedFile:
    public_url: str
    mode: str
    object_key: Optional[str] = None
    local_path: Optional[Path] = None


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_sign_headers(
    *,
    method: str,
    host: str,
    canonical_uri: str,
    region: str,
    access_key: str,
    secret_key: str,
    payload_hash: str,
    content_type: Optional[str] = None,
) -> Dict[str, str]:
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    headers_to_sign = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if content_type:
        headers_to_sign["content-type"] = content_type

    sorted_keys = sorted(headers_to_sign.keys())
    canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            method,
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    out_headers = {
        "Host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": auth_header,
    }
    if content_type:
        out_headers["Content-Type"] = content_type
    return out_headers


class VideoStagingManager:
    """Zapewnia publiczny URL HTTPS dla Instagram Graph API bez konieczności instalowania boto3."""

    def __init__(self, cfg: BotConfig) -> None:
        self.cfg = cfg

    def _s3_endpoint_and_host(self) -> tuple[str, str]:
        ig = self.cfg.platforms.instagram
        if ig.s3_endpoint_url:
            ep = ig.s3_endpoint_url.rstrip("/")
        elif ig.r2_account_id:
            ep = f"https://{ig.r2_account_id}.r2.cloudflarestorage.com"
        else:
            raise RuntimeError("Brak R2_ACCOUNT_ID lub S3_ENDPOINT_URL w .env dla stagingu Instagram.")
        host = ep.split("://", 1)[-1].split("/", 1)[0]
        return ep, host

    def stage_file(self, video_path: Path) -> StagedFile:
        ig = self.cfg.platforms.instagram
        mode = ig.staging_mode.lower()

        if mode == "tunnel":
            if not ig.public_base_url:
                raise RuntimeError("Brak PUBLIC_BASE_URL w .env dla staging_mode='tunnel'.")
            staging_dir = self.cfg.resolve_path(ig.tunnel_staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            dest = staging_dir / video_path.name
            shutil.copy2(video_path, dest)
            public_url = f"{ig.public_base_url.rstrip('/')}/{quote(video_path.name)}"
            return StagedFile(public_url=public_url, mode="tunnel", local_path=dest)

        # Domyślnie Cloudflare R2 / S3
        if not (ig.r2_access_key_id and ig.r2_secret_access_key and ig.r2_bucket and ig.r2_public_base_url):
            raise RuntimeError(
                "Niepełna konfiguracja R2/S3 w .env (wymagane: R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET, R2_PUBLIC_BASE_URL)."
            )

        endpoint, host = self._s3_endpoint_and_host()
        object_key = f"reels/{video_path.name}"
        canonical_uri = f"/{ig.r2_bucket}/{quote(object_key)}"
        data = video_path.read_bytes()
        payload_hash = hashlib.sha256(data).hexdigest()

        headers = _s3_sign_headers(
            method="PUT",
            host=host,
            canonical_uri=canonical_uri,
            region=ig.s3_region or "auto",
            access_key=ig.r2_access_key_id,
            secret_key=ig.r2_secret_access_key,
            payload_hash=payload_hash,
            content_type="video/mp4",
        )
        put_url = f"{endpoint}{canonical_uri}"
        resp = requests.put(put_url, headers=headers, data=data, timeout=180)
        if resp.status_code not in {200, 201, 204}:
            raise RuntimeError(f"Błąd uploadu do R2/S3 ({resp.status_code}): {resp.text[:300]}")

        public_url = f"{ig.r2_public_base_url.rstrip('/')}/{object_key}"
        logger.info("Plik umieszczony tymczasowo na stagingu R2: %s", public_url)
        return StagedFile(public_url=public_url, mode="r2", object_key=object_key)

    def cleanup_staged(self, staged: StagedFile) -> None:
        ig = self.cfg.platforms.instagram
        if not ig.delete_staging_after_publish:
            return
        try:
            if staged.mode == "tunnel" and staged.local_path and staged.local_path.exists():
                staged.local_path.unlink()
            elif staged.mode == "r2" and staged.object_key:
                endpoint, host = self._s3_endpoint_and_host()
                canonical_uri = f"/{ig.r2_bucket}/{quote(staged.object_key)}"
                empty_hash = hashlib.sha256(b"").hexdigest()
                headers = _s3_sign_headers(
                    method="DELETE",
                    host=host,
                    canonical_uri=canonical_uri,
                    region=ig.s3_region or "auto",
                    access_key=ig.r2_access_key_id,
                    secret_key=ig.r2_secret_access_key,
                    payload_hash=empty_hash,
                )
                requests.delete(f"{endpoint}{canonical_uri}", headers=headers, timeout=30)
                logger.info("Usunięto plik tymczasowy ze stagingu R2: %s", staged.object_key)
        except Exception as exc:
            logger.warning("Nie udało się posprzątać pliku ze stagingu: %s", exc)
