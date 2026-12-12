# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from bot.config import load_config
from bot.db import BotDatabase
from bot.logging_setup import setup_logging
from bot.system_guard import check_ffmpeg_capabilities, check_system_health, cleanup_old_files


def cmd_doctor(cfg) -> int:
    from bot.pipeline import get_enabled_platform_names
    from bot.publishers.zernio_pub import ZernioPublisher
    from bot.video.fonts import resolve_bold_font
    from bot.video.renderer import discover_backgrounds
    print("====== REDDIT BOT DIAGNOSTYKA (DOCTOR) ======")
    print(f"Katalog projektu: {cfg.root_dir}")
    print(f"Python: {sys.version.split()[0]}")

    health = check_system_health(cfg)
    print(f"Wolny dysk: {health.free_disk_mb} MB | OK={health.ok}")
    if health.free_ram_mb is not None:
        print(f"Wolny RAM: {health.free_ram_mb} MB")
    if health.cpu_temp_c is not None:
        print(f"Temperatura CPU: {health.cpu_temp_c} °C")
    for w in health.warnings:
        print(f"  [WARN] {w}")
    for e in health.errors:
        print(f"  [ERR]  {e}")

    caps = check_ffmpeg_capabilities()
    print(
        f"FFmpeg: available={caps.available} ({caps.binary}) | "
        f"libass={caps.has_ass} | loudnorm={caps.has_loudnorm} | libx264={caps.has_libx264}"
    )

    font = resolve_bold_font(cfg.root_dir)
    print(f"Czcionka: {font.family} ({font.path or 'fallback default'})")

    bgs = discover_backgrounds(cfg)
    print(f"Znalezione tła wideo ({len(bgs)}):")
    for bg_path, dur in bgs:
        print(f"  - {bg_path.name} ({dur/60:.1f} min)")

    try:
        import edge_tts  # noqa: F401
        print("Edge-TTS: zainstalowany")
    except ImportError:
        print("Edge-TTS: BRAK (zainstaluj: pip install edge-tts)")

    env_info = ", ".join(cfg.env_sources) if getattr(cfg, "env_sources", None) else "brak (użyto zmiennych systemowych)"
    print(f"Pliki z kluczami: {env_info}")
    print(f"Gemini API Key: {'USTAWIONY' if cfg.gemini_api_key else 'BRAK (uzupełnij klucze.env)'}")
    enabled = get_enabled_platform_names(cfg)
    print(f"Włączone platformy publikacji: {enabled if enabled else ['BRAK (tryb lokalny draft)']}")
    print(f"Telegram powiadomienia: {'WŁĄCZONY' if cfg.platforms.telegram.enabled else 'WYŁĄCZONY'}")
    if cfg.platforms.zernio.enabled:
        zn_key = cfg.platforms.zernio.api_key
        print(f"Zernio API Key: {'USTAWIONY' if zn_key else 'BRAK (uzupełnij klucze.env)'}")
        if zn_key:
            try:
                accs = ZernioPublisher(cfg).list_connected_accounts()
                if accs:
                    print(f"Zernio podpięte konta ({len(accs)}):")
                    for a in accs:
                        state = "active" if a.is_active else "inactive"
                        print(f"  - {a.platform}: @{a.username} (id={a.account_id}, {state})")
                else:
                    print("Zernio podpięte konta: brak (podłącz konta na https://zernio.com)")
            except Exception as exc:
                print(f"Zernio błąd sprawdzania kont: {exc}")
    return 0 if (health.ok and caps.available) else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_bot.py",
        description="Zautomatyzowany bot Shorts/Reels/TikTok zoptymalizowany pod monetyzację i Raspberry Pi 3B+.",
    )
    parser.add_argument("--config", default=None, help="Ścieżka do pliku config.yaml")
    parser.add_argument("--env", default=None, help="Ścieżka do pliku .env")

    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Pełny cykl: generacja + render + publikacja + cleanup")
    p_run.add_argument("--niche", default=None, help="Wymuś niszę / kategorię czatu")
    p_run.add_argument("--series", action="store_true", help="Wymuś wygenerowanie serii Part 1 + Part 2")
    p_run.add_argument("--format", choices=["reddit", "chat"], default=None, help="Format wideo: reddit lub chat (iMessage)")

    p_gen = sub.add_parser("generate", help="Tylko wygeneruj historię i wyrenderuj MP4 (bez publikacji)")
    p_gen.add_argument("--niche", default=None, help="Wymuś niszę / kategorię czatu")
    p_gen.add_argument("--series", action="store_true", help="Wymuś serię Part 1 + Part 2")
    p_gen.add_argument("--format", choices=["reddit", "chat"], default=None, help="Format wideo: reddit lub chat (iMessage)")

    p_pub = sub.add_parser("publish", help="Opublikuj zaległe lub wskazane wideo")
    p_pub.add_argument("--video-id", type=int, default=None, help="Konkretne ID wideo z bazy")

    sub.add_parser("retry", help="Ponów wszystkie nieudane/oczekujące publikacje")
    sub.add_parser("stats", help="Wyświetl statystyki bazy SQLite")
    sub.add_parser("doctor", help="Sprawdź środowisko, FFmpeg, dysk, RAM i konfigurację API")
    sub.add_parser("zernio", help="Wylistuj podpięte konta w Zernio (read-only)")
    sub.add_parser("cleanup", help="Posprzątaj pliki tymczasowe i stare opublikowane wideo")

    p_auth = sub.add_parser("auth", help="Autoryzacja OAuth2 dla platform")
    p_auth.add_argument("platform", choices=["youtube"], help="Platforma do autoryzacji")
    p_auth.add_argument("--headless", action="store_true", help="Tryb bez przeglądarki (np. przez SSH na RPi)")

    p_dash = sub.add_parser("dashboard", help="Uruchom lokalny panel webowy (przeglądarka)")
    p_dash.add_argument("--host", default="0.0.0.0", help="Adres nasłuchiwania (domyślnie 0.0.0.0)")
    p_dash.add_argument("--port", type=int, default=8090, help="Port HTTP (domyślnie 8090)")

    args = parser.parse_args(argv)
    cfg = load_config(args.config, args.env)
    cfg.ensure_dirs()
    setup_logging(cfg.paths.logs_dir)
    db = BotDatabase(cfg.paths.db_path)

    if args.command == "doctor":
        return cmd_doctor(cfg)

    if args.command == "dashboard":
        from bot.web.dashboard import serve_dashboard

        serve_dashboard(
            host=args.host,
            port=args.port,
            cfg_path=Path(args.config).resolve() if args.config else None,
            env_path=Path(args.env).resolve() if args.env else None,
        )
        return 0

    if args.command == "zernio":
        from bot.publishers.zernio_pub import ZernioPublisher

        accs = ZernioPublisher(cfg).list_connected_accounts()
        print(json.dumps([a.__dict__ for a in accs], indent=2, ensure_ascii=False))
        return 0

    if args.command == "cleanup":
        res = cleanup_old_files(cfg)
        print("Wyczyszczono:", res)
        return 0

    if args.command == "stats":
        print(json.dumps(db.get_stats(), indent=2, ensure_ascii=False))
        return 0

    if args.command == "auth":
        if args.platform == "youtube":
            from bot.publishers.youtube import YouTubePublisher

            yt = YouTubePublisher(cfg)
            token_path = yt.authorize_interactive(headless=args.headless)
            print(f"Zapisano token YouTube w: {token_path}")
            return 0

    if args.command == "generate":
        from bot.pipeline import generate_and_render

        vid, path, dur = generate_and_render(
            cfg,
            db,
            forced_niche=args.niche,
            force_series=True if args.series else None,
            forced_format=args.format,
        )
        print(f"Wygenerowano video_id={vid}: {path} ({dur:.1f}s)")
        return 0

    if args.command == "publish":
        from bot.pipeline import publish_video, retry_pending_publications

        if args.video_id is not None:
            results = publish_video(cfg, db, args.video_id)
            print("Wyniki publikacji:", results)
        else:
            count = retry_pending_publications(cfg, db)
            print(f"Przetworzono oczekujących wideo: {count}")
        return 0

    if args.command == "retry":
        from bot.pipeline import retry_pending_publications

        count = retry_pending_publications(cfg, db)
        print(f"Ponowiono wideo: {count}")
        return 0

    if args.command == "run":
        from bot.pipeline import run_full_cycle

        summary = run_full_cycle(
            cfg,
            db,
            forced_niche=args.niche,
            force_series=True if args.series else None,
            forced_format=args.format,
        )
        print(
            f"Cykl zakończony: video_id={summary['video_id']} "
            f"({summary['duration_sec']:.1f}s) -> {summary['file_path']}"
        )
        return 0

    return 0
