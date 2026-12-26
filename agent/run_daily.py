"""Daily run: collect -> match -> judge -> validate -> second-model review -> apply / await official confirmation -> save.

  python -m agent.run_daily                 # normal run (needs GEMINI_API_KEY for judging)
  python -m agent.run_daily --dry-run       # do everything but write nothing
  python -m agent.run_daily --no-llm        # collect + match only (no API calls)
  python -m agent.run_daily --counties taipei,tainan --days 5

Exit code is 0 even if some sources fail (reported in state/last_run.json);
it is non-zero only when the data would become invalid.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import apply as ap
from .collect import Item, collect_county
from .common import (
    AGENT_CONFIG_PATH,
    CHANGELOG_PATH,
    FEED_HEALTH_PATH,
    MAYORS_PATH,
    PENDING_PATH,
    REVIEW_LOG_PATH,
    REVIEW_QUEUE_PATH,
    RUN_LOG_PATH,
    SEEN_PATH,
    SOURCES_PATH,
    coverage_for,
    iso_now,
    load_json,
    log,
    parse_date,
    save_json,
    setup_logging,
    today_tw,
)
from .judge import judge, review
from .llm import Gemini, LLMUnavailable
from .match import candidates_for_county
from .validate import finalize, precheck
from .validate_data import validate_data

PENDING_MAX_AGE_DAYS = 14
COLLECT_WORKERS = 8
FEED_DOWN_AFTER_FAILURES = 2  # consecutive failed runs before a feed stops counting for the site's coverage notice
# Rejected status changes worth showing in the public log (state/review_log.md); fabricated quotes,
# duplicates and similar noise are only counted.
LOGGED_REJECTIONS = ("downgrade", "publication date unknown", "reviewer disagreed", "reviewer judged stage",
                     "COMPLETED needs high confidence")


def update_feed_health(health: dict, stats: list[dict], today: dt.date) -> dict:
    """Track consecutive failures per feed URL so the site never claims coverage it does not have."""
    for st in stats:
        url = st.get("url")
        if not url:
            continue
        h = health.setdefault(url, {"feed": st.get("feed"), "county": st.get("county"), "fails": 0})
        h["feed"], h["county"] = st.get("feed"), st.get("county")
        if st.get("error"):
            h["fails"] = int(h.get("fails", 0)) + 1
            h["lastFail"] = today.isoformat()
            h["lastError"] = str(st["error"])[:200]
        else:
            h["fails"] = 0
            h["lastOk"] = today.isoformat()
    return health


def down_feed_urls(health: dict) -> set[str]:
    return {u for u, h in health.items() if int(h.get("fails", 0)) >= FEED_DOWN_AFTER_FAILURES}


def rotate(counties: list[str], k: int, today: dt.date) -> list[str]:
    if not counties or k <= 0:
        return []
    start = (today.toordinal() * k) % len(counties)
    return [counties[(start + i) % len(counties)] for i in range(min(k, len(counties)))]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--no-search", action="store_true")
    p.add_argument("--counties", help="comma separated county ids")
    p.add_argument("--days", type=int, help="lookback days (default from config)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    setup_logging(args.verbose)

    cfg = load_json(AGENT_CONFIG_PATH, {})
    sources = load_json(SOURCES_PATH, {})
    data = load_json(MAYORS_PATH)
    changelog = load_json(CHANGELOG_PATH, [])
    seen_map: dict[str, str] = load_json(SEEN_PATH, {})
    pending_raw: list[dict] = load_json(PENDING_PATH, [])
    queue = load_json(REVIEW_QUEUE_PATH, {"items": []})
    feed_health: dict = load_json(FEED_HEALTH_PATH, {})

    today = today_tw()
    term_start = dt.date.fromisoformat(cfg.get("termStart", data["meta"]["termStart"]))
    since = today - dt.timedelta(days=args.days or int(cfg.get("lookbackDays", 3)))
    seen = set(seen_map)
    started = iso_now()
    mayors = {m["id"]: m for m in data["mayors"]}
    selected = [c.strip() for c in args.counties.split(",")] if args.counties else list(mayors)
    unknown = [c for c in selected if c not in mayors]
    if unknown:
        p.error(f"unknown county ids: {unknown}")

    llm = Gemini(cfg)
    use_llm = llm.enabled and not args.no_llm
    if not llm.enabled and not args.no_llm:
        log.warning("GEMINI_API_KEY not set: collecting and matching only")
    pre_term_today = today < term_start
    skip_all_judging = pre_term_today and cfg.get("preTermMode", "observe") == "skip"

    report: dict = {"startedAt": started, "since": since.isoformat(), "counties": {}, "errors": []}
    totals = defaultdict(int)
    jcfg = cfg.get("judge", {})
    max_docs, max_chars = int(jcfg.get("maxDocsPerCall", 5)), int(jcfg.get("maxCharsPerDoc", 3500))

    # ---------------------------------------------------------------- collect (concurrently, one county per worker)
    items_by_county: dict[str, list[Item]] = {c: [] for c in selected}
    with ThreadPoolExecutor(max_workers=COLLECT_WORKERS) as pool:
        futures = {c: pool.submit(collect_county, c, since, seen, sources, cfg.get("maxItemsPerFeed")) for c in selected}
        for cid, fut in futures.items():
            try:
                items, stats = fut.result()
            except Exception as exc:  # noqa: BLE001
                items, stats = [], [{"county": cid, "feed": "*", "listed": 0, "new": 0, "kept": 0, "error": str(exc)}]
            items_by_county[cid] = items
            for st in stats:
                for u in st.pop("oldUrls", []):
                    seen_map.setdefault(u, today.isoformat())
            update_feed_health(feed_health, stats, today)
            report["counties"][cid] = {"feeds": stats, "items": len(items)}
            totals["items"] += len(items)
            totals["sources"] += len(stats)
            totals["sourceErrors"] += sum(1 for s in stats if s["error"])

    # ---------------------------------------------------------------- re-queue items a previous run could not judge
    still_pending: list[dict] = []
    for d in pending_raw:
        added = parse_date(d.get("pendingSince")) or today
        if (today - added).days > PENDING_MAX_AGE_DAYS:
            continue
        cid = d["item"]["county"]
        if cid in items_by_county and all(i.url != d["item"]["url"] for i in items_by_county[cid]):
            items_by_county[cid].append(Item(**d["item"]))
            totals["pendingRetried"] += 1
        elif cid not in items_by_county:
            still_pending.append(d)
    pending_since = {d["item"]["url"]: d.get("pendingSince") for d in pending_raw}

    # ---------------------------------------------------------------- search discovery
    gs = cfg.get("groundedSearch", {})
    if use_llm and gs.get("enabled") and not args.no_search and not skip_all_judging:
        from .search import discover
        eligible = [c for c in selected if not pre_term_today or mayors[c].get("incumbent")]
        for cid in rotate(eligible, int(gs.get("countiesPerRun", 4)), today):
            found = discover(llm, mayors[cid], since, seen | {i.url for i in items_by_county[cid]}, sources)
            items_by_county[cid].extend(found)
            report["counties"][cid]["searchItems"] = len(found)
            totals["searchItems"] += len(found)

    # ---------------------------------------------------------------- match / judge / validate
    for cid in selected:
        mayor = mayors[cid]
        cands = candidates_for_county(items_by_county[cid], mayor)
        report["counties"][cid]["candidates"] = len(cands)
        totals["candidates"] += len(cands)
        if not cands or not use_llm or skip_all_judging:
            continue
        if pre_term_today and not mayor.get("incumbent"):
            continue  # previous administration still in office: nothing can count for the winner yet
        for start in range(0, len(cands), max_docs):
            chunk = cands[start:start + max_docs]
            try:
                assessments, judge_model = judge(llm, mayor, chunk, today.isoformat(), term_start.isoformat(), max_chars)
            except Exception as exc:  # noqa: BLE001  quota exhausted, malformed output, network...
                kind = "unavailable" if isinstance(exc, LLMUnavailable) else f"failed ({type(exc).__name__})"
                report["errors"].append(f"{cid}: judge {kind}: {exc}")
                for it, _ in cands[start:] if isinstance(exc, LLMUnavailable) else chunk:
                    still_pending.append({"pendingSince": pending_since.get(it.url) or today.isoformat(), "item": it.to_dict()})
                totals["pendingNew"] += len(cands[start:]) if isinstance(exc, LLMUnavailable) else len(chunk)
                if isinstance(exc, LLMUnavailable):
                    break
                continue
            for a in assessments:
                item: Item = a["_item"]
                verdict = precheck(a, mayor, item, today, term_start)
                promise = next((pp for pp in mayor["promises"] if pp["id"] == a.get("promiseId")), None)
                rev, rev_model = None, None
                if verdict.kind in ("status", "timeline"):
                    try:
                        rev, rev_model = review(llm, mayor, promise, item, a, term_start.isoformat(), max_chars, judge_model)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append(f"{cid}: review failed: {type(exc).__name__}: {exc}")
                verdict = finalize(verdict, a, rev)
                models = [m for m in (judge_model, rev_model) if m]
                log.info("[%s] %s %s -> %s (%s)", cid, a.get("promiseId"), a.get("proposedStatus"), verdict.kind,
                         "; ".join(verdict.reasons))
                if verdict.kind in ("status", "timeline"):
                    ev = ap.evidence_entry(ap.item_meta(item), a, verdict.status_effect if verdict.kind == "status" else None,
                                           verdict.pre_term, verdict.evidence_date, ["rule-checks"] + models)
                    ap.apply_change(data, changelog, cid, promise["id"], ev, today)
                    totals["applied" if verdict.kind == "status" else "timeline"] += 1
                elif verdict.kind == "confirm" and promise is not None:
                    q = ap.queue_confirmation(queue, today, cid, mayor, promise, item, a, verdict.reasons,
                                              verdict.status_effect, models, verdict.evidence_date, verdict.pre_term)
                    if q:
                        totals["awaitingOfficial"] += 1
                elif verdict.kind == "retry":
                    # the second model could not run (quota, API error): judge it again tomorrow
                    still_pending.append({"pendingSince": pending_since.get(item.url) or today.isoformat(),
                                          "item": item.to_dict()})
                    totals["retry"] += 1
                else:
                    totals["rejected"] += 1
                    if (promise is not None and a.get("proposedStatus") != promise["status"]
                            and any(r.startswith(LOGGED_REJECTIONS) for r in verdict.reasons)):
                        ap.record_decision(queue, today, ap.decision_info(cid, mayor, promise, item, a), "dropped",
                                           ap.reason_text(verdict.reasons))

    # ---------------------------------------------------------------- media reports waiting for official confirmation
    settled = ap.settle_confirmations(queue, data, today, int(cfg.get("officialConfirmationDays", ap.CONFIRM_WAIT_DAYS)))

    # ---------------------------------------------------------------- AI health (one tiny call only if nothing else ran)
    llm_health: dict | None = None
    if use_llm:
        if llm.last_ok_model is None:  # generate() skips models already marked unavailable
            try:
                llm.generate("judge", "請只回覆兩個字：正常", temperature=0.0)
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"llm health check failed: {exc}")
        llm_health = {"ok": llm.last_ok_model is not None, "model": llm.last_ok_model,
                      "exhaustedModels": sorted(llm.exhausted)}

    # ---------------------------------------------------------------- bookkeeping
    for items in items_by_county.values():
        for it in items:
            seen_map.setdefault(it.url, today.isoformat())
            if it.listing_url:
                seen_map.setdefault(it.listing_url, today.isoformat())
    keep_after = today - dt.timedelta(days=int(cfg.get("seenRetentionDays", 90)))
    seen_map = {u: d for u, d in seen_map.items() if (parse_date(d) or today) >= keep_after}
    dedup: dict[tuple[str, str], dict] = {}
    for d in still_pending:
        dedup.setdefault((d["item"]["county"], d["item"]["url"]), d)
    still_pending = list(dedup.values())

    finished = iso_now()
    summary = {
        "date": today.isoformat(), "finishedAt": finished, "sourcesChecked": totals["sources"],
        "sourceErrors": totals["sourceErrors"], "itemsRead": totals["items"] + totals["searchItems"],
        "candidates": totals["candidates"], "statusChanges": totals["applied"], "timelineEntries": totals["timeline"],
        "awaitingOfficial": totals["awaitingOfficial"], "officialConfirmed": settled["confirmed"],
        "notConfirmedDropped": settled["dropped"], "rejected": totals["rejected"], "pendingForRetry": len(still_pending),
        "llm": llm.stats() if use_llm else None, "llmEnabled": use_llm, "llmHealth": llm_health, "preTerm": pre_term_today,
    }
    changed = bool(totals["applied"] or totals["timeline"])
    configured = {f["url"] for fs in sources.get("feeds", {}).values() for f in fs}
    feed_health = {u: h for u, h in feed_health.items() if u in configured}
    down = down_feed_urls(feed_health)
    for m in data["mayors"]:  # keep the site's coverage notice in sync with config + feeds that keep failing
        m["coverage"] = coverage_for(m["id"], sources, down)
    summary["feedsDown"] = sorted(f"{h.get('county')}:{h.get('feed')}" for u, h in feed_health.items() if u in down)
    data["meta"]["lastRun"] = finished
    data["meta"]["lastRunSummary"] = summary
    data["meta"]["awaitingOfficial"] = len(queue.get("items", []))  # media reports still waiting (site panel)
    if changed:
        data["meta"]["lastUpdated"] = finished

    errors = validate_data(data)
    if errors:
        log.error("data invalid after run, nothing written: %s", errors[:5])
        return 2

    report.update({"finishedAt": finished, "summary": summary})
    if args.dry_run:
        log.info("dry run, not writing. summary=%s", summary)
        return 0
    save_json(MAYORS_PATH, data)
    save_json(CHANGELOG_PATH, changelog)
    save_json(SEEN_PATH, seen_map)
    save_json(PENDING_PATH, still_pending)
    save_json(REVIEW_QUEUE_PATH, queue)
    save_json(FEED_HEALTH_PATH, feed_health)
    ap.write_review_log(queue, REVIEW_LOG_PATH, today, int(cfg.get("officialConfirmationDays", ap.CONFIRM_WAIT_DAYS)))
    save_json(RUN_LOG_PATH, report)
    log.info("done: %s", summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
