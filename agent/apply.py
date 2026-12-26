"""Apply validated changes to data, keep the public changelog, the confirmation queue and its log.

There is no human review step. Media (tier B) reports of progress wait in
state/review_queue.json ("items") until official documents confirm them, and every
automatic decision that did not change the data is kept in "decisions". Both are
rendered for readers in state/review_log.md (linked from the site).
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from .collect import Item
from .common import STATUS_ORDER, STATUS_PROGRESS, iso_now, parse_date

CHANGELOG_KEEP = 400
CONFIRM_WAIT_DAYS = 7  # media reports not confirmed by an official document within this many days are dropped
DECISIONS_KEEP = 200
LOG_DECISIONS_SHOWN = 100

STATUS_LABEL = {"NOT_STARTED": "尚未啟動", "PLANNING": "規劃研議中", "LEGISLATION_PROCUREMENT": "預算/審議推進中",
                "PARTIAL_PILOT": "部分落實/試辦中", "COMPLETED": "已落實"}

RESULT_LABEL = {"dropped": "未採用", "confirmed": "官方已證實", "approved": "採用"}

# Validation reasons (validate.py) -> wording of the public log. Matched by prefix.
REASON_TEXT = (
    ("downgrade", "降級不自動套用"),
    ("publication date unknown", "無法確認文件日期"),
    ("reviewer disagreed", "第二個 AI 模型不同意"),
    ("reviewer judged stage", "第二個 AI 模型認定的階段不同"),
    ("COMPLETED needs high confidence", "「已落實」需要高信心的判讀"),
    ("capped at one stage", "跳級（最多只升一級）"),
    ("media report", "媒體報導須有官方文件證實"),
)


def reason_text(reasons: list[str]) -> str:
    out: list[str] = []
    for r in reasons:
        text = next((zh for prefix, zh in REASON_TEXT if r.startswith(prefix)), r)
        if text not in out:
            out.append(text)
    return "；".join(out)


def find_promise(data: dict, county: str, promise_id: str) -> tuple[dict, dict]:
    mayor = next(m for m in data["mayors"] if m["id"] == county)
    promise = next(p for p in mayor["promises"] if p["id"] == promise_id)
    return mayor, promise


def display_source(feed: str) -> str:
    """Feed names carry notes for maintainers, e.g. "自由時報地方新聞（媒體線索，須官方證實）"; readers see the outlet."""
    return re.sub(r"（媒體線索[^）]*）", "", feed).strip() or feed


def evidence_entry(item_meta: dict, proposal: dict, status_effect: str | None, pre_term: bool,
                   evidence_date: str, verified_by: list[str], approved_by: str | None = None,
                   confirmed_by: dict | None = None, reviewed_by: str | None = None) -> dict:
    ev = {
        "date": evidence_date,
        "source": display_source(item_meta.get("feed") or item_meta.get("source") or "官方網站"),
        "title": item_meta.get("title", "")[:200],
        "url": item_meta["url"],
        "quote": proposal["quote"].strip(),
        "summary": proposal.get("summary", "").strip()[:200],
        "tier": item_meta.get("tier", "A"),
        "statusEffect": status_effect,
        "preTerm": pre_term,
        "retrievedAt": item_meta.get("fetched_at") or iso_now(),
        "verifiedBy": verified_by,
    }
    if approved_by:
        ev["approvedBy"] = approved_by
    if reviewed_by:
        ev["reviewedBy"] = reviewed_by  # "ai": decided by the AI the owner delegated reviews to, not by a person
    if confirmed_by:
        ev["confirmedBy"] = confirmed_by  # official document that confirms a media report: {"url": ...}
    return ev


def apply_change(data: dict, changelog: list, county: str, promise_id: str, ev: dict, today: dt.date) -> dict:
    mayor, promise = find_promise(data, county, promise_id)
    old = promise["status"]
    promise.setdefault("evidence", []).insert(0, ev)
    promise["evidence"].sort(key=lambda e: e["date"], reverse=True)
    new = ev.get("statusEffect")
    if new and new != old:
        promise["status"] = new
        promise["progress"] = STATUS_PROGRESS[new]
        promise["lastChanged"] = today.isoformat()
    entry = {
        "date": today.isoformat(),
        "time": iso_now(),
        "county": county,
        "city": mayor["city"],
        "mayor": mayor["name"],
        "promiseId": promise_id,
        "promiseTitle": promise["title"],
        "type": "status" if new and new != old else "evidence",
        "from": old,
        "to": promise["status"],
        "url": ev["url"],
        "source": ev["source"],
        "summary": ev["summary"],
    }
    changelog.insert(0, entry)
    del changelog[CHANGELOG_KEEP:]
    return entry


def item_meta(item: Item) -> dict:
    return {"url": item.url, "title": item.title, "date": item.date, "feed": item.feed, "tier": item.tier,
            "fetched_at": item.fetched_at}


# ------------------------------------------------------------------ media reports awaiting official confirmation
def queue_confirmation(queue: dict, today: dt.date, county: str, mayor: dict, promise: dict, item: Item,
                       proposal: dict, reasons: list[str], target_status: str, models: list[str],
                       evidence_date: str | None, pre_term: bool) -> dict:
    items = queue.setdefault("items", [])
    if any(q["promiseId"] == promise["id"] and q["item"]["url"] == item.url for q in items):
        return {}
    prefix = f"r{today.strftime('%Y%m%d')}-"
    used = {q["id"] for q in items} | {d.get("id") for d in queue.get("decisions", [])} | \
        {r.get("id") for r in queue.get("rejected", [])}
    n = 1
    while f"{prefix}{n:02d}" in used:
        n += 1
    entry = {
        "id": f"{prefix}{n:02d}",
        "createdAt": iso_now(),
        "queuedOn": today.isoformat(),  # the run's date: the confirmation window counts from here
        "county": county,
        "city": mayor["city"],
        "mayor": mayor["name"],
        "promiseId": promise["id"],
        "promiseTitle": promise["title"],
        "currentStatus": promise["status"],
        "proposedStatus": proposal["proposedStatus"],
        "targetStatus": target_status,  # the stage that would be applied (one stage up at most)
        "reasons": reasons,
        "item": item_meta(item),
        "evidenceDate": evidence_date,
        "preTerm": pre_term,
        "quote": proposal["quote"],
        "summary": proposal.get("summary", ""),
        "judgeReason": proposal.get("reason", ""),
        "models": models,
    }
    items.append(entry)
    return entry


def decision_info(county: str, mayor: dict, promise: dict, item: Item, proposal: dict) -> dict:
    """Same shape as a queue entry, for proposals that were decided right away."""
    return {"county": county, "city": mayor["city"], "mayor": mayor["name"], "promiseId": promise["id"],
            "promiseTitle": promise["title"], "currentStatus": promise["status"],
            "proposedStatus": proposal.get("proposedStatus"), "item": item_meta(item)}


def record_decision(queue: dict, today: dt.date, info: dict, result: str, reason: str,
                    official_url: str | None = None) -> dict:
    """Keep an automatic decision that did not (or not yet) change the data, newest first."""
    entry = {
        "date": today.isoformat(),
        "id": info.get("id"),
        "county": info["county"],
        "city": info["city"],
        "mayor": info["mayor"],
        "promiseId": info["promiseId"],
        "promiseTitle": info["promiseTitle"],
        "from": info.get("currentStatus"),
        "to": info.get("proposedStatus"),
        "result": result,
        "reason": reason,
        "url": info["item"]["url"],
        "source": display_source(info["item"].get("feed") or ""),
        "title": info["item"].get("title", ""),
    }
    if official_url:
        entry["officialUrl"] = official_url
    queue.setdefault("decisions", []).insert(0, entry)
    del queue["decisions"][DECISIONS_KEEP:]
    return entry


def settle_confirmations(queue: dict, data: dict, today: dt.date, wait_days: int = CONFIRM_WAIT_DAYS) -> dict:
    """Resolve media reports waiting for official confirmation.

    * the promise already reached the reported stage (official evidence moved it there) -> confirmed
    * no official confirmation after ``wait_days`` -> dropped: not adopted, logged
    """
    counts = {"confirmed": 0, "dropped": 0}
    for q in list(queue.get("items", [])):
        try:
            _, promise = find_promise(data, q["county"], q["promiseId"])
        except StopIteration:  # promise no longer tracked
            queue["items"].remove(q)
            continue
        target = q.get("targetStatus") or q["proposedStatus"]
        if target in STATUS_ORDER and STATUS_ORDER.index(promise["status"]) >= STATUS_ORDER.index(target):
            queue["items"].remove(q)
            record_decision(queue, today, q, "confirmed",
                            f"官方文件已顯示「{STATUS_LABEL[promise['status']]}」，不需另外採用媒體報導")
            counts["confirmed"] += 1
            continue
        created = parse_date(q.get("queuedOn") or q.get("createdAt")) or today
        if (today - created).days >= wait_days:
            queue["items"].remove(q)
            record_decision(queue, today, q, "dropped", f"{wait_days} 天內沒有找到政府官方文件證實")
            counts["dropped"] += 1
    return counts


def write_review_log(queue: dict, path: Path, today: dt.date, wait_days: int = CONFIRM_WAIT_DAYS) -> None:
    """Readable version of the queue and the recent decisions (linked from the site's panel)."""
    def cell(s) -> str:
        return str(s or "").replace("|", "／").replace("\n", " ").strip()

    def link(url: str | None, text: str) -> str:
        return f"[{cell(text) or '原文'}]({url})" if url else cell(text)

    items = queue.get("items", [])
    decisions = queue.get("decisions", [])[:LOG_DECISIONS_SHOWN]
    lines = [
        "# 自動查證紀錄",
        "",
        f"自動產生（{today.isoformat()} 更新），沒有人工逐筆審核。",
        "",
        "- 政府官方文件：AI 判讀、程式逐字比對引用句、第二個 AI 模型獨立覆核，全部通過才更新進度；一次最多前進一個階段，降級不自動套用。",
        f"- 媒體報導：只當線索，{wait_days} 天內有政府官方文件證實才算數，否則不採用並記在下方。",
        "",
        f"## 待官方證實（{len(items)} 項）",
        "",
    ]
    if items:
        lines += ["| 編號 | 縣市 | 政見 | 媒體報導 | 報導顯示 | 期限 |", "|---|---|---|---|---|---|"]
        for q in items:
            created = parse_date(q.get("queuedOn") or q.get("createdAt")) or today
            deadline = created + dt.timedelta(days=wait_days)
            target = q.get("targetStatus") or q["proposedStatus"]
            src = display_source(q["item"].get("feed") or "")
            lines.append(f"| {cell(q['id'])} | {cell(q['city'])} {cell(q['mayor'])} | {cell(q['promiseTitle'])} | "
                         f"{link(q['item']['url'], (src + '：' if src else '') + (q['item'].get('title') or ''))} | "
                         f"{STATUS_LABEL.get(target, target)} | {deadline.isoformat()} |")
    else:
        lines.append("目前沒有。")
    lines += ["", f"## 最近的判斷（{len(decisions)} 筆）", ""]
    if decisions:
        lines += ["| 日期 | 縣市 | 政見 | 結果 | 說明 | 來源 |", "|---|---|---|---|---|---|"]
        for d in decisions:
            lines.append(f"| {cell(d['date'])} | {cell(d['city'])} {cell(d['mayor'])} | {cell(d['promiseTitle'])} | "
                         f"{RESULT_LABEL.get(d['result'], d['result'])} | {cell(d['reason'])} | "
                         f"{link(d.get('url'), d.get('source') or '原文')}"
                         f"{' ／ ' + link(d['officialUrl'], '官方文件') if d.get('officialUrl') else ''} |")
    else:
        lines.append("目前沒有。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
