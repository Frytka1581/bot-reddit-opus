# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import math
import re
import struct
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from bot.audio.tts_engine import synthesize_edge_tts
from bot.chat.chat_generator import ChatMessage, ChatStoryPackage
from bot.chat.chat_sfx import (
    generate_receive_sfx,
    generate_send_sfx,
    generate_twist_boom_sfx,
    generate_typing_sfx,
)
from bot.config import BotConfig
from bot.system_guard import find_binary

logger = logging.getLogger("redditbot.chat.audio")

_MIX_SAMPLE_RATE = 44100


@dataclass
class ChatTimelineEvent:
    kind: str  # "msg" | "typing" | "finale"
    start_sec: float
    end_sec: float
    visible_count: int
    active_sender: Optional[str] = None
    typing_sender: Optional[str] = None
    show_read_receipt: bool = False
    is_twist: bool = False


@dataclass
class ChatAudioBundle:
    master_wav_path: Path
    total_duration_sec: float
    timeline: List[ChatTimelineEvent]
    me_voice: str
    them_voice: str


def _pick_distinct_voices(cfg: BotConfig, me_gender: str, them_gender: str) -> Tuple[str, str]:
    males = list(cfg.audio.male_voices) or ["en-US-ChristopherNeural", "en-US-GuyNeural"]
    females = list(cfg.audio.female_voices) or ["en-US-AriaNeural", "en-GB-SoniaNeural"]

    me_pool = males if me_gender == "male" else females
    them_pool = males if them_gender == "male" else females

    me_voice = me_pool[0]
    them_voice = next((v for v in them_pool if v != me_voice), them_pool[0])
    if them_voice == me_voice:
        fallback = females[0] if me_voice in males else males[0]
        them_voice = fallback
    return me_voice, them_voice


def _read_mono_wav_samples(wav_path: Path) -> List[int]:
    with wave.open(str(wav_path), "r") as wf:
        raw = wf.readframes(wf.getnframes())
    count = len(raw) // 2
    if count <= 0:
        return []
    return list(struct.unpack(f"<{count}h", raw))


def _decode_audio_to_pcm_samples(audio_path: Path, tmp_wav: Path, ffmpeg_bin: str) -> List[int]:
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            str(_MIX_SAMPLE_RATE),
            "-f",
            "wav",
            str(tmp_wav),
        ],
        check=True,
        timeout=30,
    )
    return _read_mono_wav_samples(tmp_wav)


def _overlay_samples(
    mix_buf: List[float],
    samples: List[int],
    start_sec: float,
    gain: float = 1.0,
) -> None:
    offset = max(0, int(round(start_sec * _MIX_SAMPLE_RATE)))
    limit = len(mix_buf)
    for idx, s in enumerate(samples):
        pos = offset + idx
        if pos >= limit:
            break
        mix_buf[pos] += (s / 32767.0) * gain


_FILE_EXT_RE = re.compile(r"\.(?:pdf|jpe?g|png|mp4|mov|zip|txt|docx?|csv|heic)\b", re.IGNORECASE)


