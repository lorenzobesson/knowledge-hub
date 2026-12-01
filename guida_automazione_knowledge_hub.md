# Guida Rapida — Automazione Knowledge Hub (iPhone + Mac)

Questa guida riassume il funzionamento, i trigger automatici e i comandi operativi dell'integrazione tra **iOS (Comandi Rapidi)**, **macOS (`launchd` + Python/`yt-dlp`)** e **Notion**.

---

## 1. Cosa fa l'intero processo

Il flusso collega la condivisione rapida da iPhone all'arricchimento automatico sul Mac, scrivendo direttamente nel database Notion **Knowledge Hub**:
* **`database_id`**: `41c77925-65c1-8081-864a-c0b952a3e13d`
* **`data_source_id`**: `41c77925-65c1-80c2-bd0a-000ba2d71cc1`

### Fase A — Acquisizione istantanea da iPhone (`Knowledge Hub Direct.shortcut`)
Quando condividi un link dal foglio di condivisione di iOS (Instagram, YouTube, Safari, Chrome, ecc.) selezionando **Knowledge Hub Direct**:
1. Lo shortcut estrae il **Nome** dell'elemento condiviso (se esposto dall'app sorgente, come Safari o YouTube) e l'**URL** (con fallback automatico sul testo grezzo condiviso se `Ottieni URL` non lo isola).
2. Invia una richiesta silenziosa `POST https://api.notion.com/v1/pages` (senza popup di conferma/debug).
3. Crea immediatamente la riga nel database Notion con:
   * **Titolo**: titolo della pagina/video se disponibile dall'app iOS, altrimenti l'URL condiviso.
   * **URL**: link estratto.
   * **Formato**: `Link Condiviso`
   * **Stato**: `Da vedere / leggere`
   * **Data Salvataggio**: data odierna (`YYYY-MM-DD`).

### Fase B — Sincronizzazione e arricchimento metadati sul Mac (`sync_knowledge_hub.sh` + `enrich_shared_links.py`)
Quando parte il job sul Mac:
1. Viene eseguito il flusso principale di sincronizzazione del Knowledge Hub (`sync_knowledge_hub.sh`).
2. Viene eseguito `enrich_shared_links.py`, che interroga Notion filtrando le righe con `Formato = Link Condiviso` il cui `Titolo` inizia ancora con `http` (caso tipico di reel/post Instagram che non espongono metadati al foglio di condivisione iOS).
3. Per ciascun link da completare:
   * Estrae metadati tramite **`yt-dlp`** (con fallback automatico su `--cookies-from-browser chrome` e sui meta tag HTML `og:title` / `<title>`).
   * Aggiorna la pagina su Notion popolando **Titolo**, **Autore** e **Didascalia Completa**.

---

## 2. Quando si attiva

