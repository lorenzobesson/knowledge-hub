#!/usr/bin/env zsh
set -euo pipefail

PROJECT_DIR="/Users/lorenzo/dev/labs/knowledge-hub"
VENV_ACTIVATE="$PROJECT_DIR/.venv/bin/activate"
ENV_FILE="$PROJECT_DIR/.env"
REPORT_FILE="$PROJECT_DIR/notion_duplicates_report.csv"
DEFAULT_SCREENSHOT_DIR="$PROJECT_DIR/Screenshots"
LOG_DIR="$PROJECT_DIR/logs"

SCREENSHOT_DIR="$DEFAULT_SCREENSHOT_DIR"
SKIP_YT=0
SKIP_SCREENSHOTS=0
IG_EXPORT_PATH=""
CHROME_BOOKMARKS_PATH="$HOME/Library/Application Support/Google/Chrome/Default/Bookmarks"
RUN_CHROME=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-yt)
      SKIP_YT=1
      shift 1
      ;;
    --screenshots)
      SCREENSHOT_DIR="${2:-}"
      SKIP_SCREENSHOTS=0
      shift 2
      ;;
    --no-screenshots)
      SKIP_SCREENSHOTS=1
      shift 1
      ;;
    --ig)
      IG_EXPORT_PATH="${2:-}"
      shift 2
      ;;
    --chrome)
      RUN_CHROME=1
      if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
        CHROME_BOOKMARKS_PATH="$2"
        shift 2
      else
        shift 1
      fi
      ;;
    *)
      SCREENSHOT_DIR="$1"
      SKIP_SCREENSHOTS=0
      shift 1
      ;;
  esac
done

mkdir -p "$LOG_DIR" "$PROJECT_DIR/.cache"
LOCK_DIR="$PROJECT_DIR/.cache/kh_sync.lock"
LOCK_ACQUIRED=0

kh_release_lock() {
  if (( LOCK_ACQUIRED == 1 )) && [[ -d "$LOCK_DIR" ]]; then
    rm -rf -- "$LOCK_DIR" 2>/dev/null || true
    LOCK_ACQUIRED=0
  fi
}

if mkdir "$LOCK_DIR" 2>/dev/null; then
  LOCK_ACQUIRED=1
  printf "%s\n" "$$" > "$LOCK_DIR/pid"
else
  existing_pid=""
  if [[ -f "$LOCK_DIR/pid" ]]; then
    existing_pid=$(<"$LOCK_DIR/pid")
  fi
  if [[ -n "$existing_pid" ]] && kill -0 "$existing_pid" 2>/dev/null; then
    echo "[LOCK] kh-sync già in esecuzione (PID $existing_pid) — uscita per evitare sovrapposizioni."
    exit 0
  else
    rm -rf -- "$LOCK_DIR" 2>/dev/null || true
    if mkdir "$LOCK_DIR" 2>/dev/null; then
      LOCK_ACQUIRED=1
      printf "%s\n" "$$" > "$LOCK_DIR/pid"
    else
      echo "[LOCK] Impossibile acquisire il lock $LOCK_DIR — uscita."
      exit 0
    fi
  fi
fi

LOG_RETENTION_DAYS="${KH_LOG_RETENTION_DAYS:-14}"
find "$LOG_DIR" -maxdepth 1 -type f -name 'sync_*.log' -mtime "+${LOG_RETENTION_DAYS}" -delete 2>/dev/null || true

LOG_FILE="$LOG_DIR/sync_$(date +%Y%m%d_%H%M%S).log"
ln -sfn "$LOG_FILE" "$LOG_DIR/latest.log"
# Mantieni solo gli ultimi 14 log di esecuzione per evitare accumuli su disco
old_logs=()
while IFS= read -r old_log; do
  if [ -n "$old_log" ]; then
    old_logs+=("$old_log")
  fi
done <<EOF
$(ls -1t "$LOG_DIR"/sync_*.log 2>/dev/null | tail -n +15 || true)
EOF

for old_log in "${old_logs[@]}"; do
  [ -n "$old_log" ] && rm -f -- "$old_log"
done
exec > >(tee -a "$LOG_FILE") 2>&1

cd "$PROJECT_DIR"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  source "$ENV_FILE"
  set +a
fi

if [[ -f "$VENV_ACTIVATE" ]]; then
  source "$VENV_ACTIVATE"
fi

kh_notify() {
  if [ "${KH_SKIP_SYNC_NOTIFY:-0}" = "1" ]; then return 0; fi
  /usr/bin/osascript -e "display notification \"$2\" with title \"$1\"" >/dev/null 2>&1 || true
}

trap 'rc=$?; kh_print_summary || true; kh_release_lock; if [ $rc -eq 0 ]; then kh_notify "Knowledge Hub" "kh-sync completato."; else kh_notify "Knowledge Hub" "kh-sync terminato con errori (codice $rc)."; fi' EXIT

