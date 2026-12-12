# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import wave
import struct
import math
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from bot.audio.aligner import (
    WordTiming,
    build_proportional_alignment,
    find_hook_end_time,
    group_words_into_chunks,
)
from bot.audio.tts_engine import TTSResult, synthesize_edge_tts
from bot.config import load_config
from bot.content.prompts import sanitize_for_monetization
from bot.content.story_generator import StoryGenerator
from bot.db import BotDatabase, compute_story_hash
from bot.publishers.zernio_pub import ZernioPublisher
from bot.web.dashboard import (
    build_updated_crontab,
    create_server,
    parse_bot_schedule,
    read_masked_keys,
    update_keys_file,
)
from bot.video.reddit_card import render_cta_banner, render_reddit_card
from bot.video.renderer import discover_backgrounds, probe_video_info, render_video
from bot.video.sfx_music import ensure_default_music_tracks, generate_hook_pop_wav, pick_background_music
from bot.video.subtitles import generate_ass_subtitles, generate_png_concat_subtitles
from bot.chat.chat_audio import ChatTimelineEvent, _clean_text_for_tts
from bot.chat.chat_generator import ChatStoryGenerator
from bot.chat.chat_renderer import _build_render_slices, _render_overlay_frame, render_floating_chat_card
from bot.chat.chat_sfx import (
    generate_receive_sfx,
    generate_send_sfx,
    generate_slowed_reverb_bed_wav,
    generate_twist_boom_sfx,
    generate_typing_sfx,
)
from bot.video.fonts import resolve_bold_font, resolve_regular_font


ROOT_DIR = Path(__file__).resolve().parent.parent


