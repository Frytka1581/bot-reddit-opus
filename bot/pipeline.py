# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bot.audio.aligner import find_hook_end_time
from bot.audio.tts_engine import synthesize_speech
from bot.config import BotConfig
from bot.content.story_generator import StoryGenerator
from bot.db import BotDatabase
from bot.publishers.base import BasePublisher, PublishResult
from bot.publishers.instagram import InstagramPublisher
from bot.publishers.telegram_bot import TelegramNotifier
from bot.publishers.tiktok import TikTokPublisher
from bot.publishers.webhook import WebhookPublisher
from bot.publishers.youtube import YouTubePublisher
from bot.publishers.zernio_pub import ZernioPublisher
from bot.system_guard import check_system_health, cleanup_old_files
from bot.video.renderer import render_video

logger = logging.getLogger("redditbot.pipeline")


def _slugify(text: str, max_len: int = 44) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:max_len] or "story"


def get_publishers(cfg: BotConfig) -> List[BasePublisher]:
    return [
        YouTubePublisher(cfg),
        InstagramPublisher(cfg),
        TikTokPublisher(cfg),
        ZernioPublisher(cfg),
        WebhookPublisher(cfg),
    ]


def get_enabled_platform_names(cfg: BotConfig) -> List[str]:
    return [p.platform_name for p in get_publishers(cfg) if p.is_enabled()]


def _generate_and_render_chat(
    cfg: BotConfig,
    db: BotDatabase,
    *,
    forced_niche: Optional[str] = None,
) -> Tuple[int, Path, float]:
    from bot.chat.chat_audio import synthesize_chat_audio
    from bot.chat.chat_generator import ChatStoryGenerator, ChatStoryPackage
    from bot.chat.chat_renderer import render_chat_video

    chat_gen = ChatStoryGenerator(cfg, db)
    pkg = chat_gen.generate_chat_story(forced_category=forced_niche)
    story_id = chat_gen.persist_chat_package(pkg)
    story_row = db.get_story(story_id)
    assert story_row is not None

    work_dir = cfg.paths.temp_dir / f"run_chat_{story_id}_{uuid.uuid4().hex[:6]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        audio_bundle = synthesize_chat_audio(cfg, pkg, work_dir)
        slug = _slugify(pkg.title)
        out_path = cfg.paths.output_dir / f"chat_{slug}_{story_id}.mp4"
        render_res = render_chat_video(
            cfg,
            db,
            pkg=pkg,
            audio_bundle=audio_bundle,
            output_path=out_path,
            work_dir=work_dir,
        )
        video_id = db.insert_video(
            story_id=story_id,
            file_path=str(render_res.output_path),
            duration_sec=render_res.duration_sec,
            file_size_bytes=render_res.file_size_bytes,
            bg_file=render_res.bg_file,
            bg_start_sec=render_res.bg_start_sec,
            status="rendered",
        )
        db.update_story_script_and_status(story_id, status="rendered")
        for plat in get_enabled_platform_names(cfg):
            db.ensure_platform_post(video_id, plat)
        logger.info(
            "Wyrenderowano Chat Story video_id=%s: %s (%.1fs, %.2f MB)",
            video_id,
            render_res.output_path.name,
            render_res.duration_sec,
            render_res.file_size_bytes / (1024 * 1024),
        )
        return video_id, render_res.output_path, render_res.duration_sec
    except Exception:
        db.update_story_script_and_status(story_id, status="failed")
        raise
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