echo "=== Log: $LOG_FILE ==="
kh_notify "Knowledge Hub" "Avvio kh-sync..."

if [[ -z "${NOTION_TOKEN:-}" || -z "${NOTION_DATABASE_ID:-}" ]]; then
  echo "[ERRORE] NOTION_TOKEN o NOTION_DATABASE_ID non impostati (controlla $ENV_FILE)."
  exit 1
fi

HAS_NEW_ITEMS=0
SUMMARY_PRINTED=0
typeset -a STEP_NAMES STEP_STATUSES STEP_DURATIONS

kh_fmt_dur() {
  local secs="${1:-0}"
  if (( secs >= 60 )); then
    printf "%dm %02ds" $((secs / 60)) $((secs % 60))
  else
    printf "%ds" "$secs"
  fi
}

kh_record_step() {
  local step_name="$1"
  local step_status="$2"
  local step_dur="$3"
  STEP_NAMES+=("$step_name")
  STEP_STATUSES+=("$step_status")
  STEP_DURATIONS+=("$step_dur")
}

kh_print_summary() {
  if (( SUMMARY_PRINTED == 1 )) || (( ${#STEP_NAMES[@]} == 0 )); then
    return 0
  fi
  SUMMARY_PRINTED=1
  echo ""
  echo "=== Riepilogo esecuzione Knowledge Hub ==="
  printf "%-24s %-8s %10s\n" "MODULO" "STATO" "DURATA"
  printf "%-24s %-8s %10s\n" "------------------------" "--------" "----------"
  local i
  for (( i = 1; i <= ${#STEP_NAMES[@]}; i++ )); do
    printf "%-24s %-8s %10s\n" "${STEP_NAMES[$i]}" "${STEP_STATUSES[$i]}" "$(kh_fmt_dur "${STEP_DURATIONS[$i]}")"
  done
  echo "=========================================="
}

run_and_track() {
  local out_file
  out_file=$(mktemp)
  set +e
  "$@" 2>&1 | grep -vE '^\[[0-9]+/[0-9]+ \| .*\] CACHE ' > >(tee "$out_file")
  local rc=${pipestatus[1]:-0}
  set -e
  if grep -qE "(Creato|Aggiunto|Aggiornato|Importati [1-9]|Nuovi [1-9]|nuovi=[1-9]|aggiornati=[1-9]|[1-9][0-9]* voci aggiornate)" "$out_file"; then
    HAS_NEW_ITEMS=1
  fi
  rm -f "$out_file"
  return $rc
}

kh_run_module() {
  local label="$1"
  shift
  local t0=$SECONDS
  local rc=0
  set +e
  run_and_track "$@"
  rc=$?
  set -e
  local elapsed=$(( SECONDS - t0 ))
  if (( rc == 0 )); then
    kh_record_step "$label" "OK" "$elapsed"
  else
    kh_record_step "$label" "ERR" "$elapsed"
    return "$rc"
  fi
}

trap 'rc=$?; kh_print_summary || true; kh_release_lock; if [ $rc -eq 0 ]; then kh_notify "Knowledge Hub" "kh-sync completato."; else kh_notify "Knowledge Hub" "kh-sync terminato con errori (codice $rc)."; fi' EXIT

if (( SKIP_YT == 0 )); then
  echo "=== [1/4] Sync nuovi video YouTube ==="
  kh_run_module "YouTube" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/export_yt_notion.py"
else
  echo "=== [1/4] YouTube saltato ==="
  kh_record_step "YouTube" "SKIP" 0
fi

if [[ -n "$IG_EXPORT_PATH" ]]; then
  echo "=== [2/4] Sync export Instagram ($IG_EXPORT_PATH) ==="
  kh_run_module "Instagram" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/export_ig_notion.py" --input "$IG_EXPORT_PATH"
else
  echo "=== [2/4] Instagram saltato ==="
  kh_record_step "Instagram" "SKIP" 0
fi

if (( RUN_CHROME == 1 )); then
  echo "=== [3/4] Sync preferiti di Chrome ($CHROME_BOOKMARKS_PATH) ==="
  kh_run_module "Chrome Bookmarks" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/export_chrome_bookmarks_notion.py" --bookmarks "$CHROME_BOOKMARKS_PATH"
else
  echo "=== [3/4] Preferiti Chrome saltati ==="
  kh_record_step "Chrome Bookmarks" "SKIP" 0
fi

if (( SKIP_SCREENSHOTS == 0 )) && [[ -n "$SCREENSHOT_DIR" ]]; then
  if [[ -d "$SCREENSHOT_DIR" ]]; then
    echo "=== [4/4] Estrazione e sync nuovi screenshot ($SCREENSHOT_DIR) ==="
    kh_run_module "Screenshots Sync" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/process_screenshots_qwen25vl.py" "$SCREENSHOT_DIR"
  else
    echo "=== [4/4] Cartella screenshot non trovata ($SCREENSHOT_DIR) — saltata ==="
    kh_record_step "Screenshots Sync" "SKIP" 0
  fi
else
  echo "=== [4/4] Screenshot saltati ==="
  kh_record_step "Screenshots Sync" "SKIP" 0
fi

echo "=== [INBOX] Sync link condivisi da iPhone (iCloud) ==="
kh_run_module "iCloud Inbox" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/import_icloud_inbox_notion.py"

# Arricchisce Titolo, Autore e Didascalia dei Link Condivisi da iPhone
echo "=== [LINKS] Arricchimento link condivisi ==="
kh_run_module "Enrich Links" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/enrich_shared_links.py" --quiet

# Estrae testo OCR (Apple Vision) e arricchisce solo nuovi screenshot / record non ancora processati
echo "=== [OCR/ENRICH] Nuovi screenshot e record pendenti ==="
kh_run_module "Enrich Screenshots" "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/enrich_screenshots.py"

if [ "${HAS_NEW_ITEMS:-0}" -eq 1 ]; then
  echo "=== [SEMANTIC] Aggiornamento indice semantico locale ==="
  _sem_t0=$SECONDS
  ollama_host="${OLLAMA_HOST:-http://127.0.0.1:11434}"
  ollama_host="${ollama_host%/}"
  if ! curl -sf --connect-timeout 2 --max-time 4 "${ollama_host}/api/tags" >/dev/null 2>&1; then
    open -ga Ollama 2>/dev/null || nohup ollama serve >/tmp/ollama_kh.log 2>&1 &
    for _ in {1..15}; do
      curl -sf --connect-timeout 1 --max-time 2 "${ollama_host}/api/tags" >/dev/null 2>&1 && break
      sleep 1
    done
  fi
  if ! curl -sf --connect-timeout 2 --max-time 4 "${ollama_host}/api/tags" >/dev/null 2>&1; then
    open -ga Ollama 2>/dev/null || nohup ollama serve >/tmp/ollama_kh.log 2>&1 &
    for _ in {1..15}; do
      curl -sf --connect-timeout 1 --max-time 2 "${ollama_host}/api/tags" >/dev/null 2>&1 && break
      sleep 1
    done
  fi
  if ! curl -sf --connect-timeout 2 --max-time 4 "${ollama_host}/api/tags" >/dev/null 2>&1; then
    kh_record_step "Semantic Index" "WARN" $(( SECONDS - _sem_t0 ))
    echo "[SEMANTIC] Avviso: servizio Ollama non pronto su ${ollama_host} (avvio a freddo o spento); indice semantico rimandato."
  elif run_and_track "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/semantic_search_notion.py" index; then
    kh_record_step "Semantic Index" "OK" $(( SECONDS - _sem_t0 ))
  else
    kh_record_step "Semantic Index" "WARN" $(( SECONDS - _sem_t0 ))
    echo "[SEMANTIC] Avviso: indice semantico non aggiornato (errore durante l'indicizzazione); sincronizzazione Notion mantenuta."
  fi
else
  echo "[SEMANTIC] Saltato: nessun nuovo elemento o aggiornamento rilevato"
  kh_record_step "Semantic Index" "SKIP" 0
fi

if [ "${HAS_NEW_ITEMS:-0}" -eq 1 ]; then
  echo "=== [DEDUPE] Check duplicati su Notion (nuovi elementi rilevati) ==="
  _dedupe_t0=$SECONDS
  _dedupe_rc=0
  set +e
  "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/dedupe_notion.py" --report "$REPORT_FILE"
  _dedupe_rc=$?
  if (( _dedupe_rc == 0 )) && [[ -f "$REPORT_FILE" ]]; then
    DUP_COUNT=$(( $(wc -l < "$REPORT_FILE") - 1 ))
    if (( DUP_COUNT > 0 )); then
      echo "=== Trovati $DUP_COUNT duplicati: applico archiviazione su Notion ==="
      "$PROJECT_DIR/.venv/bin/python3" "$PROJECT_DIR/dedupe_notion.py" --report "$REPORT_FILE" --apply
      _dedupe_rc=$?
    else
      echo "=== Nessun duplicato da archiviare ==="
    fi
  fi
  set -e
  _dedupe_dur=$(( SECONDS - _dedupe_t0 ))
  if (( _dedupe_rc == 0 )); then
    kh_record_step "Dedupe Notion" "OK" "$_dedupe_dur"
  else
    kh_record_step "Dedupe Notion" "ERR" "$_dedupe_dur"
    exit "$_dedupe_rc"
  fi
else
  echo "=== [DEDUPE] Saltato: nessun nuovo elemento o aggiornamento rilevato ==="
  kh_record_step "Dedupe Notion" "SKIP" 0
fi

echo "=== Completato ==="
