from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class ContentKind(StrEnum):
    ARTICLE = "article"
    POST = "post"
    THREAD_POST = "thread_post"
    QUOTE = "quote"
    NOTE = "note"
    MEDIA_ITEM = "media_item"


class AttachmentType(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    LINK_CARD = "link_card"
    AUDIO = "audio"
    FILE = "file"


@dataclass(slots=True)
class Attachment:
    attachment_id: str
    media_type: AttachmentType
    url: str | None = None
    local_path: str | None = None
    mime_type: str | None = None
    alt_text: str | None = None
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None


@dataclass(slots=True)
class ContentItem:
    """Unità logica salvata (articolo web, post o elemento di thread)."""

    item_id: str
    kind: ContentKind
    platform: str
    title: str
    clean_text: str
    content_hash: str
    fetched_at: datetime
    updated_at: datetime
    external_id: str | None = None
    canonical_url: str | None = None
    source_url: str | None = None
    author_handle: str | None = None
    author_name: str | None = None
    raw_text: str = ""
    summary: str = ""
    language: str | None = None
    topic: str | None = None
    published_at: datetime | None = None
    parent_item_id: str | None = None
    thread_root_id: str | None = None
    thread_position: int | None = None
    tags: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    is_archived: bool = False


@dataclass(slots=True)
class TextChunk:
    """Segmento indicizzato per ricerca ibrida e citazione RAG."""

    chunk_id: str
    item_id: str
    chunk_index: int
    text: str
    chunk_hash: str
    section_title: str | None = None
    char_start: int | None = None
    char_end: int | None = None


@dataclass(slots=True)
class RankedSearchHit:
    """Risultato pronto per la visualizzazione CLI e per la sintesi RAG."""

    item_id: str
    chunk_id: str
    kind: ContentKind
    platform: str
    title: str
    url: str | None
    snippet: str
    answer_snippet: str
    score: float
    vec_score: float
    kw_score: float
    author_handle: str | None = None
    published_at: str | None = None
    updated_at: str | None = None
    thread_root_id: str | None = None
    thread_position: int | None = None
