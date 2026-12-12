# -*- coding: utf-8 -*-
from __future__ import annotations

import random
import re
from typing import Dict, List, Tuple

from bot.config import NicheConfig

NICHE_SCENARIOS: Dict[str, List[Dict[str, str]]] = {
    "drama_aita": [
        {
            "subreddit": "AmItheAsshole",
            "angle": "Wedding or engagement sabotage by a mother, mother-in-law, or sister (wearing white, hijacking toast, uninviting guests) where the narrator makes an unforgettable boundary call.",
            "hook_style": "My mother-in-law wore a wedding dress to mine, so I tipped my glass.",
        },
        {
            "subreddit": "AmItheAsshole",
            "angle": "Blended-family or step-family public humiliation at a family dinner where the narrator exposes hypocrisy or walks out with quiet dignity.",
            "hook_style": "My stepdaughter mocked my gift in front of twenty relatives.",
        },
        {
            "subreddit": "relationship_advice",
            "angle": "Financial or emotional betrayal uncovered through a shared account, receipt, or doorbell camera that leads to an instant breakup or lease exit.",
            "hook_style": "I checked our shared bank statement and moved out before dinner.",
        },
        {
            "subreddit": "AmItheAsshole",
            "angle": "Parenting rule dilemma or golden-child sibling favoritism where tough love triggers a 50/50 YTA vs NTA family war.",
            "hook_style": "I refused to pick my daughter up after she lied about her curfew.",
        },
    ],
    "revenge": [
        {
            "subreddit": "EntitledPeople",
            "angle": "Freeloading roommate or relative refuses to pay their share while flexing luxury buys, until the narrator cuts off financial support or housing.",
            "hook_style": "My sister insulted me while living rent-free on my paycheck.",
        },
        {
            "subreddit": "pettyrevenge",
            "angle": "Entitled neighbor or coworker pushes too far in an everyday shared space until the narrator calmly turns their own tactic back on them.",
            "hook_style": "My neighbor blocked my driveway every morning, so I read the city code.",
        },
        {
            "subreddit": "ProRevenge",
            "angle": "Public disrespect or credit-stealing by a colleague or relative exposed effortlessly in front of everyone who matters.",
            "hook_style": "My boss claimed my project in front of the board, forgetting the watermark.",
        },
        {
            "subreddit": "MaliciousCompliance",
            "angle": "Strict unfair household or workplace rule followed word-for-word until it blows up right in the rule-maker's face.",
            "hook_style": "My landlord banned anything touching the balcony rail, including his own gear.",
        },
    ],
    "finance_career": [
        {
            "subreddit": "personalfinance",
            "angle": "Salary discrepancy, hidden inheritance clause, or family money dispute with realistic numbers and divided opinions.",
            "hook_style": "Someone left the company payroll spreadsheet open on the breakroom printer.",
        },
    ],
    "mystery_safe": [
        {
            "subreddit": "Glitch_in_the_Matrix",
            "angle": "Tight PG-13 eerie time-loop, impossible coincidence, or unsettling everyday anomaly with a crisp final twist.",
            "hook_style": "My brother and I remembered two completely different childhood houses.",
        },
        {
            "subreddit": "LetsNotMeet",
            "angle": "Unsettling real-world stranger encounter or high-school prank-mystery with sharp escalation and a chilling PG-13 reveal.",
            "hook_style": "The substitute teacher locked the door and asked who changed the roster.",
        },
    ],
}

_ABBREVIATIONS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bAITA\b", re.IGNORECASE), "Am I the jerk"),
    (re.compile(r"\bWIBTA\b", re.IGNORECASE), "Would I be the jerk"),
    (re.compile(r"\bTIFU\b", re.IGNORECASE), "Today I messed up"),
    (re.compile(r"\bMIL\b"), "mother-in-law"),
    (re.compile(r"\bFIL\b"), "father-in-law"),
    (re.compile(r"\bSIL\b"), "sister-in-law"),
    (re.compile(r"\bBIL\b"), "brother-in-law"),
    (re.compile(r"\bBF\b"), "boyfriend"),
    (re.compile(r"\bGF\b"), "girlfriend"),
    (re.compile(r"\bTL;DR\b", re.IGNORECASE), ""),
    (re.compile(r"\bETA:\s*", re.IGNORECASE), "Edit: "),
]

# Słowa ryzykowne dla reklamodawców (YouTube/TikTok/IG demonetyzacja lub shadowban)
_BRAND_SAFETY_REPLACEMENTS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\basshole(s)?\b", re.IGNORECASE), r"jerk\1"),
    (re.compile(r"\bfuck(ing|ed|er|s)?\b", re.IGNORECASE), "mess"),
    (re.compile(r"\bshit(ty|s)?\b", re.IGNORECASE), "garbage"),
    (re.compile(r"\bbitch(es|ing)?\b", re.IGNORECASE), "person"),
    (re.compile(r"\bkill\s+(myself|himself|herself|themselves)\b", re.IGNORECASE), "disappear"),
    (re.compile(r"\bsuicide\b", re.IGNORECASE), "crisis"),
    (re.compile(r"\bmurder(ed|ing)?\b", re.IGNORECASE), "harm"),
    (re.compile(r"\bporn(ography)?\b", re.IGNORECASE), "explicit material"),
    (re.compile(r"\bdrug(s)?\b", re.IGNORECASE), "substances"),
]


def sanitize_for_monetization(text: str) -> str:
    """Czyści markdown, rozwija skróty Reddita pod TTS i podmienia ryzykowne słowa pod reklamy."""
    cleaned = text.strip()
    cleaned = re.sub(r"\*\*|\*|__|~~|`", "", cleaned)
    cleaned = re.sub(r"^\s*#{1,6}\s*", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\b(\d+)\s*[kK]\b", r"\1 thousand", cleaned)

    for pattern, repl in _ABBREVIATIONS:
        cleaned = pattern.sub(repl, cleaned)
    for pattern, repl in _BRAND_SAFETY_REPLACEMENTS:
        cleaned = pattern.sub(repl, cleaned)

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def choose_weighted_niche(niches: List[NicheConfig], forced_niche: str | None = None) -> NicheConfig:
    if forced_niche:
        for n in niches:
            if n.name == forced_niche:
                return n
    weights = [max(0.01, float(n.weight)) for n in niches]
    return random.choices(niches, weights=weights, k=1)[0]


def pick_scenario_for_niche(niche_name: str) -> Dict[str, str]:
    pool = NICHE_SCENARIOS.get(niche_name) or NICHE_SCENARIOS["drama_aita"]
    return random.choice(pool)
