from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent / ".cache" / "enriched_links.json"
FAILED_TTL_SECONDS = 7 * 86400
MAX_ATTEMPTS_LONG_TTL_SECONDS = 14 * 86400


def normalize_link_key(url: str) -> str:
    cleaned = url.strip()
    if "instagram.com" in cleaned:
        cleaned = cleaned.split("?", 1)[0]
    return cleaned.rstrip("/")


class LinkEnrichCache:
    def __init__(self, cache_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.cache_path = cache_path
        self.entries: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            self.entries = {}
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                self.entries = {
                    str(k): dict(v) for k, v in raw["entries"].items() if isinstance(v, dict)
                }
        except Exception:
            self.entries = {}

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "entries": self.entries}
        tmp_path = self.cache_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(self.cache_path)

    def should_skip(self, url: str, now: float | None = None) -> tuple[bool, str]:
        key = normalize_link_key(url)
        entry = self.entries.get(key)
        if not entry:
            return False, ""
        status = entry.get("status")
        if status == "ok":
            return True, "gia arricchito"
        if status == "failed":
            ts = float(entry.get("last_seen_ts") or 0.0)
            attempts = int(entry.get("attempts") or 1)
            ttl = MAX_ATTEMPTS_LONG_TTL_SECONDS if attempts >= 3 else FAILED_TTL_SECONDS
            current = time.time() if now is None else now
            if (current - ts) < ttl:
                days_left = max(0.1, (ttl - (current - ts)) / 86400.0)
                return True, f"fallito ({attempts} tent., riprova tra ~{days_left:.1f}g)"
        return False, ""

    def get_entry(self, url: str) -> dict[str, Any] | None:
        return self.entries.get(normalize_link_key(url))

    def mark_success(
        self,
        url: str,
        title: str | None = None,
        author: str | None = None,
        caption: str | None = None,
    ) -> None:
        key = normalize_link_key(url)
        self.entries[key] = {
            "status": "ok",
            "attempts": 0,
            "last_seen_ts": time.time(),
            "title": (title or "")[:180],
            "author": (author or "")[:200],
            "caption": (caption or "")[:1800],
        }

    def mark_failed(self, url: str) -> None:
        key = normalize_link_key(url)
        prev = self.entries.get(key) or {}
        attempts = int(prev.get("attempts") or 0) + 1
        self.entries[key] = {
            "status": "failed",
            "attempts": attempts,
            "last_seen_ts": time.time(),
            "title": prev.get("title", ""),
            "author": prev.get("author", ""),
        }


DEFAULT_SCREENSHOT_CACHE_PATH = (
    Path(__file__).resolve().parent / ".cache" / "screenshot_enrich_cache.json"
)
SCREENSHOT_FAIL_TTL_SECONDS = 24 * 3600
SCREENSHOT_MAX_FAIL_TTL_SECONDS = 7 * 86400


def _ocr_digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


class PendingEnrichCache:
    def __init__(self, cache_path: Path = DEFAULT_SCREENSHOT_CACHE_PATH) -> None:
        self.cache_path = cache_path
        self.entries: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            self.entries = {}
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                self.entries = {
                    str(k): dict(v) for k, v in raw["entries"].items() if isinstance(v, dict)
                }
        except Exception:
            self.entries = {}

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "entries": self.entries}
        tmp_path = self.cache_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(self.cache_path)

    def should_skip(
        self, page_id: str, ocr_text: str, now: float | None = None
    ) -> tuple[bool, str]:
        entry = self.entries.get(page_id)
        if not entry:
            return False, ""
        if entry.get("ocr_hash") != _ocr_digest(ocr_text):
            return False, ""
        attempts = int(entry.get("attempts") or 0)
        if attempts <= 0:
            return False, ""
        ts = float(entry.get("last_seen_ts") or 0.0)
        ttl = SCREENSHOT_MAX_FAIL_TTL_SECONDS if attempts >= 3 else SCREENSHOT_FAIL_TTL_SECONDS
        current = time.time() if now is None else now
        if (current - ts) < ttl:
            hours_left = max(0.1, (ttl - (current - ts)) / 3600.0)
            return True, f"backoff ({attempts} tent., riprova tra ~{hours_left:.1f}h)"
        return False, ""

    def mark_failed(self, page_id: str, ocr_text: str) -> None:
        prev = self.entries.get(page_id) or {}
        digest = _ocr_digest(ocr_text)
        prev_attempts = int(prev.get("attempts") or 0) if prev.get("ocr_hash") == digest else 0
        self.entries[page_id] = {
            "ocr_hash": digest,
            "attempts": prev_attempts + 1,
            "last_seen_ts": time.time(),
        }

    def clear(self, page_id: str) -> None:
        self.entries.pop(page_id, None)