def generate_and_render(
    cfg: BotConfig,
    db: BotDatabase,
    *,
    forced_niche: Optional[str] = None,
    force_series: Optional[bool] = None,
    forced_format: Optional[str] = None,
) -> Tuple[int, Path, float]:
    cfg.ensure_dirs()
    active_format = (forced_format or cfg.content.format or "reddit").strip().lower()
    if active_format == "chat":
        return _generate_and_render_chat(cfg, db, forced_niche=forced_niche)

    story_gen = StoryGenerator(cfg, db)

    story_row = db.pop_next_queued_story() if not forced_niche and not force_series else None
    if story_row:
        logger.info(
            "Pobrano zaplanowaną historię z kolejki: ID=%s (Part %s, %s)",
            story_row["id"],
            story_row.get("part_number", 1),
            story_row["title"],
        )
    else:
        pkg = story_gen.generate_story(forced_niche=forced_niche, force_series=force_series)
        story_id = story_gen.persist_story_package(pkg)
        story_row = db.get_story(story_id)
        assert story_row is not None

    work_dir = cfg.paths.temp_dir / f"run_{story_row['id']}_{uuid.uuid4().hex[:6]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    audio_path = work_dir / "voice.mp3"

    try:
        tts_res = synthesize_speech(cfg, story_row["script_text"], story_row["voice_gender"], audio_path)
        target_min = cfg.monetization.target_duration_min

        # Guard długości nagrania (rozszerzanie i ewentualna korekta tempa Edge-TTS)
        if tts_res.duration_sec < target_min:
            logger.info(
                "Audio ma %.1fs (< %.1fs) — dostrajam długość...",
                tts_res.duration_sec,
                target_min,
            )
            if tts_res.duration_sec < target_min - 6.0 and cfg.gemini_api_key:
                try:
                    expanded = story_gen.expand_story_if_too_short(
                        story_row["script_text"], tts_res.duration_sec, target_min
                    )
                    if expanded != story_row["script_text"]:
                        db.update_story_script_and_status(story_row["id"], script_text=expanded)
                        story_row["script_text"] = expanded
                        tts_res = synthesize_speech(
                            cfg, expanded, story_row["voice_gender"], audio_path
                        )
                except Exception as exc:
                    logger.warning("Nie udało się wydłużyć historii przez Gemini: %s", exc)

            if tts_res.duration_sec < target_min - 3.0 and cfg.audio.provider.lower() == "edge":
                retry_audio_path = work_dir / "voice_retry.mp3"
                retry_res = synthesize_speech(
                    cfg,
                    story_row["script_text"],
                    story_row["voice_gender"],
                    retry_audio_path,
                    rate_override=cfg.audio.slow_retry_rate,
                    voice_override=tts_res.voice_name,
                )
                if retry_res.duration_sec > tts_res.duration_sec:
                    tts_res = retry_res

        hook_end_sec = find_hook_end_time(tts_res.words, story_row["hook"])
        slug = _slugify(story_row["title"])
        part_suffix = f"_p{story_row['part_number']}" if story_row.get("series_group_id") else ""
        out_path = cfg.paths.output_dir / f"{slug}{part_suffix}_{story_row['id']}.mp4"

        render_res = render_video(
            cfg,
            db,
            story_row=story_row,
            tts_result=tts_res,
            hook_end_sec=hook_end_sec,
            output_path=out_path,
            work_dir=work_dir,
            min_output_duration=target_min if target_min >= 60.0 else 0.0,
        )

        video_id = db.insert_video(
            story_id=story_row["id"],
            file_path=str(render_res.output_path),
            duration_sec=render_res.duration_sec,
            file_size_bytes=render_res.file_size_bytes,
            bg_file=render_res.bg_file,
            bg_start_sec=render_res.bg_start_sec,
            status="rendered",
        )
        db.update_story_script_and_status(story_row["id"], status="rendered")

        for plat in get_enabled_platform_names(cfg):
            db.ensure_platform_post(video_id, plat)

        logger.info(
            "Wyrenderowano video_id=%s: %s (%.1fs, %.2f MB, napisy=%s)",
            video_id,
            render_res.output_path.name,
            render_res.duration_sec,
            render_res.file_size_bytes / (1024 * 1024),
            render_res.subtitle_engine_used,
        )
        return video_id, render_res.output_path, render_res.duration_sec
    except Exception:
        db.update_story_script_and_status(story_row["id"], status="failed")
        raise
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


