"""Apply validated changes to data, keep the public changelog and the review queue."""
from __future__ import annotations

import datetime as dt
import os

import requests

from .collect import Item
from .common import STATUS_PROGRESS, iso_now, log

CHANGELOG_KEEP = 400


def find_promise(data: dict, county: str, promise_id: str) -> tuple[dict, dict]:
    mayor = next(m for m in data["mayors"] if m["id"] == county)
    promise = next(p for p in mayor["promises"] if p["id"] == promise_id)
    return mayor, promise


def evidence_entry(item_meta: dict, proposal: dict, status_effect: str | None, pre_term: bool,
                   evidence_date: str, verified_by: list[str], approved_by: str | None = None) -> dict:
    ev = {
        "date": evidence_date,
        "source": item_meta.get("feed") or item_meta.get("source") or "官方網站",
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


def queue_review(queue: dict, today: dt.date, county: str, mayor: dict, promise: dict, item: Item,
                 proposal: dict, reasons: list[str], review: dict | None, models: list[str],
                 evidence_date: str | None, pre_term: bool) -> dict:
    items = queue.setdefault("items", [])
    if any(q["promiseId"] == promise["id"] and q["item"]["url"] == item.url for q in items):
        return {}
    prefix = f"r{today.strftime('%Y%m%d')}-"
    n = 1 + sum(1 for q in items if q["id"].startswith(prefix))
    entry = {
        "id": f"{prefix}{n:02d}",
        "createdAt": iso_now(),
        "county": county,
        "city": mayor["city"],
        "mayor": mayor["name"],
        "promiseId": promise["id"],
        "promiseTitle": promise["title"],
        "currentStatus": promise["status"],
        "proposedStatus": proposal["proposedStatus"],
        "reasons": reasons,
        "item": item_meta(item),
        "evidenceDate": evidence_date,
        "preTerm": pre_term,
        "quote": proposal["quote"],
        "summary": proposal.get("summary", ""),
        "judgeReason": proposal.get("reason", ""),
        "reviewer": review,
        "models": models,
    }
    items.append(entry)
    return entry


STATUS_LABEL = {"NOT_STARTED": "尚未啟動", "PLANNING": "規劃研議中", "LEGISLATION_PROCUREMENT": "預算/審議推進中",
                "PARTIAL_PILOT": "部分落實/試辦中", "COMPLETED": "已落實"}


def open_review_issue(new_items: list[dict], today: dt.date) -> str | None:
    """Open one GitHub issue listing items that need a human decision."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not new_items or not token or not repo:
        return None
    rows = []
    for q in new_items:
        rows.append(
            f"### `{q['id']}` {q['city']} {q['mayor']}｜{q['promiseTitle']}\n"
            f"- 建議：{STATUS_LABEL[q['currentStatus']]} → **{STATUS_LABEL[q['proposedStatus']]}**\n"
            f"- 需人工確認原因：{'；'.join(q['reasons'])}\n"
            f"- 來源：[{q['item']['title'] or q['item']['url']}]({q['item']['url']})（{q['item'].get('date') or '日期未知'}，{q['item'].get('tier')} 級來源）\n"
            f"- 原文引句：「{q['quote']}」\n"
            f"- AI 判讀理由：{q['judgeReason']}\n"
            f"- 覆核意見：{(q.get('reviewer') or {}).get('reason', '無')}\n"
        )
    body = (
        "每日 Agent 發現以下變更**有疑慮**，依「B 模式」不自動上線，需要你決定。\n\n"
        "**怎麼處理：** 在這個 Issue 留言\n"
        "- `/approve <編號>` 採用（可一次多個，用空白分隔）\n"
        "- `/reject <編號>` 捨棄\n\n"
        "採用後系統會自動寫入資料並重新部署網站。\n\n---\n\n" + "\n".join(rows)
    )
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        # Make sure the label exists (422 = already exists); the /approve workflow keys off it.
        requests.post(f"https://api.github.com/repos/{repo}/labels", headers=headers, timeout=30,
                      json={"name": "needs-review", "color": "fbca04", "description": "政見進度變更待人工審核"})
        r = requests.post(
            f"https://api.github.com/repos/{repo}/issues",
            headers=headers,
            json={"title": f"待審核：政見進度變更 {today.isoformat()}（{len(new_items)} 項）", "body": body,
                  "labels": ["needs-review"]},
            timeout=30,
        )
        if r.status_code in (200, 201):
            return r.json().get("html_url")
        log.warning("issue creation failed: HTTP %s %s", r.status_code, r.text[:200])
    except requests.RequestException as exc:
        log.warning("issue creation failed: %s", exc)
    return None
