# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import logging
import random
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from bot.config import BotConfig
from bot.content.prompts import (
    choose_weighted_niche,
    pick_scenario_for_niche,
    sanitize_for_monetization,
)
from bot.content.reddit_fetcher import RedditPost, fetch_candidate_post
from bot.db import BotDatabase, compute_story_hash

logger = logging.getLogger("redditbot.content")


@dataclass
class StoryPackage:
    source: str
    reddit_id: Optional[str]
    niche: str
    subreddit: str
    username: str
    title: str
    hook: str
    story_text: str
    voice_gender: str
    mood: str
    yt_title: str
    yt_description: str
    yt_tags: List[str]
    tiktok_caption: str
    tiktok_hashtags: List[str]
    ig_caption: str
    ig_hashtags: List[str]
    pinned_comment: str
    series_group_id: Optional[str] = None
    part_number: int = 1
    part2_package: Optional["StoryPackage"] = field(default=None, repr=False)

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "yt_title": self.yt_title,
            "yt_description": self.yt_description,
            "yt_tags": self.yt_tags,
            "tiktok_caption": self.tiktok_caption,
            "tiktok_hashtags": self.tiktok_hashtags,
            "ig_caption": self.ig_caption,
            "ig_hashtags": self.ig_hashtags,
            "pinned_comment": self.pinned_comment,
        }


def _extract_json_block(raw_text: str) -> Dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def _normalize_gender(val: str) -> str:
    return "male" if str(val).strip().lower().startswith("m") else "female"


def _normalize_mood(val: str) -> str:
    v = str(val).strip().lower()
    if v in {"dramatic", "revenge", "suspense", "emotional"}:
        return v
    return "dramatic"


def _clean_tags(tags: Any, limit: int = 8) -> List[str]:
    if not isinstance(tags, list):
        return ["redditstories", "storytime", "viral"]
    out: List[str] = []
    for t in tags:
        clean = re.sub(r"[^a-zA-Z0-9]", "", str(t))
        if clean and clean.lower() not in {x.lower() for x in out}:
            out.append(clean)
        if len(out) >= limit:
            break
    return out or ["redditstories", "storytime"]


def _first_sentence(text: str, max_words: int = 18) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)
    first = parts[0] if parts else text.strip()
    words = first.split()
    if len(words) > max_words:
        return " ".join(words[:max_words]) + "..."
    return first


