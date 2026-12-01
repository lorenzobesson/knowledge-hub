import os
import re
import time
from pathlib import Path

from notion_client import Client


def _load_project_env() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue

        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]

        os.environ.setdefault(key, val)


_load_project_env()

FIELDNAMES = [
    "Titolo",
    "Titolo Estratto",
    "Tipo Opera",
    "Stato Estrazione",
    "Categoria",
    "Collezione IG",
    "Origine Tag",
    "Stato",
    "Formato",
    "Autore",
    "Data Salvataggio",
    "URL",
    "Hashtag",
    "Didascalia Completa",
]

ALLOWED_CATEGORIES = [
    "Tech, AI & Sviluppo",
    "Cinema & Serie TV",
    "Società, Politica & Saggi",
    "Libri & Lettura",
    "Musica",
    "Cucina & Ricette",
    "Luoghi, Viaggi & Roma",
    "Sport",
    "Scienza & Fisica",
    "Varie / Da Rivedere",
]


def get_notion_client(token: str | None = None) -> Client:
    resolved = (token or os.getenv("NOTION_TOKEN") or "").strip()
    if not resolved or "INCOLLA_QUI" in resolved:
        raise ValueError("Imposta la variabile d'ambiente NOTION_TOKEN (o passa --token).")
    return Client(auth=resolved)


def get_database_id(db_id: str | None = None) -> str:
    resolved = (db_id or os.getenv("NOTION_DATABASE_ID") or "").strip()
    if not resolved or "INCOLLA_QUI" in resolved:
        raise ValueError("Imposta la variabile d'ambiente NOTION_DATABASE_ID (o passa --db-id).")
    return resolved


def _extract_data_source_ids(db_info: dict) -> list[str]:
    ds_list = db_info.get("data_sources") or []
    ids = []
    for ds in ds_list:
        ds_id = ds.get("id")
        if ds_id:
            ids.append(ds_id)
    return ids


def ensure_schema_and_title_col(notion: Client, db_id: str) -> tuple[str, list[str]]:
    """Verifica lo schema del database Notion, converte eventuali colonne Text e restituisce (title_col, data_source_ids)."""
    db_info = notion.databases.retrieve(database_id=db_id)
    existing_props = db_info.get("properties", {})
    ds_ids = _extract_data_source_ids(db_info)

    title_col = "Titolo"
    for prop_name, prop_meta in existing_props.items():
        if prop_meta.get("type") == "title":
            title_col = prop_name
            break

    updates = {}
    for col in ("Categoria", "Formato", "Stato", "Tipo Opera", "Origine Tag", "Stato Estrazione"):
        if col in existing_props and existing_props[col]["type"] != "select":
            updates[col] = {"select": {}}

    if "URL" in existing_props and existing_props["URL"]["type"] != "url":
        updates["URL"] = {"url": {}}

    if (
        "Data Salvataggio" in existing_props
        and existing_props["Data Salvataggio"]["type"] != "date"
    ):
        updates["Data Salvataggio"] = {"date": {}}

    if updates:
        if ds_ids:
            try:
                notion.request(
                    path=f"data_sources/{ds_ids[0]}",
                    method="PATCH",
                    body={"properties": updates},
                )
            except Exception:
                notion.databases.update(database_id=db_id, properties=updates)
        else:
            notion.databases.update(database_id=db_id, properties=updates)
        print(f"[NOTION SCHEMA] Proprietà aggiornate automaticamente: {', '.join(updates.keys())}")

    return title_col, ds_ids


def _collect_keys_from_pages(
    pages: list[dict], title_col: str, existing_titles: set[str], existing_urls: set[str]
):
    for page in pages:
        if page.get("archived") or page.get("in_trash"):
            continue
        props = page.get("properties", {})

        title_items = props.get(title_col, {}).get("title", [])
        t_text = (
            re.sub(r"\s+", " ", "".join(x.get("plain_text", "") for x in title_items))
            .strip()
            .lower()
        )
        if t_text:
            existing_titles.add(t_text)

        url_prop = props.get("URL", {})
        if url_prop.get("type") == "url" and url_prop.get("url"):
            existing_urls.add(url_prop["url"].strip().rstrip("/"))
        elif url_prop.get("type") == "rich_text":
            u_text = (
                "".join(x.get("plain_text", "") for x in url_prop.get("rich_text", []))
                .strip()
                .rstrip("/")
            )
            if u_text:
                existing_urls.add(u_text)


def fetch_existing_keys(
    notion: Client, db_id: str, title_col: str, ds_ids: list[str] | None = None
) -> tuple[set[str], set[str]]:
    """Recupera titoli e URL già presenti su Notion usando data_sources query o search fallback."""
    existing_titles: set[str] = set()
    existing_urls: set[str] = set()
    ds_ids = ds_ids or []

    if ds_ids:
        for ds_id in ds_ids:
            has_more = True
            start_cursor = None
            while has_more:
                body: dict = {"page_size": 100}
                if start_cursor:
                    body["start_cursor"] = start_cursor
                try:
                    resp = notion.request(
                        path=f"data_sources/{ds_id}/query", method="POST", body=body
                    )
                except Exception:
                    if start_cursor:
                        start_cursor = None
                        continue
                    raise
                _collect_keys_from_pages(
                    resp.get("results", []), title_col, existing_titles, existing_urls
                )
                next_cur = resp.get("next_cursor")
                has_more = bool(
                    resp.get("has_more", False) and next_cur and next_cur != start_cursor
                )
                start_cursor = next_cur if has_more else None
        return existing_titles, existing_urls

    # Fallback via Search API filtrando le pagine figlie del database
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
        matching_pages = []
        for p in resp.get("results", []):
            parent = p.get("parent") or {}
            parent_db = (parent.get("database_id") or "").replace("-", "").lower()
            parent_ds = (parent.get("data_source_id") or "").replace("-", "").lower()
            if parent_db == norm_db_id or parent_ds == norm_db_id:
                matching_pages.append(p)
        _collect_keys_from_pages(matching_pages, title_col, existing_titles, existing_urls)
        has_more = resp.get("has_more", False)
        start_cursor = resp.get("next_cursor")

    return existing_titles, existing_urls


