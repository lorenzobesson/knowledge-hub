PRAGMA foreign_keys = ON;

-- 1. Entità principale archiviata: articolo web, post social, singolo messaggio di thread o nota
CREATE TABLE IF NOT EXISTS items (
    item_id           TEXT PRIMARY KEY,          -- ID stabile interno (es. sha256 di platform:external_id o canonical_url)
    kind              TEXT NOT NULL CHECK (kind IN ('article', 'post', 'thread_post', 'quote', 'note', 'media_item')),
    platform          TEXT NOT NULL,             -- es. 'web', 'x', 'mastodon', 'bluesky', 'reddit', 'youtube', 'instagram'
    external_id       TEXT,                      -- ID nativo sulla piattaforma, se disponibile
    canonical_url     TEXT,                      -- URL ripulito (senza parametri di tracking)
    source_url        TEXT,                      -- URL originale incontrato durante l'ingestion
    title             TEXT NOT NULL DEFAULT '',
    author_handle     TEXT,                      -- es. '@autore' o dominio
    author_name       TEXT,
    raw_text          TEXT NOT NULL DEFAULT '',  -- testo estratto / corpo completo
    clean_text        TEXT NOT NULL DEFAULT '',  -- testo normalizzato per ricerca e chunking
    summary           TEXT NOT NULL DEFAULT '',  -- sintesi o estratto breve per UI/CLI
    language          TEXT,                      -- es. 'it', 'en'
    topic             TEXT,
    published_at      TEXT,                      -- ISO-8601 (data pubblicazione originale)
    fetched_at        TEXT NOT NULL,             -- ISO-8601 (ultimo recupero/ingestion)
    updated_at        TEXT NOT NULL,             -- ISO-8601 (ultimo aggiornamento record)
    parent_item_id    TEXT REFERENCES items(item_id) ON DELETE SET NULL,
    thread_root_id    TEXT REFERENCES items(item_id) ON DELETE SET NULL,
    thread_position   INTEGER,                   -- 0, 1, 2... all'interno del thread
    content_hash      TEXT NOT NULL,             -- SHA-256 del contenuto normalizzato
    metadata_json     TEXT NOT NULL DEFAULT '{}',-- campi specifici per piattaforma (like, repost, feed, ecc.)
    is_archived       INTEGER NOT NULL DEFAULT 0,
    UNIQUE (platform, external_id)
);

CREATE INDEX IF NOT EXISTS idx_items_canonical_url ON items(canonical_url);
CREATE INDEX IF NOT EXISTS idx_items_content_hash  ON items(content_hash);
CREATE INDEX IF NOT EXISTS idx_items_platform_kind ON items(platform, kind);
CREATE INDEX IF NOT EXISTS idx_items_updated_at    ON items(updated_at);
CREATE INDEX IF NOT EXISTS idx_items_thread_root   ON items(thread_root_id, thread_position);

-- 2. Alias / URL osservati che puntano allo stesso item (utile per redirect o varianti di link)
CREATE TABLE IF NOT EXISTS item_urls (
    url               TEXT PRIMARY KEY,
    canonical_url     TEXT NOT NULL,
    item_id           TEXT NOT NULL REFERENCES items(item_id) ON DELETE CASCADE,
    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_item_urls_item_id ON item_urls(item_id);

-- 3. Tag normalizzati e relazione molti-a-molti con gli item
CREATE TABLE IF NOT EXISTS tags (
    tag_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS item_tags (
    item_id           TEXT NOT NULL REFERENCES items(item_id) ON DELETE CASCADE,
    tag_id            INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
    source            TEXT NOT NULL DEFAULT 'user', -- 'user', 'platform', 'llm'
    PRIMARY KEY (item_id, tag_id)
);

-- 4. Allegati multimediali associati a un item (immagini, video, card di link, audio)
CREATE TABLE IF NOT EXISTS attachments (
    attachment_id     TEXT PRIMARY KEY,
    item_id           TEXT NOT NULL REFERENCES items(item_id) ON DELETE CASCADE,
    media_type        TEXT NOT NULL CHECK (media_type IN ('image', 'video', 'link_card', 'audio', 'file')),
    url               TEXT,
    local_path        TEXT,                      -- percorso locale se scaricato (es. media/...)
    mime_type         TEXT,
    alt_text          TEXT,                      -- descrizione accessibile o trascrizione/OCR locale
    width             INTEGER,
    height            INTEGER,
    duration_sec      REAL,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_item_id ON attachments(item_id);

-- 5. Segmenti indicizzati per ricerca ibrida e RAG (1 riga per chunk o intero item breve)
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id          TEXT PRIMARY KEY,          -- es. f"{item_id}:c{chunk_index}"
    item_id           TEXT NOT NULL REFERENCES items(item_id) ON DELETE CASCADE,
    chunk_index       INTEGER NOT NULL,
    section_title     TEXT,
    text              TEXT NOT NULL,             -- testo del chunk usato per keyword e sintesi RAG
    char_start        INTEGER,
    char_end          INTEGER,
    chunk_hash        TEXT NOT NULL,             -- evita ricalcolo embedding se il chunk non cambia
    UNIQUE (item_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_chunks_item_id    ON chunks(item_id);
CREATE INDEX IF NOT EXISTS idx_chunks_chunk_hash ON chunks(chunk_hash);

-- 6. Vettori di embedding associati ai chunk (compatibile con numpy float32 normalizzato L2)
CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_id          TEXT NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
    embed_model       TEXT NOT NULL,
    dim               INTEGER NOT NULL,
    vector_blob       BLOB NOT NULL,             -- np.ndarray(dtype=np.float32).tobytes()
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (chunk_id, embed_model)
);

-- 7. Indice testuale FTS5 per ricerca keyword rapida e BM25/score testuale
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    item_id UNINDEXED,
    title,
    author_handle,
    platform,
    text,
    tokenize = 'unicode61 remove_diacritics 2'
);
