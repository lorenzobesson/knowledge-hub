import html
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from notion_client import Client

from link_enrich_cache import LinkEnrichCache
from notion_sync_core import _load_project_env

DATA_SOURCE_ID = "41c77925-65c1-80c2-bd0a-000ba2d71cc1"


def _fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m {sec:02d}s" if h else f"{m:02d}m {sec:02d}s"


def _yt_dlp_bin() -> str:
    venv_bin = Path(__file__).resolve().parent / ".venv" / "bin" / "yt-dlp"
    if venv_bin.exists():
        return str(venv_bin)
    return shutil.which("yt-dlp") or "yt-dlp"


def extract_with_ytdlp(url: str) -> tuple[str | None, str | None, str | None]:
    clean_url = url.split("?")[0] if "instagram.com" in url else url
    yt_bin = _yt_dlp_bin()
    cmds = [
        [yt_bin, "--dump-single-json", "--skip-download", "--no-warnings", clean_url],
        [
            yt_bin,
            "--cookies-from-browser",
            "chrome",
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            clean_url,
        ],
    ]
    _kh_items = list(cmds)
    _kh_total = len(_kh_items)
    _kh_t0 = time.monotonic()
    if _kh_total:
        print(f"[enrich_shared_links] Link da valutare: {_kh_total}", flush=True)
    for _kh_idx, cmd in enumerate(_kh_items, start=1):
        _kh_elapsed = time.monotonic() - _kh_t0
        _kh_eta = _fmt_eta((_kh_elapsed / _kh_idx) * (_kh_total - _kh_idx))
        _kh_pct = (_kh_idx / _kh_total) * 100.0
        _kh_prefix = f"[{_kh_idx}/{_kh_total} | {_kh_pct:5.1f}% | ETA {_kh_eta}]"
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        except Exception:
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                data = json.loads(proc.stdout)
                uploader = (data.get("uploader") or data.get("channel") or "").strip()
                desc = (data.get("description") or "").strip()
                title = (data.get("title") or "").strip()

                first_line = next((line.strip() for line in desc.splitlines() if line.strip()), "")
                best_title = first_line or title
                if best_title.lower().startswith("video by ") and first_line:
                    best_title = first_line
                if uploader and best_title and uploader.lower() not in best_title.lower():
                    best_title = f"{uploader} — {best_title}"
                return (
                    best_title[:180] if best_title else None,
                    uploader[:200] if uploader else None,
                    desc[:1800] if desc else None,
                )
            except json.JSONDecodeError:
                pass
    if _kh_total:
        print(
            f"[enrich_shared_links] Tempo totale link: {_fmt_eta(time.monotonic() - _kh_t0)}",
            flush=True,
        )
    return None, None, None


def extract_with_http(url: str) -> str | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
            ),
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(200_000).decode("utf-8", errors="ignore")
    except Exception:
        return None

    for pattern in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
        r"<title[^>]*>(.*?)</title>",
    ):
        m = re.search(pattern, raw, flags=re.IGNORECASE | re.DOTALL)
        if m:
            candidate = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            if (
                candidate
                and not candidate.startswith("http")
                and candidate.lower() not in {"instagram", "youtube", "login • instagram"}
            ):
                return candidate[:180]
    return None


def enrich_shared_links() -> int:
    _load_project_env()
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        raise RuntimeError("NOTION_TOKEN mancante in .env")

    notion = Client(auth=token)
    res = notion.data_sources.query(
        data_source_id=DATA_SOURCE_ID,
        filter={
            "and": [
                {"property": "Formato", "select": {"equals": "Link Condiviso"}},
                {"property": "Titolo", "title": {"is_empty": True}},
            ]
        },
    )

    cache = LinkEnrichCache()
    updated = 0
    skipped_cached = 0
    _kh_items = list(res.get("results", []))
    _kh_total = len(_kh_items)
    _kh_t0 = time.monotonic()
    if _kh_total:
        print(f"[enrich_shared_links] Link da valutare: {_kh_total}", flush=True)
    for _kh_idx, page in enumerate(_kh_items, start=1):
        _kh_elapsed = time.monotonic() - _kh_t0
        _kh_eta = _fmt_eta((_kh_elapsed / _kh_idx) * (_kh_total - _kh_idx))
        _kh_pct = (_kh_idx / _kh_total) * 100.0
        _kh_prefix = f"[{_kh_idx}/{_kh_total} | {_kh_pct:5.1f}% | ETA {_kh_eta}]"
        props = page.get("properties", {})
        curr_title = "".join(
            t.get("plain_text", "") for t in props.get("Titolo", {}).get("title", [])
        ).strip()
        url = (props.get("URL", {}).get("url") or "").strip()

        if not url or (curr_title and not curr_title.startswith("http")):
            continue

        skip_link, skip_reason = cache.should_skip(url)
        if skip_link:
            skipped_cached += 1
            print(
                f"[enrich_shared_links] {_kh_prefix} Cache skip ({skip_reason}): {url}",
                flush=True,
            )
            continue

        title, author, caption = extract_with_ytdlp(url)
        if not title:
            title = extract_with_http(url)

        if title:
            update_props = {
                "Titolo": {"title": [{"text": {"content": title}}]},
            }
            if author:
                update_props["Autore"] = {"rich_text": [{"text": {"content": author}}]}
            if caption:
                update_props["Didascalia Completa"] = {
                    "rich_text": [{"text": {"content": caption}}]
                }

            notion.pages.update(page_id=page["id"], properties=update_props)
            cache.mark_success(url, title=title, author=author)
            updated += 1
            print(f"[enrich_shared_links] Aggiornato: {title}", flush=True)
        else:
            cache.mark_failed(url)

    cache.save()
    if skipped_cached:
        print(f"[enrich_shared_links] Saltati via cache: {skipped_cached}", flush=True)

    if _kh_total:
        print(
            f"[enrich_shared_links] Tempo totale link: {_fmt_eta(time.monotonic() - _kh_t0)}",
            flush=True,
        )
    return updated


if __name__ == "__main__":
    count = enrich_shared_links()
    print(f"[enrich_shared_links] Completato ({count} voci aggiornate).")