def _make_dummy_wav(path: Path, duration_sec: float = 8.0, sample_rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    total_samples = int(duration_sec * sample_rate)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total_samples):
            val = int(4000 * math.sin(2 * math.pi * 220.0 * (i / sample_rate)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return path


class BotUnitAndIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="redditbot_test_"))
        self.db = BotDatabase(self.tmp_dir / "test.db")
        self.cfg = load_config(ROOT_DIR / "config.yaml", env_path=self.tmp_dir / ".env.nonexistent")
        self.cfg.paths.data_dir = self.tmp_dir / "data"
        self.cfg.paths.output_dir = self.tmp_dir / "output"
        self.cfg.paths.uploaded_dir = self.tmp_dir / "uploaded"
        self.cfg.paths.temp_dir = self.tmp_dir / "tmp"
        self.cfg.paths.logs_dir = self.tmp_dir / "logs"
        self.cfg.paths.db_path = self.tmp_dir / "test.db"
        self.cfg.ensure_dirs()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_database_dedup_series_and_platforms(self) -> None:
        text1 = "I checked our security logs and found my boss inside the server room."
        sid1 = self.db.insert_story(
            source="ai_series",
            reddit_id=None,
            niche="revenge",
            subreddit="ProRevenge",
            username="throwaway_111",
            title="Server Room Twist Part 1",
            hook="I checked our security logs.",
            script_text=text1,
            voice_gender="male",
            mood="revenge",
            metadata={"yt_title": "Part 1 #shorts"},
            series_group_id="grp1",
            part_number=1,
            status="rendered",
        )
        sid2 = self.db.insert_story(
            source="ai_series",
            reddit_id="abc123",
            niche="revenge",
            subreddit="ProRevenge",
            username="throwaway_111",
            title="Server Room Twist Part 2",
            hook="Part two of the security log incident.",
            script_text=text1 + " Part two continues.",
            voice_gender="male",
            mood="revenge",
            metadata={"yt_title": "Part 2 #shorts"},
            series_group_id="grp1",
            part_number=2,
            status="queued",
        )
        self.assertTrue(self.db.story_exists(compute_story_hash(text1)))
        self.assertTrue(self.db.reddit_id_exists("abc123"))

        queued = self.db.pop_next_queued_story()
        self.assertIsNotNone(queued)
        self.assertEqual(queued["id"], sid2)
        self.assertEqual(queued["part_number"], 2)

        vid = self.db.insert_video(
            story_id=sid1,
            file_path=str(self.tmp_dir / "v1.mp4"),
            duration_sec=65.2,
            file_size_bytes=5_000_000,
            bg_file="background_video.mp4",
            bg_start_sec=120.0,
        )
        self.db.ensure_platform_post(vid, "youtube")
        self.db.ensure_platform_post(vid, "instagram")
        self.db.record_platform_result(video_id=vid, platform="youtube", status="published", external_id="yt_1")
        self.db.record_platform_result(video_id=vid, platform="instagram", status="failed", last_error="timeout")

        pending = self.db.get_pending_or_failed_videos(["youtube", "instagram"])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], vid)

        self.db.record_bg_segment("background_video.mp4", 120.0, 185.2)
        segs = self.db.get_used_bg_segments("background_video.mp4")
        self.assertEqual(segs, [(120.0, 185.2)])

    def test_brand_safety_sanitizer_and_story_generator_mock(self) -> None:
        raw = "**AITA** for telling my MIL she stole $5k? Read [here](https://example.com) asshole!"
        clean = sanitize_for_monetization(raw)
        self.assertNotIn("**", clean)
        self.assertNotIn("https://", clean)
        self.assertIn("Am I the jerk", clean)
        self.assertIn("mother-in-law", clean)
        self.assertIn("5 thousand", clean)
        self.assertIn("jerk", clean)

        fake_series_json = {
            "subreddit": "ProRevenge",
            "username": "throwaway_88",
            "voice_gender": "female",
            "mood": "revenge",
            "part1": {
                "title": "My boss stole my bonus",
                "hook": "My boss canceled my bonus right before my flight.",
                "story_text": "My boss canceled my bonus right before my flight. " + ("word " * 175) + "Stay tuned for part two!",
                "yt_title": "Boss Canceled My Bonus",
                "yt_description": "Crazy story",
                "yt_tags": ["prorevenge", "workplace"],
                "tiktok_caption": "Wait for part 2",
                "tiktok_hashtags": ["prorevenge", "storytime"],
                "ig_caption": "Thoughts?",
                "ig_hashtags": ["revenge", "reels"],
                "pinned_comment": "Should I have quit sooner?",
            },
            "part2": {
                "title": "Part 2 Boss Panic",
                "hook": "Part two of my boss canceling my bonus.",
                "story_text": "Part two of my boss canceling my bonus. " + ("word " * 175) + "Was I too harsh?",
                "yt_title": "Boss Panic Part 2",
                "yt_description": "Part 2",
                "yt_tags": ["prorevenge", "karma"],
                "tiktok_caption": "Instant karma",
                "tiktok_hashtags": ["karma", "storytime"],
                "ig_caption": "Fair play?",
                "ig_hashtags": ["karma", "reels"],
                "pinned_comment": "Who was right?",
            },
        }
        gen = StoryGenerator(self.cfg, self.db)
        with patch.object(gen, "_call_gemini_json", return_value=fake_series_json):
            pkg = gen._generate_two_part_series("revenge")
            sid1 = gen.persist_story_package(pkg)
            self.assertGreater(sid1, 0)
            queued_p2 = self.db.pop_next_queued_story()
            self.assertIsNotNone(queued_p2)
            self.assertEqual(queued_p2["part_number"], 2)
            self.assertEqual(queued_p2["voice_gender"], "female")

    def test_aligner_chunks_and_hook_end(self) -> None:
        text = "I found a hidden safe behind our bookshelf. Inside were three passports!"
        words = build_proportional_alignment(text, total_duration=6.0)
        self.assertEqual(len(words), len(text.split()))
        self.assertGreater(words[0].end, words[0].start)
        self.assertLessEqual(words[-1].end, 6.0)

        hook_end = find_hook_end_time(words, "I found a hidden safe behind our bookshelf.")
        self.assertGreaterEqual(hook_end, 2.2)
        self.assertLessEqual(hook_end, 6.5)

        steps = group_words_into_chunks(words, max_words=3, max_chars=22)
        self.assertTrue(len(steps) >= len(words))
        for step in steps:
            self.assertTrue(1 <= len(step.words) <= 3)
            self.assertTrue(0 <= step.active_index < len(step.words))

    def test_reddit_card_subtitles_and_sfx(self) -> None:
        card_modern = render_reddit_card(
            self.tmp_dir / "card_modern.png",
            subreddit="AmItheAsshole",
            username="throwaway_99",
            hook_text="I walked out of my own birthday dinner after my sister announced her engagement at my table.",
            style="modern",
        )
        with Image.open(card_modern) as im:
            self.assertEqual(im.mode, "RGBA")
            self.assertGreater(im.size[0], 900)

        tpl_file = ROOT_DIR / "reddit_temp.png"
        if tpl_file.exists():
            card_tpl = render_reddit_card(
                self.tmp_dir / "card_tpl.png",
                subreddit="TrueOffMyChest",
                username="user1",
                hook_text="I checked our ring camera and could not believe what I saw.",
                style="template",
                template_path=tpl_file,
            )
            with Image.open(card_tpl) as im_tpl:
                self.assertEqual(im_tpl.mode, "RGBA")

        cta_path = render_cta_banner(self.tmp_dir / "cta.png", "Follow & Comment Part 2!")
        self.assertTrue(cta_path.exists())

        steps = group_words_into_chunks(
            [
                WordTiming("I", 0.1, 0.3),
                WordTiming("CHECKED", 0.3, 0.7),
                WordTiming("LOGS.", 0.7, 1.2),
            ]
        )
        ass_path = generate_ass_subtitles(steps, self.tmp_dir / "test.ass")
        ass_content = ass_path.read_text(encoding="utf-8")
        self.assertIn("[Script Info]", ass_content)
        self.assertIn("Dialogue: 0,", ass_content)

        concat_path = generate_png_concat_subtitles(steps, self.tmp_dir / "sub_pngs", total_duration=2.0)
        concat_txt = concat_path.read_text(encoding="utf-8")
        self.assertIn("ffconcat version 1.0", concat_txt)
        # Ostatni wiersz nie może mieć dyrektywy duration
        last_line = [ln for ln in concat_txt.splitlines() if ln.strip()][-1]
        self.assertTrue(last_line.startswith("file "))

        wav_path = generate_hook_pop_wav(self.tmp_dir / "pop.wav")
        self.assertTrue(wav_path.exists())
        self.assertGreater(wav_path.stat().st_size, 1000)

        music_dir = self.tmp_dir / "music"
        tracks = ensure_default_music_tracks(music_dir)
        self.assertEqual(len(tracks), 3)
        chosen_music = pick_background_music(music_dir, "suspense")
        self.assertIsNotNone(chosen_music)
        self.assertIn("suspense", chosen_music.stem.lower())

    def test_real_ffmpeg_render_integration(self) -> None:
        if not discover_backgrounds(self.cfg):
            self.skipTest("Brak pliku tła wideo do testu integracyjnego")
        self.cfg.video.music_dir = str(self.tmp_dir / "music_integ")

        story_text = (
            "I checked our smart doorbell logs to see who took my package, "
            "and ended my five-year engagement ten minutes later. "
            "The timestamp showed my partner handing my spare apartment key to someone I never met."
        )
        hook_text = "I checked our smart doorbell logs to see who took my package."

        story_id = self.db.insert_story(
            source="ai",
            reddit_id=None,
            niche="drama_aita",
            subreddit="TrueOffMyChest",
            username="throwaway_404",
            title="Doorbell Discovery",
            hook=hook_text,
            script_text=story_text,
            voice_gender="female",
            mood="dramatic",
            metadata={"yt_title": "Doorbell Discovery #shorts"},
        )
        story_row = self.db.get_story(story_id)
        assert story_row is not None

        audio_file = self.tmp_dir / "tts_test.mp3"
        try:
            tts_res = synthesize_edge_tts(story_text, "en-US-AvaNeural", "+10%", audio_file)
        except Exception:
            wav_fallback = _make_dummy_wav(self.tmp_dir / "fallback.wav", duration_sec=8.0)
            tts_res = TTSResult(
                audio_path=wav_fallback,
                duration_sec=8.0,
                voice_name="fallback",
                words=build_proportional_alignment(story_text, 8.0),
                used_word_boundaries=False,
            )

        self.assertGreater(tts_res.duration_sec, 4.0)
        hook_end = find_hook_end_time(tts_res.words, hook_text)
        out_mp4 = self.tmp_dir / "rendered_test.mp4"
        res = render_video(
            self.cfg,
            self.db,
            story_row=story_row,
            tts_result=tts_res,
            hook_end_sec=hook_end,
            output_path=out_mp4,
            work_dir=self.tmp_dir / "render_work",
        )
        self.assertTrue(res.output_path.exists())
        info = probe_video_info(res.output_path)
        self.assertEqual(info["width"], self.cfg.video.width)
        self.assertEqual(info["height"], self.cfg.video.height)
        self.assertEqual(info["codec"], "h264")
        self.assertGreater(info["duration"], 4.0)

    def test_zernio_config_and_publisher_mock(self) -> None:
        env_file = self.tmp_dir / "zernio_test.env"
        env_file.write_text(
            "ZERNIO_ENABLED=true\n"
            "ZERNIO_API_KEY=sk_mock_123\n"
            "ZERNIO_TARGET_PLATFORMS=instagram,tiktok\n"
            "ZERNIO_TIKTOK_DRAFT=false\n"
            "ZERNIO_PUBLISH_NOW=true\n",
            encoding="utf-8",
        )
        old_env = {
            k: os.environ.get(k)
            for k in (
                "ZERNIO_ENABLED",
                "ZERNIO_API_KEY",
                "ZERNIO_TARGET_PLATFORMS",
                "ZERNIO_TIKTOK_DRAFT",
                "ZERNIO_PUBLISH_NOW",
            )
        }
        try:
            for k in old_env:
                os.environ.pop(k, None)
            z_cfg = load_config(ROOT_DIR / "config.yaml", env_path=env_file)
            self.assertTrue(z_cfg.platforms.zernio.enabled)
            self.assertEqual(z_cfg.platforms.zernio.api_key, "sk_mock_123")
            self.assertEqual(z_cfg.platforms.zernio.target_platforms, ["instagram", "tiktok"])

            dummy_mp4 = self.tmp_dir / "demo_video.mp4"
            dummy_mp4.write_bytes(b"\x00\x00\x00\x20ftypmp42testbytes")

            story_row = {
                "id": 42,
                "title": "Doorbell Twist",
                "hook": "I checked our doorbell logs.",
                "metadata": {
                    "ig_caption": "IG caption here",
                    "ig_hashtags": ["reels", "storytime"],
                    "tiktok_caption": "TT caption here",
                    "tiktok_hashtags": ["fyp", "redditstories"],
                    "pinned_comment": "Who was wrong?",
                },
            }

            mock_client = MagicMock()
            mock_client.accounts.list_accounts.return_value = {
                "accounts": [
                    {"_id": "acc_ig_1", "platform": "instagram", "username": "frytka1581", "isActive": True},
                    {"_id": "acc_tt_1", "platform": "tiktok", "username": "xalerin_", "isActive": True},
                    {"_id": "acc_yt_off", "platform": "youtube", "username": "old", "isActive": False},
                ]
            }
            mock_client.media.get_media_presigned_url.return_value = {
                "uploadUrl": "https://r2.example.com/presigned?sig=1",
                "publicUrl": "https://media.zernio.com/temp/demo_video.mp4",
            }
            mock_client.posts.create_post.return_value = {
                "post": {
                    "_id": "65f1c0a9e2b5af0012ab34cd",
                    "status": "published",
                    "platforms": [
                        {"platform": "instagram", "platformPostUrl": "https://instagram.com/reel/123"},
                        {"platform": "tiktok", "platformPostUrl": "https://tiktok.com/@xalerin_/video/456"},
                    ],
                }
            }

            mock_put_resp = MagicMock()
            mock_put_resp.raise_for_status.return_value = None

            pub = ZernioPublisher(z_cfg)
            with patch("bot.publishers.zernio_pub.Zernio", return_value=mock_client), patch(
                "bot.publishers.zernio_pub.requests.put", return_value=mock_put_resp
            ) as mock_put:
                res = pub.publish(dummy_mp4, story_row)

            self.assertEqual(res.status, "published")
            self.assertEqual(res.external_id, "65f1c0a9e2b5af0012ab34cd")
            self.assertIn("instagram:", res.external_url or "")
            self.assertIn("tiktok:", res.external_url or "")

            # Presigned PUT nie może wysyłać nagłówka Authorization
            put_headers = mock_put.call_args.kwargs["headers"]
            self.assertNotIn("Authorization", put_headers)
            self.assertEqual(put_headers["Content-Type"], "video/mp4")

            create_kwargs = mock_client.posts.create_post.call_args.kwargs
            self.assertTrue(create_kwargs["publish_now"])
            self.assertFalse(create_kwargs["is_draft"])
            self.assertEqual(
                create_kwargs["media_items"],
                [{"url": "https://media.zernio.com/temp/demo_video.mp4", "type": "video"}],
            )
            plats = {p["platform"]: p for p in create_kwargs["platforms"]}
            self.assertEqual(set(plats.keys()), {"instagram", "tiktok"})
            self.assertTrue(plats["instagram"]["platformSpecificData"]["shareToFeed"])
            self.assertEqual(plats["instagram"]["platformSpecificData"]["firstComment"], "Who was wrong?")

            tt_settings = plats["tiktok"]["platformSpecificData"]["tiktokSettings"]
            self.assertEqual(tt_settings["privacy_level"], "PUBLIC_TO_EVERYONE")
            self.assertTrue(tt_settings["content_preview_confirmed"])
            self.assertTrue(tt_settings["express_consent_given"])
            self.assertFalse(tt_settings["draft"])
        finally:
            for k, prev_v in old_env.items():
                if prev_v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = prev_v

    def test_dashboard_crontab_keys_and_http_api(self) -> None:
        # 1. Crontab preservation test (trener + @reboot must stay intact)
        sample_cron = (
            "30 6 * * * cd /home/pi/apps/trener && /home/pi/apps/trener/venv/bin/python3 sync.py\n"
            "@reboot /home/pi/apps/bot-reddit/deploy/start_dashboard.sh\n"
            "0 15 * * * /home/pi/apps/bot-reddit/deploy/run_cron.sh --jitter\n"
        )
        parsed = parse_bot_schedule(sample_cron)
        self.assertTrue(parsed["enabled"])
        self.assertTrue(parsed["jitter"])
        self.assertEqual(parsed["slots"], [{"hour": 15, "minute": 0, "days": "*"}])

        updated_cron = build_updated_crontab(
            sample_cron,
            slots=[{"hour": 12, "minute": 30, "days": "1,3,5"}],
            app_dir=self.tmp_dir,
            enabled=False,
            jitter=False,
        )
        self.assertIn("trener/venv/bin/python3", updated_cron)
        self.assertIn("start_dashboard.sh", updated_cron)
        parsed2 = parse_bot_schedule(updated_cron)
        self.assertFalse(parsed2["enabled"])
        self.assertFalse(parsed2["jitter"])
        self.assertEqual(parsed2["slots"], [{"hour": 12, "minute": 30, "days": "1,3,5"}])

        # 2. Masked keys + non-destructive update test
        key_root = self.tmp_dir / "keys_proj"
        key_root.mkdir(parents=True, exist_ok=True)
        (key_root / "klucze.env").write_text(
            "GEMINI_API_KEY=AIzaSecret123456789\nZERNIO_ENABLED=true\n",
            encoding="utf-8",
        )
        masked = read_masked_keys(key_root)
        self.assertTrue(masked["secrets"]["GEMINI_API_KEY"]["is_set"])
        self.assertNotIn("Secret123456789", masked["secrets"]["GEMINI_API_KEY"]["masked"])
        self.assertTrue(masked["values"]["ZERNIO_ENABLED"])

        old_g = os.environ.get("GEMINI_API_KEY")
        old_z = os.environ.get("ZERNIO_ENABLED")
        try:
            updated_k = update_keys_file(
                key_root,
                {"values": {"ZERNIO_ENABLED": False}, "secrets": {"GEMINI_API_KEY": ""}},
            )
            self.assertFalse(updated_k["values"]["ZERNIO_ENABLED"])
            # Pusty sekret nie może skasować istniejącego klucza
            self.assertTrue(updated_k["secrets"]["GEMINI_API_KEY"]["is_set"])
            self.assertIn("GEMINI_API_KEY=AIzaSecret123456789", (key_root / "klucze.env").read_text(encoding="utf-8"))
        finally:
            if old_g is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_g
            if old_z is None:
                os.environ.pop("ZERNIO_ENABLED", None)
            else:
                os.environ["ZERNIO_ENABLED"] = old_z

        # 3. Live HTTP server test
        import threading
        import urllib.request
        import yaml

        cfg_file = self.tmp_dir / "dash_config.yaml"
        cfg_file.write_text(
            yaml.safe_dump(
                {
                    "monetization": {"target_duration_min": 62.0},
                    "content": {"mode": "ai", "gemini_model": "gemini-3.5-flash"},
                    "video": {"width": 720, "height": 1280},
                    "paths": {
                        "data_dir": str(self.tmp_dir / "d"),
                        "output_dir": str(self.tmp_dir / "o"),
                        "uploaded_dir": str(self.tmp_dir / "u"),
                        "temp_dir": str(self.tmp_dir / "t"),
                        "logs_dir": str(self.tmp_dir / "l"),
                        "db_path": str(self.tmp_dir / "d" / "bot.db"),
                    },
                }
            ),
            encoding="utf-8",
        )
        env_file = self.tmp_dir / "dash.env"
        env_file.write_text("ZERNIO_ENABLED=false\n", encoding="utf-8")

        srv = create_server("127.0.0.1", 0, cfg_path=cfg_file, env_path=env_file)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b"RedditBot Studio", r.read())
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as r:
                st = json.loads(r.read().decode("utf-8"))
                self.assertTrue(st["ok"])
                self.assertIn("health", st)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=5) as r:
                cf = json.loads(r.read().decode("utf-8"))
                self.assertEqual(cf["config"]["video"]["width"], 720)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/stories/queue",
                data=json.dumps(
                    {
                        "title": "Custom Test Part 2",
                        "script_text": "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen.",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                qd = json.loads(r.read().decode("utf-8"))
                self.assertTrue(qd["ok"])
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/videos", timeout=5) as r:
                vd = json.loads(r.read().decode("utf-8"))
                self.assertEqual(len(vd["queued"]), 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_chat_sfx_generator_and_ui_renderer(self) -> None:
        # 1. Wszystkie 4 syntetyczne SFX czatu + podkład slowed-reverb muszą być poprawnymi plikami WAV
        for fn, name in (
            (generate_send_sfx, "send.wav"),
            (generate_receive_sfx, "recv.wav"),
            (generate_typing_sfx, "typing.wav"),
            (generate_twist_boom_sfx, "boom.wav"),
            (generate_slowed_reverb_bed_wav, "ambient.wav"),
        ):
            p = fn(self.tmp_dir / name)
            self.assertTrue(p.exists())
            self.assertGreater(p.stat().st_size, 2000)

        # 2. Mock Gemini JSON + czyszczenie emoji + opis pod platformy + zapis w SQLite
        fake_msgs = []
        for idx in range(15):
            fake_msgs.append(
                {
                    "sender": "them" if idx % 2 == 0 else "me",
                    "text": f"wait what #{idx + 1} 🔥 are u serious rn",
                    "twist": idx == 11,
                    "typing_pause": idx == 11,
                    "tapback": "!!" if idx == 6 else "",
                    "attachment_title": "",
                    "attachment_subtitle": "",
                }
            )
        fake_chat = {
            "title": "Exposed Over Text 🚨",
            "top_hook": "WHO IS SARAH?",
            "finale_cta": "WHO WAS WRONG?",
            "contact_name": "Jake",
            "chat_time": "7:23 PM",
            "me_gender": "female",
            "them_gender": "male",
            "mood": "dramatic",
            "messages": fake_msgs,
            "yt_title": "Exposed Text Story",
            "yt_description": "Wild late-night text.",
            "yt_tags": ["textstory", "imessage"],
            "tiktok_caption": "He really thought he got away with it.",
            "tiktok_hashtags": ["textingstory", "drama"],
            "ig_caption": "Who was wrong here?",
            "ig_hashtags": ["textingstory", "reels"],
            "pinned_comment": "She showed zero mercy and honestly good for her.",
        }
        cgen = ChatStoryGenerator(self.cfg, self.db)
        with patch.object(cgen, "_call_gemini_json", return_value=fake_chat):
            pkg = cgen.generate_chat_story(forced_category="breakup_twist")

        self.assertEqual(len(pkg.messages), 15)
        self.assertNotIn("🔥", pkg.messages[0].text)
        self.assertFalse(any(m.typing_pause for m in pkg.messages))
        self.assertEqual(_clean_text_for_tts("check security_fotage.pdf right now"), "check security fotage right now")
        self.assertEqual(_clean_text_for_tts("IMG_0421.JPG... wait"), "IMG 0421 wait")
        self.assertIn("subscribe", pkg.yt_description.lower())
        self.assertIn("follow", pkg.tiktok_caption.lower())
        self.assertNotIn("subscribe", pkg.tiktok_caption.lower())
        self.assertIn("follow", pkg.ig_caption.lower())

        sid = cgen.persist_chat_package(pkg)
        row = self.db.get_story(sid)
        self.assertIsNotNone(row)
        self.assertEqual(row["source"], "ai_chat")
        self.assertEqual(row["metadata"]["format"], "chat")

        # 3. Kompaktowa karta Light Mode rośnie dynamicznie od 1 dymka do limitu z przewijaniem
        bold_f = resolve_bold_font(ROOT_DIR)
        reg_f = resolve_regular_font(ROOT_DIR)
        _, h_one = render_floating_chat_card(
            pkg, visible_count=1, typing_sender=None, typing_phase=0, show_read_receipt=False,
            bold_font=bold_f, reg_font=reg_f, theme="light",
        )
        _, h_full = render_floating_chat_card(
            pkg, visible_count=15, typing_sender=None, typing_phase=0, show_read_receipt=True,
            bold_font=bold_f, reg_font=reg_f, theme="light",
        )
        self.assertLess(h_one, 360)
        self.assertEqual(h_full, 770)

        slices = _build_render_slices(
            [
                ChatTimelineEvent("msg", 0.0, 14.0, 6),
                ChatTimelineEvent("msg", 14.0, 22.0, 15, show_read_receipt=True, is_twist=True),
                ChatTimelineEvent("finale", 22.0, 22.85, 15, show_read_receipt=True),
            ]
        )
        self.assertTrue(slices[0].show_hook)
        self.assertFalse(slices[-1].show_hook)
        self.assertTrue(any(s.card_scale > 1.0 for s in slices))

        for theme in ("light", "dark"):
            out_png = _render_overlay_frame(
                self.tmp_dir / f"chat_frame_{theme}.png",
                pkg=pkg,
                sl=slices[-1],
                bold_font=bold_f,
                reg_font=reg_f,
                theme=theme,
                target_w=720,
                target_h=1280,
            )
            with Image.open(out_png) as im:
                self.assertEqual(im.mode, "RGBA")
                self.assertEqual(im.size, (720, 1280))


if __name__ == "__main__":
    unittest.main()