class StoryGenerator:
    def __init__(self, cfg: BotConfig, db: BotDatabase) -> None:
        self.cfg = cfg
        self.db = db

    def _get_client(self) -> genai.Client:
        if not self.cfg.gemini_api_key:
            raise RuntimeError("Brak GEMINI_API_KEY w pliku .env!")
        return genai.Client(api_key=self.cfg.gemini_api_key)

    def _call_gemini_json(self, prompt: str) -> Dict[str, Any]:
        client = self._get_client()
        candidates: List[str] = []
        for m in (self.cfg.content.gemini_model, "gemini-3.5-flash-lite", "gemini-flash-latest"):
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        for idx, model_name in enumerate(candidates):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.85,
                    ),
                )
                if not response.text:
                    raise RuntimeError(f"Gemini ({model_name}) zwrócił pustą odpowiedź.")
                return _extract_json_block(response.text)
            except Exception as exc:
                last_exc = exc
                err_s = str(exc)
                is_retryable_model = any(code in err_s for code in ("404", "NOT_FOUND", "429", "RESOURCE_EXHAUSTED"))
                if is_retryable_model and idx + 1 < len(candidates):
                    logger.warning("Model %s niedostępny (%s) — przełączam na %s", model_name, err_s[:120], candidates[idx + 1])
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _build_package_from_dict(
        self,
        data: Dict[str, Any],
        *,
        source: str,
        reddit_id: Optional[str],
        niche: str,
        default_subreddit: str,
        default_username: str,
        series_group_id: Optional[str] = None,
        part_number: int = 1,
    ) -> StoryPackage:
        raw_story = str(data.get("story_text", "")).strip()
        story_text = sanitize_for_monetization(raw_story)
        if not story_text:
            raise ValueError("Wygenerowany tekst historii jest pusty.")

        hook_raw = str(data.get("hook", "")).strip()
        hook = sanitize_for_monetization(hook_raw) if hook_raw else _first_sentence(story_text)
        title = sanitize_for_monetization(str(data.get("title") or hook))[:120]
        subreddit = re.sub(r"^r/", "", str(data.get("subreddit") or default_subreddit).strip())
        username = re.sub(r"^u/", "", str(data.get("username") or default_username).strip())
        voice_gender = _normalize_gender(str(data.get("voice_gender", "female")))
        mood = _normalize_mood(str(data.get("mood", "dramatic")))

        yt_title = sanitize_for_monetization(str(data.get("yt_title") or title))[:88]
        if "#shorts" not in yt_title.lower():
            yt_title = f"{yt_title[:80]} #shorts".strip()

        yt_tags = _clean_tags(data.get("yt_tags"), limit=10)
        tt_tags = _clean_tags(data.get("tiktok_hashtags"), limit=5)
        ig_tags = _clean_tags(data.get("ig_hashtags"), limit=8)

        pinned = sanitize_for_monetization(
            str(data.get("pinned_comment") or "Who is in the wrong here? Drop your honest take below.")
        )
        suffix = self.cfg.monetization.pinned_comment_cta_suffix.strip()
        if suffix:
            pinned = f"{pinned} {suffix}".strip()

        support_raw = self.cfg.monetization.description_support_text.strip()
        yt_desc = str(data.get("yt_description") or f"{hook}\n\n" + " ".join(f"#{t}" for t in yt_tags[:6])).strip()
        tt_caption = str(data.get("tiktok_caption") or hook)[:150].strip()
        ig_cap = str(data.get("ig_caption") or f"{hook}\n\nSave & share your thoughts in the comments!").strip()

        if support_raw:
            if support_raw.lower() not in yt_desc.lower():
                yt_desc = f"{yt_desc}\n\n{support_raw}".strip()
            social_support = re.sub(r"\bsubscribe\b", "follow", support_raw, flags=re.IGNORECASE)
            if social_support.lower() not in tt_caption.lower():
                tt_caption = f"{tt_caption}\n{social_support}".strip()[:240]
            if social_support.lower() not in ig_cap.lower():
                ig_cap = f"{ig_cap}\n\n{social_support}".strip()

        return StoryPackage(
            source=source,
            reddit_id=reddit_id,
            niche=niche,
            subreddit=subreddit or default_subreddit,
            username=username or default_username,
            title=title,
            hook=hook,
            story_text=story_text,
            voice_gender=voice_gender,
            mood=mood,
            yt_title=yt_title,
            yt_description=yt_desc,
            yt_tags=yt_tags,
            tiktok_caption=tt_caption,
            tiktok_hashtags=tt_tags,
            ig_caption=ig_cap,
            ig_hashtags=ig_tags,
            pinned_comment=pinned,
            series_group_id=series_group_id,
            part_number=part_number,
        )

    def generate_story(
        self,
        *,
        forced_niche: Optional[str] = None,
        force_series: Optional[bool] = None,
    ) -> StoryPackage:
        niche = choose_weighted_niche(self.cfg.niches, forced_niche=forced_niche)
        make_series = (
            force_series
            if force_series is not None
            else (
                self.cfg.monetization.enable_series_part2
                and random.random() < self.cfg.monetization.series_probability
            )
        )

        reddit_post: Optional[RedditPost] = None
        if self.cfg.content.mode in {"hybrid", "reddit"} and not make_series:
            reddit_post = fetch_candidate_post(
                niche.subreddits,
                self.db,
                min_score=self.cfg.content.min_reddit_score,
                timeframe=self.cfg.content.reddit_timeframe,
            )

        if reddit_post is not None:
            return self._rewrite_reddit_post(reddit_post, niche.name)

        if make_series:
            return self._generate_two_part_series(niche.name)

        return self._generate_single_ai_story(niche.name)

    def _rewrite_reddit_post(self, post: RedditPost, niche_name: str) -> StoryPackage:
        min_w = self.cfg.content.min_story_words
        max_w = self.cfg.content.max_story_words
        dur_min = int(round(self.cfg.monetization.target_duration_min))
        dur_max = int(round(self.cfg.monetization.target_duration_max))
        twist_at = int(round((dur_min + dur_max) * 0.35))
        goal_line = (
            f"You are an elite short-form video scriptwriter optimizing for maximum completion rate, saves, and heated comment debate in a tight {dur_min}-{dur_max}s self-contained FULL story (zero filler, fast escalation)."
            if dur_min < 60
            else "You are an elite short-form video scriptwriter optimizing for TikTok Creator Rewards (>60s retention), Instagram Reels, and YouTube Shorts."
        )
        prompt = f"""
{goal_line}
Adapt and punch up the real Reddit post below into a gripping, spoken-word first-person narration.

ORIGINAL SUBREDDIT: r/{post.subreddit}
ORIGINAL TITLE: {post.title}
ORIGINAL POST:
{post.selftext[:4500]}

STRICT RULES FOR MONETIZATION & ALGORITHM:
1. Word count of `story_text` MUST be between {min_w} and {max_w} words so the narration lasts {dur_min}-{dur_max} seconds!
2. CRITICAL HOOK RULE: `hook` AND the first sentence of `story_text` MUST be strictly **6-12 words** long and MUST NEVER spoil the ending or reveal the revenge! Open an irresistible curiosity gap so viewers stay past 6 seconds. Never say "Hey Reddit" or "Throwaway account".
3. REALISM RULE: Ground the story in believable, everyday human details (real texts, realistic timelines, human emotions). Avoid unrealistic AI clichés like "bought a house in 48 hours" or "filed 47 legal reports overnight".
4. TWIST & DEBATE RULE: Hold the real turning point until ~70% of the story (around {twist_at}s in). End `story_text` with a sharp 1-sentence morally gray question in plain English ("Was I wrong for..." or "Did I go too far?" — NEVER use obscure Reddit acronyms like YTA/NTA) so viewers fiercely argue who was wrong in the comments!
5. 100% Advertiser / Brand Safe (PG-13): NO profanity, NO slurs, NO self-harm, NO explicit violence/NSFW. Expand abbreviations naturally (e.g. "mother-in-law", "boyfriend").
6. NO markdown formatting anywhere in `story_text` or `hook`.
7. Match `voice_gender` ("male" or "female") to the narrator in the story.

Return ONLY valid JSON with exact keys:
{{
  "title": "short punchy title for card",
  "hook": "exact opening 1-sentence curiosity-gap hook matching first sentence of story_text (STRICTLY 6-12 words, NO spoilers)",
  "subreddit": "{post.subreddit}",
  "username": "{post.author}",
  "voice_gender": "female" or "male",
  "mood": "dramatic" | "revenge" | "suspense" | "emotional",
  "story_text": "{min_w}-{max_w} words plain spoken English story starting with the hook",
  "yt_title": "clickworthy title <= 80 chars + #shorts",
  "yt_description": "2-line engaging description + relevant hashtags",
  "yt_tags": ["6-8 relevant niche tags without #"],
  "tiktok_caption": "short polarizing caption without hashtags",
  "tiktok_hashtags": ["4-5 niche hashtags without # (do NOT use #horror unless mystery_safe)"],
  "ig_caption": "engaging 2-line Reels caption asking a question",
  "ig_hashtags": ["5-7 relevant hashtags without #"],
  "pinned_comment": "a polarizing question to trigger debate in comments"
}}
"""
        data = self._call_gemini_json(prompt)
        return self._build_package_from_dict(
            data,
            source="reddit",
            reddit_id=post.reddit_id,
            niche=niche_name,
            default_subreddit=post.subreddit,
            default_username=post.author,
        )

    def _generate_single_ai_story(self, niche_name: str) -> StoryPackage:
        scenario = pick_scenario_for_niche(niche_name)
        min_w = self.cfg.content.min_story_words
        max_w = self.cfg.content.max_story_words
        dur_min = int(round(self.cfg.monetization.target_duration_min))
        dur_max = int(round(self.cfg.monetization.target_duration_max))
        twist_at = int(round((dur_min + dur_max) * 0.35))
        fake_user = f"throwaway_{random.randint(1042, 9899)}"
        goal_line = (
            f"You are an elite viral short-form scriptwriter optimizing for maximum completion rate, saves, and heated comment debate in a tight {dur_min}-{dur_max}s self-contained FULL story (zero filler, fast escalation)."
            if dur_min < 60
            else "You are an elite viral short-form scriptwriter optimizing for TikTok Creator Rewards (>60s retention), Instagram Reels, and YouTube Shorts."
        )

        prompt = f"""
{goal_line}
Write an original, ultra-believable first-person Reddit-style confession story.

NICHE: {niche_name}
SUBREDDIT STYLE: r/{scenario['subreddit']}
STORY ANGLE: {scenario['angle']}
INSPIRATION FOR OPENING HOOK TONE (invent a fresh original plot, do not copy verbatim): {scenario['hook_style']}

STRICT RULES FOR MONETIZATION & ALGORITHM:
1. `story_text` MUST be between {min_w} and {max_w} words so the narration lasts {dur_min}-{dur_max} seconds!
2. CRITICAL HOOK RULE: `hook` AND the opening sentence of `story_text` MUST be strictly **6-12 words** long and MUST NEVER spoil the ending or reveal the payback! It must open an irresistible curiosity gap in 2 seconds. Never say "Hey Reddit" or "Throwaway account".
3. REALISM RULE: Write like a real person venting — grounded timelines, believable messages/receipts, natural spoken English. Avoid unrealistic AI clichés (no buying buildings in 48h or 47 instant legal filings).
4. TWIST & DEBATE RULE: Build escalating tension and reveal the turning point around {twist_at}s (~70% in). End `story_text` with a sharp 1-sentence morally gray question in plain English ("Was I wrong for..." or "Did I go too far?" — NEVER use obscure Reddit acronyms like YTA/NTA) so half the comments defend the narrator and half call them too harsh!
5. 100% Advertiser / Brand Safe (PG-13): NO profanity, NO slurs, NO self-harm, NO graphic violence/NSFW.
6. NO markdown formatting anywhere.

Return ONLY valid JSON with exact keys:
{{
  "title": "short punchy title",
  "hook": "exact opening curiosity-gap hook sentence matching first sentence of story_text (STRICTLY 6-12 words, NO spoilers)",
  "subreddit": "{scenario['subreddit']}",
  "username": "{fake_user}",
  "voice_gender": "female" or "male",
  "mood": "dramatic" | "revenge" | "suspense" | "emotional",
  "story_text": "{min_w}-{max_w} words plain spoken English story",
  "yt_title": "clickworthy title <= 80 chars + #shorts",
  "yt_description": "2-line engaging description + relevant hashtags",
  "yt_tags": ["6-8 relevant niche tags without #"],
  "tiktok_caption": "short polarizing caption without hashtags",
  "tiktok_hashtags": ["4-5 niche hashtags without # (match the niche, never #horror for drama/revenge/finance)"],
  "ig_caption": "engaging 2-line Reels caption asking a question",
  "ig_hashtags": ["5-7 relevant hashtags without #"],
  "pinned_comment": "a polarizing question to trigger debate in comments"
}}
"""
        data = self._call_gemini_json(prompt)
        return self._build_package_from_dict(
            data,
            source="ai",
            reddit_id=None,
            niche=niche_name,
            default_subreddit=scenario["subreddit"],
            default_username=fake_user,
        )

    def _generate_two_part_series(self, niche_name: str) -> StoryPackage:
        scenario = pick_scenario_for_niche(niche_name)
        min_w = self.cfg.content.min_story_words
        max_w = self.cfg.content.max_story_words
        dur_min = int(round(self.cfg.monetization.target_duration_min))
        dur_max = int(round(self.cfg.monetization.target_duration_max))
        fake_user = f"throwaway_{random.randint(1042, 9899)}"
        series_id = uuid.uuid4().hex[:12]

        prompt = f"""
You are an elite viral short-form scriptwriter. Create a TWO-PART Reddit-style story series (Part 1 + Part 2) optimized for TikTok, Instagram Reels, and YouTube Shorts.

NICHE: {niche_name}
SUBREDDIT STYLE: r/{scenario['subreddit']}
STORY ANGLE: {scenario['angle']}

RULES:
1. BOTH `part1.story_text` AND `part2.story_text` MUST EACH be {min_w}-{max_w} words ({dur_min}-{dur_max} seconds each).
2. CRITICAL HOOK RULE: `hook` (and first sentence of `story_text`) MUST be strictly **6-12 words** with a pure curiosity gap (NO ending spoilers).
3. Part 1 ends on an unforgettable cliffhanger telling viewers Part 2 is coming next.
4. Part 2 opens with a fast 6-12 word recap hook ("Part two of..."), delivers a realistic shocking confrontation around 70% in, and ends with a sharp 1-sentence morally gray question in plain English ("Was I wrong for..." or "Did I go too far?" — NEVER use acronyms like YTA/NTA) that splits comments 50/50.
5. 100% Advertiser / Brand Safe (PG-13). NO markdown.

Return ONLY valid JSON:
{{
  "subreddit": "{scenario['subreddit']}",
  "username": "{fake_user}",
  "voice_gender": "female" or "male",
  "mood": "dramatic" | "revenge" | "suspense" | "emotional",
  "part1": {{
    "title": "Part 1 title",
    "hook": "opening hook sentence",
    "story_text": "{min_w}-{max_w} words plain text",
    "yt_title": "title Part 1 <= 75 chars #shorts",
    "yt_description": "description",
    "yt_tags": ["tags"],
    "tiktok_caption": "caption",
    "tiktok_hashtags": ["4-5 hashtags"],
    "ig_caption": "caption",
    "ig_hashtags": ["5-7 hashtags"],
    "pinned_comment": "question + Part 2 coming"
  }},
  "part2": {{
    "title": "Part 2 title",
    "hook": "Part 2 opening hook sentence",
    "story_text": "{min_w}-{max_w} words plain text",
    "yt_title": "title Part 2 <= 75 chars #shorts",
    "yt_description": "description",
    "yt_tags": ["tags"],
    "tiktok_caption": "caption",
    "tiktok_hashtags": ["4-5 hashtags"],
    "ig_caption": "caption",
    "ig_hashtags": ["5-7 hashtags"],
    "pinned_comment": "final verdict question"
  }}
}}
"""
        data = self._call_gemini_json(prompt)
        shared_sub = str(data.get("subreddit") or scenario["subreddit"])
        shared_user = str(data.get("username") or fake_user)
        shared_gender = str(data.get("voice_gender") or "female")
        shared_mood = str(data.get("mood") or "dramatic")

        p1_data = dict(data["part1"])
        p1_data.setdefault("subreddit", shared_sub)
        p1_data.setdefault("username", shared_user)
        p1_data.setdefault("voice_gender", shared_gender)
        p1_data.setdefault("mood", shared_mood)

        p2_data = dict(data["part2"])
        p2_data.setdefault("subreddit", shared_sub)
        p2_data.setdefault("username", shared_user)
        p2_data.setdefault("voice_gender", shared_gender)
        p2_data.setdefault("mood", shared_mood)

        part1 = self._build_package_from_dict(
            p1_data,
            source="ai_series",
            reddit_id=None,
            niche=niche_name,
            default_subreddit=shared_sub,
            default_username=shared_user,
            series_group_id=series_id,
            part_number=1,
        )
        part2 = self._build_package_from_dict(
            p2_data,
            source="ai_series",
            reddit_id=None,
            niche=niche_name,
            default_subreddit=shared_sub,
            default_username=shared_user,
            series_group_id=series_id,
            part_number=2,
        )
        part1.part2_package = part2
        return part1

    def expand_story_if_too_short(self, story_text: str, current_duration_sec: float, target_min_sec: float) -> str:
        """Jednorazowe rozszerzenie historii jeśli nagranie wyszło poniżej docelowego progu długości."""
        missing_words = max(25, int((target_min_sec - current_duration_sec + 4.0) * 3.0))
        prompt = f"""
The spoken story below only lasted {current_duration_sec:.1f} seconds, which is below the target {target_min_sec:.0f}-second duration.
Expand the middle tension and add one vivid realistic detail or brief dialogue exchange (+{missing_words} words) WITHOUT changing the opening hook or the ending question.
Keep it 100% plain English text, no markdown, PG-13 brand safe.

STORY:
{story_text}

Return ONLY JSON: {{"story_text": "expanded full story"}}
"""
        data = self._call_gemini_json(prompt)
        expanded = sanitize_for_monetization(str(data.get("story_text") or ""))
        if len(expanded.split()) > len(story_text.split()):
            return expanded
        return story_text

    def persist_story_package(self, pkg: StoryPackage) -> int:
        if self.db.story_exists(compute_story_hash(pkg.story_text), pkg.reddit_id):
            logger.warning("Historia już istnieje w bazie — generuję unikalny wariant.")
        story_id = self.db.insert_story(
            source=pkg.source,
            reddit_id=pkg.reddit_id,
            niche=pkg.niche,
            subreddit=pkg.subreddit,
            username=pkg.username,
            title=pkg.title,
            hook=pkg.hook,
            script_text=pkg.story_text,
            voice_gender=pkg.voice_gender,
            mood=pkg.mood,
            metadata=pkg.to_metadata_dict(),
            series_group_id=pkg.series_group_id,
            part_number=pkg.part_number,
            status="queued",
        )
        if pkg.part2_package is not None:
            p2 = pkg.part2_package
            if not self.db.story_exists(compute_story_hash(p2.story_text), p2.reddit_id):
                self.db.insert_story(
                    source=p2.source,
                    reddit_id=p2.reddit_id,
                    niche=p2.niche,
                    subreddit=p2.subreddit,
                    username=p2.username,
                    title=p2.title,
                    hook=p2.hook,
                    script_text=p2.story_text,
                    voice_gender=p2.voice_gender,
                    mood=p2.mood,
                    metadata=p2.to_metadata_dict(),
                    series_group_id=p2.series_group_id,
                    part_number=2,
                    status="queued",
                )
        return story_id
