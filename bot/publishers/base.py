# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, TypeVar

logger = logging.getLogger("redditbot.publishers")
T = TypeVar("T")


@dataclass
class PublishResult:
    platform: str
    status: str  # "published" | "draft" | "failed" | "skipped"
    external_id: Optional[str] = None
    external_url: Optional[str] = None
    error: Optional[str] = None


def retry_call(fn: Callable[[], T], *, attempts: int = 3, base_delay: float = 2.0, label: str = "op") -> T:
    last_exc: Optional[Exception] = None
    for idx in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if idx >= attempts:
                break
            sleep_s = base_delay * (2 ** (idx - 1))
            logger.warning("%s nie powiodło się (próba %d/%d): %s — ponawiam za %.1fs", label, idx, attempts, exc, sleep_s)
            time.sleep(sleep_s)
    assert last_exc is not None
    raise last_exc


class BasePublisher(ABC):
    platform_name: str

    @abstractmethod
    def is_enabled(self) -> bool:
        ...

    @abstractmethod
    def publish(self, video_path: Path, story_row: Dict[str, Any]) -> PublishResult:
        ...
