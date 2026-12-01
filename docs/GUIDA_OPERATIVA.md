# Guida Operativa — Knowledge Hub

## 1. Architettura e componenti chiave

- **Repository & ambiente virtuale:** `/Users/lorenzo/dev/labs/knowledge-hub` con interprete in `.venv/bin/python` e lint/formattazione gestiti tramite **Ruff** (`ruff check .` e `ruff format --check .`).
- **Sincronizzazione principale:** `sync_knowledge_hub.sh` (invocato anche tramite alias `kh-sync`), con:
  - **Lock anti-sovrapposizione** su directory atomica `.cache/kh_sync.lock` (con controllo del PID attivo e rilascio garantito tramite `trap ... EXIT`).
  - **Riepilogo singolo** stampato una sola volta all'uscita tramite `trap EXIT` (senza duplicazioni).
  - **Controllo rapido di Ollama a freddo** su `${OLLAMA_HOST:-http://127.0.0.1:11434}/api/tags` (`--connect-timeout 2 --max-time 4`) prima di aggiornare l'indice semantico, così un daemon spento o in fase di caricamento marca `Semantic Index` come `WARN` senza bloccare la sincronizzazione Notion.
  - **Rotazione automatica dei log** in `logs/`: elimina i file `sync_*.log` più vecchi di `KH_LOG_RETENTION_DAYS` (default `14` giorni), mantenendo il symlink `logs/latest.log`.
- **Automazione al risveglio (`launchd`):** `LaunchAgent` `com.lorenzobesson.knowledgehub.daily` (`~/Library/LaunchAgents/com.lorenzobesson.knowledgehub.daily.plist`), con `RunAtLoad = true` e `StartInterval = 900`, che esegue `/Users/lorenzo/.local/bin/kh_daily_wake_runner.sh`. Il runner verifica lo stato giornaliero (`~/.local/state/knowledge_hub_last_run`), attende `15` secondi per la rete, controlla `api.notion.com` e lancia `sync_knowledge_hub.sh --no-yt` con `KH_SKIP_SYNC_NOTIFY=1` per evitare avvisi sui cookie di Chrome in sessione non interattiva.
- **Ricerca semantica, stato e manutenzione:** `semantic_search_notion.py` su `.cache/semantic_index.sqlite` (modalità `wal`) con `qwen2.5:7b-instruct` (e modelli locali su Ollama, es. `nomic-embed-text:latest`, `qwen2.5vl:7b`, `qwen3.5:9b`). Il sottocomando `search` supporta il flag `--open-top` per aprire nel browser l'URL del primo risultato, il filtro `--source <sorgente>` (che controlla in `LIKE` case-insensitive sia `d.source` sia `d.url`, così intercetta i record anche quando `source` è vuoto) e il filtro temporale `--since <YYYY-MM-DD|ISO>` confrontato su `docs.updated_at` tramite `_parse_since_dt` (normalizzando `Z` e timezone su UTC naive).

## 2. Comandi quotidiani e diagnostica

| Scopo | Comando (in `/Users/lorenzo/dev/labs/knowledge-hub`) |
| --- | --- |
| **Stato generale (DB, log, Ollama)** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py status` |
| **Compattazione e ottimizzazione SQLite** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py maintain` |
| **Ricerca semantica** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>"` |
| **Ricerca e apertura del miglior risultato** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --open-top` |
| **Ricerca per sorgente (`d.source` o `d.url`)** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --source instagram` |
| **Ricerca semantica filtrata per data** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --since 2026-11-20` |
| **Ricerca combinata sorgente e data** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/python" semantic_search_notion.py search "<query>" --source instagram --since 2026-11-20` |
| **Ultimi 25 righe di `latest.log`** | `tail -n 25 "/Users/lorenzo/dev/labs/knowledge-hub/logs/latest.log"` |
| **Log `launchd` (stdout / stderr)** | `tail -n 20 "/Users/lorenzo/Library/Logs/knowledge_hub_sync.log" "/Users/lorenzo/Library/Logs/knowledge_hub_sync.err.log"` |
| **Verifica lint e formattazione** | `"/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/ruff" check . && "/Users/lorenzo/dev/labs/knowledge-hub/.venv/bin/ruff" format --check .` |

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
