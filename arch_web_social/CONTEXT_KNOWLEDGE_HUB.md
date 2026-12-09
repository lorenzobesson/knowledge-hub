# Knowledge Hub — Documento Riassuntivo di Contesto

## 1. Scopo del sistema
**Knowledge Hub** è un sistema locale in Python per l'indicizzazione incrementale, la ricerca ibrida e la sintesi RAG (Retrieval-Augmented Generation) su contenuti salvati e annotati, progettato per girare in locale su Apple Silicon tramite **Ollama** e **SQLite** senza dipendenze cloud per l'inferenza.

## 2. Architettura attuale
* **Entry point e CLI (`semantic_search_notion.py`):** Organizzato a sottocomandi (`status`, `maintain`, `index`, `search`), con gestione di opzioni globali (`--db`, `--model` per l'embedding, `--ollama-url`) e opzioni specifiche per `search` (tra cui filtri, `--top-k`, `--max-answer-sources`, `--answer`, `--answer-model`, `--think`).
* **Persistenza locale (`SQLite`):** Indice locale (es. `.cache/semantic_index.sqlite`) che memorizza record, metadati (fonte, topic, URL, date di aggiornamento, snippet) e vettori di embedding.
* **Motore di ricerca ibrida:** Combina similarità del coseno su vettori normalizzati L2 e punteggio testuale/keyword (`vec_score`, `kw_score`, `score`), con supporto a filtri (es. `--since` su data aggiornamento, sorgente, keyword/max fonti).
* **Modelli locali via Ollama (`http://127.0.0.1:11434`):**
  * **Embedding:** `nomic-embed-text` (tramite `/api/embed`, con fallback legacy su `/api/embeddings` in caso di `HTTP 404` su versioni datate di Ollama). Il modello di embedding resta distinto dal modello di sintesi per evitare errori di contesto su endpoint non dedicati.
  * **Sintesi RAG:** `qwen3.5:9b` come modello predefinito aggiornato (in precedenza `qwen2.5:7b-instruct`), con supporto a streaming, controllo di `think` (`off`, `low`, `medium`, `high`, `on`) e gestione del limite `num_predict`.
* **Qualità del codice e test:** Suite di unit test in `tests/test_rag_filtering.py` eseguita con `pytest`, verifiche lint/formattazione con `ruff` e gestione ambienti/dipendenze con `uv`. Documentazione operativa in `docs/GUIDA_OPERATIVA.md`.

## 3. Variabili d'ambiente principali
| Variabile | Ruolo | Note / Comportamento |
| :--- | :--- | :--- |
| `OLLAMA_HOST` | URL base del server Ollama | Default `http://127.0.0.1:11434` |
| `OLLAMA_EMBED_MODEL` | Modello per calcolare gli embedding | Default `nomic-embed-text` |
| `OLLAMA_ANSWER_MODEL` | Modello LLM usato con `--answer` | Allineato a `qwen3.5:9b` |
| `OLLAMA_ANSWER_THINK` | Livello di thinking in sintesi RAG | Default `off` per contenere latenza e consumo token |
| `OLLAMA_ANSWER_MAX_CHARS` | Limite massimo di caratteri per estratto inviato a Ollama | Default `800` (valore minimo applicato `100`); testato anche a `1200` |

## 4. Flusso RAG e sintesi
1. **Recupero ibrido (`run_search`):** Calcola l'embedding della query con il modello di embedding, applica i filtri richiesti (incluso `--since` su `updated_at`) e ordina i candidati combinando segnale vettoriale e keyword.
2. **Selezione e ranking delle fonti (`_rank_rag_sources`):** Filtra/ordina le fonti da inviare alla sintesi preservando gli indici originali `1`-based per mantenere coerenti le citazioni `[1]`, `[2]`, ecc., con fallback quando i punteggi keyword sono nulli o assenti.
3. **Preparazione estratti e budget contesto:** Seleziona il testo più informativo tra `answer_snippet` e `snippet` (gestendo anche testi vuoti o molto corti) e applica il tetto `OLLAMA_ANSWER_MAX_CHARS` per evitare prompt eccessivi.
4. **Generazione in streaming e controllo `num_predict`:** Invia il payload a Ollama con il livello di `think` impostato; gestisce risposte in streaming, timeout, errori URL e casi in cui il thinking esaurisce il budget `num_predict` prima di produrre testo finale.

## 5. Punti da evolvere nella nuova architettura (web e social)
* **Modello dati multipiattaforma:** Passare da una struttura centrata su record Notion a uno schema pensato per contenuti web e social (pagine/articoli, post, thread, commenti/citazioni, autore/handle, piattaforma, URL canonico, timestamp di pubblicazione vs salvataggio, tag/topic, riferimenti a media locali/remoti).
* **Ingestion e deduplica robusta:** Separare chiaramente raccolta/parsing grezzo, normalizzazione del testo e indicizzazione; gestire deduplica tramite URL normalizzato e hash del contenuto, oltre a aggiornamenti incrementali e storico delle modifiche.
* **Segmentazione (chunking) e citazioni granulari:** Gestire contenuti eterogenei (da post brevi a articoli lunghi o thread multi-messaggio) con chunking consapevole della struttura, mantenendo tracciabilità precisa verso la fonte e il segmento originale.
* **Estensione della suite di test:** Estendere i test oltre il filtraggio RAG e il mocking di `urlopen` per coprire parser/normalizzatori, deduplica, query su SQLite e casi limite su estratti multi-fonte.
