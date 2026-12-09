from __future__ import annotations

import pytest

from arch_web_social.models import TextChunk
from arch_web_social.pipeline_utils import (
    canonicalize_url,
    chunk_text,
    compute_content_hash,
    normalize_text,
)


def test_canonicalize_url_strips_tracking_and_normalizes_host_and_path() -> None:
    raw = (
        "  HTTPS://WWW.Example.COM:443/posts/open-source-ai/?utm_source=x&"
        "utm_medium=social&fbclid=abc123&b=2&a=1#section-1  "
    )
    assert canonicalize_url(raw) == "https://example.com/posts/open-source-ai?a=1&b=2"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_canonicalize_url_handles_empty_or_none(value: str | None) -> None:
    assert canonicalize_url(value) is None


def test_canonicalize_url_preserves_root_slash_and_strips_http_80() -> None:
    assert (
        canonicalize_url("http://news.site.org:80/?utm_campaign=spring") == "http://news.site.org/"
    )


def test_compute_content_hash_is_invariant_to_whitespace_and_sensitive_to_changes() -> None:
    h1 = compute_content_hash(
        "Primo paragrafo   con   spazi.\n\n\n\nSecondo paragrafo.",
        canonical_url="https://example.com/article",
    )
    h2 = compute_content_hash(
        "Primo paragrafo con spazi.\n\nSecondo paragrafo.",
        canonical_url="https://example.com/article",
    )
    h_diff = compute_content_hash(
        "Primo paragrafo con spazi.\n\nSecondo paragrafo aggiornato.",
        canonical_url="https://example.com/article",
    )

    assert h1 == h2
    assert len(h1) == 64
    assert h1 != h_diff


def test_chunk_text_creates_ordered_chunks_with_overlap_and_hashes() -> None:
    long_text = (
        "Introduzione all\x27architettura locale con SQLite e Ollama su Apple Silicon.\n\n"
        "La ricerca ibrida combina similarita\x27 vettoriale e filtri testuali per mantenere "
        "alta la precisione sui contenuti salvati dal web e dai social network.\n\n"
        "Ogni chunk conserva un identificatore progressivo e un hash SHA-256 dedicato per "
        "evitare il ricalcolo degli embedding quando il segmento resta invariato."
    )
    chunks = chunk_text("item-42", long_text, max_chars=160, overlap_chars=30)

    assert len(chunks) >= 2
    assert all(isinstance(c, TextChunk) for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert [c.chunk_id for c in chunks] == [f"item-42:c{i}" for i in range(len(chunks))]
    assert all(len(c.chunk_hash) == 64 for c in chunks)
    assert all(c.text == normalize_text(c.text) for c in chunks)


def test_chunk_text_returns_empty_list_for_blank_input() -> None:
    assert chunk_text("item-empty", "   \n\n  ") == []


@pytest.mark.parametrize(
    ("max_chars", "overlap_chars"),
    [
        (50, 10),
        (200, -1),
        (200, 200),
        (200, 250),
    ],
)
def test_chunk_text_rejects_invalid_bounds(max_chars: int, overlap_chars: int) -> None:
    with pytest.raises(ValueError):
        chunk_text("item-err", "Testo di esempio", max_chars=max_chars, overlap_chars=overlap_chars)
