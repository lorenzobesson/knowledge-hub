import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from notion_sync_core import FIELDNAMES, push_rows_to_notion
from yt_sync_cache import (
    DEFAULT_YT_CACHE_PATH,
    extract_video_id,
    load_synced_video_ids,
    save_synced_video_ids,
)

PLAYLIST_URLS = {
    "Watch Later": "https://www.youtube.com/playlist?list=WL",
    "Video piaciuti": "https://www.youtube.com/playlist?list=LL",
}


def classify_yt_video(title: str, author: str) -> str:
    text = f"{title} {author}".lower()

    if any(
        k in text
        for k in [
            "fisica",
            "physics",
            "quantist",
            "quantum",
            "relativit",
            "einstein",
            "cosmolog",
            "universo",
            "buco nero",
            "buchi neri",
            "onde gravitazionali",
            "stringhe",
            "atomo",
            "supernova",
            "marte",
            "webb",
            "euclid",
            "lagrangian",
            "link4universe",
            "astrocaff",
            "curiuss",
            "random physics",
            "luca perri",
            "amedeo balbi",
            "barbascura",
            "zoosparkle",
            "entropy for life",
            "more entropy",
            "veritasium",
            "science asylum",
            "3blue1brown",
            "math-segnale",
            "matematica",
            "eulero",
            "pi greco",
            "logica",
            "odifreddi",
            "telmo pievani",
            "evoluzione",
            "virus",
            "crispr",
            "genetico",
            "vallortigara",
            "neuroni",
            "scienza",
            "bressanini",
            "diodo",
            "semiconduttori",
            "nucleare",
            "nuclear",
            "fusione",
            "razzo",
            "kerbal",
            "velocità della luce",
            "struttura fine",
            "entropia",
            "big bang",
            "barbujani",
            "perseverance",
            "spacex",
        ]
    ):
        return "Scienza & Fisica"

    if any(
        k in text
        for k in [
            "llm",
            "chatgpt",
            "karpathy",
            "ai ",
            "ia ",
            "deepmind",
            "synthid",
            "watermarking",
            "neuralink",
            "computer quantico",
            "fermilab",
            "software",
            "coding",
            "sviluppo",
            "tech",
        ]
    ):
        return "Tech, AI & Sviluppo"

    if any(
        k in text
        for k in [
            "ricetta",
            "recipe",
            "cucina",
            "cook",
            "chef",
            "food",
            "kebab",
            "gyros",
            "curry",
            "pho",
            "ramen",
            "udon",
            "pasta",
            "spaghetti",
            "risotto",
            "paccheri",
            "rigatoni",
            "fusilli",
            "gnocchi",
            "pollo",
            "carne",
            "bistecca",
            "polpo",
            "pesce",
            "vongole",
            "scampi",
            "baccal",
            "carbonara",
            "cime di rapa",
            "pane",
            "salsa",
            "meatball",
            "polpette",
            "pulao",
            "jollof",
            "lentil soup",
            "brodo",
            "franchino",
            "braciamiancora",
            "giallozafferano",
            "max mariola",
            "stefano barbato",
            "akis petretzikis",
            "refika",
            "joshua weissman",
            "quang tran",
            "erik yang",
            "ilboccatv",
            "dieta",
            "nutrizionista",
        ]
    ):
        return "Cucina & Ricette"

    if any(
        k in text
        for k in [
            "tool",
            "pneuma",
            "ænema",
            "tesseract",
            "perfect circle",
            "judith",
            "drum cover",
            "bass cover",
            "piano cover",
            "vocal cover",
            "gastube drums",
            "meytal",
            "troy wright",
            "rudimenti",
            "roland vad",
            "roland td",
            "batteria",
            "concert",
            "live dvd",
            "berliner philharmoniker",
            "dudamel",
            "strauss",
            "bambole di pezza",
            "rappresentante di lista",
            "elisa",
            "sting",
            "eminem",
            "rhcp",
            "mamavegas",
            "official video",
            "official music video",
            "music",
            "reggaeton",
        ]
    ):
        return "Musica"

    if any(
        k in text
        for k in [
            "film",
            "cinema",
            "slim dogs",
            "slimdogs",
            "ciakclub",
            "documentari",
            "free solo",
            "oscar",
            "oppenheimer",
            "interstellar",
            "minority report",
            "armageddon",
            "netflix",
            "serie",
            "web-serie",
            "ritals",
            "svevo moltrasio",
            "fantozzi",
            "zalone",
            "rick and morty",
            "stand-up comedian",
            "montanini",
            "space movies",
        ]
    ):
        return "Cinema & Serie TV"

    if any(
        k in text
        for k in [
            "libro",
            "audiolibro",
            "letture",
            "zerocalcare",
            "fumetti",
            "dante",
            "serianni",
            "lincei",
            "inglese",
            "joenglish",
            "connected speech",
            "listening",
            "pronuncia",
            "cinese",
            "caratteri",
            "alba di tutto",
        ]
    ):
        return "Libri & Lettura"

    if any(
        k in text
        for k in [
            "barbero",
            "storia",
            "medioevo",
            "maratona 490",
            "magellano",
            "elezioni usa",
            "francesco costa",
            "focus america",
            "tlon",
            "saudino",
            "barbasophia",
            "silvia romano",
            "petrolio",
            "economy",
            "ultima generazione",
            "santoro",
            "israel",
            "palestine",
            "putin",
            "navalny",
            "cremlino",
            "fascismo",
            "imperialismo",
            "democrazia",
            "de masi",
        ]
    ):
        return "Società, Politica & Saggi"

    if any(k in text for k in ["federer", "wimbledon", "isner", "mahut", "tennis"]):
        return "Sport"

    return "Varie / Da Rivedere"