def _clean_text_for_tts(text: str) -> str:
    """Usuwa rozszerzenia plików i podkreślniki oraz wielokropki, aby lektor czytał tekst płynnie i naturalnie."""
    cleaned = _FILE_EXT_RE.sub("", text or "")
    cleaned = cleaned.replace("_", " ")
    cleaned = re.sub(r"\.{2,}", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _spoken_text_for_tts(msg: ChatMessage) -> str:
    txt = _clean_text_for_tts(msg.text)
    if msg.attachment_title:
        att = _clean_text_for_tts(msg.attachment_title)
        if att and att.lower() not in txt.lower():
            txt = f"{att}. {txt}"
    return txt or msg.text


def synthesize_chat_audio(
    cfg: BotConfig,
    pkg: ChatStoryPackage,
    work_dir: Path,
) -> ChatAudioBundle:
    """Syntezuje dwa głosy Edge-TTS oraz miksuje je z efektami iMessage w jedną precyzyjną ścieżkę WAV."""
    work_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("Brak ffmpeg wymaganego do miksu audio czatu!")

    me_voice, them_voice = _pick_distinct_voices(cfg, pkg.me_gender, pkg.them_gender)
    rate = getattr(cfg.audio, "chat_rate", "") or "+32%"
    me_pitch = (cfg.audio.pitch_male if pkg.me_gender == "male" else cfg.audio.pitch_female) or "+0Hz"
    them_pitch = (cfg.audio.pitch_male if pkg.them_gender == "male" else cfg.audio.pitch_female) or "+0Hz"

    logger.info("Audio czatu: me=(%s, %s) | them=(%s, %s) | rate=%s", me_voice, me_pitch, them_voice, them_pitch, rate)

    sfx_send = generate_send_sfx(work_dir / "sfx_send.wav")
    sfx_recv = generate_receive_sfx(work_dir / "sfx_recv.wav")
    sfx_typing = generate_typing_sfx(work_dir / "sfx_typing.wav", duration=0.45)
    sfx_boom = generate_twist_boom_sfx(work_dir / "sfx_boom.wav")

    send_samples = _read_mono_wav_samples(sfx_send)
    recv_samples = _read_mono_wav_samples(sfx_recv)
    typing_samples = _read_mono_wav_samples(sfx_typing)
    boom_samples = _read_mono_wav_samples(sfx_boom)

    # 1. Synteza wszystkich wiadomości i budowa osi czasu
    voice_clips: List[Tuple[float, List[int]]] = []
    sfx_events: List[Tuple[float, List[int], float]] = []
    timeline: List[ChatTimelineEvent] = []

    cursor = 0.0
    total_msgs = len(pkg.messages)
    for idx, msg in enumerate(pkg.messages):
        visible_count = idx + 1
        voice = me_voice if msg.sender == "me" else them_voice
        pitch = me_pitch if msg.sender == "me" else them_pitch
        spoken = _spoken_text_for_tts(msg)

        mp3_path = work_dir / f"msg_{idx:02d}.mp3"
        pcm_wav = work_dir / f"msg_{idx:02d}.wav"
        tts_res = synthesize_edge_tts(spoken, voice, rate, mp3_path, pitch=pitch)
        msg_samples = _decode_audio_to_pcm_samples(mp3_path, pcm_wav, ffmpeg_bin)
        clip_dur = max(0.38, tts_res.duration_sec)

        # Brak pauz na kropki pisania ("...") — akcja ma iść non-stop bez przestojów
        msg_start = cursor
        # Dźwięk przyjścia/wysłania + ewentualny twist boom
        if msg.sender == "me":
            sfx_events.append((msg_start + 0.01, send_samples, 0.45))
        else:
            sfx_events.append((msg_start + 0.01, recv_samples, 0.52))
        if msg.twist:
            sfx_events.append((msg_start + 0.01, boom_samples, 0.48))

        voice_start = msg_start + 0.02
        voice_clips.append((voice_start, msg_samples))
        pause_after = 0.02 if idx < total_msgs - 1 else 0.06
        msg_end = voice_start + clip_dur + pause_after

        timeline.append(
            ChatTimelineEvent(
                kind="msg",
                start_sec=msg_start,
                end_sec=msg_end,
                visible_count=visible_count,
                active_sender=msg.sender,
                show_read_receipt=(idx == total_msgs - 1 and msg.sender == "me"),
                is_twist=msg.twist,
            )
        )
        cursor = msg_end

    # Krótka końcówka pod pętlę
    finale_dur = 0.85
    timeline.append(
        ChatTimelineEvent(
            kind="finale",
            start_sec=cursor,
            end_sec=cursor + finale_dur,
            visible_count=total_msgs,
            show_read_receipt=True,
        )
    )
    total_dur = cursor + finale_dur

    # 2. Miksowanie do jednego pliku master WAV (0 dryfu z klatkami wideo)
    total_samples = int(math.ceil(total_dur * _MIX_SAMPLE_RATE)) + 1
    mix_buf: List[float] = [0.0] * total_samples

    for t_sec, samples in voice_clips:
        _overlay_samples(mix_buf, samples, t_sec, gain=0.95)
    for t_sec, samples, gain in sfx_events:
        _overlay_samples(mix_buf, samples, t_sec, gain=gain)

    master_wav = work_dir / "master_chat_audio.wav"
    pcm_out = bytearray()
    for val in mix_buf:
        soft = math.tanh(val)
        pcm_out.extend(struct.pack("<h", int(max(-0.98, min(0.98, soft)) * 32767)))

    with wave.open(str(master_wav), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(_MIX_SAMPLE_RATE)
        wf.writeframes(bytes(pcm_out))

    return ChatAudioBundle(
        master_wav_path=master_wav,
        total_duration_sec=total_dur,
        timeline=timeline,
        me_voice=me_voice,
        them_voice=them_voice,
    )
