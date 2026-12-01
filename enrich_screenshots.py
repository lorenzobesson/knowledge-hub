import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from notion_client import Client

from link_enrich_cache import PendingEnrichCache
from notion_sync_core import _load_project_env

DATA_SOURCE_ID = "41c77925-65c1-80c2-bd0a-000ba2d71cc1"
INBOX_DIR = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Knowledge_hub_inbox"
PROCESSED_DIR = INBOX_DIR / "processed"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".webp", ".tiff"}
OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
PREFERRED_MODELS = ("qwen2.5:7b-instruct", "qwen3.5:9b", "qwen2.5:14b-instruct", "llama3.1:8b")

SWIFT_OCR = """
import Foundation, Vision, AppKit
guard CommandLine.arguments.count > 1,
      let img = NSImage(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1])),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { exit(1) }
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
req.recognitionLanguages = ["it-IT", "en-US"]
try VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
let lines = (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }
print(lines.joined(separator: "\\n"))
"""


def _ollama_reachable() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_ollama_running(wait_seconds: int = 12) -> bool:
    if _ollama_reachable():
        return True
    ollama_bin = shutil.which("ollama") or next(
        (p for p in ("/opt/homebrew/bin/ollama", "/usr/local/bin/ollama") if Path(p).exists()),
        None,
    )
    if not ollama_bin:
        return False
    print("[enrich_screenshots] Ollama spento: avvio 'ollama serve' in background...")
    with open("/tmp/ollama.log", "ab") as logf:
        subprocess.Popen([ollama_bin, "serve"], stdout=logf, stderr=logf, start_new_session=True)
    for _ in range(wait_seconds * 2):
        time.sleep(0.5)
        if _ollama_reachable():
            return True
    return False


def _fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m {sec:02d}s" if h else f"{m:02d}m {sec:02d}s"


def run_ocr(image_path: Path) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".swift", delete=False) as tf:
        tf.write(SWIFT_OCR)
        sw = Path(tf.name)
    try:
        p = subprocess.run(
            ["/usr/bin/swift", str(sw), str(image_path)], capture_output=True, text=True, timeout=30
        )
        return p.stdout.strip() if p.returncode == 0 else ""
    finally:
        sw.unlink(missing_ok=True)


def fallback_title(text: str, name: str) -> str:
    noise = re.compile(
        r"^(\d{1,2}[:.]\d{2}|5G|4G|LTE|Wi-Fi|\d{1,3}%|<|Indietro|Cerca|Search)$", re.I
    )
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    good = [line for line in lines if len(line) >= 4 and not noise.match(line)]
    if not good:
        return name[:180]
    return f"{good[0]} — {good[1]}"[:180] if len(good[0]) < 25 and len(good) > 1 else good[0][:180]


def pick_model() -> str | None:
    if not ensure_ollama_running():
        return None
    if os.environ.get("OLLAMA_MODEL", "").strip():
        return os.environ["OLLAMA_MODEL"].strip()
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as r:
            installed = [
                m.get("name", "")
                for m in json.loads(r.read().decode()).get("models", [])
                if m.get("name")
            ]
        for m in PREFERRED_MODELS:
            if m in installed:
                return m
        return installed[0] if installed else None
    except Exception:
        return None


def ollama_meta(ocr_text: str, model: str | None) -> dict | None:
    clean_ocr = re.sub(r"\s+", " ", (ocr_text or "")).strip()
    if not model or len(re.sub(r"[^0-9A-Za-zÀ-ÿ]", "", clean_ocr)) < 25:
        return None
    prompt = (
        "Analizza esclusivamente questo testo OCR di uno screenshot per un Knowledge Hub.\n"
        "Regole: ignora orario, batteria, icone, UI di sistema e like; NON inventare informazioni assenti dal testo e NON usare frasi generiche standard; se il testo è solo rumore UI o insufficiente, restituisci stringhe vuote.\n"
        'Rispondi SOLO con JSON: {"titolo": "...", "spiegazione": "...", "tematiche": ["..."]}\n'
        f"TESTO OCR:\n{clean_ocr[:4000]}"
    )
    body = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.15, "repeat_penalty": 1.15},
        }
    ).encode()
    try:
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as r:
            parsed = json.loads(json.loads(r.read().decode()).get("response", "").strip())
        tags = [
            re.sub(r"[,]", "", str(t)).strip()[:40]
            for t in (parsed.get("tematiche") or [])
            if str(t).strip()
        ][:3]
        return {
            "titolo": str(parsed.get("titolo") or "").strip()[:180],
            "spiegazione": str(parsed.get("spiegazione") or "").strip()[:1900],
            "tematiche": tags,
        }
    except Exception:
        return None


