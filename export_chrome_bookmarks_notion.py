import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from notion_sync_core import ALLOWED_CATEGORIES, push_rows_to_notion

DEFAULT_BOOKMARKS = Path.home() / "Library/Application Support/Google/Chrome/Default/Bookmarks"


def chrome_ts_to_iso(ts_str: str | None) -> str:
    if not ts_str:
        return datetime.now().strftime("%Y-%m-%d")
    try:
        # Microsecondi da 1601-01-01 (Windows/WebKit epoch)
        us = int(ts_str)
        if us <= 0:
            return datetime.now().strftime("%Y-%m-%d")
        unix_sec = (us / 1_000_000) - 11644473600
        dt = datetime.fromtimestamp(unix_sec, tz=UTC)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def infer_category(folder_path: str, title: str, url: str) -> str:
    hay = f"{folder_path} {title} {url}".lower()
    rules = [
        (
            "Tech, AI & Sviluppo",
            r"\b(github|python|ai|llm|ollama|notion|linux|macos|docker|sql|api|dev|code|ml|machine learning)\b",
        ),
        (
            "Scienza & Fisica",
            r"\b(fisica|physics|scienza|science|math|matematica|quantum|astro|arxiv)\b",
        ),
        (
            "Cinema & Serie TV",
            r"\b(film|movie|cinema|serie tv|tv series|letterboxd|imdb|regia|trailer)\b",
        ),
        (
            "Libri & Lettura",
            r"\b(libro|libri|book|saggio|romanzo|lettura|goodreads|editrice|edizioni)\b",
        ),
        ("Musica", r"\b(musica|music|album|canzone|band|spotify|soundcloud|concerto)\b"),
        ("Cucina & Ricette", r"\b(ricetta|ricette|cucina|food|chef|ristorante)\b"),
        (
            "Luoghi, Viaggi & Roma",
            r"\b(roma|viaggi|viaggio|travel|mappa|maps|stansted|volo|treno|hotel)\b",
        ),
        ("Sport", r"\b(sport|calcio|football|tennis|basket|f1|motogp|mondiali)\b"),
        (
            "Società, Politica & Saggi",
            r"\b(politica|società|societa|storia|economia|saggio|diritto)\b",
        ),
    ]
    for cat, pat in rules:
        if re.search(pat, hay):
            if cat in ALLOWED_CATEGORIES:
                return cat
    return "Varie / Da Rivedere"


def collect_bookmarks(node: dict, folder_stack: list[str], out: list[dict], seen_urls: set[str]):
    node_type = node.get("type")
    if node_type == "folder":
        name = (node.get("name") or "").strip()
        next_stack = folder_stack + ([name] if name else [])
        for child in node.get("children", []):
            collect_bookmarks(child, next_stack, out, seen_urls)
    elif node_type == "url":
        url = (node.get("url") or "").strip()
        if not url or not url.startswith(("http://", "https://")):
            return
        norm_u = url.rstrip("/").lower()
        if norm_u in seen_urls:
            return
        seen_urls.add(norm_u)

        title = re.sub(r"\s+", " ", (node.get("name") or "").strip()) or url
        folder_path = " / ".join(folder_stack)
        date_added = chrome_ts_to_iso(node.get("date_added"))
        categoria = infer_category(folder_path, title, url)

        domain = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
        cat_slug = re.sub(r"[^a-z0-9]", "", categoria.lower().split("&")[0])
        hashtag = f"#chrome, #{cat_slug}" if cat_slug else "#chrome"

        out.append(
            {
                "Titolo": title,
                "Titolo Estratto": title,
                "Tipo Opera": "Articolo / Risorsa Web",
                "Stato Estrazione": "Importato da Preferiti Chrome",
                "Categoria": categoria,
                "Collezione IG": "",
                "Origine Tag": "Chrome Bookmarks",
                "Stato": "Da vedere / leggere",
                "Formato": "Link / Articolo",
                "Autore": domain,
                "Data Salvataggio": date_added,
                "URL": url,
                "Hashtag": hashtag,
                "Didascalia Completa": f"Cartella Chrome: {folder_path}"
                if folder_path
                else f"Preferito Chrome: {url}",
            }
        )


def main():
    parser = argparse.ArgumentParser(
        description="Sincronizza i preferiti di Google Chrome su Notion."
    )
    parser.add_argument(
        "--bookmarks",
        type=Path,
        default=DEFAULT_BOOKMARKS,
        help="Percorso file Bookmarks di Chrome",
    )
    parser.add_argument("--dry-run", action="store_true", help="Estrae senza scrivere su Notion")
    args = parser.parse_args()

    if not args.bookmarks.exists():
        print(f"[ERRORE] File Bookmarks non trovato: {args.bookmarks}")
        return

    data = json.loads(args.bookmarks.read_text(encoding="utf-8"))
    roots = data.get("roots", {})
    rows: list[dict] = []
    seen_urls: set[str] = set()

    for root_key in ("bookmark_bar", "other", "synced"):
        root_node = roots.get(root_key)
        if isinstance(root_node, dict):
            collect_bookmarks(root_node, [], rows, seen_urls)

    print(f"[CHROME] Preferiti validi trovati: {len(rows)} da {args.bookmarks}")
    if args.dry_run:
        return

    push_rows_to_notion(rows)


if __name__ == "__main__":
    main()
