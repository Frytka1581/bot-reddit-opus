# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

from bot.chat.chat_audio import ChatAudioBundle, ChatTimelineEvent
from bot.chat.chat_generator import ChatMessage, ChatStoryPackage
from bot.chat.chat_sfx import generate_slowed_reverb_bed_wav
from bot.config import BotConfig
from bot.db import BotDatabase
from bot.system_guard import build_subprocess_prefix, check_ffmpeg_capabilities
from bot.video.fonts import FontSpec, load_pil_font, resolve_bold_font, resolve_regular_font
from bot.video.reddit_card import _wrap_greedy
from bot.video.renderer import (
    RenderResult,
    choose_non_overlapping_start,
    discover_backgrounds,
    probe_video_info,
)

logger = logging.getLogger("redditbot.chat.renderer")

_REF_W = 1080
_REF_H = 1920

# Kompaktowa pływająca karta jak w wiralach @texty.stories.daily / @best_texting / @aethryn
_CARD_W = 796  # ~73.7% szerokości
_CARD_X = (_REF_W - _CARD_W) // 2  # 142
_CARD_Y = 310  # górna część ekranu
_MAX_CARD_H = 770  # ~40.1% wysokości (zostawia ~60%+ tła odkryte!)
_CARD_RADIUS = 28
_HEADER_H = 112
_TS_H = 38
_SS = 2  # 2x Retina supersampling dla maksymalnej ostrości czcionek i łuków


@dataclass(frozen=True)
class _ThemePalette:
    card_bg: Tuple[int, int, int, int]
    card_border: Tuple[int, int, int, int]
    header_bg: Tuple[int, int, int, int]
    header_border: Tuple[int, int, int, int]
    avatar_bg: Tuple[int, int, int, int]
    name_fg: Tuple[int, int, int, int]
    muted_arrow_fg: Tuple[int, int, int, int]
    chevron_fg: Tuple[int, int, int, int]
    me_bubble: Tuple[int, int, int, int]
    me_fg: Tuple[int, int, int, int]
    them_bubble: Tuple[int, int, int, int]
    them_fg: Tuple[int, int, int, int]
    sub_fg: Tuple[int, int, int, int]
    att_me_bg: Tuple[int, int, int, int]
    att_them_bg: Tuple[int, int, int, int]
    typing_dot_active: Tuple[int, int, int, int]
    typing_dot_idle: Tuple[int, int, int, int]
    badge_ring: Tuple[int, int, int, int]


_THEMES: Dict[str, _ThemePalette] = {
    "light": _ThemePalette(
        card_bg=(255, 255, 255, 252),
        card_border=(222, 224, 232, 235),
        header_bg=(245, 245, 247, 255),
        header_border=(226, 226, 232, 255),
        avatar_bg=(160, 164, 172, 255),
        name_fg=(17, 17, 19, 255),
        muted_arrow_fg=(168, 168, 174, 255),
        chevron_fg=(0, 122, 255, 255),
        me_bubble=(0, 122, 255, 255),
        me_fg=(255, 255, 255, 255),
        them_bubble=(233, 233, 235, 255),
        them_fg=(17, 17, 19, 255),
        sub_fg=(142, 142, 147, 255),
        att_me_bg=(0, 94, 204, 255),
        att_them_bg=(218, 220, 226, 255),
        typing_dot_active=(110, 110, 118, 255),
        typing_dot_idle=(174, 174, 180, 255),
        badge_ring=(255, 255, 255, 255),
    ),
    "dark": _ThemePalette(
        card_bg=(12, 12, 15, 248),
        card_border=(58, 58, 66, 220),
        header_bg=(28, 28, 32, 255),
        header_border=(50, 50, 56, 255),
        avatar_bg=(99, 99, 108, 255),
        name_fg=(248, 250, 252, 255),
        muted_arrow_fg=(142, 142, 147, 255),
        chevron_fg=(10, 132, 255, 255),
        me_bubble=(10, 132, 255, 255),
        me_fg=(255, 255, 255, 255),
        them_bubble=(38, 38, 42, 255),
        them_fg=(248, 250, 252, 255),
        sub_fg=(142, 142, 147, 255),
        att_me_bg=(0, 96, 200, 255),
        att_them_bg=(24, 24, 29, 255),
        typing_dot_active=(235, 235, 240, 255),
        typing_dot_idle=(130, 132, 142, 255),
        badge_ring=(14, 14, 18, 255),
    ),
}