def build_page_properties(row: dict, title_col: str) -> dict:
    def rich_text(val: str) -> dict:
        val = (val or "").strip()
        return {"rich_text": [{"text": {"content": val[:2000]}}]} if val else {"rich_text": []}

    def select_val(val: str) -> dict:
        # Notion vieta le virgole nei nomi delle opzioni Select
        val = (val or "").strip().replace(",", " -")
        return {"select": {"name": val[:100]}} if val else {"select": None}

    titolo = re.sub(
        r"\s+", " ", (row.get("Titolo") or row.get("Titolo Estratto") or "Senza titolo")
    ).strip()
    url_val = (row.get("URL") or "").strip()
    date_val = (row.get("Data Salvataggio") or "").strip()

    return {
        title_col: {"title": [{"text": {"content": titolo[:2000]}}]},
        "Titolo Estratto": rich_text(row.get("Titolo Estratto", "")),
        "Tipo Opera": select_val(row.get("Tipo Opera", "")),
        "Stato Estrazione": rich_text(row.get("Stato Estrazione", "")),
        "Categoria": select_val(row.get("Categoria", "")),
        "Collezione IG": rich_text(row.get("Collezione IG", "")),
        "Origine Tag": select_val(row.get("Origine Tag", "")),
        "Stato": select_val(row.get("Stato", "Da vedere / leggere")),
        "Formato": select_val(row.get("Formato", "")),
        "Autore": rich_text(row.get("Autore", "")),
        "Data Salvataggio": {"date": {"start": date_val}} if date_val else {"date": None},
        "URL": {"url": url_val if url_val else None},
        "Hashtag": rich_text(row.get("Hashtag", "")),
        "Didascalia Completa": rich_text(row.get("Didascalia Completa", "")),
    }


def push_rows_to_notion(rows: list[dict], db_id: str | None = None, sleep_sec: float = 0.35):
    """Invia i record su Notion evitando duplicati su titolo normalizzato o URL."""
    if not rows:
        print("[NOTION] Nessun record da inviare.")
        return

    notion = get_notion_client()
    target_db = db_id or get_database_id()
    title_col, ds_ids = ensure_schema_and_title_col(notion, target_db)
    existing_titles, existing_urls = fetch_existing_keys(
        notion, target_db, title_col, ds_ids=ds_ids
    )

    print(
        f"[NOTION] Inizio sync: {len(rows)} record candidati | Già nel DB: {len(existing_titles)} titoli, {len(existing_urls)} URL"
    )

    created = 0
    skipped = 0

    for idx, r in enumerate(rows, start=1):
        raw_title = (r.get("Titolo") or r.get("Titolo Estratto") or "").strip()
        if not raw_title:
            raw_title = (r.get("URL") or "Senza titolo").strip()

        norm_t = re.sub(r"\s+", " ", raw_title).strip().lower()
        raw_url = (r.get("URL") or "").strip()
        norm_u = raw_url.rstrip("/")

        if (norm_t and norm_t in existing_titles) or (norm_u and norm_u in existing_urls):
            skipped += 1
            continue

        props: dict = {title_col: {"title": [{"text": {"content": raw_title[:2000]}}]}}

        for col in (
            "Categoria",
            "Formato",
            "Stato",
            "Tipo Opera",
            "Origine Tag",
            "Stato Estrazione",
        ):
            val = (r.get(col) or "").strip()
            if val:
                props[col] = {"select": {"name": val[:100]}}

        for rt_col in (
            "Titolo Estratto",
            "Collezione IG",
            "Autore",
            "Hashtag",
            "Didascalia Completa",
        ):
            val = (r.get(rt_col) or "").strip()
            if val:
                props[rt_col] = {"rich_text": [{"text": {"content": val[:2000]}}]}

        if raw_url:
            props["URL"] = {"url": raw_url[:2000]}

        data_val = (r.get("Data Salvataggio") or "").strip()
        if data_val:
            props["Data Salvataggio"] = {"date": {"start": data_val[:32]}}

        notion.pages.create(parent={"database_id": target_db}, properties=props)
        created += 1
        if norm_t:
            existing_titles.add(norm_t)
        if norm_u:
            existing_urls.add(norm_u)

        if created % 25 == 0 or idx == len(rows):
            print(f"   -> [PROGRESSO {idx}/{len(rows)}] Creati: {created} | Saltati: {skipped}")

        time.sleep(sleep_sec)

    print(f"[NOTION FINE] Aggiunti {created} nuovi record | Evitati {skipped} duplicati.")
