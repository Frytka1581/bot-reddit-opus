# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from bot.config import BotConfig

logger = logging.getLogger("redditbot.system")


@dataclass
class FFmpegCapabilities:
    available: bool
    binary: str
    has_ass: bool
    has_subtitles: bool
    has_drawtext: bool
    has_loudnorm: bool
    has_libx264: bool
    has_h264_v4l2m2m: bool


@dataclass
class SystemHealth:
    ok: bool
    free_disk_mb: float
    free_ram_mb: Optional[float]
    cpu_temp_c: Optional[float]
    warnings: List[str]
    errors: List[str]


def find_binary(name: str) -> str:
    """Szuka binarki najpierw w katalogu bieżącego Pythona (.venv/bin), potem w PATH."""
    # Uwaga: bez .resolve(), bo .venv/bin/python na Linuxie jest symlinkiem do /usr/bin/python3
    venv_bin = Path(sys.executable).parent / name
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return shutil.which(name) or ""


def check_ffmpeg_capabilities() -> FFmpegCapabilities:
    binary = find_binary("ffmpeg")
    if not binary:
        return FFmpegCapabilities(False, "", False, False, False, False, False, False)

    filters_out = ""
    encoders_out = ""
    try:
        filters_out = subprocess.check_output(
            [binary, "-hide_banner", "-filters"], stderr=subprocess.STDOUT, text=True, timeout=10
        )
    except Exception as exc:
        logger.warning("Nie udało się odczytać filtrów ffmpeg: %s", exc)

    try:
        encoders_out = subprocess.check_output(
            [binary, "-hide_banner", "-encoders"], stderr=subprocess.STDOUT, text=True, timeout=10
        )
    except Exception as exc:
        logger.warning("Nie udało się odczytać enkoderów ffmpeg: %s", exc)

    return FFmpegCapabilities(
        available=True,
        binary=binary,
        has_ass=(" ass " in filters_out or "\n ... ass " in filters_out),
        has_subtitles=(" subtitles " in filters_out),
        has_drawtext=(" drawtext " in filters_out),
        has_loudnorm=(" loudnorm " in filters_out),
        has_libx264=("libx264" in encoders_out),
        has_h264_v4l2m2m=("h264_v4l2m2m" in encoders_out),
    )


def get_cpu_temp_c() -> Optional[float]:
    thermal_file = Path("/sys/class/thermal/thermal_zone0/temp")
    if not thermal_file.exists():
        return None
    try:
        raw = thermal_file.read_text(encoding="utf-8").strip()
        return round(int(raw) / 1000.0, 1)
    except Exception:
        return None


def get_free_ram_mb() -> Optional[float]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 1)
    except Exception:
        return None
    return None


def check_system_health(cfg: BotConfig) -> SystemHealth:
    warnings: List[str] = []
    errors: List[str] = []

    usage = shutil.disk_usage(cfg.root_dir)
    free_disk_mb = round(usage.free / (1024 * 1024), 1)
    if free_disk_mb < cfg.rpi.min_free_disk_mb:
        errors.append(
            f"Za mało wolnego miejsca na dysku: {free_disk_mb} MB (minimum: {cfg.rpi.min_free_disk_mb} MB)."
        )
    elif free_disk_mb < cfg.rpi.min_free_disk_mb * 1.5:
        warnings.append(f"Niskie miejsce na dysku: {free_disk_mb} MB.")

    cpu_temp = get_cpu_temp_c()
    if cpu_temp is not None:
        if cpu_temp >= cfg.rpi.max_cpu_temp_c:
            warnings.append(
                f"Wysoka temperatura CPU RPi: {cpu_temp}°C (limit {cfg.rpi.max_cpu_temp_c}°C). Zalecane chłodzenie."
            )

    free_ram = get_free_ram_mb()
    if free_ram is not None and free_ram < 180.0:
        warnings.append(f"Mało wolnego RAM ({free_ram} MB). Upewnij się, że skonfigurowano plik swap.")

    return SystemHealth(
        ok=len(errors) == 0,
        free_disk_mb=free_disk_mb,
        free_ram_mb=free_ram,
        cpu_temp_c=cpu_temp,
        warnings=warnings,
        errors=errors,
    )


def cleanup_old_files(cfg: BotConfig) -> Dict[str, int]:
    removed_temp = 0
    removed_uploaded = 0
    now = time.time()

    if cfg.paths.temp_dir.exists():
        for item in cfg.paths.temp_dir.iterdir():
            try:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
                removed_temp += 1
            except Exception as exc:
                logger.debug("Nie usunięto %s: %s", item, exc)

    max_age_sec = cfg.rpi.keep_uploaded_days * 86400
    if cfg.paths.uploaded_dir.exists() and max_age_sec > 0:
        for item in cfg.paths.uploaded_dir.glob("*.mp4"):
            try:
                if now - item.stat().st_mtime > max_age_sec:
                    item.unlink()
                    removed_uploaded += 1
            except Exception as exc:
                logger.debug("Nie usunięto %s: %s", item, exc)

    # Przytnij katalog output jeśli przekracza max_output_dir_mb
    if cfg.paths.output_dir.exists() and cfg.rpi.max_output_dir_mb > 0:
        files = sorted(cfg.paths.output_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
        total_bytes = sum(p.stat().st_size for p in files)
        limit_bytes = cfg.rpi.max_output_dir_mb * 1024 * 1024
        for old_file in files:
            if total_bytes <= limit_bytes:
                break
            size = old_file.stat().st_size
            try:
                old_file.unlink()
                total_bytes -= size
                removed_uploaded += 1
            except Exception:
                pass

    return {"removed_temp": removed_temp, "removed_videos": removed_uploaded}


def build_subprocess_prefix(cfg: BotConfig) -> List[str]:
    if cfg.rpi.use_nice and platform.system().lower() == "linux" and shutil.which("nice"):
        prefix = ["nice", "-n", str(cfg.rpi.nice_level)]
        if shutil.which("ionice"):
            prefix = ["ionice", "-c", "3"] + prefix
        return prefix
    return []
