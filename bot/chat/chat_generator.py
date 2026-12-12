# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from bot.config import BotConfig
from bot.content.prompts import sanitize_for_monetization
from bot.db import BotDatabase, compute_story_hash

logger = logging.getLogger("redditbot.chat.gen")

CHAT_SCENARIOS: Dict[str, Dict[str, str]] = {
    "breakup_twist": {
        "mood": "emotional",
        "angle": "Heartbreaking or shocking breakup text that starts with a cold dump or accusation, builds emotional tension over real-world details, and flips with an unforgettable hidden truth.",
        "example_hook": "hey, we need to break up.",
    },
    "cheating_exposed": {
        "mood": "dramatic",
        "angle": "Partner is caught lying live over text (wrong location, shared photo, receipt, or second phone); partner gaslights hard until undeniable evidence lands and triggers a brutal walkout.",
        "example_hook": "why is your car still at Chloe's?",
    },
    "family_crisis_drama": {
        "mood": "dramatic",
        "angle": "Urgent family, wedding, or inheritance conflict where parents or a golden-child sibling demand an unfair sacrifice, forcing a devastating truth that splits everyone 50/50.",
        "example_hook": "please tell me u didnt tell mom",
    },
    "toxic_boss_2am": {
        "mood": "revenge",
        "angle": "Entitled boss texts late demanding unpaid shift cover or threatening termination; employee slowly backs the boss into a corner and drops a calm, devastating HR/client reversal.",
        "example_hook": "u need to cover the 5am shift",
    },
    "roommate_betrayal": {
        "mood": "revenge",
        "angle": "Freeloader roommate claims to be broke while caught sneaking purchases or breaking lease rules; escalating back-and-forth ending in a realistic legal/landlord consequence.",
        "example_hook": "why is there a 3rd dog in our kitchen",
    },
    "wrong_number_twist": {
        "mood": "suspense",
        "angle": "Casual wrong-number text turns eerie when the stranger drops a specific name, time, or place that accidentally exposes someone close to the narrator.",
        "example_hook": "hey sorry wrong person unless u know Jake",
    },
    "unhinged_secret": {
        "mood": "dramatic",
        "angle": "Best friend or sibling nervously texts 'dont be mad' and slowly confesses a massive real-life secret that ruins trust and leaves the narrator making a ruthless choice.",
        "example_hook": "promise u wont freak out if i tell u",
    },
}

_ALLOWED_TAPBACKS = {"", "!!", "?", "HAHA"}
_ASCII_PUNCT_MAP = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
)


def clean_ascii_ui_text(text: str) -> str:
    """Normalizuje znaki typograficzne i usuwa surowe emoji, aby Pillow na Linux/RPi nie rysował pustych prostokątów."""
    norm = str(text or "").translate(_ASCII_PUNCT_MAP)
    norm = re.sub(r"[^\x20-\x7E]", "", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _normalize_tapback(val: Any) -> str:
    s = clean_ascii_ui_text(str(val or "")).upper()
    if s in _ALLOWED_TAPBACKS:
        return s
    if "!" in s:
        return "!!"
    if "?" in s:
        return "?"
    if "HA" in s or "LOL" in s:
        return "HAHA"
    return ""


def _compute_initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", clean_ascii_ui_text(name)) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "DM"


@dataclass
class ChatMessage:
    sender: str  # "me" | "them"
    text: str
    twist: bool = False
    typing_pause: bool = False
    tapback: str = ""
    attachment_title: str = ""
    attachment_subtitle: str = ""


@dataclass
class ChatStoryPackage:
    category: str
    contact_name: str
    contact_initials: str
    chat_time: str
    battery_pct: int
    unread_count: int
    top_hook: str
    finale_cta: str
    me_gender: str
    them_gender: str
    mood: str
    messages: List[ChatMessage]
    title: str
    yt_title: str
    yt_description: str
    yt_tags: List[str]
    tiktok_caption: str
    tiktok_hashtags: List[str]
    ig_caption: str
    ig_hashtags: List[str]
    pinned_comment: str

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ChatStoryPackage":
        msgs = [ChatMessage(**m) for m in raw.get("messages", [])]
        return cls(
            category=str(raw.get("category", "cheating_receipts")),
            contact_name=str(raw.get("contact_name", "Unknown")),
            contact_initials=str(raw.get("contact_initials", "UK")),
            chat_time=str(raw.get("chat_time", "2:14 AM")),
            battery_pct=int(raw.get("battery_pct", 12)),
            unread_count=int(raw.get("unread_count", 47)),
            top_hook=str(raw.get("top_hook", "")),
            finale_cta=str(raw.get("finale_cta", "WHO WAS WRONG? COMMENT BELOW!")),
            me_gender=str(raw.get("me_gender", "female")),
            them_gender=str(raw.get("them_gender", "male")),
            mood=str(raw.get("mood", "dramatic")),
            messages=msgs,
            title=str(raw.get("title", "Text Drama")),
            yt_title=str(raw.get("yt_title", "Wild Text Story #shorts")),
            yt_description=str(raw.get("yt_description", "")),
            yt_tags=list(raw.get("yt_tags", [])),
            tiktok_caption=str(raw.get("tiktok_caption", "")),
            tiktok_hashtags=list(raw.get("tiktok_hashtags", [])),
            ig_caption=str(raw.get("ig_caption", "")),
            ig_hashtags=list(raw.get("ig_hashtags", [])),
            pinned_comment=str(raw.get("pinned_comment", "")),
        )

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "format": "chat",
            "yt_title": self.yt_title,
            "yt_description": self.yt_description,
            "yt_tags": self.yt_tags,
            "tiktok_caption": self.tiktok_caption,
            "tiktok_hashtags": self.tiktok_hashtags,
            "ig_caption": self.ig_caption,
            "ig_hashtags": self.ig_hashtags,
            "pinned_comment": self.pinned_comment,
            "chat_payload": self.to_dict(),
        }


