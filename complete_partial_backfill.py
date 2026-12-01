#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.request

from notion_client import Client

import check_backfill as cb
from notion_sync_core import _load_project_env

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b-instruct")


def _select_name(page: dict, prop_name: str) -> str:
    sel = page.get("properties", {}).get(prop_name, {}).get("select")
    return (sel or {}).get("name", "").strip()


def _title_text(page: dict) -> str:
    items = page.get("properties", {}).get("Titolo", {}).get("title", [])
    return "".join(t.get("plain_text", "") for t in items).strip()


def ask_ollama(prompt: str) -> dict | None:
    body = json.dumps(
        {
            "model": MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.15, "repeat_penalty": 1.15},
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = json.loads(r.read().decode("utf-8")).get("response", "").strip()
        return json.loads(raw)
    except Exception:
        return None


def generate_themes(title: str, category: str, explanation: str, ocr_text: str) -> list[str]:
    clean_ocr = re.sub(r"\s+", " ", ocr_text).strip()[:2500]
    prompt = (
        "Estrai da 1 a 3 tag tematici brevi in italiano (massimo 3 parole per tag, senza virgole) "
        "per classificare questo contenuto in un Knowledge Hub.\n"
        "Regole: basati solo sui dati forniti; non inventare argomenti assenti; "
        "restituisci sempre almeno 1 tag pertinente (es. cinema, registi, letteratura, tecnologia, ecc.).\n"
        'Rispondi SOLO con JSON: {"tematiche": ["tag1", "tag2"]}\n'
        f"TITOLO: {title}\n"
        f"CATEGORIA: {category}\n"
        f"SPIEGAZIONE: {explanation}\n"
        f"TESTO OCR: {clean_ocr}"
    )
    parsed = ask_ollama(prompt) or {}
    tags = [
        re.sub(r"[,]", "", str(t)).strip()[:40]
        for t in (parsed.get("tematiche") or [])
        if str(t).strip()
    ][:3]
    if not tags and category:
        tags = [category[:40]]
    return tags


def generate_light_summary(title: str, themes: list[str], ocr_text: str) -> str:
    clean_ocr = re.sub(r"\s+", " ", ocr_text).strip()[:3000]
    prompt = (
        "Scrivi una spiegazione sintetica e fedele in italiano (1-2 frasi brevi) per questo record di un Knowledge Hub.\n"
        "Regole: se il testo OCR è un elenco di titoli, film, libri o opere, indica chiaramente cosa elenca e a chi o a quale tema si riferisce; "
        "NON inventare trame, giudizi o dettagli non presenti nel testo; ignora rumore UI.\n"
        'Rispondi SOLO con JSON: {"spiegazione": "..."}\n'
        f"TITOLO: {title}\n"
        f"TEMATICHE: {', '.join(themes)}\n"
        f"TESTO OCR: {clean_ocr}"
    )
    parsed = ask_ollama(prompt) or {}
    return str(parsed.get("spiegazione") or "").strip()[:1900]


def notion_update(notion: Client, page_id: str, patch: dict) -> None:
    for att in range(4):
        try:
            notion.pages.update(page_id=page_id, properties=patch)
            return
        except Exception:
            if att == 3:
                raise
            time.sleep(1.5 * (att + 1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    _load_project_env()
    notion = Client(auth=os.environ["NOTION_TOKEN"])
    pages = cb.fetch_screenshots(notion)

    rem = [
        p
        for p in pages
        if cb._alnum_count(cb._rich_text(p, "Didascalia Completa")) >= cb.MIN_OCR_ALNUM
        and not cb._is_enriched(p)
        and not cb._is_non_informative(p)
    ]

    if args.limit is not None:
        rem = rem[: args.limit]

    total = len(rem)
    print(f"[complete_partial] Record parziali trovati: {total} (modello={MODEL})", flush=True)
    updated_themes = 0
    updated_summaries = 0

    for idx, page in enumerate(rem, start=1):
        title = _title_text(page)
        category = _select_name(page, "Categoria")
        curr_exp = cb._rich_text(page, "Spiegazione")
        curr_themes = sorted(cb._theme_names(page) - {"", cb.NON_INFO_TAG})
        ocr_text = cb._rich_text(page, "Didascalia Completa")

        if curr_exp and not curr_themes:
            tags = generate_themes(title, category, curr_exp, ocr_text)
            if tags:
                if args.dry_run:
                    print(
                        f"[{idx}/{total}] [DRY-RUN][+Tematica] {title[:45]} -> {tags}", flush=True
                    )
                else:
                    notion_update(
                        notion,
                        page["id"],
                        {"Tematica": {"multi_select": [{"name": t} for t in tags]}},
                    )
                    print(f"[{idx}/{total}] [+Tematica] {title[:45]} -> {tags}", flush=True)
                updated_themes += 1
        elif curr_themes and not curr_exp:
            summary = generate_light_summary(title, curr_themes, ocr_text)
            if summary:
                if args.dry_run:
                    print(
                        f"[{idx}/{total}] [DRY-RUN][+Spiegazione] {title[:45]} -> {summary[:80]}",
                        flush=True,
                    )
                else:
                    notion_update(
                        notion,
                        page["id"],
                        {"Spiegazione": {"rich_text": [{"text": {"content": summary}}]}},
                    )
                    print(
                        f"[{idx}/{total}] [+Spiegazione] {title[:45]} -> {summary[:80]}", flush=True
                    )
                updated_summaries += 1

    print(
        f"[complete_partial] Completato: +Tematica={updated_themes}, +Spiegazione={updated_summaries}",
        flush=True,
    )


if __name__ == "__main__":
    main()
