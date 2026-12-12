# -*- coding: utf-8 -*-
from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from typing import Callable

_SAMPLE_RATE = 44100


def _write_mono_wav(out_path: Path, duration: float, sample_fn: Callable[[float], float]) -> Path:
    """Zapisuje próbkę dźwiękową PCM 16-bit mono 44100 Hz z miękkim fade-in/out."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    num_samples = max(1, int(round(_SAMPLE_RATE * duration)))
    fade_samples = min(num_samples // 6, int(0.004 * _SAMPLE_RATE))

    frames = bytearray()
    for i in range(num_samples):
        t = i / _SAMPLE_RATE
        val = sample_fn(t)
        if fade_samples > 0:
            if i < fade_samples:
                val *= i / fade_samples
            elif i > num_samples - fade_samples:
                val *= (num_samples - i) / fade_samples
        clamped = max(-0.98, min(0.98, val))
        frames.extend(struct.pack("<h", int(clamped * 32767)))

    with wave.open(str(out_path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(_SAMPLE_RATE)
        wf.writeframes(bytes(frames))
    return out_path


def generate_send_sfx(out_path: Path) -> Path:
    """Krótki, lekki dźwięk wysłania wiadomości iMessage (~0.10s sweep w górę)."""
    dur = 0.10

    def _sample(t: float) -> float:
        progress = min(1.0, t / dur)
        freq = 520.0 * ((1180.0 / 520.0) ** progress)
        env = math.sin(math.pi * progress) ** 1.4
        return 0.42 * env * math.sin(2.0 * math.pi * freq * t)

    return _write_mono_wav(out_path, dur, _sample)


def generate_receive_sfx(out_path: Path) -> Path:
    """Charakterystyczny dwutonowy sygnał przychodzącego powiadomienia (~0.16s)."""
    dur = 0.16

    def _sample(t: float) -> float:
        if t < 0.065:
            env = math.exp(-t * 28.0)
            tone = math.sin(2.0 * math.pi * 880.0 * t) + 0.25 * math.sin(2.0 * math.pi * 1760.0 * t)
            return 0.40 * env * tone
        dt = t - 0.065
        env = math.exp(-dt * 26.0)
        tone = math.sin(2.0 * math.pi * 1318.5 * dt) + 0.20 * math.sin(2.0 * math.pi * 2637.0 * dt)
        return 0.46 * env * tone

    return _write_mono_wav(out_path, dur, _sample)


def generate_typing_sfx(out_path: Path, duration: float = 0.55) -> Path:
    """Delikatne 3-kliki pisania na klawiaturze przed bombą fabularną (~0.55s)."""
    tap_times = (0.05, 0.22, 0.39)

    def _sample(t: float) -> float:
        acc = 0.0
        for idx, ts in enumerate(tap_times):
            dt = t - ts
            if 0.0 <= dt < 0.045:
                freq = 320.0 + idx * 35.0
                env = math.exp(-dt * 110.0)
                acc += 0.22 * env * math.sin(2.0 * math.pi * freq * dt)
        return acc

    return _write_mono_wav(out_path, duration, _sample)


def generate_twist_boom_sfx(out_path: Path) -> Path:
    """Krótki kinowy sub-bass drop (~0.38s) pod zwroty akcji."""
    dur = 0.38

    def _sample(t: float) -> float:
        progress = min(1.0, t / dur)
        freq = 130.0 * ((44.0 / 130.0) ** (progress ** 0.7))
        env = math.exp(-t * 8.0) * math.sin(math.pi * min(1.0, t / 0.015) * 0.5 if t < 0.015 else 1.0)
        sub = math.sin(2.0 * math.pi * freq * t) + 0.35 * math.sin(2.0 * math.pi * (freq * 1.5) * t)
        return 0.45 * env * sub

    return _write_mono_wav(out_path, dur, _sample)


def generate_slowed_reverb_bed_wav(out_path: Path, duration: float = 28.0) -> Path:
    """Ciepły, bezszwowo zapętlany podkład slowed-reverb (klimat '3 am walk') pod czaty."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sr = 22050
    total_samples = int(sr * duration)
    chords = [
        (174.61, 220.00, 261.63, 329.63),  # Fmaj7
        (164.81, 196.00, 246.94, 293.66),  # Em7
        (146.83, 174.61, 220.00, 261.63),  # Dm7
        (130.81, 164.81, 196.00, 246.94),  # Cmaj7
    ]
    seg_len = duration / len(chords)

    frames = bytearray()
    for i in range(total_samples):
        t = i / sr
        c_idx = min(len(chords) - 1, int(t / seg_len))
        local_t = (t % seg_len) / seg_len
        chord_env = math.sin(math.pi * local_t) ** 0.55

        loop_fade = 1.0
        if t < 0.4:
            loop_fade = t / 0.4
        elif t > duration - 0.4:
            loop_fade = (duration - t) / 0.4

        pad = 0.0
        for f in chords[c_idx]:
            # Miękkie odstrojenie + delikatny pogłos harmoniczny
            pad += math.sin(2.0 * math.pi * f * t)
            pad += 0.35 * math.sin(2.0 * math.pi * (f * 1.003) * t + 0.6)
            pad += 0.18 * math.sin(2.0 * math.pi * (f * 0.5) * t)
        pad /= (len(chords[c_idx]) * 1.4)

        val = 0.28 * loop_fade * chord_env * pad
        frames.extend(struct.pack("<h", int(max(-0.98, min(0.98, val)) * 32767)))

    with wave.open(str(out_path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))
    return out_path