def publish_video(cfg: BotConfig, db: BotDatabase, video_id: int) -> List[PublishResult]:
    video_row = db.get_video(video_id)
    if not video_row:
        raise ValueError(f"Nie znaleziono wideo o ID={video_id}")
    story_row = db.get_story(video_row["story_id"])
    if not story_row:
        raise ValueError(f"Nie znaleziono historii dla video_id={video_id}")

    video_path = Path(video_row["file_path"])
    if not video_path.exists():
        raise FileNotFoundError(f"Plik wideo nie istnieje: {video_path}")

    existing_posts = db.get_video_platform_posts(video_id)
    publishers = [p for p in get_publishers(cfg) if p.is_enabled()]
    results: List[PublishResult] = []

    for pub in publishers:
        prev = existing_posts.get(pub.platform_name)
        if prev and prev["status"] in {"published", "draft"}:
            logger.info("Pomijam %s dla video_id=%s (już status=%s)", pub.platform_name, video_id, prev["status"])
            continue

        res = pub.publish(video_path, story_row)
        db.record_platform_result(
            video_id=video_id,
            platform=pub.platform_name,
            status=res.status,
            external_id=res.external_id,
            external_url=res.external_url,
            last_error=res.error,
        )
        results.append(res)

    # Jeśli wszystkie włączone platformy zakończyły się sukcesem, przenieś plik do uploaded/
    if publishers:
        updated_posts = db.get_video_platform_posts(video_id)
        all_done = all(
            updated_posts.get(p.platform_name, {}).get("status") in {"published", "draft"}
            for p in publishers
        )
        if all_done and video_path.parent.resolve() != cfg.paths.uploaded_dir.resolve():
            dest = cfg.paths.uploaded_dir / video_path.name
            shutil.move(str(video_path), str(dest))
            db.update_video_path(video_id, str(dest), status="published")
            logger.info("Przeniesiono w pełni opublikowane wideo do: %s", dest)

    return results


def retry_pending_publications(cfg: BotConfig, db: BotDatabase) -> int:
    enabled = get_enabled_platform_names(cfg)
    if not enabled:
        return 0
    pending_videos = db.get_pending_or_failed_videos(enabled)
    retried = 0
    for v in pending_videos:
        if not Path(v["file_path"]).exists():
            continue
        logger.info("Ponawiam oczekujące publikacje dla video_id=%s...", v["id"])
        publish_video(cfg, db, v["id"])
        retried += 1
    return retried


def run_full_cycle(
    cfg: BotConfig,
    db: BotDatabase,
    *,
    forced_niche: Optional[str] = None,
    force_series: Optional[bool] = None,
    forced_format: Optional[str] = None,
) -> Dict[str, Any]:
    cfg.ensure_dirs()
    telegram = TelegramNotifier(cfg)

    health = check_system_health(cfg)
    for w in health.warnings:
        logger.warning("RPi/System ostrzeżenie: %s", w)
        if telegram.enabled:
            telegram.send_message(f"⚠️ Ostrzeżenie RPi: {w}")
    if not health.ok:
        err_msg = "; ".join(health.errors)
        logger.error("Przerwano uruchomienie z powodu zasobów systemowych: %s", err_msg)
        if telegram.enabled and cfg.platforms.telegram.notify_on_error:
            telegram.send_message(f"🛑 Krytyczny błąd zasobów RPi:\n{err_msg}")
        raise RuntimeError(err_msg)

    try:
        retried = retry_pending_publications(cfg, db)
        video_id, out_path, dur_sec = generate_and_render(
            cfg,
            db,
            forced_niche=forced_niche,
            force_series=force_series,
            forced_format=forced_format,
        )
        results = publish_video(cfg, db, video_id)
        story_row = db.get_story(db.get_video(video_id)["story_id"])  # type: ignore[index]

        # Po ewentualnym przeniesieniu do uploaded_dir odśwież ścieżkę
        final_video_row = db.get_video(video_id)
        final_path = Path(final_video_row["file_path"]) if final_video_row else out_path

        if telegram.enabled and cfg.platforms.telegram.notify_on_success and story_row is not None:
            telegram.send_run_report(
                video_path=final_path,
                duration_sec=dur_sec,
                story_row=story_row,
                results=results,
            )

        cleaned = cleanup_old_files(cfg)
        return {
            "video_id": video_id,
            "file_path": str(final_path),
            "duration_sec": dur_sec,
            "retried_previous": retried,
            "publish_results": results,
            "cleanup": cleaned,
        }
    except Exception as exc:
        logger.exception("Błąd w cyklu pipeline: %s", exc)
        if telegram.enabled and cfg.platforms.telegram.notify_on_error:
            telegram.send_message(f"❌ Błąd cyklu RedditBot:\n{exc}")
        raise
