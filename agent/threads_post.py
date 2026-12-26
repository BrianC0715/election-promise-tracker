"""Post to the project's Threads account through the official Threads API (run by .github/workflows/threads-post.yml).

What gets posted and when (Asia/Taipei):
  * first run          : launch post (+ the method post as a reply)
  * any run 08:00–23:59: whatever is still due today, each at most once a day — one dated post (inauguration on 12/25,
                         Monday weekly recap, feedback form from 12/6, "why 0%" 12/10–12/24), the next post of the
                         22-county series, and a progress post on days the site recorded stage changes
  * 00:00–07:59        : nothing
GitHub starts this workflow only about four times a day, at hours it picks itself (lately ~00:30, ~05:30, ~09:40 and
~16:50), so fixed noon/evening slots kept missing. The workflow fires every 30 minutes with --slot window and every run
inside the window posts what is due; a late run after midnight stays quiet instead of posting at 1 a.m.
The account itself is the record of what has been posted: before posting, recent posts are read back and anything
already there (posted by this bot or by hand) is skipped, so re-runs never double-post.

Modes (repository variable THREADS_MODE, or the manual-run input): off | dry-run (preview only, default) | live.
Secrets: THREADS_ACCESS_TOKEN (required), THREADS_APP_SECRET (to turn a 1-hour token into a 60-day one),
THREADS_SECRET_WRITER (fine-grained GitHub token with Secrets read/write, so refreshed tokens are saved automatically).
Tokens never appear in logs: error messages are redacted and new tokens are masked before use.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass

import requests

from .common import CHANGELOG_PATH, MAYORS_PATH, ROOT, TW_TZ, load_json, log, now_tw, setup_logging
from .threads_content import (FEEDBACK_MARK, FEEDBACK_TEXT, INAUGURATION_MARK, LAUNCH_MARK, LAUNCH_TAG, MAX_LEN,
                              METHOD_TEXT, SITE_HOST, TERM_START, ZERO_MARK, ZERO_TEXT, DEFAULT_TAG, Post,
                              all_not_started, county_post, daily_progress_post, inauguration_text, launch_text,
                              progress_mark, series_mark, threads_length, valid_topic, weekly_mark, weekly_post)

API = "https://graph.threads.net"
CARDS_DIR = ROOT / "threads" / "cards"
CARDS_MANIFEST = CARDS_DIR / "manifest.json"
DEFAULT_REPO = "BrianC0715/election-promise-tracker"
LAUNCH_IMAGE = "https://election-promise-tracker.vercel.app/og-image.jpg"
FEEDBACK_FROM = dt.date(2026, 12, 6)
ZERO_FROM, ZERO_UNTIL = dt.date(2026, 12, 10), dt.date(2026, 12, 24)
WEEKLY_FROM = dt.date(2026, 12, 28)
# County series and the feedback call belong to the launch; after this date they never start (again), even if the
# old posts have scrolled out of the 500 recent posts read back from the account.
LAUNCH_PERIOD_END = dt.date(2027, 1, 31)
# Scheduled runs (--slot window): nothing before POST_FROM (Asia/Taipei); every run from then until midnight posts
# whatever is still due today. GitHub starts this workflow only ~4 times a day at hours of its own choosing (lately
# ~00:30, ~05:30, ~09:40, ~16:50): separate noon/evening slots kept missing, one long window always gets a run.
POST_FROM = dt.time(8, 0)
REFRESH_WITHIN_DAYS = 30   # refresh the 60-day token when fewer days are left (needs THREADS_SECRET_WRITER)
REMIND_WITHIN_DAYS = 14    # without THREADS_SECRET_WRITER: open a reminder issue
ISSUE_LABEL = "threads"

_SECRETS: set[str] = set()


def redact(text: str) -> str:
    for s in _SECRETS:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"(access_token|client_secret|input_token)=[^&\s]+", r"\1=***", text)


def remember_secret(value: str | None) -> None:
    if value:
        _SECRETS.add(value)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{value}", flush=True)


class ThreadsError(Exception):
    pass


class ContainerError(ThreadsError):
    """Failed before threads_publish: nothing went public, so retrying differently cannot double-post."""


# ------------------------------------------------------------------ API client
class ThreadsClient:
    def __init__(self, token: str):
        self.token = token
        self.s = requests.Session()

    def _call(self, method: str, path: str, params: dict | None = None, versioned: bool = True,
              full_url: str | None = None) -> dict:
        url = full_url or (f"{API}/v1.0/{path}" if versioned else f"{API}/{path}")
        payload = dict(params or {})
        if not full_url:
            payload.setdefault("access_token", self.token)
        try:
            if method == "GET":
                r = self.s.get(url, params=payload, timeout=60)
            else:
                r = self.s.post(url, data=payload, timeout=60)
        except requests.RequestException as exc:
            raise ThreadsError(redact(f"{method} {path or 'next page'}: network error ({exc.__class__.__name__})")) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "error" in body:
            err = body.get("error") or {}
            msg = err.get("error_user_msg") or err.get("message") or r.text[:300]
            raise ThreadsError(redact(f"{method} {path or 'next page'} → HTTP {r.status_code}: {msg}"))
        return body

    # tokens
    def debug_token(self) -> dict:
        return self._call("GET", "debug_token", {"input_token": self.token}).get("data", {})

    def exchange(self, app_secret: str) -> str:
        body = self._call("GET", "access_token", {"grant_type": "th_exchange_token", "client_secret": app_secret},
                          versioned=False)
        return body["access_token"]

    def refresh(self) -> str:
        return self._call("GET", "refresh_access_token", {"grant_type": "th_refresh_token"}, versioned=False)["access_token"]

    # reading
    def me(self) -> dict:
        return self._call("GET", "me", {"fields": "id,username"})

    def recent_posts(self, pages: int = 5) -> list[dict]:
        out: list[dict] = []
        body = self._call("GET", "me/threads", {"fields": "id,text,timestamp,permalink", "limit": 100})
        for _ in range(pages):
            out += body.get("data", [])
            nxt = (body.get("paging") or {}).get("next")
            if not nxt:
                break
            body = self._call("GET", "", full_url=nxt)
        return out

    # publishing
    def publish(self, user_id: str, post: Post, image_url: str | None, reply_to: str | None = None) -> dict:
        params: dict = {"media_type": "IMAGE" if image_url else "TEXT", "text": post.text}
        if image_url:
            params["image_url"] = image_url
            if post.alt_text:
                params["alt_text"] = post.alt_text
        elif link_attachment_for(post):
            params["link_attachment"] = link_attachment_for(post)
        if post.topic:
            params["topic_tag"] = post.topic
        if reply_to:
            params["reply_to_id"] = reply_to
        try:  # nothing is public until threads_publish succeeds, so failures here are safe to retry differently
            cid = self._call("POST", f"{user_id}/threads", params)["id"]
            time.sleep(3)
            for _ in range(30):  # wait until the container is ready (Meta suggests ~30 s for media)
                st = self._call("GET", cid, {"fields": "status,error_message"})
                if st.get("status") in ("FINISHED", "PUBLISHED"):
                    break
                if st.get("status") in ("ERROR", "EXPIRED"):
                    raise ThreadsError(redact(f"container {st.get('status')}: {st.get('error_message', '')}"))
                time.sleep(5)
            else:
                raise ThreadsError("container not ready after 150 s")
        except ThreadsError as exc:
            raise ContainerError(str(exc)) from None
        mid = self._call("POST", f"{user_id}/threads_publish", {"creation_id": cid})["id"]
        try:
            link = self._call("GET", mid, {"fields": "permalink"}).get("permalink", "")
        except ThreadsError:
            link = ""
        return {"id": mid, "permalink": link}


def link_attachment_for(post: Post) -> str | None:
    """Link card for a text post. Threads already previews the first URL in the text, and it rejected our county links
    (with a #fragment) as link_attachment ("invalid link attachment"), so it is only sent when the text has no link."""
    if not post.link or post.link in post.text:
        return None
    return post.link.split("#", 1)[0]


# ------------------------------------------------------------------ what to post
@dataclass
class Existing:
    text: str
    day: dt.date


def to_existing(posts: list[dict]) -> list[Existing]:
    out = []
    for p in posts:
        try:
            ts = dt.datetime.strptime(p.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z").astimezone(TW_TZ)
        except ValueError:
            continue
        out.append(Existing(text=p.get("text") or "", day=ts.date()))
    return out


def plan(slot: str, today: dt.date, existing: list[Existing], data: dict, changelog: list[dict],
         manifest: dict) -> list[Post]:
    """Posts for this run, in order. Pure function: everything it needs is passed in."""
    def has(mark: str) -> bool:
        return any(mark in e.text for e in existing)

    mayors = data["mayors"]
    total = len(mayors)
    launched = any(SITE_HOST in e.text or LAUNCH_MARK in e.text for e in existing)
    if not launched:  # nothing with the site link yet → open with the launch post
        return [Post(key="launch", text=launch_text(data, today), topic=LAUNCH_TAG, link="https://" + SITE_HOST + "/",
                     reply=Post(key="method", text=METHOD_TEXT))]

    posts: list[Post] = []
    # dated posts: at most one a day (scheduled runs may hit the window several times), from the noon or day slot; the
    # evening only catches up on posts whose window ends today. Time-bound posts come first, so the flexible feedback
    # call can never push the inauguration post or a weekly recap out of its day.
    dated: list[Post] = []
    if today == TERM_START and not has(INAUGURATION_MARK):
        dated.append(Post(key="inauguration", text=inauguration_text(data), topic=DEFAULT_TAG))
    if today >= WEEKLY_FROM and today.weekday() == 0:
        start = today - dt.timedelta(days=7)
        if not has(weekly_mark(start, today - dt.timedelta(days=1))):
            wp = weekly_post(today, changelog)
            if wp:
                dated.append(wp)
    if FEEDBACK_FROM <= today <= LAUNCH_PERIOD_END and not has(FEEDBACK_MARK):
        dated.append(Post(key="feedback", text=FEEDBACK_TEXT, topic=DEFAULT_TAG))
    if ZERO_FROM <= today <= ZERO_UNTIL and not has(ZERO_MARK) and all_not_started(data):
        dated.append(Post(key="zero", text=ZERO_TEXT, topic=DEFAULT_TAG))
    if dated:
        first = dated[0]
        last_chance = first.key in ("inauguration",) or first.key.startswith("weekly:") or \
            (first.key == "zero" and today == ZERO_UNTIL)
        dated_today = any(e.day == today and _is_dated(e.text) for e in existing)
        if not dated_today and (slot in ("noon", "day") or last_chance):
            posts.append(first)

    if slot in ("evening", "day"):  # "day" = everything still due today, in one run
        series_today = any(e.day == today and f"{total} 縣市政見追蹤 " in e.text for e in existing)
        if not series_today and today <= LAUNCH_PERIOD_END:
            nxt = next((i for i in range(1, total + 1) if not has(series_mark(i, total))), None)
            if nxt:
                posts.append(county_post(nxt, mayors[nxt - 1], total, manifest, today))
        if not has(progress_mark(today)):
            pp = daily_progress_post(today, changelog)
            if pp:
                posts.append(pp)
    return posts


def _is_dated(text: str) -> bool:
    """Counts toward the one-dated-post-a-day cap (so does the launch post: launch day stays uncrowded)."""
    return any(m in text for m in (LAUNCH_MARK, INAUGURATION_MARK, FEEDBACK_MARK, ZERO_MARK, "【政見進度週報】"))


def check(post: Post) -> list[str]:
    problems = []
    for p in [post] + ([post.reply] if post.reply else []):
        n = threads_length(p.text)
        if not p.text.strip():
            problems.append(f"{p.key}: 內容是空的")
        if n > MAX_LEN:
            problems.append(f"{p.key}: {n} 字，超過 {MAX_LEN} 字上限")
        if not valid_topic(p.topic):
            problems.append(f"{p.key}: 話題標籤不合法（{p.topic}）")
    return problems


def simulate(start: dt.date, first_slot: str, days: int, existing: list[Existing], data: dict,
             changelog: list[dict], manifest: dict,
             slots: tuple[str, ...] = ("noon", "evening")) -> list[tuple[dt.date, str, Post]]:
    """Preview of the coming days, assuming every planned post goes out."""
    seen = list(existing)
    out = []
    for d in range(days):
        day = start + dt.timedelta(days=d)
        for slot in slots:
            if d == 0 and first_slot == "evening" and slot == "noon":
                continue
            for p in plan(slot, day, seen, data, changelog, manifest):
                out.append((day, slot, p))
                seen.append(Existing(p.text, day))
                if p.reply:
                    seen.append(Existing(p.reply.text, day))
    return out


# ------------------------------------------------------------------ token upkeep & GitHub
def save_token(new_token: str) -> bool:
    """Store a refreshed token back into the repository secret (needs THREADS_SECRET_WRITER)."""
    pat, repo = os.environ.get("THREADS_SECRET_WRITER"), os.environ.get("GITHUB_REPOSITORY")
    if not pat or not repo:
        return False
    try:
        r = subprocess.run(["gh", "secret", "set", "THREADS_ACCESS_TOKEN", "--repo", repo], input=new_token,
                           text=True, capture_output=True, timeout=60, env={**os.environ, "GH_TOKEN": pat})
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("saving token failed: %s", redact(str(exc)))
        return False
    if r.returncode != 0:
        log.warning("saving token failed: %s", redact(r.stderr.strip()[:300]))
    return r.returncode == 0


def ensure_token(client: ThreadsClient, notes: list[str], problems: list[str], reminders: list[str]) -> None:
    try:
        info = client.debug_token()
    except ThreadsError as exc:
        notes.append(f"無法檢查權杖期限（{exc}），照常嘗試發文。")
        return
    if not info.get("is_valid", True):
        raise ThreadsError("Threads 權杖已失效或過期，請照設定說明重新產生，並更新 THREADS_ACCESS_TOKEN。")
    scopes = set(info.get("scopes") or [])
    missing = {"threads_basic", "threads_content_publish"} - scopes if scopes else set()
    if missing:
        raise ThreadsError(f"權杖缺少權限：{'、'.join(sorted(missing))}。產生權杖時請勾選這些權限。")
    now = time.time()
    expires_at, issued_at = info.get("expires_at") or 0, info.get("issued_at") or 0
    if not expires_at:
        return
    days_left = (expires_at - now) / 86400
    short_lived = (issued_at and expires_at - issued_at <= 3 * 3600) or days_left < 0.2
    if short_lived:  # 1-hour token straight from the dashboard → exchange for a 60-day token
        secret = os.environ.get("THREADS_APP_SECRET")
        if not secret:
            raise ThreadsError("這是 1 小時的短效權杖。請設定 THREADS_APP_SECRET（系統會自動換成 60 天權杖），或改貼長效權杖。")
        new = client.exchange(secret)
        remember_secret(new)
        client.token = new
        if save_token(new):
            notes.append("已把短效權杖換成 60 天長效權杖，並自動存回 GitHub Secret。")
        else:
            problems.append("已換成 60 天長效權杖，但無法存回 GitHub（未設定 THREADS_SECRET_WRITER 或權限不足），下次執行會失敗。")
        return
    if days_left < REFRESH_WITHIN_DAYS and now - issued_at > 86400 + 600:
        if os.environ.get("THREADS_SECRET_WRITER"):
            new = client.refresh()
            remember_secret(new)
            if save_token(new):
                client.token = new
                notes.append("權杖已自動延長 60 天。")
            else:
                problems.append("權杖延長失敗：無法寫回 GitHub Secret，請檢查 THREADS_SECRET_WRITER 是否過期或權限不足。")
            return
        if days_left < REMIND_WITHIN_DAYS:
            reminders.append(f"Threads 權杖再 {days_left:.0f} 天到期，請照設定說明更新 THREADS_ACCESS_TOKEN"
                             "（或設定 THREADS_SECRET_WRITER，讓系統自動延長）。")
    notes.append(f"權杖還有 {days_left:.0f} 天到期。")


def open_issue(title: str, body: str) -> None:
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        requests.post(f"https://api.github.com/repos/{repo}/labels", headers=headers, timeout=30,
                      json={"name": ISSUE_LABEL, "color": "000000", "description": "Threads 自動發文"})
        r = requests.get(f"https://api.github.com/repos/{repo}/issues", headers=headers, timeout=30,
                         params={"labels": ISSUE_LABEL, "state": "open", "per_page": 50})
        if r.ok and any(i.get("title") == title for i in r.json()):
            return
        requests.post(f"https://api.github.com/repos/{repo}/issues", headers=headers, timeout=30,
                      json={"title": title, "body": redact(body), "labels": [ISSUE_LABEL]})
    except requests.RequestException as exc:
        log.warning("issue creation failed: %s", exc.__class__.__name__)


def image_url_for(post: Post) -> str | None:
    """Public URL of the county card, checked before use (falls back to a text post with a link preview)."""
    if post.key == "launch":
        candidates = [LAUNCH_IMAGE,
                      f"https://raw.githubusercontent.com/{os.environ.get('GITHUB_REPOSITORY') or DEFAULT_REPO}/main/og-image.jpg"]
    elif post.image_file:
        repo = os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO
        candidates = [f"https://raw.githubusercontent.com/{repo}/main/threads/cards/{post.image_file}",
                      f"https://{SITE_HOST}/threads/cards/{post.image_file}"]
    else:
        return None
    for url in candidates:
        try:
            r = requests.head(url, timeout=20, allow_redirects=True)
            if r.ok and r.headers.get("content-type", "").startswith("image/"):
                return url
        except requests.RequestException:
            continue
    post.notes.append("圖片網址讀不到，改發純文字（附連結預覽）。")
    return None


# ------------------------------------------------------------------ main
def _fmt(p: Post) -> str:
    extra = f"｜話題：{p.topic}" if p.topic else ""
    img = f"｜圖卡：{p.image_file}" if p.image_file else ("｜附圖：網站分享圖" if p.key == "launch" else "")
    body = html.escape(p.text).replace("\n", "<br>")
    out = f"<details><summary><b>{p.key}</b>（{threads_length(p.text)} 字{extra}{img}）</summary>\n\n{body}\n\n</details>\n"
    if p.reply:
        out += _fmt(p.reply).replace("<summary><b>", "<summary>↳ 回覆：<b>", 1)
    for n in p.notes:
        out += f"- ⚠ {html.escape(n)}\n"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slot", default="auto", choices=["auto", "window", "noon", "evening"],
                    help="window (scheduled runs): nothing before 08:00 Taiwan time, then everything still due today; "
                         "auto (manual runs): everything still due today, right away")
    ap.add_argument("--mode", default="", help="off | dry-run | live (default: $THREADS_MODE or dry-run)")
    ap.add_argument("--today", default="", help="YYYY-MM-DD (testing)")
    ap.add_argument("--now", default=None, type=_parse_now, help="YYYY-MM-DDTHH:MM, Taiwan time (testing)")
    ap.add_argument("--preview-days", type=int, default=7)
    args = ap.parse_args(argv)
    setup_logging()

    mode = (args.mode or os.environ.get("THREADS_MODE") or "dry-run").strip().lower()
    if mode not in ("off", "dry-run", "live"):
        mode = "dry-run"
    now = args.now or now_tw()
    today = dt.date.fromisoformat(args.today) if args.today else now.date()
    if args.slot == "window":
        slot = window_slot(now)
    elif args.slot == "auto":
        slot = "day"
    else:
        slot = args.slot
    start = _parse_date(os.environ.get("THREADS_START", ""))  # scheduled go-live (repository variable)
    before_start = start is not None and today < start
    publish = mode == "live" and not before_start
    if mode == "live" and before_start:
        mode_label = f"等待開始（{start} 起自動發文，現在只預覽）"
    else:
        mode_label = {"off": "關閉", "dry-run": "預覽（不會發文）", "live": "實際發文"}[mode]
    if slot is None:  # quiet hours: no API calls, no site check, no issues
        _write_summary([f"## Threads 自動發文｜{today} {now:%H:%M}", f"模式：**{mode_label}**", "",
                        f"現在不在發文時段（每天 {POST_FROM:%H:%M}–23:59），本次不發文。"])
        return 0
    slot_label = {"day": "發今天該發的", "noon": "只發白天的貼文", "evening": "只發晚上的貼文"}[slot]
    lines = [f"## Threads 自動發文｜{today} {now:%H:%M}（{slot_label}）", f"模式：**{mode_label}**", ""]
    if mode == "off":
        _write_summary(lines + ["THREADS_MODE=off，本次不發文。"])
        return 0

    data = load_json(MAYORS_PATH)
    changelog = load_json(CHANGELOG_PATH, []) or []
    manifest = load_json(CARDS_MANIFEST, {}) or {}
    token = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    remember_secret(token)
    remember_secret(os.environ.get("THREADS_APP_SECRET"))
    remember_secret(os.environ.get("THREADS_SECRET_WRITER"))
    notes: list[str] = []
    problems: list[str] = []
    reminders: list[str] = []
    client, user_id, existing = None, "", []

    if token:
        client = ThreadsClient(token)
        try:
            ensure_token(client, notes, problems, reminders)
            me = client.me()
            user_id = me["id"]
            existing = to_existing(client.recent_posts())
            lines.append(f"帳號：@{me.get('username', '?')}（已讀取最近 {len(existing)} 篇貼文，用來避免重複發文）")
        except ThreadsError as exc:
            problems.append(str(exc))
            client = None
    else:
        notes.append("尚未設定 THREADS_ACCESS_TOKEN：只能預覽，並假設帳號還沒有任何貼文。")
    if mode == "live" and client is None:
        problems.append(f"無法連上 Threads，請在 {start} 開始自動發文前處理。" if before_start else "無法連上 Threads，本次沒有發文。")
    site_reminder = None
    if mode == "live" and start and (start - today).days == 1 and not site_public():
        site_reminder = (f"明天（{start}）開始自動發文，但網站目前還不是公開狀態。請在明天 {POST_FROM:%H:%M} 前到 Vercel 關閉部署保護"
                         "（專案 Settings → Deployment Protection → 範圍改回 Standard Protection），否則系統會先暫停發文。")

    posts = [] if before_start else plan(slot, today, existing, data, changelog, manifest)
    blocked = False
    if publish and posts and client is not None and not site_public():
        blocked = True
        problems.append("網站目前不是公開狀態（例如 Vercel 部署保護還開著）。為了不把大家導向打不開的網站，本次先不發文；"
                        "公開後，下一次排程會自動補發。")
    failed = False
    lines.append("")
    if before_start:
        lines.append(f"### 本次不發文：{start} 才開始")
    else:
        lines.append("### 本次貼文" if posts else "### 本次沒有要發的貼文")
    for post in posts:
        bad = check(post)
        if bad:
            problems += bad
            lines.append(f"- ❌ 略過 {post.key}：{'；'.join(bad)}")
            continue
        if publish and not blocked and client is not None:
            image_url = image_url_for(post)
            try:
                try:
                    res = client.publish(user_id, post, image_url)
                except ContainerError as exc:
                    if not image_url:
                        raise
                    post.notes.append(f"附圖貼文失敗（{exc}），改發純文字（附連結預覽）。")
                    res = client.publish(user_id, post, None)
            except ThreadsError as exc:
                failed = True
                problems.append(f"{post.key} 發文失敗：{exc}")
                lines.append(_fmt(post))
                continue
            lines.append(f"- ✅ 已發布 {post.key}：{res['permalink'] or res['id']}")
            if post.reply:
                try:
                    try:
                        rr = client.publish(user_id, post.reply, None, reply_to=res["id"])
                    except ContainerError as exc:  # e.g. reply permission missing → post it on its own
                        notes.append(f"回覆失敗（{exc}），改成獨立貼文。")
                        rr = client.publish(user_id, post.reply, None)
                except ThreadsError as exc:
                    rr = None
                    problems.append(f"{post.reply.key} 發文失敗：{exc}")
                if rr:
                    lines.append(f"- ✅ 已發布 {post.reply.key}：{rr['permalink'] or rr['id']}")
            time.sleep(5)
        lines.append(_fmt(post))

    if not publish:
        first_day = max(today, start) if start else today
        lines += ["", f"### 預覽：從 {first_day} 起 {args.preview_days} 天（假設每篇都順利發出）", "",
                  "| 日期 | 時段 | 貼文 | 字數 |", "|---|---|---|---|"]
        for day, _, p in simulate(first_day, "day", args.preview_days, existing, data, changelog, manifest,
                                  slots=("day",)):
            first = html.escape(p.text.split("\n", 1)[0][:40]).replace("|", "｜")
            lines.append(f"| {day:%m/%d} | {POST_FROM:%H:%M} 後 | {p.key}：{first} | {threads_length(p.text)} |")
    if notes:
        lines += ["", "### 備註"] + [f"- {n}" for n in notes]
    if problems or reminders or site_reminder:
        lines += ["", "### ⚠ 需要處理"] + [f"- {redact(p)}" for p in problems + reminders + ([site_reminder] if site_reminder else [])]
    if mode == "live":  # also while waiting for THREADS_START, so problems surface before go-live day
        if problems:
            open_issue(f"Threads 自動發文需要處理（{today}）",
                       "Threads 自動發文遇到問題：\n\n" + "\n".join(f"- {p}" for p in problems) +
                       "\n\n處理方式請見設定說明。處理好之後可以到 Actions → Threads auto-post → Run workflow 重新執行。")
        if reminders:
            open_issue("Threads 權杖即將到期，請更新", "\n".join(f"- {r}" for r in reminders))
        if site_reminder:
            open_issue(f"明天（{start}）開始自動發文：請先公開網站", site_reminder)
    _write_summary(lines)
    return 1 if (failed or blocked or (mode == "live" and client is None)) else 0


def _parse_date(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value.strip()) if value and value.strip() else None
    except ValueError:
        return None


def _parse_now(value: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(value)
    return t.replace(tzinfo=TW_TZ) if t.tzinfo is None else t.astimezone(TW_TZ)


def window_slot(now: dt.datetime) -> str | None:
    """Slot of a scheduled run from the actual Taiwan time: "day" (post whatever is still due today) or None (quiet)."""
    t = (now.astimezone(TW_TZ) if now.tzinfo else now).time()
    return "day" if t >= POST_FROM else None


def site_public() -> bool:
    """True when the website answers anonymous visitors (not behind Vercel Deployment Protection)."""
    try:
        r = requests.get(f"https://{SITE_HOST}/", timeout=20, allow_redirects=False)
    except requests.RequestException:
        return False
    return r.status_code == 200 and "PromiseTracker" in r.text


def _write_summary(lines: list[str]) -> None:
    text = redact("\n".join(lines)) + "\n"
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    print(text)


if __name__ == "__main__":
    sys.exit(main())
