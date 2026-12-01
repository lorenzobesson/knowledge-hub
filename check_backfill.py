#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import time

from notion_client import Client

from notion_sync_core import _load_project_env

DATA_SOURCE_ID = "41c77925-65c1-80c2-bd0a-000ba2d71cc1"
MIN_OCR_ALNUM = 25
NON_INFO_TAG = "OCR non informativo"


def _rich_text(page: dict, prop_name: str) -> str:
    items = page.get("properties", {}).get(prop_name, {}).get("rich_text", [])
    return "".join(t.get("plain_text", "") for t in items).strip()


def _theme_names(page: dict) -> set[str]:
    items = page.get("properties", {}).get("Tematica", {}).get("multi_select") or []
    return {t.get("name", "") for t in items}


def _alnum_count(text: str) -> int:
    return len(re.sub(r"[^0-9A-Za-zÀ-ÿ]", "", text or ""))


def _is_non_informative(page: dict) -> bool:
    return NON_INFO_TAG in _theme_names(page)


def _is_enriched(page: dict) -> bool:
    has_exp = bool(_rich_text(page, "Spiegazione"))
    themes = _theme_names(page) - {NON_INFO_TAG, ""}
    return has_exp and bool(themes)


def fetch_screenshots(notion: Client) -> list[dict]:
    for _q_attempt in range(3):
        pages: list[dict] = []
        cursor: str | None = None
        try:
            while True:
                kw: dict = {
                    "data_source_id": DATA_SOURCE_ID,
                    "filter": {"property": "Formato", "select": {"equals": "Screenshot"}},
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


def main() -> None:
    _load_project_env()
    notion = Client(auth=os.environ["NOTION_TOKEN"])
    pages = fetch_screenshots(notion)

    total = len(pages)
    valid_ocr = sum(
        1 for p in pages if _alnum_count(_rich_text(p, "Didascalia Completa")) >= MIN_OCR_ALNUM
    )
    enriched = sum(1 for p in pages if _is_enriched(p))
    non_info = sum(1 for p in pages if _is_non_informative(p))
    pending_valid = sum(
        1
        for p in pages
        if _alnum_count(_rich_text(p, "Didascalia Completa")) >= MIN_OCR_ALNUM
        and not _is_enriched(p)
        and not _is_non_informative(p)
    )

    print(
        f"Totali: {total} | OCR >= {MIN_OCR_ALNUM} char: {valid_ocr} "
        f"| Arricchiti: {enriched} | Non informativi: {non_info} | Candidati validi rimanenti: {pending_valid}"
    )


if __name__ == "__main__":
    main()
