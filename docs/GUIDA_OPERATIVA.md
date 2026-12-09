# Guida Operativa — Knowledge Hub

## 1. Architettura e componenti chiave

- **Repository & ambiente virtuale:** `/Users/lorenzo/dev/labs/knowledge-hub` con interprete in `.venv/bin/python` e lint/formattazione gestiti tramite **Ruff** (`uvx ruff check .` e `uvx ruff format --check .`) e test automatici in `tests/` (`pytest`).
- **Sincronizzazione principale:** `sync_knowledge_hub.sh` (invocato anche tramite alias `kh-sync`), con:
  - **Lock anti-sovrapposizione** su directory atomica `.cache/kh_sync.lock` (con controllo del PID attivo e rilascio garantito tramite `trap ... EXIT`).
  - **Riepilogo singolo** stampato una sola volta all'uscita tramite `trap EXIT` (senza duplicazioni).
  - **Controllo rapido di Ollama a freddo** su `${OLLAMA_HOST:-http://127.0.0.1:11434}/api/tags` (`--connect-timeout 2 --max-time 4`) prima di aggiornare l'indice semantico, così un daemon spento o in fase di caricamento marca `Semantic Index` come `WARN` senza bloccare la sincronizzazione Notion.
  - **Rotazione automatica dei log** in `logs/`: elimina i file `sync_*.log` più vecchi di `KH_LOG_RETENTION_DAYS` (default `14` giorni), mantenendo il symlink `logs/latest.log`.
