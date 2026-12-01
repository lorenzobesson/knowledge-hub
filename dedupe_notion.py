import argparse
import csv
import re
import time
from collections import defaultdict
from pathlib import Path

from notion_sync_core import (
    ensure_schema_and_title_col,
    get_database_id,
    get_notion_client,
)

GENERIC_CATEGORIES = {"", "varie / da rivedere", "varie - da rivedere"}


def norm_title(raw: str) -> str:
    txt = (raw or "").strip().lower()
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"[^\w\sàèéìòù]", " ", txt, flags=re.UNICODE)
    return re.sub(r"\s+", " ", txt).strip()


def norm_url(raw: str) -> str:
    u = (raw or "").strip().lower().rstrip("/")
    u = re.sub(r"^https?://(www\.)?", "", u)
    return u


def fetch_all_pages(notion, db_id: str, ds_ids: list[str] | None = None) -> list[dict]:
    pages: list[dict] = []
    ds_ids = ds_ids or []

    if ds_ids:
        for ds_id in ds_ids:
            has_more = True
            start_cursor = None
            while has_more:
                body: dict = {"page_size": 100}
                if start_cursor:
                    body["start_cursor"] = start_cursor
                resp = notion.request(
                    path=f"data_sources/{ds_id}/query",
                    method="POST",
                    body=body,
                )
                for p in resp.get("results", []):
                    if not p.get("archived") and not p.get("in_trash"):
                        pages.append(p)
                has_more = resp.get("has_more", False)
                start_cursor = resp.get("next_cursor")
        return pages

    norm_db_id = db_id.replace("-", "").lower()
    has_more = True
    start_cursor = None
    while has_more:
        body = {
            "page_size": 100,
            "filter": {"property": "object", "value": "page"},
        }
        if start_cursor:
            body["start_cursor"] = start_cursor
        resp = notion.search(**body)
        for p in resp.get("results", []):
            if p.get("archived") or p.get("in_trash"):
                continue
            parent = p.get("parent") or {}
            p_db = (parent.get("database_id") or "").replace("-", "").lower()
            p_ds = (parent.get("data_source_id") or "").replace("-", "").lower()
            if p_db == norm_db_id or p_ds == norm_db_id:
                pages.append(p)
        has_more = resp.get("has_more", False)
        start_cursor = resp.get("next_cursor")

    return pages


def extract_page_meta(page: dict, title_col: str) -> dict:
    props = page.get("properties", {})

    title_items = props.get(title_col, {}).get("title", [])
    title = re.sub(r"\s+", " ", "".join(x.get("plain_text", "") for x in title_items)).strip()

    url_prop = props.get("URL", {})
    url = ""
    if url_prop.get("type") == "url" and url_prop.get("url"):
        url = url_prop["url"].strip()
    elif url_prop.get("type") == "rich_text":
        url = "".join(x.get("plain_text", "") for x in url_prop.get("rich_text", [])).strip()

    cat_prop = props.get("Categoria", {})
    categoria = ""
    if cat_prop.get("type") == "select" and cat_prop.get("select"):
        categoria = (cat_prop["select"].get("name") or "").strip()

    def rt_val(name: str) -> str:
        p = props.get(name, {})
        if p.get("type") == "rich_text":
            return "".join(x.get("plain_text", "") for x in p.get("rich_text", [])).strip()
        return ""

    autore = rt_val("Autore")
    didascalia = rt_val("Didascalia Completa")

    date_prop = props.get("Data Salvataggio", {})
    data_salvataggio = ""
    if date_prop.get("type") == "date" and date_prop.get("date"):
        data_salvataggio = (date_prop["date"].get("start") or "").strip()

    score = 0
    if url:
        score += 5
    if categoria and categoria.lower() not in GENERIC_CATEGORIES:
        score += 3
    if autore:
        score += 2
    if data_salvataggio:
        score += 1
    if len(didascalia) > 40:
        score += 1

    return {
        "id": page["id"],
        "title": title,
        "t_key": norm_title(title),
        "url": url,
        "u_key": norm_url(url),
        "categoria": categoria,
        "autore": autore,
        "data": data_salvataggio,
        "score": score,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Trova e archivia record duplicati su Notion (URL o Titolo normalizzato)."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Archivia davvero i duplicati su Notion (senza flag fa solo dry-run)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("notion_duplicates_report.csv"),
        help="CSV di report duplicati",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=0.35,
        help="Pausa tra le chiamate API di archiviazione (secondi)",
    )
    args = parser.parse_args()

    notion = get_notion_client()
    db_id = get_database_id()
    title_col, ds_ids = ensure_schema_and_title_col(notion, db_id)

    raw_pages = fetch_all_pages(notion, db_id, ds_ids=ds_ids)
    items = [extract_page_meta(p, title_col) for p in raw_pages]
    print(f"[DEDUPE] Pagine attive lette da Notion: {len(items)}")

    to_archive: list[dict] = []

    by_url: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        if it["u_key"]:
            by_url[it["u_key"]].append(it)

    for u_key, group in by_url.items():
        if len(group) <= 1:
            continue
        group_sorted = sorted(
            group, key=lambda x: (-x["score"], x["data"] or "9999-99-99", x["id"])
        )
        keeper = group_sorted[0]
        for dup in group_sorted[1:]:
            to_archive.append(
                {
                    **dup,
                    "reason": f"URL duplicato ({u_key})",
                    "kept_id": keeper["id"],
                    "kept_title": keeper["title"],
                }
            )

    archived_ids = {d["id"] for d in to_archive}
    by_title: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        if it["id"] not in archived_ids and it["t_key"] and len(it["t_key"]) >= 4:
            by_title[it["t_key"]].append(it)

    for t_key, group in by_title.items():
        if len(group) <= 1:
            continue
        group_sorted = sorted(
            group, key=lambda x: (-x["score"], x["data"] or "9999-99-99", x["id"])
        )
        keeper = group_sorted[0]
        for dup in group_sorted[1:]:
            to_archive.append(
                {
                    **dup,
                    "reason": f"Titolo duplicato ({t_key})",
                    "kept_id": keeper["id"],
                    "kept_title": keeper["title"],
                }
            )

    with open(args.report, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "id",
                "title",
                "url",
                "categoria",
                "autore",
                "data",
                "score",
                "reason",
                "kept_id",
                "kept_title",
            ],
        )
        writer.writeheader()
        for row in to_archive:
            writer.writerow({k: row.get(k, "") for k in writer.fieldnames})

    print(f"[DEDUPE] Duplicati individuati: {len(to_archive)} | Report salvato in: {args.report}")

    if not args.apply:
        print(
            "[DRY-RUN] Nessuna pagina archiviata. Controlla il CSV e rilancia con --apply per procedere."
        )
        return

    archived_ok = 0
    for idx, dup in enumerate(to_archive, start=1):
        notion.pages.update(page_id=dup["id"], in_trash=True)
        archived_ok += 1
        if idx % 10 == 0 or idx == len(to_archive):
            print(f"   -> [ARCHIVIAZIONE {idx}/{len(to_archive)}] Completate: {archived_ok}")
        time.sleep(args.sleep)

    print(f"[DEDUPE FINE] Archiviate {archived_ok} pagine duplicate su Notion.")


if __name__ == "__main__":
    main()
