from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_DIR / ".cache" / "semantic_index.sqlite"
DEFAULT_ENV_PATH = PROJECT_DIR / ".env"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_EMBED_MODEL = "nomic-embed-text"
DEFAULT_ANSWER_MODEL = "qwen2.5:7b-instruct"
TOKEN_RE = re.compile(r"[a-z0-9_]+")


@dataclass(slots=True)
class NotionRecord:
    page_id: str
    title: str
    source: str
    topic: str
    url: str
    snippet: str
    answer_notes: str
    search_text: str
    content_hash: str
    updated_at: str


@dataclass(slots=True)
class SearchResult:
    score: float
    vec_score: float
    kw_score: float
    page_id: str
    title: str
    source: str
    topic: str
    url: str
    snippet: str
    answer_snippet: str = ""


def _load_dotenv_if_needed(env_path: Path = DEFAULT_ENV_PATH) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _post_json(
    service_label: str,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float = 30.0,
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:  # noqa: BLE001
            detail = ""
        suffix = f" - dettaglio: {detail[:300]}" if detail else ""
        raise RuntimeError(
            f"[{service_label}] HTTP {exc.code} ({exc.reason}) su {url}{suffix}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"[{service_label}] Errore di connessione verso {url}: {exc.reason}"
        ) from exc
    except TimeoutError as exc:
        raise RuntimeError(f"[{service_label}] Timeout dopo {timeout}s verso {url}") from exc

    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"[{service_label}] Risposta JSON non valida da {url}: {raw_body[:200]}"
        ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(f"[{service_label}] Risposta inattesa da {url} (atteso oggetto JSON).")
    return parsed


def _extract_plain_text(prop: dict[str, Any] | None) -> str:
    if not isinstance(prop, dict):
        return ""
    ptype = prop.get("type", "")
    if ptype == "title":
        return "".join(item.get("plain_text", "") for item in prop.get("title", [])).strip()
    if ptype == "rich_text":
        return "".join(item.get("plain_text", "") for item in prop.get("rich_text", [])).strip()
    if ptype == "select":
        sel = prop.get("select")
        return str(sel.get("name", "")).strip() if isinstance(sel, dict) else ""
    if ptype == "multi_select":
        names = [
            str(item.get("name", "")).strip()
            for item in prop.get("multi_select", [])
            if isinstance(item, dict)
        ]
        return ", ".join(n for n in names if n)
    if ptype == "url":
        return str(prop.get("url") or "").strip()
    return ""


def _pick_property(props: dict[str, Any], candidates: Sequence[str]) -> dict[str, Any] | None:
    for name in candidates:
        if name in props:
            return props[name]
    lower_map = {k.lower(): v for k, v in props.items()}
    for name in candidates:
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return prop
    return None


def _page_to_record(page: dict[str, Any]) -> NotionRecord | None:
    page_id = str(page.get("id", "")).strip()
    if not page_id:
        return None
    updated_at = str(page.get("last_edited_time", "")).strip()
    props = page.get("properties")
    if not isinstance(props, dict):
        props = {}

    title_prop = _pick_property(props, ("Titolo", "Title", "Name", "Nome"))
    title = _extract_plain_text(title_prop) or "(Senza titolo)"

    source_prop = _pick_property(props, ("Fonte", "Source", "Tipo", "Categoria"))
    source = _extract_plain_text(source_prop)

    topic_prop = _pick_property(props, ("Tematica", "Topic", "Argomento", "Tag", "Tags"))
    topic = _extract_plain_text(topic_prop)

    url_prop = _pick_property(props, ("URL", "Url", "Link"))
    url = _extract_plain_text(url_prop)

    notes_parts: list[str] = []
    for key in ("Spiegazione", "OCR", "Testo OCR", "Note", "Descrizione", "Riassunto"):
        val = _extract_plain_text(_pick_property(props, (key,)))
        if val and val not in notes_parts:
            notes_parts.append(val)
    full_notes = " | ".join(notes_parts)
    snippet = full_notes[:260] + ("..." if len(full_notes) > 260 else "")
    answer_notes = full_notes[:800]

    search_text = "\n".join(
        part for part in (title, source, topic, url, full_notes) if part
    ).strip()
    digest_payload = f"{updated_at}\n{search_text}\n{answer_notes}".encode()
    content_hash = hashlib.sha256(digest_payload).hexdigest()

    return NotionRecord(
        page_id=page_id,
        title=title,
        source=source,
        topic=topic,
        url=url,
        snippet=snippet,
        answer_notes=answer_notes,
        search_text=search_text,
        content_hash=content_hash,
        updated_at=updated_at,
    )


def _fetch_pages_via_rest(token: str, database_id: str) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    start_cursor: str | None = None
    url = f"https://api.notion.com/v1/databases/{database_id}/query"
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }

    while True:
        payload: dict[str, Any] = {"page_size": 100}
        if start_cursor:
            payload["start_cursor"] = start_cursor

        body = _post_json("Notion", url, payload, headers, timeout=30.0)
        batch = body.get("results", [])
        if isinstance(batch, list):
            pages.extend(p for p in batch if isinstance(p, dict))

        if not body.get("has_more"):
            break
        start_cursor = body.get("next_cursor")
        if not start_cursor:
            break

    return pages


