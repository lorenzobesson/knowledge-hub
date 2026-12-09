# Bozza Nuova Architettura — Contenuti Web e Social

Cartella di transizione creata a partire dalle basi di **Knowledge Hub** per avviare la progettazione di una nuova architettura dedicata ad articoli web, post, thread e media.

## File inclusi
* `CONTEXT_KNOWLEDGE_HUB.md` — Contesto sintetico del progetto attuale (architettura, variabili d'ambiente, flusso RAG, punti da evolvere).
* `schema.sql` — Bozza dello schema SQLite (`items`, `item_urls`, `tags`, `item_tags`, `attachments`, `chunks`, `chunk_embeddings`, `chunks_fts`).
* `models.py` — Bozza dei dataclass Python per entità, allegati, chunk e risultati di ricerca.
* `pipeline_utils.py` — Esempio di normalizzazione testo/URL canonico, calcolo `content_hash` e chunking con overlap.

## Come usarli nella nuova chat
Allega o incolla questi file insieme a `docs/GUIDA_OPERATIVA.md`, `semantic_search_notion.py` e `tests/test_rag_filtering.py` per proseguire su ingestion, deduplica, chunking e ricerca ibrida.
