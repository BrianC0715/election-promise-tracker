"""Poll short-window media feeds (marked "leads": true) and queue matching stories.

Mainstream-media RSS feeds only hold the last ~3 hours of stories, so this runs every
two hours (see .github/workflows/collect-leads.yml). Matching stories are added to
state/pending.json; the next daily run judges them like any other item. Media items are
tier B: they never change a promise by themselves and only count once an official document
confirms them (see apply.settle_confirmations).

  python -m agent.collect_leads
"""
from __future__ import annotations

import datetime as dt
import sys

from .collect import collect_feed
from .common import MAYORS_PATH, PENDING_PATH, SEEN_PATH, SOURCES_PATH, load_json, log, save_json, setup_logging, today_tw
from .match import candidates_for_county


def main() -> int:
    setup_logging()
    sources = load_json(SOURCES_PATH, {})
    mayors = {m["id"]: m for m in load_json(MAYORS_PATH)["mayors"]}
    seen_map: dict[str, str] = load_json(SEEN_PATH, {})
    pending: list[dict] = load_json(PENDING_PATH, [])
    # keyed by (county, url): one story can concern two counties
    pending_keys = {(p["item"]["county"], p["item"]["url"]) for p in pending}
    # every county is checked against the same snapshot, like the daily run, so a story picked up
    # for one county is still offered to another county whose keywords it also matches
    seen_snapshot = set(seen_map)
    seen_before = len(seen_map)
    today = today_tw()
    since = today - dt.timedelta(days=1)
    added = 0
    for cid, feeds in sources.get("feeds", {}).items():
        if cid not in mayors:
            continue
        for feed in feeds:
            if not feed.get("leads") or feed.get("disabled"):
                continue
            items, stats = collect_feed(cid, feed, since, seen_snapshot, sources, feed.get("maxItems", 10))
            for u in stats.get("oldUrls", []):
                seen_map.setdefault(u, today.isoformat())
            # keep only stories that touch one of this mayor's tracked promises
            for item, _ in candidates_for_county(items, mayors[cid]):
                if (cid, item.url) in pending_keys:
                    continue
                pending.append({"pendingSince": today.isoformat(), "item": item.to_dict(), "lead": True})
                pending_keys.add((cid, item.url))
                added += 1
            for it in items:
                seen_map.setdefault(it.url, today.isoformat())
                if it.listing_url:
                    seen_map.setdefault(it.listing_url, today.isoformat())
    if added or len(seen_map) != seen_before:
        save_json(PENDING_PATH, pending)
        save_json(SEEN_PATH, seen_map)
    log.info("media leads queued: %d (pending total %d)", added, len(pending))
    return 0


if __name__ == "__main__":
    sys.exit(main())
