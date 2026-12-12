# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import yaml

from bot.config import BotConfig, load_config
from bot.content.prompts import sanitize_for_monetization
from bot.db import BotDatabase
from bot.system_guard import check_system_health, find_binary

logger = logging.getLogger("redditbot.web")

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DISABLED_PREFIX = "# [bot-reddit-disabled] "

SECRET_ENV_KEYS = {
    "GEMINI_API_KEY",
    "ZERNIO_API_KEY",
    "IG_ACCESS_TOKEN",
    "R2_ACCOUNT_ID",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "TIKTOK_CLIENT_KEY",
    "TIKTOK_CLIENT_SECRET",
    "TIKTOK_ACCESS_TOKEN",
    "TIKTOK_REFRESH_TOKEN",
    "PUBLISH_WEBHOOK_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "ELEVENLABS_API_KEY",
    "OPENAI_API_KEY",
}

PLAIN_ENV_KEYS = [
    "ZERNIO_ENABLED",
    "ZERNIO_TARGET_PLATFORMS",
    "ZERNIO_TIKTOK_DRAFT",
    "ZERNIO_PUBLISH_NOW",
    "YOUTUBE_ENABLED",
    "YOUTUBE_CLIENT_SECRETS_FILE",
    "INSTAGRAM_ENABLED",
    "IG_USER_ID",
    "R2_BUCKET",
    "R2_PUBLIC_BASE_URL",
    "S3_ENDPOINT_URL",
    "S3_REGION",
    "PUBLIC_BASE_URL",
    "TIKTOK_ENABLED",
    "TIKTOK_PUBLISH_MODE",
    "WEBHOOK_ENABLED",
    "PUBLISH_WEBHOOK_URL",
    "TELEGRAM_ENABLED",
    "TELEGRAM_CHAT_ID",
    "ELEVENLABS_VOICE_ID",
]

BOOL_ENV_KEYS = {
    "ZERNIO_ENABLED",
    "ZERNIO_TIKTOK_DRAFT",
    "ZERNIO_PUBLISH_NOW",
    "YOUTUBE_ENABLED",
    "INSTAGRAM_ENABLED",
    "TIKTOK_ENABLED",
    "WEBHOOK_ENABLED",
    "TELEGRAM_ENABLED",
}

_DAYS_RE = re.compile(r"^(\*|[0-6](?:,[0-6])*)$")
_CRON_LINE_RE = re.compile(r"^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+([0-6,*]+)\s+(.+)$")


def _mask_secret(value: str) -> str:
    val = value.strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "•" * len(val)
    return f"{val[:4]}••••{val[-4:]}"


