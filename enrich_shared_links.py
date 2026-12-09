import argparse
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
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
)


def _fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m {sec:02d}s" if h else f"{m:02d}m {sec:02d}s"


def _yt_dlp_bin() -> str:
    venv_bin = Path(__file__).resolve().parent / ".venv" / "bin" / "yt-dlp"
    return str(venv_bin) if venv_bin.exists() else (shutil.which("yt-dlp") or "yt-dlp")


def _clean_text(val: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", val)).strip()


def extract_with_ytdlp(url: str) -> tuple[str | None, str | None, str | None]:
    clean_url = url.split("?")[0] if "instagram.com" in url else url
    yt_bin = _yt_dlp_bin()
    cmds = [
        [
            yt_bin,
            "--ignore-errors",
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            clean_url,
        ],
        [
            yt_bin,
            "--ignore-errors",
            "--cookies-from-browser",
            "chrome",
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            clean_url,
        ],
    ]
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        except Exception:
            continue
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
        if not lines:
            continue
        try:
            data = json.loads(lines[-1])
        except json.JSONDecodeError:
            continue
        uploader = (data.get("uploader") or data.get("channel") or "").strip()
        desc = (data.get("description") or "").strip()
        title = (data.get("title") or "").strip()
        first_line = next((line.strip() for line in desc.splitlines() if line.strip()), "")
        best_title = first_line or title
        if best_title.lower().startswith(("video by ", "post by ")) and first_line:
            best_title = first_line
        if uploader and best_title and uploader.lower() not in best_title.lower():
            best_title = f"{uploader} — {best_title}"
        if best_title or desc:
            return (
                best_title[:180] if best_title else None,
                uploader[:200] if uploader else None,
                desc[:1800] if desc else None,
            )
    return None, None, None


def extract_instagram_embed(url: str) -> tuple[str | None, str | None, str | None]:
    m = re.search(r"instagram\.com/(?:p|reel)/([^/?#]+)", url, flags=re.IGNORECASE)
    if not m:
        return None, None, None
    embed_url = f"https://www.instagram.com/p/{m.group(1)}/embed/captioned/"
    req = urllib.request.Request(
        embed_url, headers={"User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9,en;q=0.8"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(300_000).decode("utf-8", errors="ignore")
    except Exception:
        return None, None, None

    u_m = re.search(r'class=["\'][^"\']*UsernameText[^"\']*["\'][^>]*>(.*?)<', raw, re.I | re.S)
    author = _clean_text(re.sub(r"<[^>]+>", " ", u_m.group(1))) if u_m else None

    c_m = re.search(r'class=["\'][^"\']*Caption[^"\']*["\'][^>]*>(.*?)</div>', raw, re.I | re.S)
    caption = None
    if c_m:
        cap_raw = re.sub(
            r'<div[^>]+class=["\'][^"\']*CaptionComments[^"\']*["\'][^>]*>.*$',
            "",
            c_m.group(1),
            flags=re.I | re.S,
        )
        caption = _clean_text(re.sub(r"<[^>]+>", " ", cap_raw))
        if author and caption.startswith(author):
            caption = caption[len(author) :].strip(" :-—")

    if not caption:
        return None, author, None
    first_part = caption[:140].strip()
    title = f"{author} — {first_part}" if author else first_part
    return title[:180], (author[:200] if author else None), caption[:1800]


def extract_with_http(url: str) -> tuple[str | None, str | None]:
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9,en;q=0.8"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(250_000).decode("utf-8", errors="ignore")
    except Exception:
        return None, None

    blocked = {"instagram", "youtube", "login • instagram", "log in or sign up"}
    title: str | None = None
    for pat in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
        r"<title[^>]*>(.*?)</title>",
    ):
        m = re.search(pat, raw, re.I | re.S)
        if m:
            cand = _clean_text(m.group(1))
            if cand and not cand.startswith("http") and cand.lower() not in blocked:
                title = cand[:180]
                break

    desc: str | None = None
    for pat in (
        r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:description["\']',
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']',
    ):
        m = re.search(pat, raw, re.I | re.S)
        if m:
            cand_d = _clean_text(m.group(1))
            if cand_d and cand_d.lower() not in blocked:
                desc = cand_d[:1800]
                break
    return title, desc


def enrich_shared_links(quiet: bool = False) -> int:
    _load_project_env()
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        raise RuntimeError("NOTION_TOKEN mancante in .env")

    notion = Client(auth=token)
    res = notion.data_sources.query(
        data_source_id=DATA_SOURCE_ID,
        filter={"property": "Formato", "select": {"equals": "Link Condiviso"}},
    )
    cache = LinkEnrichCache()
    updated = 0
    skipped_cached = 0
    items = list(res.get("results", []))
    total = len(items)
    t0 = time.monotonic()
    if total:
        if not quiet:
            print(f"[enrich_shared_links] Link da valutare: {total}", flush=True)

    for idx, page in enumerate(items, start=1):
        elapsed = time.monotonic() - t0
        eta = _fmt_eta((elapsed / idx) * (total - idx))
        prefix = f"[{idx}/{total} | {(idx / total) * 100.0:5.1f}% | ETA {eta}]"
        props = page.get("properties", {})
        curr_title = "".join(
            t.get("plain_text", "") for t in props.get("Titolo", {}).get("title", [])
        ).strip()
        curr_caption = "".join(
            t.get("plain_text", "")
            for t in props.get("Didascalia Completa", {}).get("rich_text", [])
        ).strip()
        url = (props.get("URL", {}).get("url") or "").strip()

        needs_title = not curr_title or curr_title.startswith("http")
        needs_caption = not curr_caption
        if not url or (not needs_title and not needs_caption):
            continue

        cached = cache.get_entry(url)
        if cached and cached.get("status") == "ok":
            c_title = (cached.get("title") or "").strip()
            c_author = (cached.get("author") or "").strip()
            c_caption = (cached.get("caption") or "").strip()
            sync_props: dict[str, object] = {}
            if needs_title and c_title:
                sync_props["Titolo"] = {"title": [{"text": {"content": c_title}}]}
            if c_author:
                sync_props["Autore"] = {"rich_text": [{"text": {"content": c_author}}]}
            if needs_caption and c_caption:
                sync_props["Didascalia Completa"] = {
                    "rich_text": [{"text": {"content": c_caption}}]
                }
            if sync_props:
                notion.pages.update(page_id=page["id"], properties=sync_props)
                updated += 1
                print(
                    f"[enrich_shared_links] Aggiornato da cache: {c_title or curr_title}",
                    flush=True,
                )
                continue

        skip_link, skip_reason = cache.should_skip(url)
        if skip_link:
            skipped_cached += 1
            if not quiet:
                print(
                    f"[enrich_shared_links] {prefix} Cache skip ({skip_reason}): {url}", flush=True
                )
            continue

        title, author, caption = extract_with_ytdlp(url)
        if not title and not caption and "instagram.com" in url:
            title, author, caption = extract_instagram_embed(url)
        if not title or not caption:
            http_title, http_desc = extract_with_http(url)
            title = title or http_title
            caption = caption or http_desc

        update_props: dict[str, object] = {}
        if needs_title and title:
            update_props["Titolo"] = {"title": [{"text": {"content": title}}]}
        if author:
            update_props["Autore"] = {"rich_text": [{"text": {"content": author}}]}
        if needs_caption and caption:
            update_props["Didascalia Completa"] = {"rich_text": [{"text": {"content": caption}}]}

        if update_props:
            notion.pages.update(page_id=page["id"], properties=update_props)
            cache.mark_success(
                url, title=title or curr_title, author=author, caption=caption or curr_caption
            )
            updated += 1
            print(f"[enrich_shared_links] Aggiornato: {title or curr_title}", flush=True)
        else:
            cache.mark_failed(url)

    cache.save()
    if skipped_cached:
        if not quiet:
            print(f"[enrich_shared_links] Saltati via cache: {skipped_cached}", flush=True)
    if total:
        print(
            f"[enrich_shared_links] Tempo totale link: {_fmt_eta(time.monotonic() - t0)}",
            flush=True,
        )
    return updated


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Arricchisce i link condivisi su Notion.")
    parser.add_argument(
        "--quiet", action="store_true", help="Mostra solo aggiornamenti e riepilogo."
    )
    args = parser.parse_args()
    count = enrich_shared_links(quiet=args.quiet)
    print(f"[enrich_shared_links] Completato ({count} voci aggiornate).")
