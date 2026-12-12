# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import ImageFont


@dataclass
class FontSpec:
    path: Optional[str]
    family: str


_CANDIDATE_FONTS = [
    # Lokalny katalog projektu
    ("assets/fonts/Montserrat-ExtraBold.ttf", "Montserrat ExtraBold"),
    ("assets/fonts/Inter-Bold.ttf", "Inter Bold"),
    ("assets/fonts/DejaVuSans-Bold.ttf", "DejaVu Sans"),
    # Raspberry Pi OS / Debian / Ubuntu
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVu Sans"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", "Liberation Sans"),
    ("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf", "Liberation Sans"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf", "Noto Sans"),
    ("/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf", "Ubuntu"),
    # macOS
    ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", "Arial"),
    ("/System/Library/Fonts/Helvetica.ttc", "Helvetica"),
    ("/Library/Fonts/Arial Bold.ttf", "Arial"),
]


_REGULAR_CANDIDATE_FONTS = [
    ("assets/fonts/Inter-Regular.ttf", "Inter"),
    ("assets/fonts/DejaVuSans.ttf", "DejaVu Sans"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVu Sans"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "Liberation Sans"),
    ("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf", "Liberation Sans"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "Noto Sans"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "Arial"),
    ("/System/Library/Fonts/Helvetica.ttc", "Helvetica"),
    ("/Library/Fonts/Arial.ttf", "Arial"),
]


def resolve_bold_font(root_dir: Optional[Path] = None) -> FontSpec:
    for raw_path, family in _CANDIDATE_FONTS:
        p = Path(raw_path)
        if not p.is_absolute() and root_dir is not None:
            p = root_dir / p
        if p.exists():
            return FontSpec(path=str(p), family=family)
    return FontSpec(path=None, family="DejaVu Sans")


def resolve_regular_font(root_dir: Optional[Path] = None) -> FontSpec:
    """Znajduje czysty krój regular do treści dymków czatu, z fallbackiem do czcionki bold."""
    for raw_path, family in _REGULAR_CANDIDATE_FONTS:
        p = Path(raw_path)
        if not p.is_absolute() and root_dir is not None:
            p = root_dir / p
        if p.exists():
            return FontSpec(path=str(p), family=family)
    return resolve_bold_font(root_dir)


def load_pil_font(font_spec: FontSpec, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_spec.path:
        try:
            return ImageFont.truetype(font_spec.path, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()
