"""Collect recent items from official sources configured in config/sources.json.

Feed types
  rss   RSS/Atom feed URL.
  html  A press-release list page; links are picked with ``linkPattern`` (regex
        on the absolute URL) and optionally ``linkSelector`` (CSS selector).

Each item is fetched and its main text extracted, so later stages can verify
quotes against the real page content.

CLI (used to test a feed configuration):
  python -m agent.collect --county taipei --days 7 --show 5
  python -m agent.collect --all --days 3
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import re
import sys
from pathlib import Path
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin, urldefrag

import feedparser
import trafilatura
from bs4 import BeautifulSoup

from .common import (
    SOURCES_PATH,
    TW_TZ,
    fetch,
    find_dates,
    iso_now,
    load_json,
    log,
    normalize_text,
    response_text,
    setup_logging,
    sha256,
    source_tier,
    today_tw,
)

MAX_TEXT_CHARS = 20000
PUB_LABEL_RE = re.compile(r"(發布|發佈|公告|上稿|刊登|新聞|建檔|上架|發文|發稿)\s*(日期|時間)\s*[:：]?")
UPDATE_LABEL_RE = re.compile(r"(更新|修改|異動)\s*(日期|時間)\s*[:：]?")


@dataclass
class Item:
    county: str
    feed: str
    url: str
    title: str
    date: str | None
    text: str
    tier: str
    fetched_at: str = field(default_factory=iso_now)
    sha256: str = ""
    listing_url: str = ""  # URL as listed in the feed (before redirects)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- helpers
def _clean_url(url: str) -> str:
    return urldefrag(url.strip())[0]


def _date_from_struct(t) -> dt.date | None:
    """feedparser normalises times to UTC; convert to the Taiwan calendar date."""
    try:
        return dt.datetime.fromtimestamp(calendar.timegm(t), TW_TZ).date() if t else None
    except Exception:  # noqa: BLE001
        return None


def extract_article(html: str, url: str) -> tuple[str, str, dt.date | None]:
    """Return (title, main_text, published_date) for an article page."""
    title, text, date = "", "", None
    try:
        data = trafilatura.extract(
            html, url=url, output_format="json", with_metadata=True,
            include_comments=False, include_tables=True, favor_recall=True,
        )
        if data:
            j = json.loads(data)
            title = (j.get("title") or "").strip()
            text = (j.get("text") or "").strip()
            if j.get("date"):
                try:
                    date = dt.date.fromisoformat(j["date"][:10])
                except ValueError:
                    date = None
    except Exception as exc:  # noqa: BLE001
        log.debug("trafilatura failed for %s: %s", url, exc)
    soup = None
    if not text or len(text) < 80:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "noscript", "nav", "footer", "header"]):
            tag.decompose()
        text = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n", strip=True))
    if not title:
        soup = soup or BeautifulSoup(html, "lxml")
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
    # Prefer an explicit publication label (發布日期...) over metadata guesses; never use
    # generic labels like 活動時間 which are often future event dates.
    plain = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    labelled = _labelled_date(plain, PUB_LABEL_RE)
    if labelled:
        date = labelled
    elif date is None:
        date = _labelled_date(plain, UPDATE_LABEL_RE)
    if date is None:
        ds = [d for d in find_dates(text[:600]) if d <= today_tw()]
        date = ds[0] if ds else None
    return title, text[:MAX_TEXT_CHARS], date


def _labelled_date(plain: str, pattern: re.Pattern) -> dt.date | None:
    for m in pattern.finditer(plain):
        ds = find_dates(plain[m.end(): m.end() + 40])
        if ds and ds[0] <= today_tw() + dt.timedelta(days=1):
            return ds[0]
    return None


def _effective_tier(feed: dict, url: str, sources_cfg: dict) -> str:
    """Tier from the domain; a feed may only LOWER it (e.g. a government-run newspaper -> "B")."""
    tier = source_tier(url, sources_cfg)
    forced = feed.get("tier")
    return forced if forced in ("A", "B", "C") and forced > tier else tier


# --------------------------------------------------------------------------- listing
# Each listing entry: (url, title, date or None, snippet used for keyword pre-filtering)
def list_rss(feed: dict) -> list[tuple[str, str, dt.date | None, str]]:
    resp = fetch(feed["url"])
    resp.raise_for_status()
    parsed = feedparser.parse(resp.content)
    out = []
    for e in parsed.entries:
        link = e.get("link") or ""
        if not link:
            continue
        d = _date_from_struct(e.get("published_parsed") or e.get("updated_parsed"))
        if d is None:
            ds = find_dates(" ".join(str(e.get(k, "")) for k in ("published", "updated", "summary")))
            d = ds[0] if ds else None
        title = re.sub(r"\s+", " ", (e.get("title") or "")).strip()
        snippet = f"{title} {BeautifulSoup(e.get('summary', '') or '', 'lxml').get_text(' ', strip=True)}"
        out.append((_clean_url(urljoin(feed["url"], link)), title, d, snippet))
    return out


def list_html(feed: dict) -> list[tuple[str, str, dt.date | None, str]]:
    resp = fetch(feed["url"])
    resp.raise_for_status()
    soup = BeautifulSoup(response_text(resp), "lxml")
    pattern = re.compile(feed["linkPattern"])
    anchors = soup.select(feed["linkSelector"]) if feed.get("linkSelector") else soup.find_all("a", href=True)
    out, seen = [], set()

    def matching_links(node) -> int:
        urls = {_clean_url(urljoin(resp.url, x["href"])) for x in node.find_all("a", href=True)}
        return sum(1 for u in urls if pattern.search(u))

    for a in anchors:
        href = a.get("href")
        if not href or href.startswith(("javascript:", "mailto:", "#")):
            continue
        url = _clean_url(urljoin(resp.url, href))
        if not pattern.search(url) or url in seen:
            continue
        seen.add(url)
        anchor_text = a.get_text(" ", strip=True)
        title_attr = (a.get("title") or "").strip()
        # Card layouts wrap date + summary in the link; the clean title is then in the title attribute.
        if title_attr and (not anchor_text or (len(anchor_text) > 80 and len(title_attr) < len(anchor_text))):
            title = title_attr
        else:
            title = anchor_text or title_attr
        # Look for a date in the surrounding row / list item, ignoring dates inside the title itself
        # (titles often mention deadlines such as 116年1月30日截止). Stop before climbing into the
        # list container, otherwise a neighbouring item's date would be picked up.
        d = None
        node = a
        for _ in range(4):
            node = node.parent
            if node is None or matching_links(node) > 1:
                break
            row_text = node.get_text(" ", strip=True)
            if anchor_text:
                row_text = row_text.replace(anchor_text, " ")
            ds = find_dates(row_text)
            if ds:
                d = ds[0]
                break
        if d is None:  # "card" layouts put the date inside the link itself
            ds = [x for x in find_dates(anchor_text) if x <= today_tw()]
            d = ds[0] if ds else None
        out.append((url, title, d, title))
    return out


# --------------------------------------------------------------------------- collect
def collect_feed(county: str, feed: dict, since: dt.date, seen: set[str], sources_cfg: dict,
                 max_items: int | None = None) -> tuple[list[Item], dict]:
    """Fetch new items (published on/after ``since``) from one feed.

    Returns (items, stats). Never raises for a single broken feed; the error is
    reported in stats so one county cannot break the whole run.
    """
    stats = {"county": county, "feed": feed.get("name", feed["url"]), "url": feed["url"], "listed": 0, "new": 0, "kept": 0,
             "error": None, "oldUrls": []}
    try:
        listing = list_rss(feed) if feed["type"] == "rss" else list_html(feed)
    except Exception as exc:  # noqa: BLE001
        stats["error"] = f"list failed: {exc}"
        log.warning("[%s] %s: %s", county, stats["feed"], stats["error"])
        return [], stats
    stats["listed"] = len(listing)
    limit = max_items or feed.get("maxItems", 40)
    kws = feed.get("filterKeywords") or []
    items: list[Item] = []
    for url, title, d, snippet in (listing if kws else listing[: limit * 2]):
        if url in seen:
            continue
        if d is not None and d < since:
            continue
        if kws and not any(k in snippet for k in kws):
            continue
        stats["new"] += 1
        try:
            resp = fetch(url)
            if resp.status_code != 200:
                log.info("[%s] skip %s (HTTP %s)", county, url, resp.status_code)
                continue
            page_title, text, page_date = extract_article(response_text(resp), resp.url)
        except Exception as exc:  # noqa: BLE001
            log.info("[%s] fetch failed %s: %s", county, url, exc)
            continue
        if kws and not any(k in f"{title}\n{text}" for k in kws):
            continue
        date = d or page_date
        if date is not None and date < since:
            stats["oldUrls"].append(url)  # fetched only to learn its date; remember so we skip it next time
            continue
        if date is not None and date > today_tw() + dt.timedelta(days=1):
            date = None  # bogus future date, let validation decide later
        item = Item(
            county=county, feed=stats["feed"], url=_clean_url(resp.url),
            title=title or page_title, date=date.isoformat() if date else None,
            text=text, tier=_effective_tier(feed, resp.url, sources_cfg), listing_url=url,
        )
        item.sha256 = sha256(item.text)
        items.append(item)
        stats["kept"] += 1
        if len(items) >= limit:
            break
    return items, stats


def collect_county(county: str, since: dt.date, seen: set[str], sources_cfg: dict | None = None,
                   max_items: int | None = None) -> tuple[list[Item], list[dict]]:
    sources_cfg = sources_cfg or load_json(SOURCES_PATH, {})
    items, stats = [], []
    titles: set[str] = set()
    for feed in sources_cfg.get("feeds", {}).get(county, []):
        if feed.get("disabled"):
            continue
        got, st = collect_feed(county, feed, since, seen, sources_cfg, max_items)
        for it in got:
            key = normalize_text(it.title)
            if len(key) >= 8 and key in titles:
                continue  # same story republished under another URL / feed
            titles.add(key)
            items.append(it)
        stats.append(st)
    return items, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--county", help="county id, e.g. taipei")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--show", type=int, default=3, help="items to print per county")
    ap.add_argument("--max-items", type=int, default=8)
    ap.add_argument("--config", help="alternate sources.json (same format) for testing a feed")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    setup_logging(args.verbose)
    cfg = load_json(Path(args.config) if args.config else SOURCES_PATH, {})
    counties = list(cfg.get("feeds", {})) if args.all else [args.county]
    if not counties or counties == [None]:
        ap.error("use --county ID or --all")
    since = today_tw() - dt.timedelta(days=args.days)
    ok = True
    for c in counties:
        items, stats = collect_county(c, since, set(), cfg, args.max_items)
        for st in stats:
            print(f"[{c}] {st['feed']}: listed={st['listed']} new={st['new']} kept={st['kept']} error={st['error']}")
        dated = sum(1 for i in items if i.date)
        print(f"[{c}] items={len(items)} with_date={dated} tiers={sorted({i.tier for i in items})}")
        for it in items[: args.show]:
            print(f"   - {it.date} | {it.tier} | {it.title[:60]} | {it.url}\n     text[{len(it.text)}]: {it.text[:120].replace(chr(10), ' ')}")
        if not items:
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