def query_screenshots(notion: Client, backfill: bool) -> list[dict]:
    filt = {
        "and": [
            {"property": "Formato", "select": {"equals": "Screenshot"}},
            {
                "and": [
                    {"property": "Spiegazione", "rich_text": {"is_empty": True}},
                    {"property": "Tematica", "multi_select": {"is_empty": True}},
                ]
            },
        ]
    }
    for _q_attempt in range(3):
        pages: list[dict] = []
        cursor: str | None = None
        try:
            while True:
                kw: dict = {
                    "data_source_id": DATA_SOURCE_ID,
                    "filter": filt,
                    "page_size": 100,
                }
                if cursor:
                    kw["start_cursor"] = cursor
                res = notion.data_sources.query(**kw)
                pages.extend(res.get("results", []))
                if not res.get("has_more"):
                    return pages
                cursor = res.get("next_cursor")
        except Exception as exc:
            if "start_cursor" in str(exc) and _q_attempt < 2:
                time.sleep(1.5 * (_q_attempt + 1))
                continue
            raise
    return []


def process_inbox(notion: Client, db_id: str, model: str | None) -> int:
    if not INBOX_DIR.exists():
        return 0
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in sorted(INBOX_DIR.iterdir()):
        if not f.is_file() or f.suffix.lower() not in IMAGE_EXTS:
            continue
        ocr = run_ocr(f)
        if not ocr:
            continue
        ai = ollama_meta(ocr, model)
        title = ai["titolo"] if ai and ai["titolo"] else fallback_title(ocr, f.stem)
        props = {
            "Titolo": {"title": [{"text": {"content": title}}]},
            "Formato": {"select": {"name": "Screenshot"}},
            "Stato": {"select": {"name": "Da vedere / leggere"}},
            "Data Salvataggio": {"date": {"start": datetime.now().strftime("%Y-%m-%d")}},
            "Didascalia Completa": {"rich_text": [{"text": {"content": ocr[:1900]}}]},
        }
        if ai and ai["spiegazione"]:
            props["Spiegazione"] = {"rich_text": [{"text": {"content": ai["spiegazione"]}}]}
        if ai and ai["tematiche"]:
            props["Tematica"] = {"multi_select": [{"name": t} for t in ai["tematiche"]]}
        notion.pages.create(parent={"database_id": db_id}, properties=props)
        shutil.move(str(f), str(PROCESSED_DIR / f.name))
        n += 1
        print(f"[enrich_screenshots] Creato da inbox: {title}")
    return n


