# -*- coding: utf-8 -*-
from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path
from typing import List, Optional, Tuple

_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".aac"}


def generate_hook_pop_wav(out_path: Path, sample_rate: int = 44100) -> Path:
    """Generuje czysty, krótki dźwięk pop/whoosh (~0.18s) w czystym Pythonie bez zewnętrznych plików."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = 0.18
    num_samples = int(sample_rate * duration)

    with wave.open(str(out_path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        frames = bytearray()
        for i in range(num_samples):
            t = i / sample_rate
            freq = 240.0 + 440.0 * (t / duration)
            env = math.sin(math.pi * (t / duration)) ** 1.6
            sample = 0.55 * env * math.sin(2.0 * math.pi * freq * t)
            frames.extend(struct.pack("<h", int(max(-32767, min(32767, sample * 32767)))))
        wf.writeframes(bytes(frames))
    return out_path


def _write_ambient_loop_wav(
    out_path: Path,
    *,
    chords_hz: List[Tuple[float, ...]],
    pulse_hz: float,
    duration_sec: float = 24.0,
    sample_rate: int = 22050,
) -> Path:
    """Generuje ciepły, bezszwowo zapętlany podkład dark-ambient/suspense (bez ostrych tonów)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_samples = int(sample_rate * duration_sec)
    seg_len = duration_sec / len(chords_hz)

    with wave.open(str(out_path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        frames = bytearray()
        for i in range(total_samples):
            t = i / sample_rate
            chord_idx = min(len(chords_hz) - 1, int(t / seg_len))
            local_t = (t % seg_len) / seg_len
            chord_env = 0.45 + 0.55 * math.sin(math.pi * local_t)
            loop_fade = 1.0
            if t < 0.35:
                loop_fade = t / 0.35
            elif t > duration_sec - 0.35:
                loop_fade = (duration_sec - t) / 0.35

            pad = 0.0
            freqs = chords_hz[chord_idx]
            for f in freqs:
                pad += math.sin(2.0 * math.pi * f * t)
                pad += 0.25 * math.sin(2.0 * math.pi * (f * 2.0) * t)
            pad /= max(1, len(freqs))

            beat_phase = (t * pulse_hz) % 1.0
            pulse_env = math.exp(-beat_phase * 7.5)
            sub_bass = 0.35 * pulse_env * math.sin(2.0 * math.pi * (freqs[0] * 0.5) * t)

            val = 0.32 * loop_fade * ((pad * chord_env * 0.75) + sub_bass)
            frames.extend(struct.pack("<h", int(max(-32767, min(32767, val * 32767)))))
        wf.writeframes(bytes(frames))
    return out_path


def ensure_default_music_tracks(music_dir: Path) -> List[Path]:
    """Tworzy domyślne podkłady muzyczne bez praw autorskich, jeśli katalog assets/music jest pusty."""
    music_dir.mkdir(parents=True, exist_ok=True)
    existing = [p for p in music_dir.iterdir() if p.is_file() and p.suffix.lower() in _AUDIO_EXTS]
    if existing:
        return existing

    specs = [
        (
            "dramatic_dark_pad.wav",
            [(110.0, 164.81, 220.0, 261.63), (87.31, 130.81, 174.61, 207.65), (98.0, 146.83, 196.0, 233.08)],
            1.5,
        ),
        (
            "suspense_tension_pulse.wav",
            [(92.5, 138.59, 185.0, 220.0), (82.41, 123.47, 164.81, 196.0), (98.0, 146.83, 185.0, 220.0)],
            2.0,
        ),
        (
            "revenge_minimal_bass.wav",
            [(82.41, 123.47, 196.0), (73.42, 110.0, 174.61), (98.0, 146.83, 220.0)],
            1.8,
        ),
    ]
    created: List[Path] = []
    for filename, chords, pulse in specs:
        created.append(_write_ambient_loop_wav(music_dir / filename, chords_hz=chords, pulse_hz=pulse))
    return created


def pick_background_music(music_dir: Path, mood: str) -> Optional[Path]:
    """Wybiera ścieżkę muzyczną z assets/music/, generując domyślne podkłady gdy katalog jest pusty."""
    tracks = ensure_default_music_tracks(music_dir)
    if not tracks:
        return None

    mood_l = mood.lower()
    matching = [t for t in tracks if mood_l in t.stem.lower()]
    if matching:
        return random.choice(matching)
    return random.choice(tracks)
