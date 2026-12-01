import argparse
import csv
import json
import re
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

from notion_sync_core import ALLOWED_CATEGORIES, FIELDNAMES, push_rows_to_notion


def ts_to_iso(ts) -> str:
    if not ts:
        return datetime.now().strftime("%Y-%m-%d")
    try:
        val = int(ts)
        if val > 10**12:
            val = val // 1000
        return datetime.fromtimestamp(val).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def parse_json_file(path: Path, collection_label: str) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = []
    if isinstance(raw, list):
        entries = raw
    elif isinstance(raw, dict):
        for key in ("saved_saved_media", "impressions_history_posts_seen", "likes_media_likes"):
            if isinstance(raw.get(key), list):
                entries = raw[key]
                break
        if not entries:
            for v in raw.values():
                if isinstance(v, list):
                    entries.extend(v)

    rows = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        author = (item.get("author") or "").strip()
        url = ""
        ts = None

        smed = item.get("string_map_data") or {}
        if isinstance(smed, dict):
            for k, v in smed.items():
                if isinstance(v, dict):
                    if not url and v.get("href"):
                        url = str(v["href"]).strip()
                    if not ts and v.get("timestamp"):
                        ts = v["timestamp"]
                    if not title and v.get("value"):
                        title = str(v["value"]).strip()

        if not ts:
            ldata = item.get("string_list_data") or []
            if ldata and isinstance(ldata[0], dict):
                if not url and ldata[0].get("href"):
                    url = str(ldata[0]["href"]).strip()
                ts = ldata[0].get("timestamp")
                if not title and ldata[0].get("value"):
                    title = str(ldata[0]["value"]).strip()

        final_title = re.sub(
            r"\s+", " ", title or author or url or f"Instagram ({path.stem})"
        ).strip()
        cat = "Varie / Da Rivedere" if "Varie / Da Rivedere" in ALLOWED_CATEGORIES else ""

        rows.append(
            {
                "Titolo": final_title,
                "Titolo Estratto": final_title,
                "Tipo Opera": "Post / Reel Instagram",
                "Stato Estrazione": "Importato da Export Instagram",
                "Categoria": cat,
                "Collezione IG": collection_label,
                "Origine Tag": "Instagram",
                "Stato": "Da vedere / leggere",
                "Formato": "Instagram",
                "Autore": author,
                "Data Salvataggio": ts_to_iso(ts),
                "URL": url,
                "Hashtag": "#instagram",
                "Didascalia Completa": final_title,
            }
        )
    return rows


def parse_html_file(path: Path, collection_label: str) -> list[dict]:
    soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "html.parser")
    rows = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.startswith(("http://", "https://")):
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip() or href
        rows.append(
            {
                "Titolo": text,
                "Titolo Estratto": text,
                "Tipo Opera": "Post / Reel Instagram",
                "Stato Estrazione": "Importato da Export Instagram HTML",
                "Categoria": "Varie / Da Rivedere",
                "Collezione IG": collection_label,
                "Origine Tag": "Instagram",
                "Stato": "Da vedere / leggere",
                "Formato": "Instagram",
                "Autore": "",
                "Data Salvataggio": datetime.now().strftime("%Y-%m-%d"),
                "URL": href,
                "Hashtag": "#instagram",
                "Didascalia Completa": text,
            }
        )
    return rows


def parse_csv_file(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        out = []
        for r in reader:
            row = {col: (r.get(col) or "").strip() for col in FIELDNAMES}
            if not row.get("Titolo"):
                row["Titolo"] = row.get("Titolo Estratto") or row.get("URL") or "Senza titolo"
            out.append(row)
        return out


def main():
    parser = argparse.ArgumentParser(
        description="Sincronizza export Instagram (JSON/HTML/CSV o cartella) su Notion."
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="File JSON/HTML/CSV o cartella di export Instagram",
    )
    parser.add_argument("--dry-run", action="store_true", help="Estrae senza inviare su Notion")
    args = parser.parse_args()

    if not args.input.exists():
        print(f"[ERRORE] Percorso non trovato: {args.input}")
        return

    rows: list[dict] = []
    if args.input.is_file():
        suf = args.input.suffix.lower()
        if suf == ".csv":
            rows.extend(parse_csv_file(args.input))
        elif suf == ".json":
            rows.extend(parse_json_file(args.input, args.input.stem))
        elif suf in (".html", ".htm"):
            rows.extend(parse_html_file(args.input, args.input.stem))
    else:
        targets = ("saved_posts.json", "liked_posts.json", "saved_posts.html", "liked_posts.html")
        matched = [p for p in args.input.rglob("*") if p.is_file() and p.name.lower() in targets]
        for p in sorted(matched):
            if p.suffix.lower() == ".json":
                rows.extend(parse_json_file(p, p.stem))
            else:
                rows.extend(parse_html_file(p, p.stem))

    print(f"[IG] Record estratti: {len(rows)} da {args.input}")
    if args.dry_run:
        return

    push_rows_to_notion(rows)


if __name__ == "__main__":
    main()
