"""Handle `/approve <ids>` and `/reject <ids>` comments on review issues.

Invoked by .github/workflows/review-command.yml with the comment body and author.
Only repository owners/collaborators can trigger it (checked in the workflow).
"""
from __future__ import annotations

import argparse
import os
import re
import sys

import requests

from . import apply as ap
from .common import CHANGELOG_PATH, MAYORS_PATH, REVIEW_QUEUE_PATH, iso_now, load_json, save_json, today_tw
from .validate_data import validate_data


def parse_command(body: str) -> tuple[list[str], list[str]]:
    approve, reject = [], []
    for line in body.splitlines():
        m = re.match(r"\s*/(approve|reject)\s+(.+)", line.strip(), re.I)
        if not m:
            continue
        ids = re.findall(r"r\d{8}-\d{2}", m.group(2))
        (approve if m.group(1).lower() == "approve" else reject).extend(ids)
    return approve, reject


def comment(text: str) -> None:
    token, repo, issue = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY"), os.environ.get("ISSUE_NUMBER")
    if not (token and repo and issue):
        print(text)
        return
    requests.post(f"https://api.github.com/repos/{repo}/issues/{issue}/comments",
                  headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                  json={"body": text}, timeout=30)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--body", required=True)
    p.add_argument("--actor", required=True)
    args = p.parse_args(argv)
    approve, reject = parse_command(args.body)
    if not approve and not reject:
        return 0
    data = load_json(MAYORS_PATH)
    changelog = load_json(CHANGELOG_PATH, [])
    queue = load_json(REVIEW_QUEUE_PATH, {"items": []})
    by_id = {q["id"]: q for q in queue.get("items", [])}
    today = today_tw()
    done, missing = [], []
    for rid in approve:
        q = by_id.get(rid)
        if not q:
            missing.append(rid)
            continue
        _, promise = ap.find_promise(data, q["county"], q["promiseId"])
        effect = None if q.get("preTerm") or q["proposedStatus"] == promise["status"] else q["proposedStatus"]
        ev = ap.evidence_entry(q["item"], {"quote": q["quote"], "summary": q["summary"]}, effect,
                               bool(q.get("preTerm")), q.get("evidenceDate") or today.isoformat(),
                               ["rule-checks"] + q.get("models", []) + ["human-review"], approved_by=args.actor)
        ap.apply_change(data, changelog, q["county"], q["promiseId"], ev, today)
        queue["items"].remove(q)
        done.append(f"✅ `{rid}` 已採用：{q['city']}｜{q['promiseTitle']}")
    for rid in reject:
        q = by_id.get(rid)
        if not q:
            missing.append(rid)
            continue
        if q in queue["items"]:
            queue["items"].remove(q)
        queue.setdefault("rejected", []).append({"id": rid, "url": q["item"]["url"], "promiseId": q["promiseId"],
                                                  "by": args.actor, "at": iso_now()})
        done.append(f"🗑️ `{rid}` 已捨棄")
    errors = validate_data(data)
    if errors:
        comment("⚠️ 套用後資料檢查失敗，未寫入：\n" + "\n".join(f"- {e}" for e in errors[:10]))
        return 1
    if approve:
        data["meta"]["lastUpdated"] = iso_now()
    data["meta"]["pendingReview"] = len(queue.get("items", []))  # the site's "待人工審核" count; also triggers a redeploy
    save_json(MAYORS_PATH, data)
    save_json(CHANGELOG_PATH, changelog)
    save_json(REVIEW_QUEUE_PATH, queue)
    msg = "\n".join(done)
    if missing:
        msg += "\n\n找不到這些編號（可能已處理過）：" + ", ".join(f"`{m}`" for m in missing)
    comment(msg + "\n\n網站會在幾分鐘內自動重新部署。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
