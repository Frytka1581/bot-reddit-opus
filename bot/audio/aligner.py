# -*- coding: utf-8 -*-
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import List, Sequence


@dataclass
class WordTiming:
    text: str
    start: float
    end: float


@dataclass
class SubtitleChunkStep:
    """Pojedynczy krok animacji napisu (grupa słów z dokładnie jednym podświetlonym słowem)."""

    words: List[str]
    active_index: int
    start: float
    end: float


def normalize_word_timings(words: Sequence[WordTiming], total_duration: float) -> List[WordTiming]:
    """Gwarantuje niemalejące, dodatnie czasy trwania bez luk przekraczających czas audio."""
    if not words:
        return []
    out: List[WordTiming] = []
    prev_end = 0.0
    for w in words:
        text = w.text.strip()
        if not text:
            continue
        start = max(prev_end, float(w.start))
        end = max(start + 0.08, float(w.end))
        if total_duration > 0:
            if start >= total_duration:
                break
            end = min(end, total_duration)
        out.append(WordTiming(text=text, start=round(start, 3), end=round(end, 3)))
        prev_end = end
    return out


def build_proportional_alignment(text: str, total_duration: float) -> List[WordTiming]:
    """Stabilny fallback alignment oparty na długości słów i pauzach interpunkcyjnych."""
    tokens = [t.strip() for t in re.split(r"\s+", text.strip()) if t.strip()]
    if not tokens or total_duration <= 0:
        return []

    weights: List[float] = []
    for tok in tokens:
        alnum_len = max(1, len(re.sub(r"[^a-zA-Z0-9]", "", tok)))
        weight = math.sqrt(alnum_len) + 0.45
        if tok.endswith((".", "!", "?")):
            weight += 1.35
        elif tok.endswith((",", ";", ":")):
            weight += 0.65
        weights.append(weight)

    total_weight = sum(weights) or 1.0
    # Zostawiamy mały margines 0.12s na końcu
    usable_duration = max(0.5, total_duration - 0.12)

    timings: List[WordTiming] = []
    cursor = 0.04
    for tok, w in zip(tokens, weights):
        dur = (w / total_weight) * usable_duration
        # Czas samego wypowiadania słowa bez końcowej pauzy interpunkcyjnej
        pause = 0.0
        if tok.endswith((".", "!", "?")):
            pause = min(0.24, dur * 0.35)
        elif tok.endswith((",", ";", ":")):
            pause = min(0.12, dur * 0.22)
        word_end = min(total_duration, cursor + max(0.09, dur - pause))
        timings.append(WordTiming(text=tok, start=round(cursor, 3), end=round(word_end, 3)))
        cursor = min(total_duration, cursor + dur)
    return timings


def find_hook_end_time(
    words: Sequence[WordTiming],
    hook_text: str,
    *,
    min_sec: float = 2.2,
    max_sec: float = 6.5,
) -> float:
    """Oblicza moment zakończenia czytania hooka, aby karta Reddit zniknęła w idealnym momencie."""
    if not words:
        return 3.8
    hook_tokens = [t for t in re.split(r"\s+", hook_text.strip()) if t]
    hook_word_count = max(4, len(hook_tokens))
    idx = min(len(words) - 1, hook_word_count - 1)
    raw_end = words[idx].end + 0.20
    return round(max(min_sec, min(max_sec, raw_end)), 2)


def group_words_into_chunks(
    words: Sequence[WordTiming],
    *,
    max_words: int = 3,
    max_chars: int = 22,
    max_pause_gap: float = 0.45,
) -> List[SubtitleChunkStep]:
    """Grupuje słowa w dynamiczne frazy 2-3 słowa z podświetleniem aktualnie wypowiadanego słowa."""
    if not words:
        return []

    groups: List[List[WordTiming]] = []
    current: List[WordTiming] = []

    for w in words:
        clean_len = sum(len(x.text) for x in current) + len(current) + len(w.text)
        gap = (w.start - current[-1].end) if current else 0.0
        ends_sentence = bool(current and current[-1].text.endswith((".", "!", "?")))

        if current and (
            len(current) >= max_words
            or clean_len > max_chars
            or gap > max_pause_gap
            or ends_sentence
        ):
            groups.append(current)
            current = [w]
        else:
            current.append(w)

    if current:
        groups.append(current)

    steps: List[SubtitleChunkStep] = []
    for grp in groups:
        grp_words = [w.text.upper() for w in grp]
        for idx, w in enumerate(grp):
            next_start = grp[idx + 1].start if idx + 1 < len(grp) else w.end
            step_end = max(w.end, next_start)
            steps.append(
                SubtitleChunkStep(
                    words=grp_words,
                    active_index=idx,
                    start=round(w.start, 3),
                    end=round(step_end, 3),
                )
            )
    return steps
