# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from typing import List, Optional

import requests

from bot.db import BotDatabase

logger = logging.getLogger("redditbot.reddit")

USER_AGENT = "Mozilla/5.0 (compatible; StoryForgeBot/2.0; +https://example.org/bot)"


@dataclass
class RedditPost:
    reddit_id: str
    subreddit: str
    author: str
    title: str
    selftext: str
    score: int
    permalink: str


def fetch_candidate_post(
    subreddits: List[str],
    db: BotDatabase,
    *,
    min_score: int = 150,
    timeframe: str = "week",
    timeout_sec: int = 12,
) -> Optional[RedditPost]:
    """Pobiera najświeższy niewykorzystany, bezpieczny post z publicznego JSON Reddita."""
    if not subreddits:
        return None

    shuffled = list(subreddits)
    random.shuffle(shuffled)

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    for sub in shuffled:
        url = f"https://www.reddit.com/r/{sub}/top.json"
        params = {"t": timeframe, "limit": 25, "raw_json": 1}
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=timeout_sec)
            if resp.status_code == 403:
                logger.info("Reddit zablokował anonimowy JSON (HTTP 403) — przełączam od razu na generator AI.")
                return None
            if resp.status_code == 429:
                logger.warning("Reddit rate limit (429) dla r/%s", sub)
                continue
            if resp.status_code != 200:
                logger.warning("Reddit HTTP %s dla r/%s", resp.status_code, sub)
                continue
            payload = resp.json()
        except Exception as exc:
            logger.warning("Błąd pobierania z r/%s: %s", sub, exc)
            continue

        children = payload.get("data", {}).get("children", [])
        candidates: List[RedditPost] = []
        for child in children:
            data = child.get("data", {})
            if data.get("over_18") or data.get("stickied") or data.get("is_video"):
                continue
            reddit_id = str(data.get("id", "")).strip()
            title = str(data.get("title", "")).strip()
            selftext = str(data.get("selftext", "")).strip()
            score = int(data.get("score") or 0)
            author = str(data.get("author") or "throwaway_user").strip()

            if not reddit_id or not title or not selftext:
                continue
            if selftext in {"[removed]", "[deleted]"}:
                continue
            if score < min_score:
                continue
            if not (350 <= len(selftext) <= 6500):
                continue
            if db.reddit_id_exists(reddit_id):
                continue

            candidates.append(
                RedditPost(
                    reddit_id=reddit_id,
                    subreddit=sub,
                    author=author if author != "[deleted]" else f"throwaway_{random.randint(100, 999)}",
                    title=title,
                    selftext=selftext,
                    score=score,
                    permalink=str(data.get("permalink") or ""),
                )
            )

        if candidates:
            # Preferujemy górną połowę wg score, z lekką losowością
            candidates.sort(key=lambda c: c.score, reverse=True)
            top_slice = candidates[: min(5, len(candidates))]
            chosen = random.choice(top_slice)
            logger.info("Wybrano post Reddit r/%s [%s] (score=%s)", chosen.subreddit, chosen.reddit_id, chosen.score)
            return chosen

    logger.info("Brak nowych kandydatów na Reddicie — przełączam na generator AI.")
    return None