def fetch_notion_records() -> list[NotionRecord]:
    """Recupera i record dal DB Notion usando notion_sync_core quando possibile."""
    _load_dotenv_if_needed()

    try:
        import notion_sync_core as nsc  # type: ignore[import-not-found]
    except ImportError:
        nsc = None

    raw_pages: list[dict[str, Any]] | None = None
    if nsc is not None:
        for fn_name in ("fetch_all_pages", "query_database_pages", "get_all_database_pages"):
            fn = getattr(nsc, fn_name, None)
            if callable(fn):
                res = fn()
                if isinstance(res, list):
                    raw_pages = [p for p in res if isinstance(p, dict)]
                    break

    if raw_pages is None:
        token = os.environ.get("NOTION_TOKEN", "").strip()
        db_id = os.environ.get("NOTION_DATABASE_ID", "").strip()
        if not token or not db_id:
            raise RuntimeError(
                "[Notion] NOTION_TOKEN o NOTION_DATABASE_ID non impostati e nessun fetcher "
                "compatibile trovato in notion_sync_core.py."
            )
        raw_pages = _fetch_pages_via_rest(token, db_id)

    records: list[NotionRecord] = []
    for page in raw_pages:
        rec = _page_to_record(page)
        if rec is not None:
            records.append(rec)
    return records


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-12:
        return arr
    return arr / norm


def embed_texts_ollama(
    texts: Sequence[str],
    model: str = DEFAULT_EMBED_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 60.0,
) -> list[np.ndarray]:
    """Calcola embedding normalizzati L2 tramite endpoint locale Ollama."""
    if not texts:
        return []

    root = base_url.rstrip("/")
    headers = {"Content-Type": "application/json"}
    vectors: list[np.ndarray] = []

    embed_url = f"{root}/api/embed"
    try:
        data = _post_json(
            f"Ollama ({model})",
            embed_url,
            {"model": model, "input": list(texts)},
            headers,
            timeout=timeout,
        )
        raw_embeddings = data.get("embeddings")
        if isinstance(raw_embeddings, list) and len(raw_embeddings) == len(texts):
            for raw_vec in raw_embeddings:
                vectors.append(_l2_normalize(np.asarray(raw_vec, dtype=np.float32)))
            return vectors
    except RuntimeError as batch_exc:
        # Se /api/embed non è supportato (es. 404 su versioni più vecchie di Ollama), prova /api/embeddings
        if "HTTP 404" not in str(batch_exc):
            raise

    legacy_url = f"{root}/api/embeddings"
    for text in texts:
        data = _post_json(
            f"Ollama ({model})",
            legacy_url,
            {"model": model, "prompt": text},
            headers,
            timeout=timeout,
        )
        raw_vec = data.get("embedding")
        if not isinstance(raw_vec, list) or not raw_vec:
            raise RuntimeError(f"[Ollama ({model})] Risposta embedding non valida da {legacy_url}.")
        vectors.append(_l2_normalize(np.asarray(raw_vec, dtype=np.float32)))

    return vectors