- **Automazione al risveglio (`launchd`):** `LaunchAgent` `com.lorenzobesson.knowledgehub.daily` (`~/Library/LaunchAgents/com.lorenzobesson.knowledgehub.daily.plist`), con `RunAtLoad = true` e `StartInterval = 900`, che esegue `/Users/lorenzo/.local/bin/kh_daily_wake_runner.sh`. Il runner verifica lo stato giornaliero (`~/.local/state/knowledge_hub_last_run`), attende `15` secondi per la rete, controlla `api.notion.com` e lancia `sync_knowledge_hub.sh --no-yt` con `KH_SKIP_SYNC_NOTIFY=1` per evitare avvisi sui cookie di Chrome in sessione non interattiva.
- **Ricerca semantica, stato e manutenzione:** `semantic_search_notion.py` su `.cache/semantic_index.sqlite` (modalità `wal`) con `qwen2.5:7b-instruct` (e modelli locali su Ollama, es. `nomic-embed-text:latest`, `qwen2.5vl:7b`, `qwen3.5:9b`). I sottocomandi disponibili sono `status`, `maintain`, `index` (indicizzazione incrementale) e `search`. `search` supporta `--open-top` (apre l'URL del primo risultato), `--top-k`, `--alpha` (peso vettoriale in `[0.0, 1.0]`), `--topic`, `--source <sorgente>` (`LIKE` case-insensitive su `d.source` o `d.url`), `--since <YYYY-MM-DD|ISO>` (confrontato su `docs.updated_at` tramite `_parse_since_dt` normalizzando su UTC naive; in passato un errore di indice leggeva `r[-2]`/`e.dim` invece di `r[7]`/`d.updated_at`) e la sintesi RAG locale tramite `--answer` (`--answer-model`, `--think`, `--min-answer-kw`, `--max-answer-sources`), che filtra le fonti con fallback se tutti i punteggi keyword sono nulli e conserva gli indici citazione originali `[1]..[N]`.

## 2. Comandi quotidiani e diagnostica

| Scopo | Comando (in `/Users/lorenzo/dev/labs/knowledge-hub`) |
| --- | --- |
| **Stato generale (DB, log, Ollama)** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python3" semantic_search_notion.py status` |
| **Indicizzazione incrementale** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python3" semantic_search_notion.py index` |
| **Compattazione e ottimizzazione SQLite** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py maintain` |
| **Ricerca semantica** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>"` |
| **Ricerca e apertura del miglior risultato** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --open-top` |
| **Ricerca per sorgente (`d.source` o `d.url`)** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --source instagram` |
| **Ricerca semantica filtrata per data** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --since 2026-11-20` |
| **Ricerca combinata sorgente e data** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --source instagram --since 2026-11-20` |
| **Ultimi 25 righe di `latest.log`** | `tail -n 25 "/Users/lorenzo/dev/labs/knowledge-hub/logs/latest.log"` |
| **Log `launchd` (stdout / stderr)** | `tail -n 20 "/Users/lorenzo/Library/Logs/knowledge_hub_sync.log" "/Users/lorenzo/Library/Logs/knowledge_hub_sync.err.log"` |
| **Ricerca con sintesi RAG (`--answer`)** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --since 2026-12-01 --answer --answer-model qwen3.5:9b --think off` |
| **Esecuzione suite test (`pytest`)** | `PYTHONPATH=. uv run --with pytest pytest -v tests/` |
| **Verifica lint e formattazione** | `uvx ruff check . && uvx ruff format --check .` |

## 3. Procedure di test e verifica

### Test rapido del lock anti-sovrapposizione

```zsh
cd "/Users/lorenzo/dev/labs/knowledge-hub" && \
LOCK_DIR="/Users/lorenzo/dev/labs/knowledge-hub/.cache/kh_sync.lock" && \
mkdir -p "$LOCK_DIR" && \
sleep 6 &
BG_PID=$! && \
printf "%s\n" "$BG_PID" > "$LOCK_DIR/pid" && \
KH_SKIP_SYNC_NOTIFY=1 "/Users/lorenzo/dev/labs/knowledge-hub/sync_knowledge_hub.sh" --no-yt --no-screenshots ; \
RC=$? ; \
kill "$BG_PID" 2>/dev/null || true ; \
wait "$BG_PID" 2>/dev/null || true ; \
rm -rf -- "$LOCK_DIR" ; \
echo "Exit code seconda istanza: $RC"
```

### Suite di test automatici (`pytest` su RAG e `--since`)

Verifica i filtri keyword/sorgente (`--min-answer-kw`, `--max-answer-sources`, fallback a punteggio zero), le modalità `--think` (`off`..`on`), lo streaming/timeout/`URLError` di Ollama e la regressione del filtro `--since` su `docs.updated_at` (`test_run_search_since_filters_by_updated_at`):

```zsh
cd "/Users/lorenzo/dev/labs/knowledge-hub" && \
PYTHONPATH=. uv run --with pytest pytest -v tests/test_rag_filtering.py
```

### Verifica filtro temporale `--since` su `search`

```zsh
cd "/Users/lorenzo/dev/labs/knowledge-hub" && \
"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "agenti locali" --since 2099-01-01 && \
"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "agenti locali" --since 2026-11-20
```

### Verifica sintassi Zsh e stato `LaunchAgent`

```zsh
zsh -n "/Users/lorenzo/dev/labs/knowledge-hub/sync_knowledge_hub.sh" && \
zsh -n "/Users/lorenzo/.local/bin/kh_daily_wake_runner.sh" && \
launchctl list | grep "com.lorenzobesson.knowledgehub.daily"
```

## 4. Parametri configurabili tramite variabili d'ambiente

- `KH_LOG_RETENTION_DAYS`: giorni di conservazione dei file `sync_*.log` (default `14`).
- `KH_SKIP_SYNC_NOTIFY`: se impostato a `1`, sopprime le notifiche desktop interne di `sync_knowledge_hub.sh` (usato dal runner `launchd` che gestisce le proprie notifiche).
- `OLLAMA_HOST`: endpoint locale di Ollama (default `http://127.0.0.1:11434`).
- `OLLAMA_ANSWER_THINK`: modalità di ragionamento per `--answer` (`off`, `low`, `medium`, `high`, `on`; default `off`).
- `OLLAMA_MIN_ANSWER_KW`: soglia minima di score keyword per includere una fonte nella sintesi RAG (default `0.0`).
- `OLLAMA_MAX_ANSWER_SOURCES`: numero massimo di fonti inviate al modello nella sintesi RAG (default `10`).
- `OLLAMA_ANSWER_TIMEOUT`: timeout in secondi sullo stream di risposta Ollama (default `180.0`).
- `OLLAMA_ANSWER_NUM_PREDICT`: budget massimo di token (`num_predict`) per `--answer` (default: `450` con `think=off`, `2048` con `low`, `3072` con `medium`, `4096` con `high`/`on`).
- `OLLAMA_ANSWER_MAX_CHARS`: massimo caratteri per estratto in `--answer` (default `800`, minimo `100`).
