"""Apply `/approve <ids>` and `/reject <ids>` to media reports waiting for official confirmation.

The daily run decides on its own (see validate.py); nothing waits for a person. This command is
the manual override for items in state/review_queue.json, e.g. when the AI the owner delegated
reviews to found the official press release on a government site the daily run cannot read:

  /approve r20261226-01 https://www.example.gov.tw/News_Content.aspx?n=1&s=2 AI查證
  /reject r20261226-02 AI查證

* A government URL right after an id is the official document confirming that media report; the
  site shows it next to the evidence. Non-government URLs are refused.
* "AI查證" marks a decision made by the AI the owner delegated reviews to, so the site says
  "AI 查證" instead of presenting it as a person's review.
* An approval never moves a promise more than one stage.

Invoked by .github/workflows/review-command.yml, from a comment on a needs-review issue or from
"Run workflow" (workflow_dispatch). Only repository owners/collaborators can trigger it.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

import requests

from . import apply as ap
from .common import (
    AGENT_CONFIG_PATH,
    CHANGELOG_PATH,
    MAYORS_PATH,
    REVIEW_LOG_PATH,
    REVIEW_QUEUE_PATH,
    SOURCES_PATH,
    STATUS_ORDER,
    iso_now,
    load_json,
    save_json,
    source_tier,
    today_tw,
)
from .validate import next_stage, rank
from .validate_data import validate_data

ID_RE = r"r\d{8}-\d{2}"


def parse_command(body: str) -> tuple[list[str], list[str]]:
    approve, reject = [], []
    for line in body.splitlines():
        m = re.match(r"\s*/(approve|reject)\s+(.+)", line.strip(), re.I)
        if not m:
            continue
        ids = re.findall(ID_RE, m.group(2))
        (approve if m.group(1).lower() == "approve" else reject).extend(ids)
    return approve, reject


def parse_official_urls(body: str) -> dict[str, str]:
    """`/approve r1 https://a.gov.tw/x r2 https://b.gov.tw/y` -> {r1: url, r2: url}: a URL belongs to the id before it."""
    urls: dict[str, str] = {}
    for line in body.splitlines():
        m = re.match(r"\s*/approve\s+(.+)", line.strip(), re.I)
        if not m:
            continue
        last = None
        for tok in m.group(1).split():
            if re.fullmatch(ID_RE, tok):
                last = tok
            elif last and re.match(r"https?://", tok):
                urls.setdefault(last, tok.rstrip("，。、；,;"))
    return urls


def is_ai_review(body: str) -> bool:
    return bool(re.search(r"AI\s*查證", body, re.I))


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
    official = parse_official_urls(args.body)
    by_ai = is_ai_review(args.body)
    who = "AI 查證" if by_ai else "人工審核"
    sources = load_json(SOURCES_PATH, {})
    cfg = load_json(AGENT_CONFIG_PATH, {})
    data = load_json(MAYORS_PATH)
    changelog = load_json(CHANGELOG_PATH, [])
    queue = load_json(REVIEW_QUEUE_PATH, {"items": []})
    by_id = {q["id"]: q for q in queue.get("items", [])}
    today = today_tw()
    done, missing = [], []
    applied = 0
    for rid in approve:
        q = by_id.get(rid)
        if not q or q not in queue["items"]:
            missing.append(rid)
            continue
        url = official.get(rid)
        if url and source_tier(url, sources) != "A":
            done.append(f"⚠️ `{rid}` 未採用：{url} 不是政府網站，不能當作官方證實")
            continue
        _, promise = ap.find_promise(data, q["county"], q["promiseId"])
        target = q.get("targetStatus") or q["proposedStatus"]
        effect = None
        if not q.get("preTerm") and target in STATUS_ORDER and rank(target) > rank(promise["status"]):
            effect = next_stage(promise["status"])  # one stage at most, like the daily run
        verified = (["rule-checks"] + q.get("models", []) + (["official-confirmation"] if url else [])
                    + (["ai-review"] if by_ai else ["human-review"]))
        ev = ap.evidence_entry(q["item"], {"quote": q["quote"], "summary": q["summary"]}, effect,
                               bool(q.get("preTerm")), q.get("evidenceDate") or today.isoformat(), verified,
                               approved_by=args.actor, confirmed_by={"url": url} if url else None,
                               reviewed_by="ai" if by_ai else None)
        ap.apply_change(data, changelog, q["county"], q["promiseId"], ev, today)
        queue["items"].remove(q)
        ap.record_decision(queue, today, q, "approved", f"{who}：" + ("找到政府官方文件證實" if url else "採用"),
                           official_url=url)
        applied += 1
        done.append(f"✅ `{rid}` 已採用：{q['city']}｜{q['promiseTitle']}" + (f"（官方證實：{url}）" if url else ""))
    for rid in reject:
        q = by_id.get(rid)
        if not q:
            missing.append(rid)
            continue
        if q in queue["items"]:
            queue["items"].remove(q)
        queue.setdefault("rejected", []).append({"id": rid, "url": q["item"]["url"], "promiseId": q["promiseId"],
                                                  "by": args.actor, "at": iso_now()})
        ap.record_decision(queue, today, q, "dropped", f"{who}後不採用")
        done.append(f"🗑️ `{rid}` 已捨棄")
    errors = validate_data(data)
    if errors:
        comment("⚠️ 套用後資料檢查失敗，未寫入：\n" + "\n".join(f"- {e}" for e in errors[:10]))
        return 1
    if applied:
        data["meta"]["lastUpdated"] = iso_now()
    data["meta"]["awaitingOfficial"] = len(queue.get("items", []))  # the site's "待官方證實" count; also triggers a redeploy
    save_json(MAYORS_PATH, data)
    save_json(CHANGELOG_PATH, changelog)
    save_json(REVIEW_QUEUE_PATH, queue)
    ap.write_review_log(queue, REVIEW_LOG_PATH, today, int(cfg.get("officialConfirmationDays", ap.CONFIRM_WAIT_DAYS)))
    msg = "\n".join(done)
    if missing:
        msg += "\n\n找不到這些編號（可能已處理過）：" + ", ".join(f"`{m}`" for m in missing)
    comment(msg + "\n\n網站會在幾分鐘內自動重新部署。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
