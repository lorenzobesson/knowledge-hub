#!/usr/bin/env python3
import argparse
import base64
import csv
import hashlib
import io
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from notion_sync_core import push_rows_to_notion

try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

OLLAMA_TAGS_URL = "http://localhost:11434/api/tags"
OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "qwen2.5vl:7b"

PROMPT_SISTEMA = (
    "Sei un estrattore strutturato per un archivio personale di cultura, libri, film, serie TV, "
    "fumetti, articoli e citazioni. Analizza l'immagine (uno screenshot o una foto/storia) e rispondi "
    "ESCLUSIVAMENTE con un oggetto JSON valido, senza markdown, senza commenti e senza testo extra.\n\n"
    "Campi richiesti:\n"
    '- "titoli": array di stringhe (0-5 elementi) con i titoli esatti di opere, libri, film, serie TV, '
    "fumetti o articoli menzionati o visibili; se non ci sono opere riconoscibili, usa [].\n"
    '- "tipo_opera": uno tra ["Libro / Saggio", "Film", "Serie TV", "Fumetto / Manga", '
    '"Articolo", "Citazione / Pensiero", "Altro"].\n'
    '- "categoria": uno tra ["Libri & Lettura", "Cinema & Serie TV", "Fumetti", '
    '"Cultura & Saggi", "Altro"].\n'
    '- "autore": stringa con autore/regista/pagina/fonte se visibile, altrimenti "".\n'
    '- "testo_rilevato": sintesi fedele del testo rilevante (max 600 caratteri), senza inventare.\n'
)


def fmt_duration(sec: float) -> str:
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h > 0 else f"{m:02d}m {s:02d}s"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def infer_file_date(path: Path) -> str:
    m = re.search(r"(20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)", path.name)
    if m:
        y, mo, d = m.group(1), m.group(2), m.group(3)
        try:
            dt = datetime(int(y), int(mo), int(d))
            if datetime(2015, 1, 1) <= dt <= datetime.now():
                return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    ts = path.stat().st_mtime
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def prepare_image_b64(img_path: Path, max_side: int = 1600) -> tuple[str, int]:
    if not HAS_PIL:
        raw = img_path.read_bytes()
        return base64.b64encode(raw).decode("ascii"), len(raw)

    with Image.open(img_path) as im:
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        elif im.mode == "L":
            im = im.convert("RGB")

        w, h = im.size
        longest = max(w, h)
        if longest > max_side and longest > 0:
            scale = max_side / float(longest)
            new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
            im = im.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        raw = buf.getvalue()
        return base64.b64encode(raw).decode("ascii"), len(raw)


def resolve_ollama_model(preferred: str) -> str:
    try:
        req = urllib.request.Request(OLLAMA_TAGS_URL, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception as e:
        raise RuntimeError(
            f"Impossibile contattare Ollama su {OLLAMA_TAGS_URL}. Avvia prima `ollama serve`. Dettaglio: {e}"
        ) from e

    if not models:
        raise RuntimeError("Nessun modello installato in Ollama.")

    if preferred in models:
        return preferred

    base_pref = preferred.split(":")[0]
    for m in models:
        if m.startswith(base_pref):
            return m

    for m in models:
        if "vl" in m.lower() or "vision" in m.lower() or "qwen" in m.lower():
            return m

    return models[0]


def parse_json_payload(raw_text: str) -> dict:
    txt = raw_text.strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt).strip()

    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    return {
        "titoli": [],
        "tipo_opera": "Altro",
        "categoria": "Altro",
        "autore": "",
        "testo_rilevato": txt[:600],
    }