def extract_youtube_rows(
    browser_spec: str,
    cached_ids: set[str] | None = None,
) -> tuple[list[dict], int]:
    active_cache = cached_ids or set()
    seen_urls = set()
    seen_ids = set()
    rows = []
    skipped_cached = 0

    venv_yt = Path(sys.executable).parent / "yt-dlp"
    yt_bin = str(venv_yt) if venv_yt.is_file() else (shutil.which("yt-dlp") or "yt-dlp")

    for fonte_label, url in PLAYLIST_URLS.items():
        cmd = [
            yt_bin,
            "--cookies-from-browser",
            browser_spec,
            "--flat-playlist",
            "--dump-single-json",
            "--no-warnings",
            url,
        ]
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
        if res.returncode != 0 or not res.stdout.strip():
            print(f"[AVVISO] Impossibile leggere {fonte_label}: {(res.stderr or '').strip()}")
            continue

        data = json.loads(res.stdout)
        entries = data.get("entries", [])
        print(f"[OK] {fonte_label}: trovati {len(entries)} elementi")

        for item in entries:
            if not item:
                continue
            vid_id = item.get("id")
            title = re.sub(r"\s+", " ", (item.get("title") or "")).strip()
            if not vid_id or title in ("", "[Private video]", "[Deleted video]"):
                continue

            raw_url = item.get("url") or f"https://www.youtube.com/watch?v={vid_id}"
            video_url = (
                raw_url
                if raw_url.startswith("http")
                else f"https://www.youtube.com/watch?v={vid_id}"
            )
            norm_vid = extract_video_id(video_url) or str(vid_id).strip()
            if video_url in seen_urls or norm_vid in seen_ids:
                continue
            seen_urls.add(video_url)
            seen_ids.add(norm_vid)

            if norm_vid in active_cache:
                skipped_cached += 1
                continue

            uploader = re.sub(
                r"\s+", " ", (item.get("uploader") or item.get("channel") or "")
            ).strip()
            if "hbmf0bB38h0" in video_url or "P-medYaqVak" in video_url:
                uploader = uploader or "Stanford (Leonard Susskind)"

            desc = (item.get("description") or "").strip()
            today = datetime.now().strftime("%Y-%m-%d")
            categoria = classify_yt_video(title, uploader)

            tags = ["#youtube", "#watchlater" if fonte_label == "Watch Later" else "#videopiaciuti"]
            for t in re.findall(r"#\w+", title.lower()):
                if t not in tags:
                    tags.append(t)

            rows.append(
                {
                    "Titolo": title,
                    "Titolo Estratto": title,
                    "Tipo Opera": "Video YouTube",
                    "Stato Estrazione": "Estratto da YouTube",
                    "Categoria": categoria,
                    "Collezione IG": "",
                    "Origine Tag": fonte_label,
                    "Stato": "Da vedere / leggere",
                    "Formato": "Video YouTube",
                    "Autore": uploader,
                    "Data Salvataggio": today,
                    "URL": video_url,
                    "Hashtag": ", ".join(tags),
                    "Didascalia Completa": desc,
                }
            )

    return rows, skipped_cached


def main():
    parser = argparse.ArgumentParser(
        description="Estrae YouTube (WL + Liked) e invia direttamente a Notion."
    )
    parser.add_argument(
        "--browser", type=str, default="chrome", help="Specifica browser yt-dlp (default: chrome)"
    )
    parser.add_argument(
        "--csv", type=Path, default=None, help="Salva anche una copia CSV locale opzionale"
    )
    parser.add_argument(
        "--from-existing-csv",
        type=Path,
        default=None,
        help="Carica su Notion da un CSV YouTube già generato senza rilanciare yt-dlp",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=DEFAULT_YT_CACHE_PATH,
        help="Percorso cache JSON degli ID video YouTube già sincronizzati",
    )
    parser.add_argument(
        "--ignore-cache",
        action="store_true",
        help="Ignora la cache locale durante questo giro",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Non scrive su Notion, mostra solo quanti record verrebbero estratti",
    )
    args = parser.parse_args()

    cached_ids = set() if args.ignore_cache else load_synced_video_ids(args.cache)
    updated_cache = set(cached_ids)
    skipped_cached = 0

    if args.from_existing_csv:
        with open(args.from_existing_csv, encoding="utf-8-sig") as f:
            all_csv_rows = list(csv.DictReader(f))
        print(f"[INFO] Letti {len(all_csv_rows)} record da {args.from_existing_csv}")
        rows = []
        for row in all_csv_rows:
            vid = extract_video_id(str(row.get("URL") or ""))
            if vid and vid in cached_ids:
                skipped_cached += 1
                continue
            rows.append(row)
    else:
        rows, skipped_cached = extract_youtube_rows(args.browser, cached_ids=cached_ids)

    print(f"[CACHE YT] Nuovi candidati: {len(rows)} | Saltati via cache locale: {skipped_cached}")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            writer.writeheader()
            writer.writerows(rows)
        print(f"[CSV] Backup salvato in {args.csv}")

    if args.dry_run:
        print(f"[DRY-RUN] {len(rows)} video pronti per Notion.")
        return

    if not rows:
        print("[CACHE YT] Nessun nuovo video da inviare a Notion.")
        return

    push_rows_to_notion(rows)

    for row in rows:
        vid = extract_video_id(str(row.get("URL") or ""))
        if vid:
            updated_cache.add(vid)

    if updated_cache != cached_ids:
        save_synced_video_ids(updated_cache, args.cache)
        print(f"[CACHE YT] Cache aggiornata in {args.cache} ({len(updated_cache)} ID totali).")


if __name__ == "__main__":
    main()
