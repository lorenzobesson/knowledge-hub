from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_YT_CACHE_PATH = PROJECT_DIR / ".cache" / "yt_synced_ids.json"
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_video_id(value: str | None) -> str:
    """Estrae un ID video YouTube valido (11 caratteri) da ID grezzo o URL."""
    if not value:
        return ""
    raw = value.strip()
    if _YT_ID_RE.match(raw):
        return raw

    try:
        parsed = urlparse(raw)
    except ValueError:
        return ""

    host = parsed.netloc.lower()
    if "youtube.com" in host or "youtube-nocookie.com" in host or "music.youtube.com" in host:
        query_ids = parse_qs(parsed.query).get("v", [])
        if query_ids and _YT_ID_RE.match(query_ids[0]):
            return query_ids[0]
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "v"}:
            if _YT_ID_RE.match(parts[1]):
                return parts[1]
    elif "youtu.be" in host:
        parts = [p for p in parsed.path.split("/") if p]
        if parts and _YT_ID_RE.match(parts[0]):
            return parts[0]

    return ""


def load_synced_video_ids(cache_path: Path = DEFAULT_YT_CACHE_PATH) -> set[str]:
    """Carica gli ID video YouTube già sincronizzati dalla cache locale."""
    if not cache_path.is_file():
        return set()
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()

    if isinstance(data, dict):
        raw_ids = data.get("synced_ids", [])
    elif isinstance(data, list):
        raw_ids = data
    else:
        return set()

    valid: set[str] = set()
    for item in raw_ids:
        vid = extract_video_id(str(item))
        if vid:
            valid.add(vid)
    return valid


def save_synced_video_ids(
    video_ids: Iterable[str],
    cache_path: Path = DEFAULT_YT_CACHE_PATH,
) -> None:
    """Salva gli ID video sincronizzati in modo atomico su disco."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = sorted({vid for item in video_ids if (vid := extract_video_id(item))})
    payload = {
        "version": 1,
        "count": len(cleaned),
        "synced_ids": cleaned,
    }
    tmp_path = cache_path.with_suffix(f"{cache_path.suffix}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, cache_path)