* **Da iPhone (in tempo reale):** ogni volta che tocchi **Condividi → Knowledge Hub Direct**.
* **Sul Mac (automatico, 1 volta al giorno al risveglio o all'accensione):**
  * L'agente `launchd` (`com.lorenzobesson.knowledgehub.daily`) avvia lo script wrapper `~/.local/bin/kh_daily_wake_runner.sh` all'accensione (`RunAtLoad`) e poi lo controlla ogni **15 minuti** (`900` secondi).
  * Appena il Mac si risveglia dallo sleep o viene acceso in una nuova giornata:
    1. Controlla la data registrata in `~/.local/state/knowledge_hub_last_run`.
    2. Se la data coincide con quella odierna, esce immediatamente senza fare nulla.
    3. Se è un nuovo giorno, attende **15 secondi** per dare tempo al Wi-Fi di riconnettersi e verifica con `ping` che `api.notion.com` risponda.
    4. Esegue `sync_knowledge_hub.sh` (incluso `enrich_shared_links.py`) e salva la data odierna nello state file, bloccando ulteriori esecuzioni fino al giorno successivo.

---

## 3. Comandi per attivarlo manualmente

### Eseguire subito la sincronizzazione completa + arricchimento link condivisi
```zsh
kh-sync
```
*(Alias configurato verso `/Users/lorenzo/ml-projects/Knowledge_Hub/sync_knowledge_hub.sh`)*

### Eseguire solo l'arricchimento titoli/didascalie dei link condivisi da iPhone
```zsh
cd "/Users/lorenzo/ml-projects/Knowledge_Hub" && .venv/bin/python3 enrich_shared_links.py
```

### Forzare subito l'esecuzione del runner giornaliero (anche se oggi ha già girato)
```zsh
rm -f ~/.local/state/knowledge_hub_last_run && ~/.local/bin/kh_daily_wake_runner.sh
```

---

## 4. Comandi per verificare se tutto funziona

### 1. Controllare lo stato del servizio automatico `launchd`
```zsh
launchctl print "gui/$(id -u)/com.lorenzobesson.knowledgehub.daily" | head -n 25
```
*Cosa verificare:* il servizio deve risultare caricato (`state = waiting` o `state = running`) con `last exit code = 0`.

### 2. Verificare la data dell'ultima esecuzione giornaliera riuscita
```zsh
cat ~/.local/state/knowledge_hub_last_run
```

### 3. Leggere i log di esecuzione ed eventuali errori
```zsh
tail -n 30 ~/Library/Logs/knowledge_hub_sync.log
tail -n 30 ~/Library/Logs/knowledge_hub_sync.err.log
```

### 4. Controllare le ultime 5 pagine create o aggiornate su Notion
```zsh
cd "/Users/lorenzo/ml-projects/Knowledge_Hub"
.venv/bin/python3 - << 'EOF'
import os
from notion_client import Client
from notion_sync_core import _load_project_env

_load_project_env()
notion = Client(auth=os.environ["NOTION_TOKEN"])

res = notion.search(
    filter={"property": "object", "value": "page"},
    sort={"direction": "descending", "timestamp": "last_edited_time"},
    page_size=5,
)

for page in res.get("results", []):
    props = page.get("properties", {})
    title = "".join(t.get("plain_text", "") for t in props.get("Titolo", {}).get("title", []))
    url = props.get("URL", {}).get("url", "")
    formato = (props.get("Formato", {}).get("select") or {}).get("name", "")
    stato = (props.get("Stato", {}).get("select") or {}).get("name", "")
    print(f"- {page['created_time']} | {title} | {url} | Formato={formato} | Stato={stato}")
EOF
```

---

## 5. Mappa dei file e gestione del servizio

| Componente | Percorso sul Mac |
| :--- | :--- |
| **Script principale sync** | `/Users/lorenzo/ml-projects/Knowledge_Hub/sync_knowledge_hub.sh` |
| **Script arricchimento link iOS** | `/Users/lorenzo/ml-projects/Knowledge_Hub/enrich_shared_links.py` |
| **Wrapper giornaliero al risveglio** | `~/.local/bin/kh_daily_wake_runner.sh` |
| **File stato ultima esecuzione** | `~/.local/state/knowledge_hub_last_run` |
| **Configurazione `launchd`** | `~/Library/LaunchAgents/com.lorenzobesson.knowledgehub.daily.plist` |
| **Pacchetto `.shortcut` firmato** | `~/Library/Mobile Documents/com~apple~CloudDocs/Knowledge_hub_inbox/Knowledge Hub Direct.shortcut` |
| **Log standard** | `~/Library/Logs/knowledge_hub_sync.log` |
| **Log errori** | `~/Library/Logs/knowledge_hub_sync.err.log` |

### Disattivare o riattivare l'esecuzione automatica giornaliera
```zsh
# Disattivare il job automatico
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lorenzobesson.knowledgehub.daily.plist"

# Riattivare il job automatico
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lorenzobesson.knowledgehub.daily.plist"
```

## Backfill Ollama screenshot storici
- Completato il backfill retroattivo con `enrich_screenshots.py --backfill-ollama` sugli screenshot storici presenti su Notion con `Didascalia Completa` valorizzata, rigenerando `Titolo`, `Spiegazione` e `Tematica` tramite LLM locale (Ollama).
- `enrich_screenshots.py` avvia automaticamente `ollama serve` in background se `localhost:11434` non risponde, supporta `--dry-run` e `--limit`, e mostra il progresso `[i/N | % | ETA]`.
- **Ripresa incrementale a tranche:** `process_existing` salta automaticamente gli screenshot che hanno già sia `Spiegazione` sia `Tematica` valorizzati (oltre a quelli con meno di 25 caratteri alfanumerici OCR), permettendo di lanciare `--backfill-ollama --limit 150` più volte in modo incrementale senza rielaborare i record già completati.
- **Marcatura OCR non informativo (`Tematica`):** quando `ollama_meta` restituisce campi vuoti su un record con almeno 25 caratteri alfanumerici OCR, `enrich_screenshots.py` imposta `Tematica` su `OCR non informativo` (con retry su errori transitori). Nelle tranche successive il record viene saltato subito, e `check_backfill.py` espone anche il conteggio `Non informativi` oltre ad `Arricchiti` e `Candidati validi rimanenti`.
- **Query filtrata lato Notion e retry su `start_cursor`:** `query_screenshots` in `enrich_screenshots.py` applica direttamente un filtro API (`Spiegazione` vuota oppure `Tematica` vuota) per scaricare solo i record ancora incompleti invece dellintero database. Sia `query_screenshots` sia `fetch_screenshots` (`check_backfill.py`) intercettano eventuali errori di `start_cursor` scaduto e riavviano automaticamente la paginazione dallinizio (fino a 3 tentativi).
- **Logging automatico di `sync_knowledge_hub.sh`:** ogni esecuzione salva output e errori in `logs/sync_YYYYMMDD_HHMMSS.log` aggiornando il link simbolico `logs/latest.log`.
- Verifica post-backfill tramite `check_backfill.py` (`.venv/bin/python3 check_backfill.py`) e notifiche macOS di avvio/completamento in `~/.local/bin/kh_daily_wake_runner.sh`.

### Affidabilita arricchimento Ollama e retry Notion (enrich_screenshots.py)
- **Filtro minimo OCR (25 caratteri):** in `ollama_meta` il testo OCR viene normalizzato e conteggiato sui soli caratteri alfanumerici; sotto i 25 caratteri la chiamata a `qwen2.5:7b-instruct` viene saltata per evitare titoli generici o ripetuti su schermate prive di testo utile.
- **Controllo ripetizioni e prompt vincolato:** `ollama_meta` impone di basarsi esclusivamente sul testo OCR fornito e applica `temperature: 0.15` e `repeat_penalty: 1.15` per ridurre loop ripetitivi.
- **Retry su errori 500 di Notion:** `notion.pages.update` esegue fino a 4 tentativi con attesa progressiva (`1.5s`, `3.0s`, `4.5s`) per assorbire errori `500 Internal Server Error` transitori dell API Notion senza interrompere la tranche (`--limit`).