def init_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS docs (
            page_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            topic TEXT NOT NULL,
            url TEXT NOT NULL,
            snippet TEXT NOT NULL,
            answer_notes TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    cols = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(docs)").fetchall() if len(row) > 1
    }
    if "answer_notes" not in cols:
        conn.execute("ALTER TABLE docs ADD COLUMN answer_notes TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS embeddings (
            page_id TEXT PRIMARY KEY REFERENCES docs(page_id) ON DELETE CASCADE,
            dim INTEGER NOT NULL,
            vector BLOB NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def _iter_chunks(
    items: Sequence[NotionRecord], batch_size: int
) -> Iterable[Sequence[NotionRecord]]:
    for idx in range(0, len(items), batch_size):
        yield items[idx : idx + batch_size]


def _tokenize(text: str) -> set[str]:
    return {tok for tok in TOKEN_RE.findall(text.lower()) if len(tok) >= 2}


def compute_keyword_score(query: str, title: str, snippet: str) -> float:
    """Calcola uno score lessicale normalizzato in [0.0, 1.0] su titolo ed estratto."""
    q_clean = " ".join(query.lower().split())
    if not q_clean:
        return 0.0

    q_tokens = _tokenize(q_clean)
    title_low = title.lower()
    snippet_low = snippet.lower()
    title_tokens = _tokenize(title_low)
    snippet_tokens = _tokenize(snippet_low)

    if not q_tokens:
        return 1.0 if (q_clean in title_low or q_clean in snippet_low) else 0.0

    title_weight = 2.0
    snippet_weight = 1.0
    max_per_token = title_weight + snippet_weight

    token_points = 0.0
    for tok in q_tokens:
        pts = 0.0
        if tok in title_tokens:
            pts += title_weight
        if tok in snippet_tokens:
            pts += snippet_weight
        token_points += min(pts, max_per_token) / max_per_token

    coverage = token_points / len(q_tokens)
    phrase_bonus = 0.0
    if len(q_clean) >= 4:
        if q_clean in title_low:
            phrase_bonus += 0.15
        elif q_clean in snippet_low:
            phrase_bonus += 0.10

    return min(1.0, coverage + phrase_bonus)


def run_index(
    db_path: Path = DEFAULT_DB_PATH,
    model: str = DEFAULT_EMBED_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
    batch_size: int = 32,
    force: bool = False,
) -> tuple[int, int, int]:
    """Indicizza incrementalmente i record di Notion. Ritorna (indicizzati, saltati, rimossi)."""
    records = fetch_notion_records()
    conn = init_sqlite(db_path)

    try:
        existing_rows = conn.execute("SELECT page_id, content_hash FROM docs").fetchall()
        existing_map = {str(pid): str(chash) for pid, chash in existing_rows}
        current_ids = {rec.page_id for rec in records}

        stale_ids = [pid for pid in existing_map if pid not in current_ids]
        for pid in stale_ids:
            conn.execute("DELETE FROM docs WHERE page_id = ?", (pid,))
        if stale_ids:
            conn.commit()

        to_embed: list[NotionRecord] = []
        skipped = 0
        for rec in records:
            if not force and existing_map.get(rec.page_id) == rec.content_hash:
                skipped += 1
            else:
                to_embed.append(rec)

        indexed = 0
        for chunk in _iter_chunks(to_embed, max(1, batch_size)):
            texts = [rec.search_text or rec.title for rec in chunk]
            vecs = embed_texts_ollama(texts, model=model, base_url=base_url)
            for rec, vec in zip(chunk, vecs, strict=True):
                dim = int(vec.shape[0])
                blob = vec.astype(np.float32).tobytes()
                conn.execute(
                    """
                    INSERT INTO docs (
                        page_id,
                        title,
                        source,
                        topic,
                        url,
                        snippet,
                        answer_notes,
                        content_hash,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(page_id) DO UPDATE SET
                        title = excluded.title,
                        source = excluded.source,
                        topic = excluded.topic,
                        url = excluded.url,
                        snippet = excluded.snippet,
                        answer_notes = excluded.answer_notes,
                        content_hash = excluded.content_hash,
                        updated_at = excluded.updated_at;
                    """,
                    (
                        rec.page_id,
                        rec.title,
                        rec.source,
                        rec.topic,
                        rec.url,
                        rec.snippet,
                        rec.answer_notes[:800],
                        rec.content_hash,
                        rec.updated_at,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO embeddings (page_id, dim, vector)
                    VALUES (?, ?, ?)
                    ON CONFLICT(page_id) DO UPDATE SET
                        dim = excluded.dim,
                        vector = excluded.vector;
                    """,
                    (rec.page_id, dim, blob),
                )
                indexed += 1
            conn.commit()

        return indexed, skipped, len(stale_ids)
    finally:
        conn.close()


def _parse_since_dt(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        text = f"{text}T00:00:00"
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def run_search(
    query: str,
    top_k: int = 8,
    alpha: float = 0.75,
    topic: str | None = None,
    source: str | None = None,
    since: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    model: str = DEFAULT_EMBED_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
) -> list[SearchResult]:
    """Esegue ricerca ibrida combinando similarità del coseno e matching testuale."""
    if not db_path.is_file():
        raise FileNotFoundError(
            f"Indice non trovato in {db_path}. Esegui prima: python semantic_search_notion.py index"
        )

    alpha_clamped = max(0.0, min(1.0, float(alpha)))
    conn = init_sqlite(db_path)
    try:
        sql = """
            SELECT
                d.page_id,
                d.title,
                d.source,
                d.topic,
                d.url,
                d.snippet,
                d.answer_notes,
                d.updated_at,
                e.dim,
                e.vector
            FROM docs d
            JOIN embeddings e ON d.page_id = e.page_id
            WHERE 1=1
        """
        params: list[Any] = []
        if topic:
            sql += " AND LOWER(d.topic) LIKE ?"
            params.append(f"%{topic.strip().lower()}%")
        if source:
            src_pattern = f"%{source.strip().lower()}%"
            sql += (
                " AND (LOWER(COALESCE(d.source, '')) LIKE ? OR LOWER(COALESCE(d.url, '')) LIKE ?)"
            )
            params.extend([src_pattern, src_pattern])

        rows = conn.execute(sql, params).fetchall()
        if not rows:
            return []

        since_dt = _parse_since_dt(since)
        if since_dt is not None:
            filtered = []
            for r in rows:
                raw_upd = r[7]
                if not raw_upd:
                    continue
                try:
                    upd_dt = _parse_since_dt(str(raw_upd))
                except ValueError:
                    continue
                if upd_dt is not None and upd_dt >= since_dt:
                    filtered.append(r)
            rows = filtered
            if not rows:
                return []

        query_vec = embed_texts_ollama([query], model=model, base_url=base_url)[0]
        q_dim = int(query_vec.shape[0])

        valid_rows: list[tuple[str, str, str, str, str, str, str, np.ndarray]] = []
        for page_id, title, rec_src, top, url, snippet, ans_notes, _upd, dim, blob in rows:
            if int(dim) != q_dim:
                continue
            vec = np.frombuffer(blob, dtype=np.float32)
            if vec.shape[0] == q_dim:
                valid_rows.append(
                    (
                        str(page_id),
                        str(title),
                        str(rec_src),
                        str(top),
                        str(url),
                        str(snippet),
                        str(ans_notes or ""),
                        vec,
                    )
                )

        if not valid_rows:
            return []

        matrix = np.vstack([item[7] for item in valid_rows]).astype(np.float32)
        cos_scores = matrix @ query_vec.astype(np.float32)
        vec_norm_scores = np.clip((cos_scores + 1.0) * 0.5, 0.0, 1.0)

        kw_scores = np.array(
            [compute_keyword_score(query, item[1], item[5]) for item in valid_rows],
            dtype=np.float32,
        )

        hybrid_scores = alpha_clamped * vec_norm_scores + (1.0 - alpha_clamped) * kw_scores

        k = min(max(1, top_k), len(valid_rows))
        top_indices = np.argpartition(-hybrid_scores, k - 1)[:k]
        sorted_indices = top_indices[np.argsort(-hybrid_scores[top_indices])]

        results: list[SearchResult] = []
        for idx in sorted_indices:
            i = int(idx)
            pid, title, src, top, url, snippet, ans_notes, _ = valid_rows[i]
            fallback_snip = (
                snippet.removesuffix("...").strip() if snippet.endswith("...") else snippet
            )
            ans_snip = (ans_notes or fallback_snip)[:800]
            results.append(
                SearchResult(
                    score=float(hybrid_scores[i]),
                    vec_score=float(vec_norm_scores[i]),
                    kw_score=float(kw_scores[i]),
                    page_id=pid,
                    title=title,
                    source=src,
                    topic=top,
                    url=url,
                    snippet=snippet,
                    answer_snippet=ans_snip,
                )
            )
        return results
    finally:
        conn.close()


def _rank_rag_sources(indexed_results: list[tuple[int, Any]], query: str) -> list[tuple[int, Any]]:
    if not indexed_results:
        return []
    if not any((getattr(r, "kw_score", 0.0) or 0.0) > 0.0 for _, r in indexed_results):
        return indexed_results

    def _key(item: tuple[int, Any]) -> tuple[int, float, int]:
        idx, r = item
        kw = float(getattr(r, "kw_score", 0.0) or 0.0)
        vec = float(getattr(r, "vec_score", 0.0) or 0.0)
        sc = float(getattr(r, "score", 0.0) or 0.0)
        tier = 0 if (kw > 0.0 or vec >= 0.75) else 1
        return (tier, -(kw + 0.5 * vec + sc), idx)

    return sorted(indexed_results, key=_key)


def synthesize_answer_ollama(
    query: str,
    results: Sequence[SearchResult],
    model: str = DEFAULT_ANSWER_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 180.0,
    stream_output: bool = True,
    think_mode: str = "off",
) -> str:
    """Risposta RAG in streaming verboso tramite Ollama."""
    import time

    blocks: list[str] = []
    indexed_results: list[tuple[int, SearchResult]] = []
    for pos, item in enumerate(results, 1):
        if isinstance(item, tuple) and len(item) == 2:
            orig_idx, r = int(item[0]), item[1]
        else:
            orig_idx, r = pos, item
        indexed_results.append((orig_idx, r))

    for i, r in _rank_rag_sources(indexed_results, query):
        row = [f"[{i}] Titolo: {r.title}"]
        if r.source:
            row.append(f"Fonte: {r.source}")
        if r.topic:
            row.append(f"Tematica: {r.topic}")
        if r.url:
            row.append(f"URL: {r.url}")
        raw_max = os.getenv("OLLAMA_ANSWER_MAX_CHARS", "").strip()
        max_chars = int(raw_max) if raw_max.isdigit() and int(raw_max) >= 100 else 800
        ans_snip = (r.answer_snippet or "").strip()
        base_snip = (r.snippet or "").strip()
        txt = ans_snip if len(ans_snip) >= len(base_snip) else base_snip
        if txt:
            row.append(f"Estratto: {txt[:max_chars]}")
        blocks.append(chr(10).join(row))

    prompt = (
        "Sei l'assistente del Knowledge Hub. Rispondi SOLO in italiano e SOLO sulle fonti "
        "numerate [1], [2], ecc. Se mancano dati, dillo chiaramente senza inventare."
        + chr(10)
        + chr(10)
        + f"DOMANDA: {query}"
        + chr(10)
        + chr(10)
        + "FONTI RECUPERATE:"
        + chr(10)
        + (chr(10) + chr(10)).join(blocks)
    )
    url = f"{base_url.rstrip('/')}/api/generate"
    mode = think_mode.strip().lower()
    think_val: bool | str
    if mode in ("off", "false", "0", "no"):
        think_val = False
        default_predict = 450
    elif mode == "low":
        think_val = "low"
        default_predict = 2048
    elif mode == "medium":
        think_val = "medium"
        default_predict = 3072
    elif mode == "high":
        think_val = "high"
        default_predict = 4096
    else:
        think_val = True
        default_predict = 4096

    raw_predict = os.getenv("OLLAMA_ANSWER_NUM_PREDICT", "").strip()
    num_predict = (
        int(raw_predict) if raw_predict.isdigit() and int(raw_predict) > 0 else default_predict
    )

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": True,
        "think": think_val,
        "options": {"temperature": 0.2, "num_predict": num_predict},
    }
    if stream_output:
        print(
            f"[RAG] Invio {len(results)} fonti ({len(prompt)} car.) a {model} "
            f"(think={mode}, timeout {timeout:.0f}s)...",
            file=sys.stderr,
            flush=True,
        )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    t_ready = None
    t_ans = None
    t_chunks = 0
    out_parts: list[str] = []
    stats: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                ch = json.loads(line)
                now = time.perf_counter()
                if t_ready is None:
                    t_ready = now
                    if stream_output:
                        print(
                            f"[RAG] Modello pronto in {t_ready - t0:.1f}s.",
                            file=sys.stderr,
                            flush=True,
                        )
                th = str(ch.get("thinking") or "")
                if th:
                    t_chunks += 1
                    if stream_output and (t_chunks == 1 or t_chunks % 25 == 0):
                        print(
                            chr(13) + f"[RAG] Thinking... ({t_chunks} chunk, {now - t0:.1f}s)",
                            end="",
                            file=sys.stderr,
                            flush=True,
                        )
                rp = str(ch.get("response") or "")
                if rp:
                    if t_ans is None:
                        t_ans = now
                        if stream_output:
                            if t_chunks > 0:
                                print(file=sys.stderr, flush=True)
                            print(
                                f"[RAG] Risposta avviata a {t_ans - t0:.1f}s:" + chr(10),
                                file=sys.stderr,
                                flush=True,
                            )
                    out_parts.append(rp)
                    if stream_output:
                        print(rp, end="", flush=True)
                if ch.get("done"):
                    stats = ch
                    break
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        suffix = f" - {detail[:200]}" if detail else ""
        raise RuntimeError(f"[Ollama ({model})] HTTP {exc.code} su {url}{suffix}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"[Ollama ({model})] Connessione {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(f"[Ollama ({model})] Timeout {timeout}s su {url}") from exc

    ans = "".join(out_parts).strip()
    if not ans:
        if t_chunks > 0:
            raise RuntimeError(
                f"[Ollama ({model})] Budget num_predict={num_predict} esaurito durante il thinking "
                f"({t_chunks} chunk). Usa --think off o imposta OLLAMA_ANSWER_NUM_PREDICT."
            )
        raise RuntimeError(f"[Ollama ({model})] Risposta vuota da {url}.")
    if stream_output:
        tot = time.perf_counter() - t0
        ld = stats.get("load_duration", 0) / 1e9
        ec = int(stats.get("eval_count") or 0)
        es = stats.get("eval_duration", 0) / 1e9
        tps = (ec / es) if es > 0 else 0.0
        print(
            chr(10) + chr(10) + f"[RAG] Fine in {tot:.1f}s (load={ld:.1f}s, think={t_chunks}, "
            f"out={ec} tok @ {tps:.1f} tok/s)" + chr(10),
            file=sys.stderr,
            flush=True,
        )
    return ans


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Indicizzazione incrementale e ricerca ibrida locale sul DB Notion."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Percorso SQLite indice.")
    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("OLLAMA_EMBED_MODEL", DEFAULT_EMBED_MODEL),
        help="Modello embedding Ollama locale.",
    )
    parser.add_argument(
        "--ollama-url",
        type=str,
        default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_URL),
        help="URL base Ollama locale.",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    status_parser = sub.add_parser(
        "status",
        help="Mostra lo stato dell'indice SQLite, dei log e del daemon Ollama",
    )
    status_parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Percorso del file SQLite dell'indice semantico",
    )
    maintain_parser = sub.add_parser(
        "maintain",
        help="Esegue WAL checkpoint (TRUNCATE), optimize e VACUUM sull'indice SQLite",
    )
    maintain_parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Percorso del file SQLite dell'indice semantico",
    )

    p_index = sub.add_parser("index", help="Aggiorna l'indice per record nuovi o modificati.")
    p_index.add_argument("--batch-size", type=int, default=32, help="Dimensione batch embedding.")
    p_index.add_argument(
        "--force", action="store_true", help="Ricalcola tutti gli embedding da zero."
    )

    p_search = sub.add_parser("search", help="Cerca semanticamente e per parole chiave.")
    p_search.add_argument(
        "--since",
        type=str,
        default=None,
        help="Filtra risultati aggiornati da questa data (YYYY-MM-DD o ISO)",
    )
    p_search.add_argument("query", type=str, help="Query in linguaggio naturale o parole chiave.")
    p_search.add_argument("--top-k", type=int, default=8, help="Numero massimo risultati.")
    p_search.add_argument(
        "--alpha",
        type=float,
        default=0.75,
        help="Peso similarità vettoriale in [0.0, 1.0] (1 - alpha = peso keyword).",
    )
    p_search.add_argument("--topic", type=str, default=None, help="Filtra per Tematica.")
    p_search.add_argument("--source", type=str, default=None, help="Filtra per Fonte/Tipo.")
    p_search.add_argument(
        "--answer",
        action="store_true",
        help="Genera una risposta sintetica RAG locale con Ollama dai risultati trovati.",
    )
    p_search.add_argument(
        "--answer-model",
        type=str,
        default=os.environ.get("OLLAMA_ANSWER_MODEL", DEFAULT_ANSWER_MODEL),
        help="Modello LLM Ollama per --answer.",
    )
    p_search.add_argument(
        "--think",
        type=str,
        choices=["off", "low", "medium", "high", "on"],
        default=os.environ.get("OLLAMA_ANSWER_THINK", "off"),
        help="Livello di thinking Ollama per --answer (default: off).",
    )
    p_search.add_argument(
        "--min-answer-kw",
        type=float,
        default=float(os.environ.get("OLLAMA_MIN_ANSWER_KW", "0.0")),
        help="Soglia minima punteggio keyword per includere una fonte in --answer (default: 0.0, esclude kw<=0 se ci sono match).",
    )
    p_search.add_argument(
        "--max-answer-sources",
        type=int,
        default=int(os.environ.get("OLLAMA_MAX_ANSWER_SOURCES", "10")),
        help="Numero massimo di fonti inviate a synthesize_answer_ollama (default: 10).",
    )

    return parser


def run_status(db_path: Path, ollama_url: str, model: str) -> None:
    import json
    import urllib.error
    import urllib.request
    from datetime import datetime

    print("=== Stato Knowledge Hub ===")

    state_file = Path.home() / ".local" / "state" / "knowledge_hub_last_run"
    if state_file.exists():
        last_daily = state_file.read_text(encoding="utf-8").strip() or "vuoto"
    else:
        last_daily = "nessuna esecuzione registrata"
    print(f"Ultimo run automatico (wake): {last_daily}")

    logs_dir = Path(__file__).resolve().parent / "logs"
    latest_log = logs_dir / "latest.log"
    if latest_log.exists():
        target = latest_log.resolve()
        mtime = datetime.fromtimestamp(target.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        print(f"Ultimo log sync:             {target.name} ({mtime})")
    else:
        print("Ultimo log sync:             non trovato")

    if not db_path.exists():
        print(f"Database SQLite:             non trovato ({db_path})")
    else:
        db_kb = db_path.stat().st_size / 1024
        wal_path = Path(f"{db_path}-wal")
        wal_kb = (wal_path.stat().st_size / 1024) if wal_path.exists() else 0.0
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
                ).fetchall()
            ]
            counts: list[str] = []
            for tbl in tables:
                n = conn.execute(f'SELECT COUNT(*) FROM "{tbl}";').fetchone()[0]
                counts.append(f"{tbl}={n}")
            journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0] or "unknown")
        finally:
            conn.close()

        counts_str = ", ".join(counts) if counts else "nessuna tabella"
        print(
            f"Database SQLite:             {db_path} ({db_kb:.1f} KB, WAL={wal_kb:.1f} KB, mode={journal_mode})"
        )
        print(f"Record indicizzati:          {counts_str}")

    base_url = ollama_url.rstrip("/")
    try:
        req = urllib.request.Request(f"{base_url}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in payload.get("models", []) if m.get("name")]
        has_target = any(m == model or m.startswith(f"{model}:") for m in models)
        models_preview = ", ".join(models[:5]) if models else "nessun modello caricato"
        status_label = "ONLINE" if has_target else f"ONLINE (modello '{model}' non presente)"
        print(f"Ollama ({base_url}): {status_label}")
        print(f"Modelli disponibili:         {models_preview}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"Ollama ({base_url}): OFFLINE / non raggiungibile ({exc})")


def run_maintain(db_path: Path) -> None:
    if not db_path.exists():
        print(f"[MAINTAIN] Database non trovato: {db_path}")
        return

    before_bytes = db_path.stat().st_size
    wal_path = Path(f"{db_path}-wal")
    wal_before = wal_path.stat().st_size if wal_path.exists() else 0

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0] or "").lower()
        wal_ckpt = None
        if journal_mode == "wal" or wal_before > 0:
            wal_ckpt = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
        conn.execute("PRAGMA optimize;")
        conn.commit()
        conn.execute("VACUUM;")
    finally:
        conn.close()

    after_bytes = db_path.stat().st_size
    wal_after = wal_path.stat().st_size if wal_path.exists() else 0
    saved_bytes = max(0, (before_bytes + wal_before) - (after_bytes + wal_after))

    print(f"[MAINTAIN] Database: {db_path}")
    print(f"[MAINTAIN] Journal mode: {journal_mode or 'unknown'}")
    if wal_ckpt is not None:
        print(
            "[MAINTAIN] WAL checkpoint(TRUNCATE): "
            f"busy={wal_ckpt[0]}, log={wal_ckpt[1]}, checkpointed={wal_ckpt[2]}"
        )
    print(
        f"[MAINTAIN] Dimensione SQLite: {before_bytes / 1024:.1f} KB -> {after_bytes / 1024:.1f} KB"
    )
    if wal_before > 0 or wal_after > 0:
        print(
            f"[MAINTAIN] Dimensione WAL:    {wal_before / 1024:.1f} KB -> {wal_after / 1024:.1f} KB"
        )
    print(f"[MAINTAIN] Spazio recuperato stimato: {saved_bytes / 1024:.1f} KB")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            run_status(args.db, args.ollama_url, args.model)
            return 0

        if args.command == "maintain":
            run_maintain(args.db)
            return 0

        if args.command == "index":
            indexed, skipped, removed = run_index(
                db_path=args.db,
                model=args.model,
                base_url=args.ollama_url,
                batch_size=args.batch_size,
                force=args.force,
            )
            print(
                f"[SEMANTIC INDEX] Indicizzati: {indexed} | Saltati (invariati): {skipped} | "
                f"Rimossi: {removed}"
            )
            return 0

        if args.command == "search":
            results = run_search(
                query=args.query,
                top_k=args.top_k,
                alpha=args.alpha,
                topic=args.topic,
                source=args.source,
                since=args.since,
                db_path=args.db,
                model=args.model,
                base_url=args.ollama_url,
            )
            if not results:
                print("Nessun risultato trovato.")
                return 0
            for rank, res in enumerate(results, start=1):
                meta_parts = [p for p in (res.source, res.topic) if p]
                meta = f" [{' | '.join(meta_parts)}]" if meta_parts else ""
                print(
                    f"{rank}. ({res.score:.4f} | vec={res.vec_score:.3f}, kw={res.kw_score:.3f}) "
                    f"{res.title}{meta}"
                )
                if res.url:
                    print(f"   URL: {res.url}")
                if res.snippet:
                    print(f"   Estratto: {res.snippet}")
            if args.answer:
                max_src = max(1, int(args.max_answer_sources))
                min_kw = float(args.min_answer_kw)
                indexed_all = list(enumerate(results, start=1))
                if min_kw > 0.0:
                    filtered_indexed = [
                        (idx, r)
                        for idx, r in indexed_all
                        if float(getattr(r, "kw_score", 0.0) or 0.0) >= min_kw
                    ]
                else:
                    filtered_indexed = [
                        (idx, r)
                        for idx, r in indexed_all
                        if float(getattr(r, "kw_score", 0.0) or 0.0) > 0.0
                    ]
                answer_results = (filtered_indexed if filtered_indexed else indexed_all)[:max_src]
                shown_indices = ", ".join(str(idx) for idx, _ in answer_results)
                print(
                    chr(10)
                    + f"--- Risposta RAG ({args.answer_model}) [fonti: {len(answer_results)}/{len(results)} -> {shown_indices}] ---"
                )
                raw_to = os.environ.get("OLLAMA_ANSWER_TIMEOUT", "180.0").strip()
                try:
                    ans_to = max(10.0, float(raw_to))
                except ValueError:
                    ans_to = 180.0
                synthesize_answer_ollama(
                    query=args.query,
                    results=answer_results,
                    model=args.answer_model,
                    base_url=args.ollama_url,
                    timeout=ans_to,
                    stream_output=True,
                    think_mode=args.think,
                )
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[ERRORE] {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
