# -*- coding: utf-8 -*-
from __future__ import annotations

import random
import textwrap
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

from bot.video.fonts import FontSpec, load_pil_font, resolve_bold_font


def _wrap_greedy(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int = 4) -> List[str]:
    words = text.split()
    if not words:
        return [""]
    lines: List[str] = []
    idx = 0
    while idx < len(words) and len(lines) < max_lines:
        line = words[idx]
        idx += 1
        while idx < len(words):
            cand = f"{line} {words[idx]}"
            bbox = draw.textbbox((0, 0), cand, font=font)
            if bbox[2] - bbox[0] <= max_width:
                line = cand
                idx += 1
            else:
                break
        lines.append(line)

    if idx < len(words) and lines:
        last = lines[-1]
        while True:
            cand = f"{last}..."
            bbox = draw.textbbox((0, 0), cand, font=font)
            if bbox[2] - bbox[0] <= max_width or " " not in last:
                lines[-1] = cand
                break
            last = last.rsplit(" ", 1)[0]
    return lines


def _draw_modern_card(
    out_path: Path,
    *,
    subreddit: str,
    username: str,
    hook_text: str,
    font_spec: FontSpec,
    card_width: int = 960,
) -> Path:
    pad_shadow = 24
    inner_w = 960
    text_max_w = inner_w - 88

    # Auto-dopasowanie rozmiaru czcionki do długości hooka
    temp_img = Image.new("RGBA", (10, 10))
    temp_draw = ImageDraw.Draw(temp_img)
    chosen_font = load_pil_font(font_spec, 46)
    lines: List[str] = []
    for size in (52, 46, 42, 36):
        fnt = load_pil_font(font_spec, size)
        wrapped = _wrap_greedy(temp_draw, hook_text, fnt, text_max_w, max_lines=4)
        if len(wrapped) <= 3 or size == 36:
            chosen_font = fnt
            lines = wrapped
            break

    line_heights: List[int] = []
    for line in lines:
        bbox = temp_draw.textbbox((0, 0), line, font=chosen_font)
        line_heights.append(max(36, (bbox[3] - bbox[1]) + 10))
    text_block_h = sum(line_heights)

    header_h = 118
    footer_h = 68
    inner_h = header_h + text_block_h + footer_h + 26

    canvas_w = inner_w + pad_shadow * 2
    canvas_h = inner_h + pad_shadow * 2
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # Miękki cień pod kartą
    shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow)
    s_draw.rounded_rectangle(
        [(pad_shadow, pad_shadow + 8), (pad_shadow + inner_w, pad_shadow + inner_h + 8)],
        radius=38,
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    canvas = Image.alpha_composite(canvas, shadow)

    draw = ImageDraw.Draw(canvas)
    x0, y0 = pad_shadow, pad_shadow
    draw.rounded_rectangle(
        [(x0, y0), (x0 + inner_w, y0 + inner_h)],
        radius=38,
        fill=(255, 255, 255, 250),
        outline=(230, 234, 240, 255),
        width=2,
    )

    # Avatar subreddita
    avatar_colors = [(255, 69, 0), (29, 155, 240), (139, 92, 246), (16, 185, 129)]
    av_color = random.choice(avatar_colors)
    av_x, av_y, av_r = x0 + 40, y0 + 30, 34
    draw.ellipse([(av_x, av_y), (av_x + av_r * 2, av_y + av_r * 2)], fill=av_color)
    av_font = load_pil_font(font_spec, 30)
    draw.text((av_x + 17, av_y + 15), "r/", font=av_font, fill=(255, 255, 255, 255))

    # Nagłówek r/subreddit i u/username + badge
    sub_font = load_pil_font(font_spec, 28)
    user_font = load_pil_font(font_spec, 23)
    meta_x = av_x + av_r * 2 + 20
    draw.text((meta_x, y0 + 28), f"r/{subreddit}", font=sub_font, fill=(20, 23, 26, 255))
    draw.text((meta_x, y0 + 64), f"Posted by u/{username}", font=user_font, fill=(101, 119, 134, 255))

    # Pigułka FULL STORY (wyraźna czerwona etykieta jak na wiralowych kartach TikTok)
    badge_x1 = x0 + inner_w - 190
    badge_x2 = x0 + inner_w - 38
    draw.rounded_rectangle([(badge_x1, y0 + 34), (badge_x2, y0 + 70)], radius=18, fill=(220, 38, 38, 255))
    pill_font = load_pil_font(font_spec, 20)
    pill_text = "FULL STORY"
    pb = draw.textbbox((0, 0), pill_text, font=pill_font)
    pw, ph = pb[2] - pb[0], pb[3] - pb[1]
    draw.text(
        (badge_x1 + ((badge_x2 - badge_x1) - pw) // 2 - pb[0], y0 + 34 + (36 - ph) // 2 - pb[1]),
        pill_text,
        font=pill_font,
        fill=(255, 255, 255, 255),
    )

    # Treść hooka
    ty = y0 + header_h + 4
    for line, lh in zip(lines, line_heights):
        draw.text((x0 + 44, ty), line, font=chosen_font, fill=(17, 24, 39, 255))
        ty += lh

    # Dolny pasek statystyk (upvotes + comments)
    fy = y0 + inner_h - footer_h + 10
    draw.line([(x0 + 44, fy - 12), (x0 + inner_w - 44, fy - 12)], fill=(235, 238, 242, 255), width=2)
    upvotes = f"{random.randint(8, 38)}.{random.randint(1, 9)}k"
    comments = f"{random.randint(1, 4)}.{random.randint(1, 9)}k"
    stat_font = load_pil_font(font_spec, 24)
    draw.text((x0 + 44, fy + 4), f"^ {upvotes} Upvotes", font=stat_font, fill=(255, 69, 0, 255))
    draw.text((x0 + 295, fy + 4), f"{comments} Comments", font=stat_font, fill=(91, 112, 131, 255))
    draw.text((x0 + inner_w - 165, fy + 4), "Share ->", font=stat_font, fill=(91, 112, 131, 255))

    if card_width != inner_w:
        scale_ratio = card_width / inner_w
        new_w = max(1, int(round(canvas.width * scale_ratio)))
        new_h = max(1, int(round(canvas.height * scale_ratio)))
        canvas = canvas.resize((new_w, new_h), Image.LANCZOS)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def _draw_template_card(
    out_path: Path,
    *,
    template_path: Path,
    hook_text: str,
    font_spec: FontSpec,
    target_width: int = 960,
) -> Path:
    img = Image.open(template_path).convert("RGBA")
    w, h = img.size
    if w != target_width:
        new_h = int(h * (target_width / w))
        img = img.resize((target_width, new_h), Image.LANCZOS)
        w, h = img.size

    mask = Image.new("L", (w, h), 0)
    m_draw = ImageDraw.Draw(mask)
    m_draw.rounded_rectangle([(0, 0), (w, h)], radius=38, fill=255)
    img.putalpha(mask)

    draw = ImageDraw.Draw(img)
    text_max_w = int(w * 0.84)
    font = load_pil_font(font_spec, max(26, int(w * 0.042)))
    lines = _wrap_greedy(draw, hook_text, font, text_max_w, max_lines=3)

    y_text = int(h * 0.44)
    margin_x = int(w * 0.08)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        lh = (bbox[3] - bbox[1]) + 10
        draw.text((margin_x, y_text), line, font=font, fill=(17, 24, 39, 255))
        y_text += lh

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def render_reddit_card(
    out_path: Path,
    *,
    subreddit: str,
    username: str,
    hook_text: str,
    style: str = "modern",
    template_path: Optional[Path] = None,
    font_spec: Optional[FontSpec] = None,
    width: int = 960,
) -> Path:
    spec = font_spec or resolve_bold_font()
    if style == "template" and template_path and template_path.exists():
        return _draw_template_card(
            out_path,
            template_path=template_path,
            hook_text=hook_text,
            font_spec=spec,
            target_width=width,
        )
    return _draw_modern_card(
        out_path,
        subreddit=subreddit,
        username=username,
        hook_text=hook_text,
        font_spec=spec,
        card_width=width,
    )


def render_cta_banner(
    out_path: Path,
    text: str,
    *,
    font_spec: Optional[FontSpec] = None,
    max_width: int = 900,
) -> Path:
    spec = font_spec or resolve_bold_font()
    font = load_pil_font(spec, 34)
    tmp = Image.new("RGBA", (10, 10))
    td = ImageDraw.Draw(tmp)
    wrapped = textwrap.wrap(text.strip(), width=34)[:2] or ["Follow for Part 2!"]
    text_str = "\n".join(wrapped)
    bbox = td.multiline_textbbox((0, 0), text_str, font=font, spacing=8)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    pad_x, pad_y = 42, 22
    w = min(max_width, tw + pad_x * 2)
    h = th + pad_y * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(0, 0), (w - 1, h - 1)],
        radius=28,
        fill=(18, 18, 22, 220),
        outline=(255, 215, 0, 255),
        width=4,
    )
    tx = (w - tw) // 2 - bbox[0]
    ty = (h - th) // 2 - bbox[1]
    draw.multiline_text((tx, ty), text_str, font=font, fill=(255, 215, 0, 255), align="center", spacing=8)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def render_support_widget(
    out_path: Path,
    text: str,
    *,
    font_spec: Optional[FontSpec] = None,
    max_width: int = 900,
) -> Path:
    """Renderuje dyskretny górny widget wsparcia (czerwone serce rysowane w Pillow + max 2 linie tekstu)."""
    spec = font_spec or resolve_bold_font()
    ref_max_w = 900
    font = load_pil_font(spec, 30)
    tmp = Image.new("RGBA", (10, 10))
    td = ImageDraw.Draw(tmp)
    wrapped = _wrap_greedy(td, text.strip() or "Please like & subscribe to support me!", font, ref_max_w - 140, max_lines=2)
    text_str = "\n".join(wrapped)
    bbox = td.multiline_textbbox((0, 0), text_str, font=font, spacing=8)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    heart_box = 48
    gap = 18
    pad_x, pad_y = 30, 20
    w = min(ref_max_w, pad_x * 2 + heart_box + gap + tw)
    h = max(heart_box + pad_y * 2, th + pad_y * 2)

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(0, 0), (w - 1, h - 1)],
        radius=28,
        fill=(18, 20, 26, 225),
        outline=(255, 68, 88, 255),
        width=3,
    )

    # Geometryczne czerwone serce (bez zależności od fontów emoji na Linux/RPi)
    hc_x = pad_x + heart_box // 2
    hc_y = h // 2
    r = 10
    heart_color = (255, 59, 86, 255)
    draw.ellipse([(hc_x - r * 2 + 1, hc_y - r - 2), (hc_x + 1, hc_y + r - 2)], fill=heart_color)
    draw.ellipse([(hc_x - 1, hc_y - r - 2), (hc_x + r * 2 - 1, hc_y + r - 2)], fill=heart_color)
    draw.polygon([(hc_x - r * 2 + 2, hc_y + 1), (hc_x + r * 2 - 2, hc_y + 1), (hc_x, hc_y + 20)], fill=heart_color)

    tx = pad_x + heart_box + gap - bbox[0]
    ty = (h - th) // 2 - bbox[1]
    draw.multiline_text((tx, ty), text_str, font=font, fill=(245, 247, 250, 255), align="left", spacing=8)

    if max_width != ref_max_w and w > max_width:
        ratio = max_width / w
        img = img.resize((max(1, int(round(w * ratio))), max(1, int(round(h * ratio)))), Image.LANCZOS)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path