@dataclass
class _RenderSlice:
    start_sec: float
    end_sec: float
    visible_count: int
    typing_sender: Optional[str]
    typing_phase: int
    show_read_receipt: bool
    show_hook: bool = False
    shake_dx: int = 0
    shake_dy: int = 0
    card_scale: float = 1.0


def _measure_bubble(
    msg: ChatMessage,
    *,
    bold_font: FontSpec,
    reg_font: FontSpec,
) -> Dict[str, object]:
    """Mierzy dymek bezpośrednio w siatce Retina 2x dla ostrego zawijania."""
    s = _SS
    tmp = Image.new("RGBA", (10, 10))
    td = ImageDraw.Draw(tmp)

    f_msg = load_pil_font(reg_font, 33 * s)
    f_att_t = load_pil_font(bold_font, 22 * s)
    f_att_s = load_pil_font(reg_font, 19 * s)

    max_bubble_w = int(_CARD_W * s * 0.76)
    pad_x, pad_y = 22 * s, 13 * s
    max_text_w = max_bubble_w - pad_x * 2

    att_h = 0
    att_w = 0
    if msg.attachment_title:
        tbb = td.textbbox((0, 0), msg.attachment_title, font=f_att_t)
        sbb = td.textbbox((0, 0), msg.attachment_subtitle or "Attachment", font=f_att_s)
        att_w = min(max_text_w, max(tbb[2] - tbb[0], sbb[2] - sbb[0]) + 30 * s)
        att_h = 66 * s

    lines = _wrap_greedy(td, msg.text, f_msg, max_text_w, max_lines=5)
    txt = "\n".join(lines)
    bb = td.multiline_textbbox((0, 0), txt, font=f_msg, spacing=7 * s)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]

    content_w = max(tw, att_w)
    bw = min(max_bubble_w, max(92 * s, content_w + pad_x * 2))
    bh = pad_y * 2 + th + (att_h + 10 * s if att_h > 0 else 0)
    return {
        "bw": bw,
        "bh": bh,
        "txt": txt,
        "bbox": bb,
        "f_msg": f_msg,
        "f_att_t": f_att_t,
        "f_att_s": f_att_s,
        "att_h": att_h,
        "pad_x": pad_x,
        "pad_y": pad_y,
    }