def _extract_json(raw_text: str) -> Dict[str, Any]:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    return json.loads(txt)


def _clean_tags(tags: Any, limit: int = 6) -> List[str]:
    if not isinstance(tags, list):
        return ["textstory", "imessage", "drama", "viral"]
    out: List[str] = []
    for t in tags:
        clean = re.sub(r"[^a-zA-Z0-9]", "", str(t))
        if clean and clean.lower() not in {x.lower() for x in out}:
            out.append(clean)
        if len(out) >= limit:
            break
    return out or ["textstory", "imessage", "drama"]


class ChatStoryGenerator:
    """Generator ultraszybkich, kontrowersyjnych historii iMessage pod niską uwagę widza."""

    def __init__(self, cfg: BotConfig, db: BotDatabase) -> None:
        self.cfg = cfg
        self.db = db

    def _call_gemini_json(self, prompt: str) -> Dict[str, Any]:
        if not self.cfg.gemini_api_key:
            raise RuntimeError("Brak GEMINI_API_KEY w pliku klucze.env / .env!")
        client = genai.Client(api_key=self.cfg.gemini_api_key)
        candidates: List[str] = []
        for m in (
            self.cfg.content.gemini_model,
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
        ):
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        for idx, model_name in enumerate(candidates):
            for attempt in range(2):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.8,
                        ),
                    )
                    if not resp.text:
                        raise RuntimeError(f"Gemini ({model_name}) zwrócił pustą odpowiedź.")
                    return _extract_json(resp.text)
                except Exception as exc:
                    last_exc = exc
                    err_s = str(exc)
                    transient = any(
                        c in err_s
                        for c in ("404", "NOT_FOUND", "429", "RESOURCE_EXHAUSTED", "500", "502", "503", "504", "UNAVAILABLE", "DEADLINE_EXCEEDED")
                    )
                    if transient and attempt == 0 and "404" not in err_s and "NOT_FOUND" not in err_s:
                        logger.warning("Gemini %s chwilowo niedostępny (%s) — ponawiam za 4s...", model_name, err_s[:100])
                        time.sleep(4)
                        continue
                    if transient and idx + 1 < len(candidates):
                        logger.warning("Model %s niedostępny (%s) — przełączam na %s", model_name, err_s[:100], candidates[idx + 1])
                        break
                    raise
        assert last_exc is not None
        raise last_exc

    def generate_chat_story(self, *, forced_category: Optional[str] = None) -> ChatStoryPackage:
        if forced_category and forced_category in CHAT_SCENARIOS:
            category = forced_category
        else:
            category = random.choice(list(CHAT_SCENARIOS.keys()))
        spec = CHAT_SCENARIOS[category]

        prompt = f"""
You are a viral TikTok texting-story writer (like @texty.stories.daily, @best_texting, @aethryn) writing deeply gripping, realistic, emotionally charged 3-act iMessage dramas.

ARCHETYPE: {category}
SCENARIO: {spec['angle']}
EXAMPLE FIRST BUBBLE VIBE (invent a completely fresh plot): "{spec['example_hook']}"

CRITICAL STORYTELLING & REALISM RULES:
1. BUBBLE #1 IS THE HOOK: Message #1 MUST immediately grab attention in 1 second ("hey, we need to break up.", "why is your car at Chloe's?", "promise u wont freak out"). NEVER write "Hey how are you" or "Can we talk?". Conflict MUST explode by message #2-#3!
2. HIGH-RETENTION 3-ACT ARC (14 TO 18 MESSAGES, 110-145 WORDS TOTAL -> ~40-52 SECONDS!):
   - Act 1 (Msg 1-4): Immediate shock hook + confused pushback + why the stakes actually matter.
   - Act 2 (Msg 5-11): Fast escalating lies, gaslighting, believable real-life details — ZERO filler!
   - Act 3 (Msg 12-17): Jaw-dropping logical twist (mark 1-2 key bombs `"twist": true`, always `"typing_pause": false`) + a **genuinely controversial, morally gray ending** where half the comments defend "me" and half argue "too far!".
3. STRICT REAL-WORLD COHERENCE (CRITICAL!):
   - Every twist and action MUST make 100% logical real-world sense. NEVER write absurd cartoon self-sabotage or nonsense punchlines!
4. NATURAL HUMAN TEXTING VOICE & NO FILENAMES:
   - Mix crisp 1-4 word emotional bursts ("wait what", "no way", "stop lying", "are u serious?") with natural 5-11 word progression lines.
   - NEVER write raw filenames with underscores or extensions (NEVER "security_footage.pdf", "photo_1.jpg", "IMG_002.png") — use natural spoken phrases like "the security clip" or "your bank receipt".
   - STRICTLY BAN corporate/AI phrasing ("furthermore", "unacceptable behavior", "boundaries", "registration portal").
   - Do NOT use `"attachment_title"` for fake files; optionally include at most 2 `"tapback"` reactions (`"!!"`, `"?"`, `"HAHA"`).
5. `top_hook`: 3-6 punchy ALL-CAPS words for the 0-2s thumb-stopper banner (e.g. "SHE PAWNED MY LAPTOP", "BOSS THREATENED ME AT 2AM").
6. PURE ASCII ONLY (NO emojis anywhere — emojis break Linux fonts). 100% PG-13 brand safe.

Return ONLY valid JSON:
{{
  "title": "short punchy story title",
  "top_hook": "short 5-9 word title",
  "finale_cta": "short 4-5 word question",
  "contact_name": "short believable name like 'Mom', 'Jake', 'Chloe', 'Mark'",
  "chat_time": "realistic clock like '7:23 PM' or '1:14 AM'",
  "me_gender": "female" or "male",
  "them_gender": "male" or "female",
  "mood": "{spec['mood']}",
  "messages": [
    {{
      "sender": "them" or "me",
      "text": "1-10 word authentic human text without emojis",
      "twist": false,
      "typing_pause": false,
      "tapback": "" or "!!" or "?" or "HAHA",
      "attachment_title": "",
      "attachment_subtitle": ""
    }}
  ],
  "yt_title": "clickworthy title <= 78 chars #shorts",
  "yt_description": "2-line hook description",
  "yt_tags": ["textstory", "imessage", "drama", "plottwist", "viral"],
  "tiktok_caption": "short polarizing caption without hashtags",
  "tiktok_hashtags": ["textingstory", "imessage", "redditstories", "plottwist", "storytime"],
  "ig_caption": "2-line engaging question",
  "ig_hashtags": ["textingstory", "imessage", "reels", "drama", "plottwist"],
  "pinned_comment": "short opinion taking a side to ignite comments"
}}
"""
        raw = self._call_gemini_json(prompt)
        return self._build_package_from_dict(raw, category=category, default_mood=spec["mood"])

    def _build_package_from_dict(
        self,
        data: Dict[str, Any],
        *,
        category: str,
        default_mood: str = "dramatic",
    ) -> ChatStoryPackage:
        raw_msgs = data.get("messages") or []
        messages: List[ChatMessage] = []
        for idx, item in enumerate(raw_msgs[:20]):
            if not isinstance(item, dict):
                continue
            sender = "me" if str(item.get("sender", "")).strip().lower() == "me" else "them"
            txt = clean_ascii_ui_text(sanitize_for_monetization(str(item.get("text", ""))))
            if not txt:
                continue
            twist = bool(item.get("twist", False))
            typing_pause = False
            tapback = _normalize_tapback(item.get("tapback", ""))
            if twist and not tapback:
                tapback = "!!"
            att_t = clean_ascii_ui_text(sanitize_for_monetization(str(item.get("attachment_title", ""))))[:42]
            att_s = clean_ascii_ui_text(sanitize_for_monetization(str(item.get("attachment_subtitle", ""))))[:54]
            messages.append(
                ChatMessage(
                    sender=sender,
                    text=txt,
                    twist=twist,
                    typing_pause=typing_pause,
                    tapback=tapback,
                    attachment_title=att_t,
                    attachment_subtitle=att_s,
                )
            )

        if len(messages) < 4:
            raise ValueError("Wygenerowana rozmowa ma za mało wiadomości (< 4).")

        # Upewnij się, że co najmniej jedna wiadomość ma flagę twist dla kulminacji dźwiękowej i wizualnej
        if not any(m.twist for m in messages):
            pivot = max(1, (len(messages) * 2) // 3)
            messages[pivot].twist = True
            if not messages[pivot].tapback:
                messages[pivot].tapback = "!!"

        contact_name = clean_ascii_ui_text(str(data.get("contact_name") or "Unknown"))[:20] or "Unknown"
        top_hook = clean_ascii_ui_text(sanitize_for_monetization(str(data.get("top_hook") or messages[0].text)))[:68]
        finale_cta = clean_ascii_ui_text(str(data.get("finale_cta") or "WHO WAS WRONG? COMMENT BELOW!"))[:46]
        title = clean_ascii_ui_text(sanitize_for_monetization(str(data.get("title") or top_hook)))[:110]
        chat_time = clean_ascii_ui_text(str(data.get("chat_time") or random.choice(["1:47 AM", "2:14 AM", "11:38 PM", "6:05 AM"])))[:12]

        me_gender = "male" if str(data.get("me_gender", "")).strip().lower().startswith("m") else "female"
        them_gender = "female" if str(data.get("them_gender", "")).strip().lower().startswith("f") else "male"
        mood = str(data.get("mood") or default_mood).strip().lower()
        if mood not in {"dramatic", "revenge", "suspense", "emotional"}:
            mood = default_mood

        yt_tags = _clean_tags(data.get("yt_tags"), limit=8)
        tt_tags = _clean_tags(data.get("tiktok_hashtags"), limit=5)
        ig_tags = _clean_tags(data.get("ig_hashtags"), limit=7)

        yt_title = clean_ascii_ui_text(sanitize_for_monetization(str(data.get("yt_title") or title)))[:88]
        if "#shorts" not in yt_title.lower():
            yt_title = f"{yt_title[:80]} #shorts".strip()

        support_raw = self.cfg.monetization.description_support_text.strip()
        yt_desc = clean_ascii_ui_text(str(data.get("yt_description") or f"{top_hook}\n\n" + " ".join(f"#{t}" for t in yt_tags[:5])))
        tt_caption = clean_ascii_ui_text(str(data.get("tiktok_caption") or top_hook))[:150]
        ig_cap = clean_ascii_ui_text(str(data.get("ig_caption") or f"{top_hook}\n\nWho was wrong?"))

        if support_raw:
            support_clean = clean_ascii_ui_text(support_raw)
            if support_clean.lower() not in yt_desc.lower():
                yt_desc = f"{yt_desc}\n\n{support_clean}".strip()
            social_support = re.sub(r"\bsubscribe\b", "follow", support_clean, flags=re.IGNORECASE)
            if social_support.lower() not in tt_caption.lower():
                tt_caption = f"{tt_caption}\n{social_support}".strip()[:240]
            if social_support.lower() not in ig_cap.lower():
                ig_cap = f"{ig_cap}\n\n{social_support}".strip()

        pinned = clean_ascii_ui_text(
            sanitize_for_monetization(
                str(data.get("pinned_comment") or "Who was actually in the wrong here? Drop your take!")
            )
        )
        suffix = clean_ascii_ui_text(self.cfg.monetization.pinned_comment_cta_suffix)
        if suffix:
            pinned = f"{pinned} {suffix}".strip()

        return ChatStoryPackage(
            category=category,
            contact_name=contact_name,
            contact_initials=_compute_initials(contact_name),
            chat_time=chat_time,
            battery_pct=random.randint(7, 16),
            unread_count=random.randint(1, 12),
            top_hook=top_hook,
            finale_cta=finale_cta,
            me_gender=me_gender,
            them_gender=them_gender,
            mood=mood,
            messages=messages,
            title=title,
            yt_title=yt_title,
            yt_description=yt_desc,
            yt_tags=yt_tags,
            tiktok_caption=tt_caption,
            tiktok_hashtags=tt_tags,
            ig_caption=ig_cap,
            ig_hashtags=ig_tags,
            pinned_comment=pinned,
        )

    def persist_chat_package(self, pkg: ChatStoryPackage) -> int:
        flattened = " ".join(f"{m.sender}: {m.text}" for m in pkg.messages)
        if self.db.story_exists(compute_story_hash(flattened)):
            logger.warning("Podobna historia czatu już istnieje w bazie — zapisuję mimo to pod nowym ID.")
            flattened = f"{flattened} [{pkg.chat_time}]"
        return self.db.insert_story(
            source="ai_chat",
            reddit_id=None,
            niche=pkg.category,
            subreddit="iMessage",
            username=pkg.contact_name,
            title=pkg.title,
            hook=pkg.top_hook,
            script_text=flattened,
            voice_gender=pkg.me_gender,
            mood=pkg.mood,
            metadata=pkg.to_metadata_dict(),
            series_group_id=None,
            part_number=1,
            status="queued",
        )
