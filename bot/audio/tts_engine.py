# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import logging
import random
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import requests

from bot.audio.aligner import WordTiming, build_proportional_alignment, normalize_word_timings
from bot.config import BotConfig
from bot.system_guard import find_binary

logger = logging.getLogger("redditbot.audio")


@dataclass
class TTSResult:
    audio_path: Path
    duration_sec: float
    voice_name: str
    words: List[WordTiming]
    used_word_boundaries: bool


def probe_audio_duration(audio_path: Path) -> float:
    ffprobe = find_binary("ffprobe")
    if ffprobe:
        try:
            out = subprocess.check_output(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                text=True,
                timeout=10,
            ).strip()
            return float(out)
        except Exception as exc:
            logger.warning("ffprobe nie odczytał czasu %s: %s", audio_path, exc)
    return 0.0


def pick_voice(cfg: BotConfig, voice_gender: str) -> str:
    if voice_gender == "male" and cfg.audio.male_voices:
        return random.choice(cfg.audio.male_voices)
    if cfg.audio.female_voices:
        return random.choice(cfg.audio.female_voices)
    return "en-US-AndrewNeural"


def _tighten_text_for_tts(text: str) -> str:
    """Usuwa wielokropki i długie pauzy interpunkcyjne dla zwartego tempa TikTok bez utraty WordBoundary."""
    t = re.sub(r"\.\.\.+|…", ", ", text)
    t = re.sub(r"\s*[—–]\s*|--+", ", ", t)
    return re.sub(r"\s+", " ", t).strip()


async def _edge_synthesize_async(
    text: str, voice: str, rate: str, out_path: Path, pitch: str = "+0Hz"
) -> List[WordTiming]:
    import edge_tts

    try:
        communicate = edge_tts.Communicate(
            text=text, voice=voice, rate=rate, pitch=pitch, boundary="WordBoundary"
        )
    except TypeError:
        # Starsze edge-tts 6.x nie przyjmuje argumentu boundary (domyślnie emituje WordBoundary)
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)

    words: List[WordTiming] = []
    with open(out_path, "wb") as audio_file:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_file.write(chunk["data"])
            elif ctype == "WordBoundary":
                offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_sec = float(chunk.get("duration", 0)) / 10_000_000.0
                word_txt = str(chunk.get("text", "")).strip()
                if word_txt:
                    words.append(
                        WordTiming(
                            text=word_txt,
                            start=offset_sec,
                            end=max(offset_sec + 0.08, offset_sec + dur_sec),
                        )
                    )
    return words


def synthesize_edge_tts(
    text: str, voice: str, rate: str, out_path: Path, pitch: str = "+0Hz"
) -> TTSResult:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tight_text = _tighten_text_for_tts(text)
    words = asyncio.run(_edge_synthesize_async(tight_text, voice, rate, out_path, pitch=pitch))
    duration = probe_audio_duration(out_path)
    used_boundaries = len(words) >= max(5, len(tight_text.split()) // 3)
    if used_boundaries:
        norm_words = normalize_word_timings(words, duration)
    else:
        logger.warning("Brak pełnych WordBoundary z Edge-TTS (%s słów) — używam fallback alignmentu.", len(words))
        norm_words = build_proportional_alignment(tight_text, duration)
    return TTSResult(
        audio_path=out_path,
        duration_sec=duration,
        voice_name=voice,
        words=norm_words,
        used_word_boundaries=used_boundaries,
    )


def synthesize_elevenlabs(cfg: BotConfig, text: str, out_path: Path) -> TTSResult:
    if not cfg.elevenlabs_api_key or not cfg.elevenlabs_voice_id:
        raise RuntimeError("Brak ELEVENLABS_API_KEY lub ELEVENLABS_VOICE_ID w .env")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{cfg.elevenlabs_voice_id}"
    headers = {
        "xi-api-key": cfg.elevenlabs_api_key,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    payload = {
        "text": text,
        "model_id": "eleven_turbo_v2_5",
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.78},
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=90)
    resp.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(resp.content)
    duration = probe_audio_duration(out_path)
    return TTSResult(
        audio_path=out_path,
        duration_sec=duration,
        voice_name=f"elevenlabs:{cfg.elevenlabs_voice_id}",
        words=build_proportional_alignment(text, duration),
        used_word_boundaries=False,
    )


def synthesize_openai_tts(cfg: BotConfig, text: str, voice_gender: str, out_path: Path) -> TTSResult:
    if not cfg.openai_api_key:
        raise RuntimeError("Brak OPENAI_API_KEY w .env")
    voice = "onyx" if voice_gender == "male" else "nova"
    resp = requests.post(
        "https://api.openai.com/v1/audio/speech",
        headers={
            "Authorization": f"Bearer {cfg.openai_api_key}",
            "Content-Type": "application/json",
        },
        json={"model": "gpt-4o-mini-tts", "voice": voice, "input": text},
        timeout=90,
    )
    resp.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(resp.content)
    duration = probe_audio_duration(out_path)
    return TTSResult(
        audio_path=out_path,
        duration_sec=duration,
        voice_name=f"openai:{voice}",
        words=build_proportional_alignment(text, duration),
        used_word_boundaries=False,
    )


def synthesize_speech(
    cfg: BotConfig,
    text: str,
    voice_gender: str,
    out_path: Path,
    *,
    rate_override: Optional[str] = None,
    voice_override: Optional[str] = None,
) -> TTSResult:
    provider = cfg.audio.provider.lower()
    if provider == "elevenlabs":
        return synthesize_elevenlabs(cfg, text, out_path)
    if provider == "openai":
        return synthesize_openai_tts(cfg, text, voice_gender, out_path)

    voice = voice_override or pick_voice(cfg, voice_gender)
    rate = rate_override or cfg.audio.rate
    pitch = (cfg.audio.pitch_male if voice_gender == "male" else cfg.audio.pitch_female) or "+0Hz"
    logger.info("Synteza Edge-TTS: voice=%s rate=%s pitch=%s", voice, rate, pitch)
    return synthesize_edge_tts(text, voice, rate, out_path, pitch=pitch)
