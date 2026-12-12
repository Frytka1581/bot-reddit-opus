# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_story_hash(text: str) -> str:
    normalized = " ".join(text.lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class BotDatabase:
    """SQLite persistence for deduplication, series queue, background segments, and per-platform publishing."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS stories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    story_hash TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    reddit_id TEXT UNIQUE,
                    niche TEXT NOT NULL,
                    subreddit TEXT NOT NULL,
                    username TEXT NOT NULL,
                    title TEXT NOT NULL,
                    hook TEXT NOT NULL,
                    script_text TEXT NOT NULL,
                    voice_gender TEXT NOT NULL DEFAULT 'female',
                    mood TEXT NOT NULL DEFAULT 'dramatic',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    series_group_id TEXT,
                    part_number INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'queued',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    story_id INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
                    file_path TEXT NOT NULL,
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    file_size_bytes INTEGER NOT NULL DEFAULT 0,
                    bg_file TEXT NOT NULL DEFAULT '',
                    bg_start_sec REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'rendered',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS platform_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    external_id TEXT,
                    external_url TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    published_at TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(video_id, platform)
                );

                CREATE TABLE IF NOT EXISTS used_bg_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bg_file TEXT NOT NULL,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    used_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_stories_status ON stories(status, part_number, id);
                CREATE INDEX IF NOT EXISTS idx_posts_status ON platform_posts(platform, status);
                CREATE INDEX IF NOT EXISTS idx_bg_segments_file ON used_bg_segments(bg_file);
                """
            )

    def story_exists(self, story_hash: str, reddit_id: Optional[str] = None) -> bool:
        with self.connect() as conn:
            if reddit_id:
                row = conn.execute(
                    "SELECT 1 FROM stories WHERE story_hash = ? OR reddit_id = ? LIMIT 1",
                    (story_hash, reddit_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM stories WHERE story_hash = ? LIMIT 1",
                    (story_hash,),
                ).fetchone()
            return row is not None

    def reddit_id_exists(self, reddit_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM stories WHERE reddit_id = ? LIMIT 1",
                (reddit_id,),
            ).fetchone()
            return row is not None

    def insert_story(
        self,
        *,
        source: str,
        reddit_id: Optional[str],
        niche: str,
        subreddit: str,
        username: str,
        title: str,
        hook: str,
        script_text: str,
        voice_gender: str,
        mood: str,
        metadata: Dict[str, Any],
        series_group_id: Optional[str] = None,
        part_number: int = 1,
        status: str = "queued",
    ) -> int:
        story_hash = compute_story_hash(script_text)
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO stories (
                    story_hash, source, reddit_id, niche, subreddit, username,
                    title, hook, script_text, voice_gender, mood, metadata_json,
                    series_group_id, part_number, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    story_hash,
                    source,
                    reddit_id,
                    niche,
                    subreddit,
                    username,
                    title,
                    hook,
                    script_text,
                    voice_gender,
                    mood,
                    json.dumps(metadata, ensure_ascii=False),
                    series_group_id,
                    part_number,
                    status,
                    _utcnow(),
                ),
            )
            return int(cur.lastrowid)

    def update_story_script_and_status(self, story_id: int, script_text: Optional[str] = None, status: Optional[str] = None) -> None:
        with self.connect() as conn:
            if script_text is not None and status is not None:
                conn.execute(
                    "UPDATE stories SET script_text = ?, story_hash = ?, status = ? WHERE id = ?",
                    (script_text, compute_story_hash(script_text), status, story_id),
                )
            elif script_text is not None:
                conn.execute(
                    "UPDATE stories SET script_text = ?, story_hash = ? WHERE id = ?",
                    (script_text, compute_story_hash(script_text), story_id),
                )
            elif status is not None:
                conn.execute("UPDATE stories SET status = ? WHERE id = ?", (status, story_id))

    def pop_next_queued_story(self) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM stories
                WHERE status = 'queued'
                ORDER BY part_number DESC, id ASC
                LIMIT 1
                """
            ).fetchone()
            return self._row_to_story(row) if row else None

    def get_story(self, story_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
            return self._row_to_story(row) if row else None

    @staticmethod
    def _row_to_story(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["metadata"] = json.loads(d.get("metadata_json") or "{}")
        except json.JSONDecodeError:
            d["metadata"] = {}
        return d

    def insert_video(
        self,
        *,
        story_id: int,
        file_path: str,
        duration_sec: float,
        file_size_bytes: int,
        bg_file: str,
        bg_start_sec: float,
        status: str = "rendered",
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO videos (
                    story_id, file_path, duration_sec, file_size_bytes,
                    bg_file, bg_start_sec, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    story_id,
                    file_path,
                    duration_sec,
                    file_size_bytes,
                    bg_file,
                    bg_start_sec,
                    status,
                    _utcnow(),
                ),
            )
            return int(cur.lastrowid)

    def update_video_path(self, video_id: int, file_path: str, status: Optional[str] = None) -> None:
        with self.connect() as conn:
            if status:
                conn.execute(
                    "UPDATE videos SET file_path = ?, status = ? WHERE id = ?",
                    (file_path, status, video_id),
                )
            else:
                conn.execute("UPDATE videos SET file_path = ? WHERE id = ?", (file_path, video_id))

    def get_video(self, video_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
            return dict(row) if row else None

    def record_bg_segment(self, bg_file: str, start_sec: float, end_sec: float) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO used_bg_segments (bg_file, start_sec, end_sec, used_at) VALUES (?, ?, ?, ?)",
                (bg_file, start_sec, end_sec, _utcnow()),
            )

    def get_used_bg_segments(self, bg_file: str, limit: int = 50) -> List[Tuple[float, float]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT start_sec, end_sec FROM used_bg_segments WHERE bg_file = ? ORDER BY id DESC LIMIT ?",
                (bg_file, limit),
            ).fetchall()
            return [(float(r["start_sec"]), float(r["end_sec"])) for r in rows]

    def ensure_platform_post(self, video_id: int, platform: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO platform_posts (video_id, platform, status, updated_at)
                VALUES (?, ?, 'pending', ?)
                """,
                (video_id, platform, _utcnow()),
            )

    def record_platform_result(
        self,
        *,
        video_id: int,
        platform: str,
        status: str,
        external_id: Optional[str] = None,
        external_url: Optional[str] = None,
        last_error: Optional[str] = None,
    ) -> None:
        now = _utcnow()
        published_at = now if status in {"published", "draft"} else None
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO platform_posts (
                    video_id, platform, status, external_id, external_url,
                    attempts, last_error, published_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(video_id, platform) DO UPDATE SET
                    status = excluded.status,
                    external_id = COALESCE(excluded.external_id, platform_posts.external_id),
                    external_url = COALESCE(excluded.external_url, platform_posts.external_url),
                    attempts = platform_posts.attempts + 1,
                    last_error = excluded.last_error,
                    published_at = COALESCE(excluded.published_at, platform_posts.published_at),
                    updated_at = excluded.updated_at
                """,
                (video_id, platform, status, external_id, external_url, last_error, published_at, now),
            )

    def get_pending_or_failed_videos(self, enabled_platforms: List[str], max_attempts: int = 5) -> List[Dict[str, Any]]:
        if not enabled_platforms:
            return []
        placeholders = ",".join("?" for _ in enabled_platforms)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT DISTINCT v.*
                FROM videos v
                JOIN platform_posts p ON p.video_id = v.id
                WHERE p.platform IN ({placeholders})
                  AND p.status IN ('pending', 'failed')
                  AND p.attempts < ?
                ORDER BY v.id ASC
                """,
                (*enabled_platforms, max_attempts),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_video_platform_posts(self, video_id: int) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM platform_posts WHERE video_id = ?",
                (video_id,),
            ).fetchall()
            return {r["platform"]: dict(r) for r in rows}

    def get_stats(self) -> Dict[str, Any]:
        with self.connect() as conn:
            stories_total = conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
            stories_queued = conn.execute("SELECT COUNT(*) FROM stories WHERE status = 'queued'").fetchone()[0]
            videos_total = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
            avg_dur = conn.execute("SELECT AVG(duration_sec) FROM videos").fetchone()[0] or 0.0
            posts_by_platform = conn.execute(
                """
                SELECT platform, status, COUNT(*) as cnt
                FROM platform_posts
                GROUP BY platform, status
                ORDER BY platform, status
                """
            ).fetchall()
            recent_videos = conn.execute(
                """
                SELECT v.id, s.title, s.niche, s.part_number, v.duration_sec, v.file_path, v.created_at
                FROM videos v
                JOIN stories s ON s.id = v.story_id
                ORDER BY v.id DESC
                LIMIT 10
                """
            ).fetchall()
            return {
                "stories_total": stories_total,
                "stories_queued": stories_queued,
                "videos_total": videos_total,
                "avg_duration_sec": round(float(avg_dur), 2),
                "posts_by_platform": [dict(r) for r in posts_by_platform],
                "recent_videos": [dict(r) for r in recent_videos],
            }
