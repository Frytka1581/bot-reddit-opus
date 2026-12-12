# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import random
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bot.audio.aligner import SubtitleChunkStep, group_words_into_chunks
from bot.audio.tts_engine import TTSResult
from bot.config import BotConfig
from bot.db import BotDatabase
from bot.system_guard import build_subprocess_prefix, check_ffmpeg_capabilities, find_binary
from bot.video.fonts import resolve_bold_font
from bot.video.reddit_card import render_cta_banner, render_reddit_card, render_support_widget
from bot.video.sfx_music import generate_hook_pop_wav, pick_background_music
from bot.video.subtitles import generate_ass_subtitles, generate_png_concat_subtitles

logger = logging.getLogger("redditbot.renderer")

_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}


@dataclass
class RenderResult:
    output_path: Path
    duration_sec: float
    file_size_bytes: int
    bg_file: str
    bg_start_sec: float
    subtitle_engine_used: str


def probe_video_info(video_path: Path) -> Dict[str, Any]:
    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        return {"duration": 0.0, "width": 0, "height": 0}
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,codec_name:format=duration",
                "-of",
                "default=noprint_wrappers=1",
                str(video_path),
            ],
            text=True,
            timeout=15,
        )
        info: Dict[str, Any] = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
        return {
            "duration": float(info.get("duration", 0.0)),
            "width": int(info.get("width", 0)),
            "height": int(info.get("height", 0)),
            "codec": info.get("codec_name", ""),
        }
    except Exception as exc:
        logger.warning("ffprobe błąd dla %s: %s", video_path, exc)
        return {"duration": 0.0, "width": 0, "height": 0}


def discover_backgrounds(cfg: BotConfig, dirs: Optional[List[str]] = None) -> List[Tuple[Path, float]]:
    hd_h264: List[Tuple[Path, float]] = []
    hd_other: List[Tuple[Path, float]] = []
    sd_found: List[Tuple[Path, float]] = []
    seen: set[Path] = set()
    for raw_dir in (dirs if dirs is not None else cfg.video.background_dirs):
        d = cfg.resolve_path(raw_dir)
        if not d.exists() or not d.is_dir():
            continue
        for item in sorted(d.iterdir()):
            if not item.is_file():
                continue
            if item.suffix.lower() not in _VIDEO_EXTS:
                continue
            name_l = item.name.lower()
            if ".part" in name_l or name_l.startswith("finalny_"):
                continue
            resolved = item.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            info = probe_video_info(resolved)
            dur = float(info.get("duration", 0.0))
            w = int(info.get("width", 0))
            h = int(info.get("height", 0))
            codec = str(info.get("codec", "")).lower()
            # Wymagamy prawdziwego strumienia wideo (pomija audio-only .webm)
            if dur >= 10.0 and w > 0 and h > 0:
                if max(w, h) >= 720:
                    if codec == "h264":
                        hd_h264.append((resolved, dur))
                    else:
                        hd_other.append((resolved, dur))
                else:
                    sd_found.append((resolved, dur))
    if hd_h264:
        return hd_h264
    return hd_other if hd_other else sd_found


def choose_non_overlapping_start(
    bg_duration: float,
    needed_duration: float,
    used_segments: List[Tuple[float, float]],
) -> float:
    max_start = max(0.0, bg_duration - needed_duration - 1.0)
    if max_start <= 1.0:
        return 0.0

    for _ in range(25):
        cand = random.uniform(0.0, max_start)
        cand_end = cand + needed_duration
        overlaps = any(not (cand_end <= u_start or cand >= u_end) for u_start, u_end in used_segments)
        if not overlaps:
            return round(cand, 2)
    return round(random.uniform(0.0, max_start), 2)