def extract_from_image(model_name: str, img_path: Path, max_side: int = 1600) -> tuple[dict, dict]:
    img_b64, prep_bytes = prepare_image_b64(img_path, max_side=max_side)

    payload = {
        "model": model_name,
        "stream": False,
        "format": "json",
        "keep_alive": "15m",
        "options": {
            "temperature": 0.1,
            "num_predict": 512,
        },
        "messages": [
            {"role": "system", "content": PROMPT_SISTEMA},
            {
                "role": "user",
                "content": "Estrai i metadati richiesti da questa immagine e restituisci solo JSON.",
                "images": [img_b64],
            },
        ],
    }

    t0 = time.perf_counter()
    req = urllib.request.Request(
        OLLAMA_CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Errore HTTP {e.code} da Ollama: {err_body}") from e
    except Exception as e:
        raise RuntimeError(f"Errore chiamata Ollama per {img_path.name}: {e}") from e

    wall_sec = time.perf_counter() - t0
    content = (body.get("message") or {}).get("content", "")
    parsed = parse_json_payload(content)

    eval_cnt = body.get("eval_count") or 0
    eval_dur = body.get("eval_duration") or 0
    tok_per_sec = (eval_cnt / (eval_dur / 1e9)) if eval_cnt and eval_dur else 0.0

    return parsed, {
        "wall_sec": wall_sec,
        "prep_kb": prep_bytes / 1024.0,
        "tok_per_sec": tok_per_sec,
    }


def load_checkpoint(checkpoint_path: Path) -> tuple[dict[str, dict], dict[str, dict], list[dict]]:
    by_hash: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    all_records: list[dict] = []

    if not checkpoint_path.exists():
        return by_hash, by_name, all_records

    with open(checkpoint_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue

            h = (rec.get("sha256") or "").strip().lower()
            name = (rec.get("file") or "").strip()
            if h:
                rec["sha256"] = h
                by_hash[h] = rec
            if name:
                by_name[name] = rec
            all_records.append(rec)

    return by_hash, by_name, all_records


def save_checkpoint_atomic(checkpoint_path: Path, records: list[dict]) -> None:
    tmp_path = checkpoint_path.with_suffix(".jsonl.tmp")
    seen_keys: set[str] = set()
    ordered_to_write: list[dict] = []

    for rec in records:
        h = (rec.get("sha256") or "").strip().lower()
        name = (rec.get("file") or "").strip()
        key = h or name
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        ordered_to_write.append(rec)

    with open(tmp_path, "w", encoding="utf-8") as f:
        for rec in ordered_to_write:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    tmp_path.replace(checkpoint_path)


def build_notion_rows(records: list[dict]) -> list[dict]:
    rows = []
    seen_titles: set[str] = set()

    for rec in records:
        img_name = rec.get("file", "")
        file_date = rec.get("date") or datetime.now().strftime("%Y-%m-%d")
        parsed = rec.get("parsed") or {}

        raw_titoli = parsed.get("titoli")
        if isinstance(raw_titoli, list):
            titoli = [str(t).strip() for t in raw_titoli if str(t).strip()]
        elif isinstance(raw_titoli, str) and raw_titoli.strip():
            titoli = [raw_titoli.strip()]
        else:
            titoli = []

        if not titoli:
            titoli = [f"Screenshot: {img_name}"]

        tipo_opera = str(parsed.get("tipo_opera") or "Altro").strip()
        categoria = str(parsed.get("categoria") or "Altro").strip()
        autore = str(parsed.get("autore") or "").strip()
        testo = str(parsed.get("testo_rilevato") or "").strip()

        for titolo in titoli:
            key = re.sub(r"\s+", " ", titolo).strip().lower()
            if not key or key in seen_titles:
                continue
            seen_titles.add(key)

            cat_slug = re.sub(r"[^a-z0-9]", "", categoria.lower().split("&")[0])
            hashtag = f"#screenshot, #{cat_slug}" if cat_slug else "#screenshot"

            rows.append(
                {
                    "Titolo": titolo[:2000],
                    "Titolo Estratto": titolo[:2000],
                    "Tipo Opera": tipo_opera[:100],
                    "Categoria": categoria[:100],
                    "Stato": "Da vedere / leggere",
                    "Formato": "Screenshot",
                    "Autore": autore[:2000],
                    "Data Salvataggio": file_date[:32],
                    "URL": "",
                    "Hashtag": hashtag[:2000],
                    "Didascalia Completa": (testo or f"Screenshot: {img_name}")[:2000],
                }
            )

    return rows


def save_optional_csv(csv_path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    fieldnames = [
        "Titolo",
        "Titolo Estratto",
        "Tipo Opera",
        "Categoria",
        "Stato",
        "Formato",
        "Autore",
        "Data Salvataggio",
        "URL",
        "Hashtag",
        "Didascalia Completa",
    ]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})


def main():
    parser = argparse.ArgumentParser(
        description="Estrae metadati da screenshot via Ollama qwen2.5vl e li sincronizza su Notion."
    )
    parser.add_argument("folder", type=Path, help="Cartella contenente gli screenshot")
    parser.add_argument(
        "--model", type=str, default=DEFAULT_MODEL, help="Modello Ollama (default: qwen2.5vl:7b)"
    )
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=Path("screenshots_checkpoint.jsonl"),
        help="File checkpoint JSONL",
    )
    parser.add_argument(
        "--csv", type=Path, default=None, help="Salva anche una copia CSV locale opzionale"
    )
    parser.add_argument(
        "--max-side", type=int, default=1600, help="Lato massimo PIL in pixel (default: 1600)"
    )
    parser.add_argument("--reset", action="store_true", help="Azzera il checkpoint esistente")
    parser.add_argument("--dry-run", action="store_true", help="Estrae senza inviare su Notion")
    parser.add_argument(
        "--backfill-hashes",
        action="store_true",
        help="Aggiorna gli hash SHA-256 nel checkpoint per i file gia noti senza chiamare Ollama",
    )
    args = parser.parse_args()

    if not args.folder.exists() or not args.folder.is_dir():
        print(f"[ERRORE] Cartella non valida: {args.folder}")
        return

    if args.reset and args.checkpoint.exists():
        args.checkpoint.unlink()

    run_start = time.perf_counter()
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    files = sorted([p for p in args.folder.iterdir() if p.is_file() and p.suffix.lower() in exts])
    total = len(files)

    by_hash, by_name, all_records = load_checkpoint(args.checkpoint)

    file_hashes: dict[Path, str] = {}
    hashes_updated = 0

    for img_path in files:
        file_hash = sha256_file(img_path)
        file_hashes[img_path] = file_hash

        rec_by_hash = by_hash.get(file_hash)
        rec_by_name = by_name.get(img_path.name)

        if rec_by_hash is None and rec_by_name is not None:
            if not rec_by_name.get("sha256"):
                rec_by_name["sha256"] = file_hash
                by_hash[file_hash] = rec_by_name
                hashes_updated += 1
        elif rec_by_hash is not None:
            rec_by_hash["path"] = str(img_path)
            if not rec_by_hash.get("file"):
                rec_by_hash["file"] = img_path.name

    if hashes_updated > 0:
        merged_recs = list(all_records)
        existing_ids = {id(r) for r in merged_recs}
        for r in by_hash.values():
            if id(r) not in existing_ids:
                merged_recs.append(r)
                existing_ids.add(id(r))
        save_checkpoint_atomic(args.checkpoint, merged_recs)
        by_hash, by_name, all_records = load_checkpoint(args.checkpoint)
        print(
            f"[CHECKPOINT] Aggiornati {hashes_updated} hash SHA-256 persistenti in {args.checkpoint.name}"
        )

    print(
        f"[START] Cartella: {args.folder} | File: {total} | "
        f"In cache: {len(by_hash)} hash / {len(by_name)} nomi | PIL: {HAS_PIL}"
    )

    if args.backfill_hashes:
        print("[BACKFILL] Operazione completata senza chiamare Ollama.")
        return

    ordered_records: list[dict] = []
    new_records: list[dict] = []
    processed_durations: list[float] = []
    model_name: str | None = None

    with open(args.checkpoint, "a", encoding="utf-8") as ck_out:
        for idx, img_path in enumerate(files, start=1):
            pct = (idx / total * 100.0) if total else 100.0
            file_hash = file_hashes[img_path]

            cached_rec = by_hash.get(file_hash)
            if cached_rec is not None:
                ordered_records.append(cached_rec)
                print(f"[{idx}/{total} | {pct:5.1f}%] CACHE {img_path.name}")
                continue

            if model_name is None:
                model_name = resolve_ollama_model(args.model)
                print(f"[OLLAMA] Modello attivo: {model_name}")

            file_date = infer_file_date(img_path)
            parsed, stats = extract_from_image(model_name, img_path, max_side=args.max_side)
            processed_durations.append(stats["wall_sec"])

            avg_sec = sum(processed_durations) / len(processed_durations)
            eta_sec = (total - idx) * avg_sec

            rec = {
                "file": img_path.name,
                "path": str(img_path),
                "sha256": file_hash,
                "date": file_date,
                "parsed": parsed,
            }
            ck_out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            ck_out.flush()

            by_hash[file_hash] = rec
            by_name[img_path.name] = rec
            all_records.append(rec)
            ordered_records.append(rec)
            new_records.append(rec)

            titoli_preview = parsed.get("titoli") or []
            titoli_str = (
                ", ".join(str(t) for t in titoli_preview[:2])
                if titoli_preview
                else "(nessun titolo)"
            )
            print(
                f"[{idx}/{total} | {pct:5.1f}%] OK {img_path.name} | "
                f"{stats['wall_sec']:.1f}s ({stats['tok_per_sec']:.1f} tok/s) | "
                f"ETA {fmt_duration(eta_sec)} | {titoli_str}"
            )

    if args.csv:
        all_rows = build_notion_rows(ordered_records)
        save_optional_csv(args.csv, all_rows)
        print(f"[CSV] Salvate {len(all_rows)} righe in {args.csv}")

    elapsed = time.perf_counter() - run_start
    new_rows = build_notion_rows(new_records)
    print(
        f"[ESTRAZIONE COMPLETATA] Tempo: {fmt_duration(elapsed)} | "
        f"Nuovi file: {len(new_records)} | Record nuovi: {len(new_rows)}"
    )

    if args.dry_run:
        print("[DRY-RUN] Invio su Notion saltato.")
        return

    if not new_rows:
        print(
            "[NOTION] Nessun nuovo record da inviare (tutti gli screenshot risultano gia processati)."
        )
        return

    push_rows_to_notion(new_rows)


if __name__ == "__main__":
    main()