def _draw_header_block(
    draw: ImageDraw.ImageDraw,
    *,
    pkg: ChatStoryPackage,
    pal: _ThemePalette,
    bold_font: FontSpec,
    reg_font: FontSpec,
    y_offset: int,
) -> None:
    s = _SS
    cw = _CARD_W * s
    hh = _HEADER_H * s
    if y_offset + hh < -20 * s or y_offset > _MAX_CARD_H * s:
        return

    draw.rectangle([(0, y_offset), (cw, y_offset + hh)], fill=pal.header_bg)
    draw.line([(0, y_offset + hh - s), (cw, y_offset + hh - s)], fill=pal.header_border, width=max(2, s))

    # Strzałka powrotu '<' + pigułka liczby nieprzeczytanych
    draw.line(
        [(36 * s, y_offset + 40 * s), (22 * s, y_offset + 54 * s), (36 * s, y_offset + 68 * s)],
        fill=pal.chevron_fg,
        width=4 * s,
    )
    unread_txt = str(pkg.unread_count)
    f_unread = load_pil_font(bold_font, 18 * s)
    ubb = draw.textbbox((0, 0), unread_txt, font=f_unread)
    uw = max(30 * s, (ubb[2] - ubb[0]) + 16 * s)
    draw.rounded_rectangle([(45 * s, y_offset + 40 * s), (45 * s + uw, y_offset + 68 * s)], radius=14 * s, fill=pal.chevron_fg)
    draw.text(
        (45 * s + (uw - (ubb[2] - ubb[0])) // 2 - ubb[0], y_offset + 40 * s + (28 * s - (ubb[3] - ubb[1])) // 2 - ubb[1]),
        unread_txt,
        font=f_unread,
        fill=(255, 255, 255, 255),
    )

    # Awatar kołowy + pogrubiona nazwa kontaktu + subtelne '>' obok
    av_d = 54 * s
    av_x = (cw - av_d) // 2
    av_y = y_offset + 14 * s
    draw.ellipse([(av_x, av_y), (av_x + av_d, av_y + av_d)], fill=pal.avatar_bg)
    f_init = load_pil_font(bold_font, 23 * s)
    ibb = draw.textbbox((0, 0), pkg.contact_initials, font=f_init)
    draw.text(
        (av_x + (av_d - (ibb[2] - ibb[0])) // 2 - ibb[0], av_y + (av_d - (ibb[3] - ibb[1])) // 2 - ibb[1]),
        pkg.contact_initials,
        font=f_init,
        fill=(255, 255, 255, 255),
    )

    f_name = load_pil_font(bold_font, 23 * s)
    f_arrow = load_pil_font(reg_font, 20 * s)
    nbb = draw.textbbox((0, 0), pkg.contact_name, font=f_name)
    nw = nbb[2] - nbb[0]
    abb = draw.textbbox((0, 0), ">", font=f_arrow)
    aw = abb[2] - abb[0]
    gap_arrow = 6 * s
    total_nw = nw + gap_arrow + aw
    nx = (cw - total_nw) // 2 - nbb[0]
    ny = av_y + av_d + 9 * s - nbb[1]
    draw.text((nx, ny), pkg.contact_name, font=f_name, fill=pal.name_fg)
    draw.text((nx + nbb[0] + nw + gap_arrow - abb[0], av_y + av_d + 11 * s - abb[1]), ">", font=f_arrow, fill=pal.muted_arrow_fg)

    # Ikona kamery FaceTime po prawej (z zaokrąglonym konturem Retina)
    cam_x = cw - 68 * s
    cam_y = y_offset + 42 * s
    draw.rounded_rectangle([(cam_x, cam_y), (cam_x + 28 * s, cam_y + 21 * s)], radius=5 * s, outline=pal.chevron_fg, width=3 * s)
    draw.polygon(
        [(cam_x + 30 * s, cam_y + 6 * s), (cam_x + 41 * s, cam_y + 2 * s), (cam_x + 41 * s, cam_y + 19 * s), (cam_x + 30 * s, cam_y + 15 * s)],
        outline=pal.chevron_fg,
        width=2 * s,
    )


def render_floating_chat_card(
    pkg: ChatStoryPackage,
    *,
    visible_count: int,
    typing_sender: Optional[str],
    typing_phase: int,
    show_read_receipt: bool,
    bold_font: FontSpec,
    reg_font: FontSpec,
    theme: str = "light",
) -> Tuple[Image.Image, int]:
    """Buduje kartę czatu w rozdzielczości 2x Retina i skaluje w dół LANCZOS dla idealnej ostrości."""
    pal = _THEMES.get(theme.lower(), _THEMES["light"])
    s = _SS
    cw = _CARD_W * s

    cur_y = (_HEADER_H + _TS_H + 8) * s
    msgs = pkg.messages[:visible_count]
    items: List[Dict[str, object]] = []

    for idx, msg in enumerate(msgs):
        m = _measure_bubble(msg, bold_font=bold_font, reg_font=reg_font)
        top_extra = 20 * s if msg.tapback else 0
        gap = (10 if (idx + 1 < len(msgs) and msgs[idx + 1].sender == msg.sender) else 17) * s
        items.append({"msg": msg, "y": cur_y + top_extra, "meta": m})
        cur_y += top_extra + int(m["bh"]) + gap

    typing_y = None
    typing_h = 46 * s
    if typing_sender in {"me", "them"}:
        typing_y = cur_y
        cur_y += typing_h + 14 * s

    if show_read_receipt and visible_count > 0:
        cur_y += 26 * s

    total_stack_h = cur_y + 18 * s
    logical_card_h = min(_MAX_CARD_H, max(_HEADER_H + 140, (total_stack_h + s - 1) // s))
    ch = logical_card_h * s
    scroll_offset = max(0, total_stack_h - ch)

    card_2x = Image.new("RGBA", (cw, ch), pal.card_bg)
    draw = ImageDraw.Draw(card_2x)

    _draw_header_block(
        draw,
        pkg=pkg,
        pal=pal,
        bold_font=bold_font,
        reg_font=reg_font,
        y_offset=-scroll_offset,
    )

    ts_y = (_HEADER_H + 12) * s - scroll_offset
    if -30 * s < ts_y < ch:
        f_ts = load_pil_font(bold_font, 17 * s)
        ts_txt = f"Today {pkg.chat_time}"
        tbb = draw.textbbox((0, 0), ts_txt, font=f_ts)
        draw.text(
            ((cw - (tbb[2] - tbb[0])) // 2 - tbb[0], ts_y),
            ts_txt,
            font=f_ts,
            fill=pal.sub_fg,
        )

    margin_side = 24 * s
    for item in items:
        msg: ChatMessage = item["msg"]  # type: ignore[assignment]
        m: Dict[str, object] = item["meta"]  # type: ignore[assignment]
        bw = int(m["bw"])  # type: ignore[arg-type]
        bh = int(m["bh"])  # type: ignore[arg-type]
        by = int(item["y"]) - scroll_offset  # type: ignore[arg-type]
        if by + bh < -30 * s or by > ch + 20 * s:
            continue

        is_me = msg.sender == "me"
        bx = (cw - margin_side - bw) if is_me else margin_side
        b_color = pal.me_bubble if is_me else pal.them_bubble
        txt_color = pal.me_fg if is_me else pal.them_fg

        twist_outline = (255, 59, 86, 235) if msg.twist else None
        draw.rounded_rectangle(
            [(bx, by), (bx + bw, by + bh)],
            radius=22 * s,
            fill=b_color,
            outline=twist_outline,
            width=(3 * s if msg.twist else 0),
        )
        if is_me:
            draw.polygon([(bx + bw - 14 * s, by + bh - 4 * s), (bx + bw + 7 * s, by + bh + s), (bx + bw - 2 * s, by + bh - 18 * s)], fill=b_color)
        else:
            draw.polygon([(bx + 14 * s, by + bh - 4 * s), (bx - 7 * s, by + bh + s), (bx + 2 * s, by + bh - 18 * s)], fill=b_color)

        pad_x = int(m["pad_x"])  # type: ignore[arg-type]
        pad_y = int(m["pad_y"])  # type: ignore[arg-type]
        content_y = by + pad_y

        att_h = int(m["att_h"])  # type: ignore[arg-type]
        if att_h > 0:
            att_bg = pal.att_me_bg if is_me else pal.att_them_bg
            draw.rounded_rectangle([(bx + pad_x - 5 * s, content_y), (bx + bw - pad_x + 5 * s, content_y + att_h)], radius=14 * s, fill=att_bg)
            draw.rounded_rectangle([(bx + pad_x - 5 * s, content_y + 6 * s), (bx + pad_x, content_y + att_h - 6 * s)], radius=3 * s, fill=(255, 59, 86, 255))
            draw.text((bx + pad_x + 9 * s, content_y + 8 * s), msg.attachment_title, font=m["f_att_t"], fill=txt_color)  # type: ignore[arg-type]
            sub_c = (215, 230, 250, 255) if is_me else pal.sub_fg
            draw.text((bx + pad_x + 9 * s, content_y + 36 * s), msg.attachment_subtitle or "Attachment", font=m["f_att_s"], fill=sub_c)  # type: ignore[arg-type]
            content_y += att_h + 10 * s

        bb = m["bbox"]  # type: ignore[assignment]
        draw.multiline_text(
            (bx + pad_x - bb[0], content_y - bb[1]),  # type: ignore[index]
            str(m["txt"]),
            font=m["f_msg"],  # type: ignore[arg-type]
            fill=txt_color,
            align="left",
            spacing=7 * s,
        )

        if msg.tapback:
            badge_fill = (255, 59, 86, 255) if "!" in msg.tapback else (0, 122, 255, 255)
            f_tb = load_pil_font(bold_font, 15 * s)
            tbb = draw.textbbox((0, 0), msg.tapback, font=f_tb)
            tb_w = max(32 * s, (tbb[2] - tbb[0]) + 14 * s)
            tb_h = 26 * s
            tb_x = (bx - 12 * s) if is_me else (bx + bw - tb_w + 12 * s)
            tb_y = by - 18 * s
            draw.rounded_rectangle(
                [(tb_x, tb_y), (tb_x + tb_w, tb_y + tb_h)],
                radius=13 * s,
                fill=badge_fill,
                outline=pal.badge_ring,
                width=2 * s,
            )
            draw.text(
                (tb_x + (tb_w - (tbb[2] - tbb[0])) // 2 - tbb[0], tb_y + (tb_h - (tbb[3] - tbb[1])) // 2 - tbb[1]),
                msg.tapback,
                font=f_tb,
                fill=(255, 255, 255, 255),
            )

    if typing_y is not None and typing_sender in {"me", "them"}:
        ty = typing_y - scroll_offset
        if 0 <= ty < ch:
            is_me_t = typing_sender == "me"
            tbw = 92 * s
            tbx = (cw - margin_side - tbw) if is_me_t else margin_side
            tcol = pal.me_bubble if is_me_t else pal.them_bubble
            draw.rounded_rectangle([(tbx, ty), (tbx + tbw, ty + typing_h)], radius=23 * s, fill=tcol)
            for d_idx in range(3):
                active = (d_idx == typing_phase % 3)
                dot_c = pal.typing_dot_active if active else pal.typing_dot_idle
                dot_r = (6 if active else 5) * s
                dx = tbx + 25 * s + d_idx * 21 * s
                dy = ty + typing_h // 2
                draw.ellipse([(dx - dot_r, dy - dot_r), (dx + dot_r, dy + dot_r)], fill=dot_c)

    if show_read_receipt and items:
        last_item = items[-1]
        last_bh = int(last_item["meta"]["bh"])  # type: ignore[index]
        ry = int(last_item["y"]) - scroll_offset + last_bh + 6 * s  # type: ignore[arg-type]
        if 0 <= ry < ch - 16 * s:
            f_rd = load_pil_font(bold_font, 16 * s)
            rd_txt = "Delivered"
            rbb = draw.textbbox((0, 0), rd_txt, font=f_rd)
            draw.text(
                (cw - margin_side - (rbb[2] - rbb[0]) - rbb[0], ry),
                rd_txt,
                font=f_rd,
                fill=pal.sub_fg,
            )

    # Subtelna obwódka 1px + gładkie zaokrąglone rogi w 2x przed LANCZOS downscale
    draw.rounded_rectangle([(0, 0), (cw - 1, ch - 1)], radius=_CARD_RADIUS * s, outline=pal.card_border, width=s)
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rounded_rectangle([(0, 0), (cw - 1, ch - 1)], radius=_CARD_RADIUS * s, fill=255)
    card_2x.putalpha(Image.composite(card_2x.getchannel("A"), Image.new("L", (cw, ch), 0), mask))

    card = card_2x.resize((_CARD_W, logical_card_h), Image.LANCZOS)
    return card, logical_card_h


def _draw_top_hook_banner(
    canvas: Image.Image,
    *,
    hook_text: str,
    bold_font: FontSpec,
) -> None:
    """Rysuje przyciągający wzrok napis-haczyk nad kartą przez pierwsze ~2.5s filmu."""
    clean = (hook_text or "").strip().upper()
    if not clean:
        return
    draw = ImageDraw.Draw(canvas)
    f_hook = load_pil_font(bold_font, 46)
    lines = _wrap_greedy(draw, clean, f_hook, _REF_W - 140, max_lines=2)
    txt = "\n".join(lines)
    bb = draw.multiline_textbbox((0, 0), txt, font=f_hook, spacing=8, stroke_width=7)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    tx = (_REF_W - tw) // 2 - bb[0]
    ty = max(95, _CARD_Y - th - 44) - bb[1]
    draw.multiline_text(
        (tx, ty),
        txt,
        font=f_hook,
        fill=(255, 255, 255, 255),
        align="center",
        spacing=8,
        stroke_width=7,
        stroke_fill=(10, 10, 14, 245),
    )


def _render_overlay_frame(
    out_path: Path,
    *,
    pkg: ChatStoryPackage,
    sl: _RenderSlice,
    bold_font: FontSpec,
    reg_font: FontSpec,
    theme: str,
    target_w: int,
    target_h: int,
) -> Path:
    card, card_h = render_floating_chat_card(
        pkg,
        visible_count=sl.visible_count,
        typing_sender=sl.typing_sender,
        typing_phase=sl.typing_phase,
        show_read_receipt=sl.show_read_receipt,
        bold_font=bold_font,
        reg_font=reg_font,
        theme=theme,
    )

    if sl.card_scale != 1.0:
        sw = max(1, int(round(_CARD_W * sl.card_scale)))
        sh_scaled = max(1, int(round(card_h * sl.card_scale)))
        card = card.resize((sw, sh_scaled), Image.LANCZOS)
        cx = _CARD_X - (sw - _CARD_W) // 2 + sl.shake_dx
        cy = _CARD_Y - (sh_scaled - card_h) // 2 + sl.shake_dy
        eff_w, eff_h = sw, sh_scaled
    else:
        cx = _CARD_X + sl.shake_dx
        cy = _CARD_Y + sl.shake_dy
        eff_w, eff_h = _CARD_W, card_h

    canvas = Image.new("RGBA", (_REF_W, _REF_H), (0, 0, 0, 0))
    sh_pad = 26
    sh = Image.new("RGBA", (eff_w + sh_pad * 2, eff_h + sh_pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        [(sh_pad, sh_pad + 6), (sh_pad + eff_w, sh_pad + eff_h + 6)],
        radius=_CARD_RADIUS,
        fill=(0, 0, 0, 115),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(18))
    canvas.alpha_composite(sh, (cx - sh_pad, cy - sh_pad))
    canvas.alpha_composite(card, (cx, cy))

    if sl.show_hook and pkg.top_hook:
        _draw_top_hook_banner(canvas, hook_text=pkg.top_hook, bold_font=bold_font)

    if (target_w, target_h) != (_REF_W, _REF_H):
        canvas = canvas.resize((target_w, target_h), Image.LANCZOS)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", compress_level=1)
    return out_path


_HOOK_END_SEC = 2.5


def _build_render_slices(timeline: List[ChatTimelineEvent]) -> List[_RenderSlice]:
    """Konwertuje zdarzenia osi czasu na klatki z haczykiem (0-2.5s) oraz efektem shake/pop przy twiście."""
    slices: List[_RenderSlice] = []
    for ev in timeline:
        if ev.kind == "typing":
            step_d = (ev.end_sec - ev.start_sec) / 3.0
            for phase in range(3):
                s_t = ev.start_sec + phase * step_d
                e_t = ev.start_sec + (phase + 1) * step_d
                slices.append(
                    _RenderSlice(
                        s_t,
                        e_t,
                        ev.visible_count,
                        ev.typing_sender,
                        phase,
                        False,
                        show_hook=(s_t < _HOOK_END_SEC),
                    )
                )
            continue

        # Rozbijamy na pod-odcinki dla granicy haczyka (2.5s) lub uderzenia twist
        sub_spans: List[Tuple[float, float, int, int, float]] = []
        cur_s = ev.start_sec
        if ev.is_twist and (ev.end_sec - ev.start_sec) > 0.24:
            sub_spans.append((cur_s, cur_s + 0.06, -10, 6, 1.04))
            sub_spans.append((cur_s + 0.06, cur_s + 0.12, 8, -5, 1.02))
            cur_s += 0.12
        sub_spans.append((cur_s, ev.end_sec, 0, 0, 1.0))

        for s_t, e_t, dx, dy, sc in sub_spans:
            if s_t < _HOOK_END_SEC < e_t:
                slices.append(
                    _RenderSlice(s_t, _HOOK_END_SEC, ev.visible_count, None, 0, ev.show_read_receipt, True, dx, dy, sc)
                )
                slices.append(
                    _RenderSlice(_HOOK_END_SEC, e_t, ev.visible_count, None, 0, ev.show_read_receipt, False, dx, dy, sc)
                )
            else:
                slices.append(
                    _RenderSlice(
                        s_t,
                        e_t,
                        ev.visible_count,
                        None,
                        0,
                        ev.show_read_receipt,
                        show_hook=(s_t < _HOOK_END_SEC),
                        shake_dx=dx,
                        shake_dy=dy,
                        card_scale=sc,
                    )
                )
    return slices


def render_chat_video(
    cfg: BotConfig,
    db: BotDatabase,
    *,
    pkg: ChatStoryPackage,
    audio_bundle: ChatAudioBundle,
    output_path: Path,
    work_dir: Path,
) -> RenderResult:
    """Kompozytuje wideo w stylu wiralowym: jasne tło Minecraft parkour + ostra 2x Retina karta czatu."""
    caps = check_ffmpeg_capabilities()
    if not caps.available:
        raise RuntimeError("Brak ffmpeg w systemie!")

    backgrounds = discover_backgrounds(cfg, dirs=cfg.video.chat_background_dirs)
    if not backgrounds:
        backgrounds = discover_backgrounds(cfg)
    if not backgrounds:
        raise RuntimeError("Brak pliku tła wideo w assets/chat_backgrounds/ lub assets/backgrounds/!")

    bg_path, bg_duration = random.choice(backgrounds)
    used_segs = db.get_used_bg_segments(str(bg_path))
    needed_dur = max(5.0, audio_bundle.total_duration_sec)

    bg_speed = round(random.uniform(1.18, 1.38), 2)
    source_needed = needed_dur * bg_speed
    if bg_duration > source_needed + 25.0:
        bg_start = choose_non_overlapping_start(bg_duration - 15.0, source_needed, used_segs)
        bg_start = max(10.0, bg_start)
    elif bg_duration > source_needed:
        bg_start = choose_non_overlapping_start(bg_duration, source_needed, used_segs)
    else:
        bg_start = 0.0

    work_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bold_font = resolve_bold_font(cfg.root_dir)
    reg_font = resolve_regular_font(cfg.root_dir)
    theme = (cfg.content.chat_theme or "light").strip().lower()

    slices = _build_render_slices(audio_bundle.timeline)
    frames_dir = work_dir / "chat_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    cache: Dict[Tuple[int, Optional[str], int, bool], Path] = {}
    manifest_lines: List[str] = ["ffconcat version 1.0\n"]
    last_frame: Optional[Path] = None

    for idx, sl in enumerate(slices):
        dur = max(0.04, sl.end_sec - sl.start_sec)
        key = (sl.visible_count, sl.typing_sender, sl.typing_phase, sl.show_read_receipt, sl.show_hook, sl.shake_dx, sl.shake_dy, sl.card_scale)
        frame_path = cache.get(key)
        if frame_path is None:
            frame_path = _render_overlay_frame(
                frames_dir / f"frame_{idx:03d}.png",
                pkg=pkg,
                sl=sl,
                bold_font=bold_font,
                reg_font=reg_font,
                theme=theme,
                target_w=cfg.video.width,
                target_h=cfg.video.height,
            )
            cache[key] = frame_path
        manifest_lines.append(f"file '{frame_path.resolve()}'\n")
        manifest_lines.append(f"duration {dur:.3f}\n")
        last_frame = frame_path

    if last_frame is not None:
        manifest_lines.append(f"file '{last_frame.resolve()}'\n")

    concat_path = frames_dir / "chat_frames.txt"
    concat_path.write_text("".join(manifest_lines), encoding="utf-8")

    music_path = generate_slowed_reverb_bed_wav(work_dir / "chat_ambient.wav", duration=28.0)

    w, h = cfg.video.width, cfg.video.height
    cmd: List[str] = build_subprocess_prefix(cfg) + [caps.binary, "-y", "-hide_banner", "-loglevel", "warning"]

    if bg_duration < source_needed:
        cmd.extend(["-stream_loop", "-1", "-i", str(bg_path)])
    else:
        cmd.extend(["-ss", f"{bg_start:.2f}", "-i", str(bg_path)])

    cmd.extend(["-i", str(audio_bundle.master_wav_path)])
    cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_path)])
    cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])

    scale_flags = "fast_bilinear" if cfg.video.preset.lower() == "ultrafast" else "lanczos"
    vf_steps = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags={scale_flags}",
        f"crop={w}:{h}:(iw-{w})/2:(ih-{h})/2",
    ]
    if cfg.video.allow_hflip_variation and random.random() < 0.5:
        vf_steps.append("hflip")
    vf_steps.append("eq=contrast=1.07:saturation=1.18:brightness=0.02")
    vf_steps.append("format=yuv420p")

    filter_parts: List[str] = [
        f"[0:v]setpts=(PTS-STARTPTS)/{bg_speed:.2f},{','.join(vf_steps)}[vbase]",
        "[vbase][2:v]overlay=x=0:y=0:shortest=1[vout]",
    ]

    punch_chain = (
        "highpass=f=85,acompressor=threshold=-18dB:ratio=3:attack=5:release=60:makeup=2,"
        if cfg.audio.voice_punch
        else ""
    )
    fade_out_start = max(0.1, needed_dur - 2.0)
    filter_parts.extend(
        [
            f"[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"{punch_chain}apad,atrim=0:{needed_dur:.2f},volume=1.0[avoice]",
            f"[3:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{needed_dur:.2f},afade=t=out:st={fade_out_start:.2f}:d=2.0,volume=0.11[amusic]",
            "[avoice][amusic]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[amix]",
        ]
    )

    if cfg.audio.loudnorm and caps.has_loudnorm:
        filter_parts.append("[amix]loudnorm=I=-14:TP=-1.5:LRA=7[aout]")
        final_a_map = "[aout]"
    else:
        final_a_map = "[amix]"

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-map",
            final_a_map,
            "-t",
            f"{needed_dur:.2f}",
            "-r",
            str(cfg.video.fps),
            "-c:v",
            "libx264",
            "-preset",
            cfg.video.preset,
            "-crf",
            str(cfg.video.crf),
            "-pix_fmt",
            "yuv420p",
            "-threads",
            str(cfg.video.threads),
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
        ]
    )
    if cfg.video.preset.lower() == "ultrafast":
        cmd.extend(["-x264-params", "rc-lookahead=0:ref=1:bframes=0"])
    cmd.append(str(output_path))

    logger.info(
        "Renderowanie Chat Story FFmpeg (%s, %sx%s, speed=%.2fx, bg=%s, frames=%s) -> %s",
        theme,
        w,
        h,
        bg_speed,
        bg_path.name,
        len(cache),
        output_path.name,
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg chat render błąd ({proc.returncode}): {proc.stderr[-1500:]}")

    db.record_bg_segment(str(bg_path), bg_start, bg_start + source_needed)

    info = probe_video_info(output_path)
    out_dur = float(info.get("duration") or needed_dur)
    return RenderResult(
        output_path=output_path,
        duration_sec=out_dur,
        file_size_bytes=output_path.stat().st_size,
        bg_file=str(bg_path),
        bg_start_sec=bg_start,
        subtitle_engine_used=f"chat_{theme}",
    )