def _escape_filter_path(path: Path) -> str:
    s = str(path.resolve())
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render_video(
    cfg: BotConfig,
    db: BotDatabase,
    *,
    story_row: Dict[str, Any],
    tts_result: TTSResult,
    hook_end_sec: float,
    output_path: Path,
    work_dir: Path,
    min_output_duration: float = 0.0,
) -> RenderResult:
    caps = check_ffmpeg_capabilities()
    if not caps.available:
        raise RuntimeError("Brak zainstalowanego narzędzia ffmpeg w systemie!")

    backgrounds = discover_backgrounds(cfg)
    if not backgrounds:
        raise RuntimeError(
            "Nie znaleziono żadnego pliku tła wideo! Dodaj plik MP4 do assets/backgrounds/ lub tlo/."
        )

    bg_path, bg_duration = random.choice(backgrounds)
    used_segs = db.get_used_bg_segments(str(bg_path))
    needed_dur = max(1.0, tts_result.duration_sec)
    if min_output_duration > 0 and tts_result.duration_sec >= 45.0:
        needed_dur = max(needed_dur, float(min_output_duration))

    speed_min = max(1.0, float(cfg.video.bg_speed_min))
    speed_max = max(speed_min, float(cfg.video.bg_speed_max))
    bg_speed = round(random.uniform(speed_min, speed_max), 2)
    source_needed = needed_dur * bg_speed

    cuts_cfg = max(1, int(cfg.video.bg_scene_cuts))
    cut_starts: List[float] = []
    if cuts_cfg > 1 and needed_dur >= 20.0 and bg_duration >= source_needed * 1.3:
        num_cuts = cuts_cfg
        seg_src_dur = source_needed / num_cuts
        local_used = list(used_segs)
        for _ in range(num_cuts):
            s = choose_non_overlapping_start(bg_duration, seg_src_dur + 0.25, local_used)
            cut_starts.append(s)
            local_used.append((s, s + seg_src_dur + 0.25))
        bg_start = cut_starts[0]
    else:
        num_cuts = 1
        seg_src_dur = source_needed
        bg_start = choose_non_overlapping_start(bg_duration, source_needed, used_segs) if bg_duration > source_needed else 0.0
        cut_starts = [bg_start]

    work_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_spec = resolve_bold_font(cfg.root_dir)

    # 1. Karta Reddit PNG
    tpl_path = cfg.resolve_path(cfg.video.card_template)
    card_path = render_reddit_card(
        work_dir / "reddit_card.png",
        subreddit=story_row["subreddit"],
        username=story_row["username"],
        hook_text=story_row["hook"],
        style=cfg.video.card_style,
        template_path=tpl_path if tpl_path.exists() else None,
        font_spec=font_spec,
        width=int(cfg.video.width * 0.89),
    )

    # 2. Baner końcowy CTA PNG
    cta_path = render_cta_banner(
        work_dir / "cta_banner.png",
        cfg.monetization.cta_overlay_text,
        font_spec=font_spec,
        max_width=int(cfg.video.width * 0.84),
    )

    # 2b. Opcjonalny mid-roll widget wsparcia (np. 15.0s–18.5s u góry ekranu)
    support_path: Optional[Path] = None
    sw_start = float(cfg.monetization.midroll_widget_start_sec)
    sw_end = min(needed_dur - 5.0, sw_start + float(cfg.monetization.midroll_widget_duration_sec))
    if (
        cfg.monetization.midroll_widget_enabled
        and cfg.monetization.midroll_widget_text.strip()
        and needed_dur >= sw_start + 4.0
        and sw_end > sw_start + 0.5
    ):
        support_path = render_support_widget(
            work_dir / "support_widget.png",
            cfg.monetization.midroll_widget_text,
            font_spec=font_spec,
            max_width=int(cfg.video.width * 0.88),
        )

    # 3. Napisy (ASS gdy dostępny libass lub wymuszony, inaczej PNG+concat)
    req_engine = cfg.video.subtitle_engine.lower()
    use_ass = (req_engine == "ass") or (req_engine == "auto" and caps.has_ass)
    steps = group_words_into_chunks(
        tts_result.words,
        max_words=cfg.video.subtitle_max_words_per_chunk,
        max_chars=cfg.video.subtitle_max_chars_per_chunk,
    )
    if cfg.video.hide_subtitles_during_card:
        filtered_steps: List[SubtitleChunkStep] = []
        for st in steps:
            if st.end <= hook_end_sec:
                continue
            if st.start < hook_end_sec:
                filtered_steps.append(
                    SubtitleChunkStep(
                        words=st.words,
                        active_index=st.active_index,
                        start=round(hook_end_sec, 3),
                        end=st.end,
                    )
                )
            else:
                filtered_steps.append(st)
        steps = filtered_steps

    ass_path: Optional[Path] = None
    concat_path: Optional[Path] = None
    if use_ass:
        ass_path = generate_ass_subtitles(
            steps,
            work_dir / "subtitles.ass",
            width=cfg.video.width,
            height=cfg.video.height,
            mood=story_row.get("mood", "dramatic"),
            font_family=font_spec.family,
        )
        engine_used = "ass"
    else:
        concat_path = generate_png_concat_subtitles(
            steps,
            work_dir / "sub_frames",
            total_duration=needed_dur,
            width=int(cfg.video.width * 0.90),
            height=max(180, int(cfg.video.height * 0.13)),
            mood=story_row.get("mood", "dramatic"),
            font_spec=font_spec,
        )
        engine_used = "png_concat"

    # 4. Audio SFX + Muzyka
    sfx_path: Optional[Path] = None
    if cfg.audio.enable_hook_sfx:
        sfx_path = generate_hook_pop_wav(work_dir / "hook_pop.wav")

    music_path = pick_background_music(cfg.resolve_path(cfg.video.music_dir), story_row.get("mood", "dramatic"))

    # 5. Budowa polecenia FFmpeg
    w, h = cfg.video.width, cfg.video.height
    cmd: List[str] = build_subprocess_prefix(cfg) + [caps.binary, "-y", "-hide_banner", "-loglevel", "warning"]

    # Inputs 0..(num_cuts-1): Tło wideo (szybki input seek)
    if num_cuts > 1:
        for s in cut_starts:
            cmd.extend(["-ss", f"{s:.2f}", "-t", f"{seg_src_dur + 0.15:.2f}", "-i", str(bg_path)])
    elif bg_duration < source_needed:
        cmd.extend(["-stream_loop", "-1", "-i", str(bg_path)])
    else:
        cmd.extend(["-ss", f"{bg_start:.2f}", "-i", str(bg_path)])

    audio_idx = num_cuts
    card_idx = num_cuts + 1
    cta_idx = num_cuts + 2

    # Input audio lektora + statyczne klatki PNG
    cmd.extend(["-i", str(tts_result.audio_path)])
    cmd.extend(["-i", str(card_path)])
    cmd.extend(["-i", str(cta_path)])

    next_idx = num_cuts + 3
    support_idx: Optional[int] = None
    if support_path is not None:
        cmd.extend(["-i", str(support_path)])
        support_idx = next_idx
        next_idx += 1

    sub_idx: Optional[int] = None
    if concat_path is not None:
        cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_path)])
        sub_idx = next_idx
        next_idx += 1

    sfx_idx: Optional[int] = None
    if sfx_path is not None:
        cmd.extend(["-i", str(sfx_path)])
        sfx_idx = next_idx
        next_idx += 1

    music_idx: Optional[int] = None
    if music_path is not None:
        cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])
        music_idx = next_idx
        next_idx += 1

    # --- Video Filter Graph ---
    scale_flags = "fast_bilinear" if cfg.video.preset.lower() == "ultrafast" else "lanczos"
    vf_steps = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags={scale_flags}",
        f"crop={w}:{h}:(iw-{w})/2:(ih-{h})/2",
    ]
    if cfg.video.allow_hflip_variation and random.random() < 0.5:
        vf_steps.append("hflip")
    if cfg.video.allow_color_variation:
        contrast = round(random.uniform(1.02, 1.07), 3)
        sat = round(random.uniform(1.04, 1.12), 3)
        bright = round(random.uniform(-0.03, 0.02), 3)
        vf_steps.append(f"eq=contrast={contrast}:saturation={sat}:brightness={bright}")
    if cfg.video.vignette:
        vf_steps.append("vignette=PI/6")
    vf_steps.append("format=yuv420p")

    filter_parts: List[str] = []
    if num_cuts > 1:
        concat_labels: List[str] = []
        for idx in range(num_cuts):
            lbl = f"c{idx}"
            filter_parts.append(f"[{idx}:v]setpts=PTS-STARTPTS[{lbl}]")
            concat_labels.append(f"[{lbl}]")
        filter_parts.append(
            f"{''.join(concat_labels)}concat=n={num_cuts}:v=1:a=0,setpts=PTS/{bg_speed:.2f},{','.join(vf_steps)}[vbase]"
        )
    else:
        filter_parts.append(f"[0:v]setpts=(PTS-STARTPTS)/{bg_speed:.2f},{','.join(vf_steps)}[vbase]")

    cur_v = "vbase"

    # Pasek postępu retencji na górze ekranu (kompatybilny z każdym ffmpeg)
    if cfg.video.enable_progress_bar:
        filter_parts.append(f"color=c=#FFD700:s={w}x10:d={needed_dur:.2f}[pbar]")
        filter_parts.append(f"[{cur_v}][pbar]overlay=x='-W+(W*(t/{needed_dur:.2f}))':y=0:shortest=1[vpbar]")
        cur_v = "vpbar"

    # Karta Reddit widoczna w trakcie czytania hooka (bez shortest=1 dla pojedynczej klatki PNG!)
    card_y = "H*0.24" if cfg.video.hide_subtitles_during_card else "H*0.13"
    filter_parts.append(
        f"[{cur_v}][{card_idx}:v]overlay=x=(W-w)/2:y={card_y}:eof_action=repeat:enable='between(t,0.05,{hook_end_sec:.2f})'[vcard]"
    )
    cur_v = "vcard"

    # Napisy
    if ass_path is not None:
        esc_ass = _escape_filter_path(ass_path)
        if font_spec.path:
            esc_fontsdir = _escape_filter_path(Path(font_spec.path).parent)
            filter_parts.append(f"[{cur_v}]ass='{esc_ass}':fontsdir='{esc_fontsdir}'[vsub]")
        else:
            filter_parts.append(f"[{cur_v}]ass='{esc_ass}'[vsub]")
        cur_v = "vsub"
    elif sub_idx is not None:
        filter_parts.append(f"[{cur_v}][{sub_idx}:v]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1[vsub]")
        cur_v = "vsub"

    # Mid-roll widget wsparcia u góry ekranu (bez kolizji z wyśrodkowanymi napisami)
    if support_idx is not None:
        filter_parts.append(
            f"[{cur_v}][{support_idx}:v]overlay=x=(W-w)/2:y=H*0.11:eof_action=repeat:enable='between(t,{sw_start:.2f},{sw_end:.2f})'[vsup]"
        )
        cur_v = "vsup"

    # Baner CTA na ostatnie 4.5s (bez shortest=1 dla pojedynczej klatki PNG!)
    cta_start = max(0.0, needed_dur - 4.5)
    filter_parts.append(
        f"[{cur_v}][{cta_idx}:v]overlay=x=(W-w)/2:y=H*0.77:eof_action=repeat:enable='gte(t,{cta_start:.2f})'[vout]"
    )

    # --- Audio Filter Graph ---
    audio_inputs = ["[avoice]"]
    punch_chain = (
        "highpass=f=85,acompressor=threshold=-18dB:ratio=3:attack=5:release=60:makeup=2,"
        if cfg.audio.voice_punch
        else ""
    )
    filter_parts.append(
        f"[{audio_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"{punch_chain}apad,atrim=0:{needed_dur:.2f},volume=1.0[avoice]"
    )

    if sfx_idx is not None:
        filter_parts.append(
            f"[{sfx_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,adelay=40|40,volume={cfg.audio.hook_sfx_volume}[asfx]"
        )
        audio_inputs.append("[asfx]")

    if music_idx is not None:
        fade_out_start = max(0.1, needed_dur - 2.0)
        filter_parts.append(
            f"[{music_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{needed_dur:.2f},afade=t=out:st={fade_out_start:.2f}:d=2.0,"
            f"volume={cfg.audio.music_volume}[amusic]"
        )
        audio_inputs.append("[amusic]")

    if len(audio_inputs) > 1:
        filter_parts.append(
            f"{''.join(audio_inputs)}amix=inputs={len(audio_inputs)}:duration=first:dropout_transition=2:normalize=0[amixed]"
        )
        mixed_label = "amixed"
    else:
        mixed_label = "avoice"

    if cfg.audio.loudnorm and caps.has_loudnorm:
        filter_parts.append(f"[{mixed_label}]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    else:
        filter_parts.append(f"[{mixed_label}]anull[aout]")

    cmd.extend(["-filter_complex", ";".join(filter_parts)])
    cmd.extend(["-map", "[vout]", "-map", "[aout]"])
    cmd.extend(["-t", f"{needed_dur:.2f}"])
    encode_args = [
        "-c:v",
        "libx264",
        "-preset",
        cfg.video.preset,
        "-crf",
        str(cfg.video.crf),
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(cfg.video.fps),
        "-threads",
        str(cfg.video.threads),
    ]
    if cfg.video.preset.lower() == "ultrafast":
        encode_args.extend(["-x264-params", "rc-lookahead=0:ref=1:bframes=0"])
    encode_args.extend(["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(output_path)])
    cmd.extend(encode_args)

    logger.info(
        "Renderowanie FFmpeg (%s, speed=%.2fx, cuts=%d) -> %s",
        engine_used,
        bg_speed,
        num_cuts,
        output_path.name,
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg zakończył się błędem ({proc.returncode}): {proc.stderr[-1000:]}")

    info = probe_video_info(output_path)
    out_dur = float(info.get("duration") or needed_dur)
    size_bytes = output_path.stat().st_size if output_path.exists() else 0

    if size_bytes < 10_000:
        raise RuntimeError(f"Wyrenderowany plik {output_path} jest podejrzanie mały ({size_bytes} B).")

    for s in cut_starts:
        db.record_bg_segment(str(bg_path), s, s + seg_src_dur)

    return RenderResult(
        output_path=output_path,
        duration_sec=out_dur,
        file_size_bytes=size_bytes,
        bg_file=str(bg_path),
        bg_start_sec=bg_start,
        subtitle_engine_used=engine_used,
    )