def process_existing(
    notion: Client, backfill: bool, limit: int | None, dry_run: bool, model: str | None
) -> int:
    all_pages = query_screenshots(notion, backfill)
    candidates = []
    for page in all_pages:
        props = page.get("properties", {})
        curr_cap = "".join(
            t.get("plain_text", "")
            for t in props.get("Didascalia Completa", {}).get("rich_text", [])
        ).strip()
        curr_sum = "".join(
            t.get("plain_text", "") for t in props.get("Spiegazione", {}).get("rich_text", [])
        ).strip()
        curr_themes = props.get("Tematica", {}).get("multi_select") or []
        valid_ocr = len(re.sub(r"[^0-9A-Za-zÀ-ÿ]", "", curr_cap)) >= 25
        if valid_ocr and not (curr_sum and curr_themes):
            candidates.append(page)

    if limit is not None:
        candidates = candidates[:limit]

    total = len(candidates)
    if total == 0:
        return 0

    pending_cache = PendingEnrichCache()
    print(
        f"[enrich_screenshots] Record da elaborare: {total} (modello={model or 'solo-OCR'})",
        flush=True,
    )
    updated = 0
    skipped_cached = 0
    t_start = time.monotonic()

    for idx, page in enumerate(candidates, start=1):
        props = page.get("properties", {})
        curr_title = "".join(
            t.get("plain_text", "") for t in props.get("Titolo", {}).get("title", [])
        ).strip()
        curr_cap = "".join(
            t.get("plain_text", "")
            for t in props.get("Didascalia Completa", {}).get("rich_text", [])
        ).strip()

        elapsed = time.monotonic() - t_start
        avg = elapsed / idx
        eta = _fmt_eta(avg * (total - idx))
        pct = (idx / total) * 100.0
        prefix = f"[{idx}/{total} | {pct:5.1f}% | ETA {eta}]"

        if not backfill:
            skip_rec, skip_reason = pending_cache.should_skip(page["id"], curr_cap)
            if skip_rec:
                skipped_cached += 1
                print(
                    f"{prefix} Cache skip ({skip_reason}): {curr_title[:55]}",
                    flush=True,
                )
                continue

        ai = ollama_meta(curr_cap, model)

        if not ai:
            if not dry_run:
                pending_cache.mark_failed(page["id"], curr_cap)
            print(f"{prefix} Saltato (nessuna risposta Ollama): {curr_title[:55]}", flush=True)
            continue

        patch = {}
        if ai["titolo"] and (
            backfill
            or not curr_title
            or curr_title.lower().startswith(("img_", "screenshot", "http"))
        ):
            patch["Titolo"] = {"title": [{"text": {"content": ai["titolo"]}}]}
        if ai["spiegazione"]:
            patch["Spiegazione"] = {"rich_text": [{"text": {"content": ai["spiegazione"]}}]}
        if ai["tematiche"]:
            patch["Tematica"] = {"multi_select": [{"name": t} for t in ai["tematiche"]]}

        if patch:
            new_t = ai["titolo"] or curr_title
            if dry_run:
                print(
                    f"{prefix} [DRY-RUN] {curr_title[:40]!r} -> {new_t[:55]!r} | {ai['tematiche']}",
                    flush=True,
                )
            else:
                for _att in range(4):
                    try:
                        notion.pages.update(page_id=page["id"], properties=patch)
                        break
                    except Exception as _exc:
                        if _att == 3:
                            raise
                        time.sleep(1.5 * (_att + 1))
                print(f"{prefix} Aggiornato: {new_t[:70]}", flush=True)
            updated += 1
        else:
            if dry_run:
                print(
                    f"{prefix} [DRY-RUN] Marcato OCR non informativo: {curr_title[:55]}", flush=True
                )
            else:
                for _att in range(4):
                    try:
                        notion.pages.update(
                            page_id=page["id"],
                            properties={
                                "Tematica": {"multi_select": [{"name": "OCR non informativo"}]}
                            },
                        )
                        break
                    except Exception:
                        if _att == 3:
                            raise
                        time.sleep(1.5 * (_att + 1))
                print(f"{prefix} Marcato OCR non informativo: {curr_title[:55]}", flush=True)

    if not dry_run:
        pending_cache.save()
    if skipped_cached:
        print(f"[enrich_screenshots] Saltati via cache: {skipped_cached}", flush=True)

    print(
        f"[enrich_screenshots] Tempo totale elaborazione: {_fmt_eta(time.monotonic() - t_start)}",
        flush=True,
    )
    return updated


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-ollama", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    _load_project_env()
    token, db_id = (
        os.environ.get("NOTION_TOKEN", "").strip(),
        os.environ.get("NOTION_DATABASE_ID", "").strip(),
    )
    if not token or not db_id:
        raise RuntimeError("NOTION_TOKEN o NOTION_DATABASE_ID mancanti in .env")
    model = pick_model()
    if args.backfill_ollama and not model:
        raise RuntimeError(
            f"Ollama non raggiungibile su {OLLAMA_URL} o nessun modello disponibile."
        )
    notion = Client(auth=token)
    c1 = 0 if args.backfill_ollama else process_inbox(notion, db_id, model)
    c2 = process_existing(notion, args.backfill_ollama, args.limit, args.dry_run, model)
    print(f"[enrich_screenshots] Completato (nuovi={c1}, aggiornati={c2}).")


if __name__ == "__main__":
    main()
