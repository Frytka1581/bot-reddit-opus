# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from bot.audio.aligner import SubtitleChunkStep
from bot.video.fonts import FontSpec, load_pil_font, resolve_bold_font

# Kolory w formacie ASS (&HBBGGRR&) oraz RGB dla PNG fallback
MOOD_HIGHLIGHT_ASS: Dict[str, str] = {
    "dramatic": "&H0000D7FF&",  # Złoty (#FFD700)
    "revenge": "&H0055FF66&",   # Neon zielony (#66FF55)
    "suspense": "&H00FFFF40&",  # Cyjan (#40FFFF)
    "emotional": "&H0066B2FF&", # Ciepły bursztyn (#FFB266)
}

MOOD_HIGHLIGHT_RGB: Dict[str, Tuple[int, int, int]] = {
    "dramatic": (255, 215, 0),
    "revenge": (102, 255, 85),
    "suspense": (64, 255, 255),
    "emotional": (255, 178, 102),
}


def _ass_timestamp(sec: float) -> str:
    sec = max(0.0, sec)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    seconds = int(sec % 60)
    centis = int(round((sec - int(sec)) * 100))
    if centis >= 100:
        seconds += 1
        centis = 0
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def generate_ass_subtitles(
    steps: List[SubtitleChunkStep],
    out_ass_path: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    mood: str = "dramatic",
    font_family: str = "DejaVu Sans",
) -> Path:
    """Generuje wyśrodkowane napisy Hormozi-style w formacie ASS."""
    highlight_bgr = MOOD_HIGHLIGHT_ASS.get(mood, MOOD_HIGHLIGHT_ASS["dramatic"])
    font_size = max(58, int(width * 0.080))
    margin_v = 20

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Viral,{font_family},{font_size},&H00FFFFFF&,&H0000FFFF&,&H00000000&,&H90000000&,-1,0,0,0,100,100,1,0,1,8,3,5,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: List[str] = [header]
    for step in steps:
        if step.end <= step.start:
            continue
        rendered_words: List[str] = []
        for idx, word in enumerate(step.words):
            safe_word = _escape_ass_text(word)
            if idx == step.active_index:
                rendered_words.append(f"{{\\c{highlight_bgr}\\fscx108\\fscy108}}{safe_word}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
            else:
                rendered_words.append(safe_word)
        pop_tag = "{\\fscx92\\fscy92\\t(0,60,\\fscx103\\fscy103)\\t(60,115,\\fscx100\\fscy100)}"
        line_text = pop_tag + " ".join(rendered_words)
        lines.append(
            f"Dialogue: 0,{_ass_timestamp(step.start)},{_ass_timestamp(step.end)},Viral,,0,0,0,,{line_text}\n"
        )

    out_ass_path.parent.mkdir(parents=True, exist_ok=True)
    out_ass_path.write_text("".join(lines), encoding="utf-8")
    return out_ass_path


def _render_chunk_png(
    out_path: Path,
    *,
    words: List[str],
    active_index: int,
    highlight_rgb: Tuple[int, int, int],
    font_spec: FontSpec,
    canvas_width: int = 980,
    canvas_height: int = 240,
) -> None:
    img = Image.new("RGBA", (canvas_width, canvas_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Auto-zmniejszanie czcionki gdy fraza jest szeroka
    base_size = max(56, int(canvas_width * 0.082))
    font = load_pil_font(font_spec, base_size)
    full_phrase = " ".join(words)
    for size in (base_size, int(base_size * 0.88), int(base_size * 0.76)):
        cand_font = load_pil_font(font_spec, size)
        bbox = draw.textbbox((0, 0), full_phrase, font=cand_font, stroke_width=8)
        if (bbox[2] - bbox[0]) <= canvas_width - 40 or size == int(base_size * 0.76):
            font = cand_font
            break

    stroke_w = 8
    space_bbox = draw.textbbox((0, 0), " ", font=font)
    space_w = max(14, (space_bbox[2] - space_bbox[0]) + 4)

    word_widths: List[int] = []
    word_heights: List[int] = []
    for w in words:
        wb = draw.textbbox((0, 0), w, font=font, stroke_width=stroke_w)
        word_widths.append(wb[2] - wb[0])
        word_heights.append(wb[3] - wb[1])

    total_w = sum(word_widths) + space_w * max(0, len(words) - 1)
    max_h = max(word_heights) if word_heights else 60
    cursor_x = max(16, (canvas_width - total_w) // 2)
    base_y = max(16, (canvas_height - max_h) // 2)

    for idx, w in enumerate(words):
        color = highlight_rgb if idx == active_index else (255, 255, 255)
        # Miękki cień
        draw.text(
            (cursor_x + 4, base_y + 5),
            w,
            font=font,
            fill=(0, 0, 0, 175),
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, 175),
        )
        draw.text(
            (cursor_x, base_y),
            w,
            font=font,
            fill=(*color, 255),
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, 255),
        )
        cursor_x += word_widths[idx] + space_w

    img.save(out_path, format="PNG", compress_level=1)


def generate_png_concat_subtitles(
    steps: List[SubtitleChunkStep],
    work_dir: Path,
    total_duration: float,
    *,
    width: int = 980,
    height: int = 240,
    mood: str = "dramatic",
    font_spec: Optional[FontSpec] = None,
) -> Path:
    """Uniwersalny generator napisów PNG + ffmpeg concat demuxer (działa na każdym FFmpeg bez libass)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    spec = font_spec or resolve_bold_font()
    highlight_rgb = MOOD_HIGHLIGHT_RGB.get(mood, MOOD_HIGHLIGHT_RGB["dramatic"])

    blank_path = work_dir / "blank.png"
    Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(blank_path, format="PNG", compress_level=1)

    manifest_lines: List[str] = ["ffconcat version 1.0\n"]
    cursor = 0.0
    last_file = blank_path
    cache: Dict[Tuple[Tuple[str, ...], int], Path] = {}

    for idx, step in enumerate(steps):
        if step.end <= step.start:
            continue
        start = max(cursor, step.start)
        end = min(total_duration, step.end) if total_duration > 0 else step.end
        if end <= start:
            continue

        if start - cursor >= 0.02:
            manifest_lines.append(f"file '{blank_path.resolve()}'\n")
            manifest_lines.append(f"duration {start - cursor:.3f}\n")
            last_file = blank_path

        key = (tuple(step.words), step.active_index)
        png_path = cache.get(key)
        if png_path is None:
            png_path = work_dir / f"cap_{idx:04d}.png"
            _render_chunk_png(
                png_path,
                words=step.words,
                active_index=step.active_index,
                highlight_rgb=highlight_rgb,
                font_spec=spec,
                canvas_width=width,
                canvas_height=height,
            )
            cache[key] = png_path

        dur = end - start
        manifest_lines.append(f"file '{png_path.resolve()}'\n")
        manifest_lines.append(f"duration {dur:.3f}\n")
        last_file = png_path
        cursor = end

    if total_duration > cursor + 0.02:
        manifest_lines.append(f"file '{blank_path.resolve()}'\n")
        manifest_lines.append(f"duration {total_duration - cursor:.3f}\n")
        last_file = blank_path

    # Wymóg ffmpeg concat demuxer: ostatni wpis powtórzony bez duration
    manifest_lines.append(f"file '{last_file.resolve()}'\n")

    concat_path = work_dir / "captions.ffconcat"
    concat_path.write_text("".join(manifest_lines), encoding="utf-8")
    return concat_path
