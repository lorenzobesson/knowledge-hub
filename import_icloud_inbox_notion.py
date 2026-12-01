#!/usr/bin/env python3
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from notion_sync_core import push_rows_to_notion

DEFAULT_INBOX = (
    Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Knowledge_hub_inbox/condivisi.txt"
)


def detect_source(url: str) -> tuple[str, str, str]:
    host = (urlparse(url).netloc or "").lower()
    if "youtube.com" in host or "youtu.be" in host:
        return "Video", "Condivisione iPhone, #youtube", "YouTube"
    if "instagram.com" in host:
        return "Reel / Post", "Condivisione iPhone, #instagram", "Instagram"
    return "Link", "Condivisione iPhone, #web", "Web"


def main() -> None:
    if not DEFAULT_INBOX.is_file():
        print(f"[INBOX] File non trovato ({DEFAULT_INBOX}) — salto.")
        return

    raw_lines = [
        line.strip()
        for line in DEFAULT_INBOX.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]

    urls = [line for line in raw_lines if line.startswith(("http://", "https://"))]
    if not urls:
        print("[INBOX] Nessun nuovo link da importare.")
        return

    today = datetime.now().strftime("%Y-%m-%d")
    rows = []
    for url in urls:
        formato, hashtag, fonte = detect_source(url)
        rows.append(
            {
                "Titolo": url[:2000],
                "Titolo Estratto": url[:2000],
                "Tipo Opera": "Altro",
                "Categoria": "Altro",
                "Stato": "Da vedere / leggere",
                "Formato": formato,
                "Autore": fonte,
                "Data Salvataggio": today,
                "URL": url[:2000],
                "Hashtag": hashtag,
                "Didascalia Completa": f"Condiviso da iPhone ({fonte}): {url}"[:2000],
            }
        )

    print(f"[INBOX] Trovati {len(rows)} link in condivisi.txt — invio a Notion...")
    push_rows_to_notion(rows)

    # Svuota il file solo dopo l'invio riuscito
    DEFAULT_INBOX.write_text("", encoding="utf-8")
    print("[INBOX] condivisi.txt svuotato dopo l'importazione.")


if __name__ == "__main__":
    main()
