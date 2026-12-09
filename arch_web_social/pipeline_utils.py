from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from arch_web_social.models import TextChunk

_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "ref_url",
    "s",
    "t",
    "share",
}
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    """Normalizza spazi e interruzioni di riga mantenendo la struttura a paragrafi."""
    if not text:
        return ""
    lines = [_WS_RE.sub(" ", line).strip() for line in text.splitlines()]
    joined = "\n".join(lines)
    return _MULTI_NL_RE.sub("\n\n", joined).strip()


def canonicalize_url(raw_url: str | None) -> str | None:
    """Rimuove parametri di tracciamento comuni e normalizza schema, host e slash."""
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None

    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()

    if netloc.startswith("www."):
        netloc = netloc[4:]
    if (scheme == "http" and netloc.endswith(":80")) or (
        scheme == "https" and netloc.endswith(":443")
    ):
        netloc = netloc.rsplit(":", 1)[0]

    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    filtered_query.sort(key=lambda pair: (pair[0].lower(), pair[1]))
    query = urlencode(filtered_query)

    return urlunsplit((scheme, netloc, path, query, ""))


def compute_content_hash(clean_text: str, canonical_url: str | None = None) -> str:
    """Calcola SHA-256 deterministico sul testo normalizzato (e URL canonico se presente)."""
    normalized = normalize_text(clean_text)
    payload = f"{canonical_url or ''}\n---\n{normalized}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def chunk_text(
    item_id: str,
    text: str,
    max_chars: int = 900,
    overlap_chars: int = 120,
) -> list[TextChunk]:
    """Segmenta il testo normalizzato in chunk contigui con overlap controllato."""
    if max_chars < 100:
        raise ValueError("max_chars deve essere almeno 100")
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("overlap_chars deve essere >= 0 e < max_chars")

    normalized = normalize_text(text)
    if not normalized:
        return []

    chunks: list[TextChunk] = []
    length = len(normalized)
    start = 0
    index = 0

    while start < length:
        end = min(start + max_chars, length)

        # Cerca di chiudere su un fine riga o spazio vicino al limite superiore
        if end < length:
            split_pos = normalized.rfind("\n\n", start + max_chars // 2, end)
            if split_pos == -1:
                split_pos = normalized.rfind(" ", start + max_chars // 2, end)
            if split_pos != -1 and split_pos > start:
                end = split_pos

        segment = normalized[start:end].strip()
        if segment:
            chunk_id = f"{item_id}:c{index}"
            chunk_hash = hashlib.sha256(segment.encode("utf-8")).hexdigest()
            chunks.append(
                TextChunk(
                    chunk_id=chunk_id,
                    item_id=item_id,
                    chunk_index=index,
                    text=segment,
                    chunk_hash=chunk_hash,
                    char_start=start,
                    char_end=end,
                )
            )
            index += 1

        if end >= length:
            break
        next_start = max(end - overlap_chars, start + 1)
        start = next_start

    return chunks