def _read_swap_mb() -> Tuple[Optional[float], Optional[float]]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None, None
    total_kb = None
    free_kb = None
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("SwapTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("SwapFree:"):
                free_kb = int(line.split()[1])
    except Exception:
        return None, None
    return (
        round(total_kb / 1024.0, 1) if total_kb is not None else None,
        round(free_kb / 1024.0, 1) if free_kb is not None else None,
    )


def _read_raw_crontab() -> str:
    if not shutil.which("crontab"):
        return ""
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    if proc.returncode != 0:
        return ""
    return proc.stdout


def _write_raw_crontab(text: str) -> None:
    if not shutil.which("crontab"):
        raise RuntimeError("Narzędzie crontab nie jest dostępne w tym systemie.")
    payload = text if text.endswith("\n") or text == "" else text + "\n"
    proc = subprocess.run(["crontab", "-"], input=payload, capture_output=True, text=True, timeout=10)
    if proc.returncode != 0:
        raise RuntimeError(f"Nie udało się zapisać crontab: {proc.stderr}")


def parse_bot_schedule(crontab_text: str) -> Dict[str, Any]:
    """Wyciąga wyłącznie wpisy harmonogramu bot-reddit (/deploy/run_cron.sh)."""
    slots: List[Dict[str, Any]] = []
    enabled = True
    jitter = True
    active_count = 0
    disabled_count = 0

    for raw_line in crontab_text.splitlines():
        line = raw_line.strip()
        if "deploy/run_cron.sh" not in line:
            continue

        is_disabled = False
        if line.startswith(_DISABLED_PREFIX.strip()):
            is_disabled = True
            line = line[len(_DISABLED_PREFIX.strip()) :].strip()
        elif line.startswith("#"):
            # Inny ręcznie zakomentowany wpis bota
            is_disabled = True
            line = line.lstrip("#").strip()

        m = _CRON_LINE_RE.match(line)
        if not m:
            continue
        minute, hour, days, cmd_part = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            continue
        if "--jitter" not in cmd_part:
            jitter = False
        slots.append({"hour": hour, "minute": minute, "days": days})
        if is_disabled:
            disabled_count += 1
        else:
            active_count += 1

    if slots and active_count == 0 and disabled_count > 0:
        enabled = False

    slots.sort(key=lambda s: (s["hour"], s["minute"], s["days"]))
    return {"enabled": enabled, "jitter": jitter, "slots": slots}


def build_updated_crontab(
    existing_crontab: str,
    *,
    slots: List[Dict[str, Any]],
    app_dir: Path,
    enabled: bool = True,
    jitter: bool = True,
) -> str:
    """Buduje nowy crontab zachowując 1:1 wszystkie inne wpisy (np. trener i @reboot)."""
    preserved: List[str] = []
    for raw_line in existing_crontab.splitlines():
        if "deploy/run_cron.sh" in raw_line:
            continue
        preserved.append(raw_line)

    while preserved and not preserved[-1].strip():
        preserved.pop()

    validated_lines: List[str] = []
    seen_keys: set[Tuple[int, int, str]] = set()
    script_path = (app_dir / "deploy" / "run_cron.sh").resolve()
    jitter_arg = " --jitter" if jitter else ""

    for slot in slots:
        hour = int(slot.get("hour", 0))
        minute = int(slot.get("minute", 0))
        days = str(slot.get("days", "*")).strip() or "*"
        if not (0 <= hour <= 23):
            raise ValueError(f"Nieprawidłowa godzina: {hour} (wymagane 0-23)")
        if not (0 <= minute <= 59):
            raise ValueError(f"Nieprawidłowa minuta: {minute} (wymagane 0-59)")
        if not _DAYS_RE.match(days):
            raise ValueError(f"Nieprawidłowe dni tygodnia: {days} (dozwolone * lub np. 1,3,5)")

        key = (hour, minute, days)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        cron_line = f"{minute} {hour} * * {days} {script_path}{jitter_arg}"
        if not enabled:
            cron_line = f"{_DISABLED_PREFIX}{cron_line}"
        validated_lines.append(cron_line)

    combined = preserved + validated_lines
    return ("\n".join(combined) + "\n") if combined else ""


def _resolve_env_file(root_dir: Path) -> Path:
    klucze = root_dir / "klucze.env"
    if klucze.exists():
        return klucze
    dotenv = root_dir / ".env"
    if dotenv.exists():
        return dotenv
    return klucze


def _parse_env_lines(env_file: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not env_file.exists():
        return values
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def read_masked_keys(root_dir: Path) -> Dict[str, Any]:
    env_file = _resolve_env_file(root_dir)
    raw = _parse_env_lines(env_file)
    result: Dict[str, Any] = {"file": env_file.name, "values": {}, "secrets": {}}
    for k in PLAIN_ENV_KEYS:
        val = raw.get(k, os.getenv(k, ""))
        if k in BOOL_ENV_KEYS:
            result["values"][k] = str(val).strip().lower() in {"1", "true", "yes", "on"}
        else:
            result["values"][k] = val

    for sk in sorted(SECRET_ENV_KEYS):
        val = raw.get(sk, "")
        result["secrets"][sk] = {
            "is_set": bool(val.strip()),
            "masked": _mask_secret(val),
        }
    return result


def update_keys_file(root_dir: Path, payload: Dict[str, Any]) -> Dict[str, Any]:
    env_file = _resolve_env_file(root_dir)
    updates: Dict[str, str] = {}

    raw_values = payload.get("values") or {}
    for k in PLAIN_ENV_KEYS:
        if k in raw_values:
            v = raw_values[k]
            if k in BOOL_ENV_KEYS:
                updates[k] = "true" if bool(v) and str(v).lower() not in {"false", "0", "no", "off"} else "false"
            else:
                updates[k] = str(v).strip()

    raw_secrets = payload.get("secrets") or {}
    for sk in SECRET_ENV_KEYS:
        if sk in raw_secrets:
            val = str(raw_secrets[sk] or "").strip()
            # Puste pole sekretu nigdy nie kasuje istniejącego klucza
            if val:
                updates[sk] = val

    existing_lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    new_lines: List[str] = []
    written: set[str] = set()

    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}")
                written.add(k)
                continue
        new_lines.append(line)

    for k, v in updates.items():
        if k not in written:
            new_lines.append(f"{k}={v}")

    env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    # Odśwież bieżący proces dashboardu
    for k, v in updates.items():
        os.environ[k] = v

    return read_masked_keys(root_dir)


class TaskRunner:
    """Zarządza pojedynczym zadaniem bota w tle z podglądem logów na żywo."""

    def __init__(self, root_dir: Path, log_path: Path) -> None:
        self.root_dir = root_dir
        self.log_path = log_path
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._running = False
        self._action: Optional[str] = None
        self._started_at: Optional[str] = None
        self._finished_at: Optional[str] = None
        self._exit_code: Optional[int] = None
        self._lines: Deque[str] = deque(maxlen=400)

    def start(self, action: str, cli_args: List[str]) -> Dict[str, Any]:
        with self._lock:
            if self._running:
                raise RuntimeError(f"Inne zadanie już trwa ({self._action}). Poczekaj lub zatrzymaj je.")

            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._lines.clear()
            self._running = True
            self._action = action
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._finished_at = None
            self._exit_code = None

            cmd = [sys.executable, str(self.root_dir / "run_bot.py"), *cli_args]
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            self._lines.append(f"$ {' '.join(cmd)}")

            self._proc = subprocess.Popen(
                cmd,
                cwd=str(self.root_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            t = threading.Thread(target=self._reader_loop, daemon=True)
            t.start()
            return self.status()

    def _reader_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8") as lf:
                lf.write(f"\n=== [{self._started_at}] ACTION={self._action} ===\n")
                for raw_line in proc.stdout:
                    clean = raw_line.rstrip("\r\n")
                    with self._lock:
                        self._lines.append(clean)
                    lf.write(clean + "\n")
                    lf.flush()
        finally:
            code = proc.wait()
            with self._lock:
                self._exit_code = code
                self._finished_at = datetime.now(timezone.utc).isoformat()
                self._running = False
                self._proc = None

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            if not self._running or self._proc is None:
                return self.status()
            self._proc.terminate()
            self._lines.append("[DASHBOARD] Wysłano sygnał przerwania (SIGTERM)...")
        return self.status()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "action": self._action,
                "pid": self._proc.pid if self._proc else None,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "exit_code": self._exit_code,
                "lines": list(self._lines),
            }


class DashboardContext:
    def __init__(self, cfg_path: Optional[Path] = None, env_path: Optional[Path] = None) -> None:
        self.cfg_path = cfg_path
        self.env_path = env_path
        initial_cfg = self.load_cfg()
        initial_cfg.ensure_dirs()
        self.root_dir = initial_cfg.root_dir
        self.runner = TaskRunner(self.root_dir, initial_cfg.paths.logs_dir / "dashboard_task.log")
        self._cache_lock = threading.Lock()
        self._zernio_cache: Tuple[float, Any] = (0.0, None)
        self._yt_cache: Tuple[float, Optional[bool]] = (0.0, None)

    def load_cfg(self) -> BotConfig:
        return load_config(self.cfg_path, self.env_path)

    def db(self, cfg: Optional[BotConfig] = None) -> BotDatabase:
        c = cfg or self.load_cfg()
        return BotDatabase(c.paths.db_path)

    def get_zernio_summary(self, cfg: BotConfig, force: bool = False) -> Dict[str, Any]:
        if not cfg.platforms.zernio.enabled:
            return {"enabled": False, "accounts": [], "error": None}
        if not cfg.platforms.zernio.api_key:
            return {"enabled": True, "accounts": [], "error": "Brak ZERNIO_API_KEY"}
        now = time.time()
        with self._cache_lock:
            ts, cached = self._zernio_cache
            if not force and cached is not None and now - ts < 60.0:
                return cached
        try:
            req = urllib.request.Request(
                "https://zernio.com/api/v1/accounts",
                headers={
                    "Authorization": f"Bearer {cfg.platforms.zernio.api_key.strip()}",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            accs = []
            for item in raw.get("accounts", []) or []:
                accs.append(
                    {
                        "account_id": str(item.get("_id") or item.get("id") or ""),
                        "platform": str(item.get("platform") or "").lower(),
                        "username": str(item.get("username") or ""),
                        "display_name": str(item.get("displayName") or item.get("username") or ""),
                        "is_active": bool(item.get("isActive", True)),
                    }
                )
            payload = {"enabled": True, "accounts": accs, "error": None}
        except Exception as exc:
            payload = {"enabled": True, "accounts": [], "error": str(exc)}
        with self._cache_lock:
            self._zernio_cache = (now, payload)
        return payload

    def get_youtube_auth_valid(self, cfg: BotConfig, force: bool = False) -> Optional[bool]:
        if not cfg.platforms.youtube.enabled:
            return None
        now = time.time()
        with self._cache_lock:
            ts, cached = self._yt_cache
            if not force and cached is not None and now - ts < 60.0:
                return cached
        valid = False
        token_json = cfg.resolve_path(cfg.platforms.youtube.token_file)
        if token_json.exists():
            try:
                t_data = json.loads(token_json.read_text(encoding="utf-8"))
                valid = bool(t_data.get("refresh_token") or t_data.get("token"))
            except Exception:
                valid = False
        elif cfg.resolve_path(cfg.platforms.youtube.legacy_pickle_file).exists():
            valid = True
        with self._cache_lock:
            self._yt_cache = (now, valid)
        return valid


def _light_enabled_platforms(cfg: BotConfig) -> List[str]:
    out: List[str] = []
    if cfg.platforms.youtube.enabled:
        out.append("youtube")
    if cfg.platforms.instagram.enabled:
        out.append("instagram")
    if cfg.platforms.tiktok.enabled:
        out.append("tiktok")
    if cfg.platforms.zernio.enabled:
        out.append("zernio")
    if cfg.platforms.webhook.enabled:
        out.append("webhook")
    return out


def _light_list_backgrounds(cfg: BotConfig) -> List[Dict[str, Any]]:
    ffprobe = find_binary("ffprobe")
    exts = {".mp4", ".mov", ".mkv", ".webm"}
    out: List[Dict[str, Any]] = []
    seen: set[Path] = set()
    for raw_dir in cfg.video.background_dirs:
        d = cfg.resolve_path(raw_dir)
        if not d.exists() or not d.is_dir():
            continue
        for item in sorted(d.iterdir()):
            if not item.is_file() or item.suffix.lower() not in exts:
                continue
            name_l = item.name.lower()
            if ".part" in name_l or name_l.startswith("finalny_"):
                continue
            resolved = item.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            dur_min = 0.0
            if ffprobe:
                try:
                    raw = subprocess.check_output(
                        [
                            ffprobe, "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width:format=duration",
                            "-of", "default=noprint_wrappers=1", str(resolved),
                        ],
                        text=True,
                        timeout=6,
                    )
                    kv = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
                    if int(kv.get("width", 0)) <= 0:
                        continue
                    dur_min = round(float(kv.get("duration", 0.0)) / 60.0, 1)
                except Exception:
                    continue
            out.append({"name": item.name, "duration_min": dur_min})
    return out


def _tail_lines(path: Path, max_lines: int = 150) -> List[str]:
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return content[-max(1, min(1000, max_lines)) :]
    except Exception:
        return []


def _list_videos_and_queue(db: BotDatabase, cfg: BotConfig) -> Dict[str, Any]:
    videos: List[Dict[str, Any]] = []
    queued: List[Dict[str, Any]] = []
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT v.id, v.story_id, v.file_path, v.duration_sec, v.file_size_bytes,
                   v.bg_file, v.bg_start_sec, v.status, v.created_at,
                   s.title, s.hook, s.niche, s.subreddit, s.part_number, s.series_group_id
            FROM videos v
            JOIN stories s ON s.id = v.story_id
            ORDER BY v.id DESC
            LIMIT 30
            """
        ).fetchall()
        for r in rows:
            item = dict(r)
            p = Path(item["file_path"])
            item["exists"] = p.exists()
            item["file_name"] = p.name
            item["posts"] = list(db.get_video_platform_posts(item["id"]).values())
            videos.append(item)

        q_rows = conn.execute(
            """
            SELECT id, title, hook, niche, subreddit, part_number, source, created_at
            FROM stories
            WHERE status = 'queued'
            ORDER BY part_number DESC, id ASC
            LIMIT 20
            """
        ).fetchall()
        queued = [dict(r) for r in q_rows]
    return {"videos": videos, "queued": queued}


def _make_handler(ctx: DashboardContext):
    class DashboardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            logger.debug("HTTP %s - " + format, self.address_string(), *args)

        def do_HEAD(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/index.html"}:
                html_file = _STATIC_DIR / "index.html"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(html_file.stat().st_size))
                self.end_headers()
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, status: int, message: str) -> None:
            self._send_json(status, {"ok": False, "error": message})

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ValueError("Payload zbyt duży")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path in {"/", "/index.html"}:
                    html_file = _STATIC_DIR / "index.html"
                    data = html_file.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                    return

                cfg = ctx.load_cfg()
                db = ctx.db(cfg)

                if path == "/api/status":
                    force = qs.get("refresh", ["0"])[0] == "1"
                    health = check_system_health(cfg)
                    swap_total, swap_free = _read_swap_mb()
                    bgs = _light_list_backgrounds(cfg)
                    sched = parse_bot_schedule(_read_raw_crontab())
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "root_dir": str(cfg.root_dir),
                            "health": {
                                "ok": health.ok,
                                "free_disk_mb": health.free_disk_mb,
                                "free_ram_mb": health.free_ram_mb,
                                "swap_total_mb": swap_total,
                                "swap_free_mb": swap_free,
                                "cpu_temp_c": health.cpu_temp_c,
                                "warnings": health.warnings,
                                "errors": health.errors,
                            },
                            "task": ctx.runner.status(),
                            "stats": db.get_stats(),
                            "enabled_platforms": _light_enabled_platforms(cfg),
                            "backgrounds": bgs,
                            "gemini_configured": bool(cfg.gemini_api_key),
                            "zernio": ctx.get_zernio_summary(cfg, force=force),
                            "youtube_auth_valid": ctx.get_youtube_auth_valid(cfg, force=force),
                            "schedule": sched,
                        },
                    )
                    return

                if path == "/api/config":
                    cfg_file = ctx.cfg_path or (cfg.root_dir / "config.yaml")
                    raw_yaml = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": raw_yaml})
                    return

                if path == "/api/schedule":
                    sched = parse_bot_schedule(_read_raw_crontab())
                    self._send_json(HTTPStatus.OK, {"ok": True, **sched})
                    return

                if path == "/api/keys":
                    self._send_json(HTTPStatus.OK, {"ok": True, **read_masked_keys(cfg.root_dir)})
                    return

                if path == "/api/videos":
                    self._send_json(HTTPStatus.OK, {"ok": True, **_list_videos_and_queue(db, cfg)})
                    return

                if path == "/api/logs":
                    src = qs.get("source", ["task"])[0]
                    lines_n = int(qs.get("lines", ["150"])[0])
                    log_map = {
                        "task": cfg.paths.logs_dir / "dashboard_task.log",
                        "bot": cfg.paths.logs_dir / "bot.log",
                        "cron": cfg.paths.logs_dir / "cron.log",
                        "dashboard": cfg.paths.logs_dir / "dashboard.log",
                    }
                    if src == "task" and ctx.runner.status()["running"]:
                        lines = ctx.runner.status()["lines"][-lines_n:]
                    else:
                        lines = _tail_lines(log_map.get(src, cfg.paths.logs_dir / "bot.log"), lines_n)
                    self._send_json(HTTPStatus.OK, {"ok": True, "source": src, "lines": lines})
                    return

                m_stream = re.match(r"^/api/videos/(\d+)/stream$", path)
                if m_stream:
                    vid = int(m_stream.group(1))
                    self._handle_video_stream(cfg, db, vid, download=qs.get("download", ["0"])[0] == "1")
                    return

                self._send_error_json(HTTPStatus.NOT_FOUND, "Nieznany endpoint")
            except Exception as exc:
                logger.exception("Błąd GET %s: %s", path, exc)
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

        def _handle_video_stream(self, cfg: BotConfig, db: BotDatabase, video_id: int, download: bool = False) -> None:
            v_row = db.get_video(video_id)
            if not v_row:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Nie znaleziono wideo")
                return
            file_path = Path(v_row["file_path"]).resolve()
            allowed_roots = [cfg.paths.output_dir.resolve(), cfg.paths.uploaded_dir.resolve()]
            if not any(file_path == r or r in file_path.parents for r in allowed_roots):
                self._send_error_json(HTTPStatus.FORBIDDEN, "Brak dostępu do ścieżki")
                return
            if not file_path.exists():
                self._send_error_json(HTTPStatus.NOT_FOUND, "Plik MP4 nie istnieje na dysku")
                return

            file_size = file_path.stat().st_size
            range_header = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status_code = HTTPStatus.OK

            if range_header:
                m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                    if m.group(2):
                        end = min(end, int(m.group(2)))
                    if start >= file_size or start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status_code = HTTPStatus.PARTIAL_CONTENT

            chunk_len = end - start + 1
            self.send_response(status_code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(chunk_len))
            if status_code == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
            self.end_headers()

            with open(file_path, "rb") as vf:
                vf.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    buf = vf.read(min(65536, remaining))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    remaining -= len(buf)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                cfg = ctx.load_cfg()
                db = ctx.db(cfg)

                if path == "/api/config":
                    cfg_file = ctx.cfg_path or (cfg.root_dir / "config.yaml")
                    current = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
                    allowed_sections = {"monetization", "niches", "content", "audio", "video", "rpi", "platforms"}
                    incoming = body.get("config", body)
                    for k, v in incoming.items():
                        if k in allowed_sections:
                            current[k] = v
                    cfg_file.write_text(
                        yaml.safe_dump(current, sort_keys=False, allow_unicode=True),
                        encoding="utf-8",
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": current})
                    return

                if path == "/api/schedule":
                    slots = body.get("slots", [])
                    enabled = bool(body.get("enabled", True))
                    jitter = bool(body.get("jitter", True))
                    current_raw = _read_raw_crontab()
                    updated = build_updated_crontab(
                        current_raw,
                        slots=slots,
                        app_dir=cfg.root_dir,
                        enabled=enabled,
                        jitter=jitter,
                    )
                    _write_raw_crontab(updated)
                    self._send_json(HTTPStatus.OK, {"ok": True, **parse_bot_schedule(updated)})
                    return

                if path == "/api/keys":
                    masked = update_keys_file(cfg.root_dir, body)
                    with ctx._cache_lock:
                        ctx._zernio_cache = (0.0, None)
                        ctx._yt_cache = (0.0, None)
                    self._send_json(HTTPStatus.OK, {"ok": True, **masked})
                    return

                if path == "/api/stories/queue":
                    title = sanitize_for_monetization(str(body.get("title") or "").strip())
                    script_text = sanitize_for_monetization(str(body.get("script_text") or "").strip())
                    if len(script_text.split()) < 15:
                        self._send_error_json(HTTPStatus.BAD_REQUEST, "Tekst historii jest za krótki (min. 15 słów).")
                        return
                    niche = str(body.get("niche") or "drama_aita").strip()
                    subreddit = str(body.get("subreddit") or "TrueOffMyChest").strip().lstrip("r/")
                    username = str(body.get("username") or "throwaway_custom").strip().lstrip("u/")
                    voice_gender = "male" if str(body.get("voice_gender", "female")).lower().startswith("m") else "female"
                    mood = str(body.get("mood") or "dramatic").strip()
                    part_number = int(body.get("part_number") or 1)
                    hook = sanitize_for_monetization(str(body.get("hook") or "")) or script_text.split(".")[0] + "."
                    if not title:
                        title = " ".join(hook.split()[:8])
                    sid = db.insert_story(
                        source="manual",
                        reddit_id=None,
                        niche=niche,
                        subreddit=subreddit,
                        username=username,
                        title=title[:120],
                        hook=hook,
                        script_text=script_text,
                        voice_gender=voice_gender,
                        mood=mood,
                        metadata={
                            "yt_title": f"{title[:80]} #shorts",
                            "yt_description": hook,
                            "yt_tags": ["shorts", "redditstories", niche],
                            "tiktok_caption": hook[:140],
                            "tiktok_hashtags": ["redditstories", "storytime", "fyp"],
                            "ig_caption": hook,
                            "ig_hashtags": ["redditstories", "reels", "storytime"],
                            "pinned_comment": "What would you do in this situation?",
                        },
                        part_number=part_number,
                        status="queued",
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "story_id": sid})
                    return

                if path == "/api/actions/stop":
                    st = ctx.runner.stop()
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                if path == "/api/actions/generate":
                    args = ["generate"]
                    if body.get("niche"):
                        args.extend(["--niche", str(body["niche"])])
                    if body.get("series"):
                        args.append("--series")
                    st = ctx.runner.start("generate", args)
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                if path == "/api/actions/run":
                    args = ["run"]
                    if body.get("niche"):
                        args.extend(["--niche", str(body["niche"])])
                    if body.get("series"):
                        args.append("--series")
                    st = ctx.runner.start("run", args)
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                if path == "/api/actions/retry":
                    st = ctx.runner.start("retry", ["retry"])
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                if path == "/api/actions/cleanup":
                    st = ctx.runner.start("cleanup", ["cleanup"])
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                if path == "/api/actions/publish":
                    vid = body.get("video_id")
                    args = ["publish"]
                    if vid is not None:
                        args.extend(["--video-id", str(int(vid))])
                    st = ctx.runner.start(f"publish:{vid or 'all'}", args)
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": st})
                    return

                self._send_error_json(HTTPStatus.NOT_FOUND, "Nieznana akcja")
            except ValueError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            except RuntimeError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, str(exc))
            except Exception as exc:
                logger.exception("Błąd POST %s: %s", path, exc)
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    return DashboardHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8090,
    *,
    cfg_path: Optional[Path] = None,
    env_path: Optional[Path] = None,
) -> ThreadingHTTPServer:
    ctx = DashboardContext(cfg_path=cfg_path, env_path=env_path)
    handler_cls = _make_handler(ctx)
    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), handler_cls)


def serve_dashboard(
    host: str = "0.0.0.0",
    port: int = 8090,
    *,
    cfg_path: Optional[Path] = None,
    env_path: Optional[Path] = None,
) -> None:
    server = create_server(host=host, port=port, cfg_path=cfg_path, env_path=env_path)
    logger.info("Dashboard uruchomiony pod adresem http://%s:%s", host, port)
    print(f"Dashboard RedditBot działa: http://{host}:{port} (Ctrl+C aby zatrzymać)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
