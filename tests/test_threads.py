import datetime as dt
import json
from pathlib import Path

import pytest

from agent import threads_post as tp
from agent.threads_content import (COUNTY_TAGS, FEEDBACK_TEXT, MAX_LEN, METHOD_TEXT, ZERO_TEXT, card_fingerprint,
                                   county_post, county_text, daily_progress_post, inauguration_text, launch_text,
                                   series_mark, threads_length, valid_topic, weekly_post)

ROOT = Path(__file__).resolve().parent.parent
DATA = json.loads((ROOT / "data" / "mayors.json").read_text(encoding="utf-8"))
SITE_POST = "https://election-promise-tracker.vercel.app/"
D = dt.date


def pre_term_data():
    """The data as it was before the term started (every promise NOT_STARTED): the live file keeps changing."""
    data = json.loads(json.dumps(DATA))
    for m in data["mayors"]:
        for p in m["promises"]:
            p["status"] = "NOT_STARTED"
    return data


def ex(text, day):
    return tp.Existing(text, day)


def entry(day, county="taipei", typ="status", frm="NOT_STARTED", to="PLANNING", title="成立臺北市消費者保護基金會"):
    return {"date": day, "time": f"{day}T07:10:00+08:00", "county": county, "city": "臺北市", "mayor": "蔣萬安",
            "promiseId": "tpe-06", "promiseTitle": title, "type": typ, "from": frm, "to": to,
            "url": "https://www.gov.taipei/x", "source": "臺北市政府", "summary": ""}


# ------------------------------------------------------------------ texts
def test_every_county_post_fits_and_links_to_its_county():
    total = len(DATA["mayors"])
    for i, m in enumerate(DATA["mayors"], 1):
        text = county_text(i, total, m)
        assert threads_length(text) <= MAX_LEN, m["id"]
        assert text.startswith(series_mark(i, total))
        assert f"{SITE_POST}#{m['id']}" in text
        assert valid_topic(COUNTY_TAGS[m["id"]])
        for p in m["promises"]:
            assert p["title"] in text


def test_coverage_notice_follows_the_data():
    m = json.loads(json.dumps(DATA["mayors"][0]))
    m["coverage"] = {"level": "leads"}
    assert "政府網站目前無法自動讀取" in county_text(1, 22, m)
    m["coverage"] = {"level": "full"}
    assert "※" not in county_text(1, 22, m)


def test_fixed_posts_fit():
    for text in (launch_text(DATA, D(2026, 12, 4)), launch_text(DATA, D(2026, 12, 25)), launch_text(DATA, D(2027, 1, 4)),
                 METHOD_TEXT, FEEDBACK_TEXT, ZERO_TEXT, inauguration_text(DATA)):
        assert threads_length(text) <= MAX_LEN
    assert "12/25 就要上任" in launch_text(DATA, D(2026, 12, 4))
    assert "已在 12/25 上任" in launch_text(DATA, D(2027, 1, 4))


def test_threads_length_counts_emoji_as_bytes():
    assert threads_length("政見") == 2
    assert threads_length("👉") == 4
    assert threads_length("1️⃣") == 7


# ------------------------------------------------------------------ schedule
def test_empty_account_starts_with_launch_then_one_county_per_evening():
    day = D(2026, 12, 4)
    first = tp.plan("noon", day, [], DATA, [], {})
    assert [p.key for p in first] == ["launch"] and first[0].reply.key == "method"
    seen = [ex(first[0].text, day)]
    evening = tp.plan("evening", day, seen, DATA, [], {})
    assert [p.key for p in evening] == ["county:1"]
    seen.append(ex(evening[0].text, day))
    assert tp.plan("evening", day, seen, DATA, [], {}) == []  # re-run of the same evening posts nothing


def test_launch_posted_by_hand_is_recognised():
    seen = [ex(f"我自己先發了：{SITE_POST}", D(2026, 12, 3))]
    assert [p.key for p in tp.plan("evening", D(2026, 12, 4), seen, DATA, [], {})] == ["county:1"]


def test_simulation_posts_each_county_once_in_site_order_and_dated_posts_on_time():
    sim = tp.simulate(D(2026, 12, 4), "noon", 28, [], pre_term_data(), [], {})
    keys = [p.key for _, _, p in sim]
    assert len(keys) == len(set(keys))
    assert [k for k in keys if k.startswith("county:")] == [f"county:{i}" for i in range(1, 23)]
    when = {p.key: (d, s) for d, s, p in sim}
    assert when["launch"] == (D(2026, 12, 4), "noon")
    assert when["county:22"] == (D(2026, 12, 25), "evening")
    assert when["feedback"] == (D(2026, 12, 6), "noon")
    assert when["zero"] == (D(2026, 12, 10), "noon")
    assert when["inauguration"] == (D(2026, 12, 25), "noon")


def test_late_start_keeps_the_series_going_after_inauguration():
    sim = tp.simulate(D(2026, 12, 20), "evening", 15, [], pre_term_data(), [], {})
    counties = [p.key for _, _, p in sim if p.key.startswith("county:")]
    assert counties[:2] == ["county:1", "county:2"] and len(counties) == 14
    assert "zero" in [p.key for _, _, p in sim]  # still before 12/25 → the "why 0%" post goes out


def test_zero_post_only_while_everything_is_not_started():
    data = json.loads(json.dumps(DATA))
    data["mayors"][0]["promises"][0]["status"] = "PLANNING"
    seen = [ex(SITE_POST, D(2026, 12, 4)), ex(FEEDBACK_TEXT, D(2026, 12, 6))]
    assert all(p.key != "zero" for p in tp.plan("noon", D(2026, 12, 10), seen, data, [], {}))


def test_inauguration_post_only_on_the_day():
    seen = [ex(SITE_POST, D(2026, 12, 4)), ex(FEEDBACK_TEXT, D(2026, 12, 6))]
    assert all(p.key != "inauguration" for p in tp.plan("noon", D(2026, 12, 26), seen, DATA, [], {}))
    # noon run missed on 12/25 → the evening run catches up
    assert "inauguration" in [p.key for p in tp.plan("evening", D(2026, 12, 25), seen, DATA, [], {})]


def test_launch_period_posts_never_restart_later():
    # a year later the old series posts have scrolled out of the 500 posts read back: nothing may start over
    seen = [ex(SITE_POST, D(2027, 6, 1))]
    assert tp.plan("noon", D(2027, 6, 2), seen, DATA, [], {}) == []
    assert tp.plan("evening", D(2027, 6, 2), seen, DATA, [], {}) == []


# ------------------------------------------------------------------ progress posts
def test_daily_progress_post_only_when_a_stage_changed():
    day = D(2027, 1, 5)
    assert daily_progress_post(day, [entry("2027-01-05", typ="evidence", to="NOT_STARTED")]) is None
    post = daily_progress_post(day, [entry("2027-01-05"), entry("2027-01-05", typ="evidence", to="NOT_STARTED")])
    assert "成立臺北市消費者保護基金會：尚未啟動 → 規劃研議中" in post.text
    assert "另新增 1 筆官方佐證" in post.text
    assert post.link.endswith("#taipei")


def test_progress_post_stays_within_limit_with_many_changes():
    post = daily_progress_post(D(2027, 1, 5), [entry("2027-01-05", title="很長的政見標題" * 4) for _ in range(30)])
    assert threads_length(post.text) <= MAX_LEN and "另有" in post.text


def test_evening_after_the_series_posts_progress_once():
    seen = [ex(SITE_POST, D(2026, 12, 4))] + [ex(series_mark(i, 22), D(2026, 12, 4)) for i in range(1, 23)]
    log = [entry("2027-01-05")]
    first = tp.plan("evening", D(2027, 1, 5), seen, DATA, log, {})
    assert [p.key for p in first] == ["progress:2027-01-05"]
    seen.append(ex(first[0].text, D(2027, 1, 5)))
    assert tp.plan("evening", D(2027, 1, 5), seen, DATA, log, {}) == []


def test_weekly_recap_covers_last_monday_to_sunday():
    post = weekly_post(D(2027, 1, 4), [entry("2026-12-29"), entry("2027-01-04")])
    assert post.text.startswith("【政見進度週報】12/28–1/3")
    assert "上週有 1 項政見的進度變動" in post.text
    assert weekly_post(D(2027, 1, 4), []) is None


# ------------------------------------------------------------------ cards & safety
def test_stale_card_falls_back_to_text():
    m = DATA["mayors"][0]
    good = {m["id"]: {"file": "01_taipei.jpg", "fingerprint": card_fingerprint(m)}}
    stale = {m["id"]: {"file": "01_taipei.jpg", "fingerprint": "0000"}}
    assert county_post(1, m, 22, good).image_file == "01_taipei.jpg"
    post = county_post(1, m, 22, stale)
    assert post.image_file is None and post.notes and post.link.endswith("#taipei")


def test_redact_hides_tokens():
    tp.remember_secret("SECRET123")
    assert "SECRET123" not in tp.redact("GET me?access_token=SECRET123&x=1 failed")
    assert "abc" not in tp.redact("https://graph.threads.net/x?client_secret=abc&grant_type=y")


# ------------------------------------------------------------------ end-to-end against a fake Threads API
class FakeResp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.ok, self.text = status < 400, json.dumps(body)

    def json(self):
        return self._body


class FakeThreads:
    """Just enough of graph.threads.net to run one bot pass."""

    def __init__(self, posts=None, days_left=50, issued_days_ago=10):
        import time as _t
        now = _t.time()
        self.debug = {"is_valid": True, "expires_at": now + days_left * 86400, "issued_at": now - issued_days_ago * 86400,
                      "scopes": ["threads_basic", "threads_content_publish"]}
        self.posts, self.calls, self.n, self.broken = posts or [], [], 0, set()

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.calls.append(("GET", url, params))
        path = url.split("graph.threads.net/", 1)[1]
        if path == "v1.0/debug_token":
            return FakeResp(200, {"data": self.debug})
        if path == "refresh_access_token":
            return FakeResp(200, {"access_token": "NEW_TOKEN_456", "token_type": "bearer", "expires_in": 5183944})
        if path == "v1.0/me":
            return FakeResp(200, {"id": "42", "username": "promisetracker.tw"})
        if path == "v1.0/me/threads":
            return FakeResp(200, {"data": self.posts})
        if path.startswith("v1.0/c"):
            if path[5:] in self.broken:
                return FakeResp(200, {"id": path[5:], "status": "ERROR", "error_message": "media download failed"})
            return FakeResp(200, {"id": path[5:], "status": "FINISHED"})
        if path.startswith("v1.0/m"):
            return FakeResp(200, {"id": path[5:], "permalink": f"https://www.threads.com/@promisetracker.tw/post/{path[5:]}"})
        return FakeResp(404, {"error": {"message": "unknown path"}})

    def post(self, url, data=None, timeout=None):
        data = dict(data or {})
        self.calls.append(("POST", url, data))
        if url.endswith("/threads"):
            self.n += 1
            return FakeResp(200, {"id": f"c{self.n}"})
        if url.endswith("/threads_publish"):
            return FakeResp(200, {"id": "m" + data["creation_id"][1:]})
        return FakeResp(404, {"error": {"message": "unknown path"}})


def run_bot(monkeypatch, tmp_path, fake, argv, env=None, public=True, issues=None):
    monkeypatch.setattr(tp.ThreadsClient, "__init__", lambda self, token: (setattr(self, "token", token), setattr(self, "s", fake))[0])
    monkeypatch.setattr(tp.time, "sleep", lambda s: None)
    monkeypatch.setattr(tp.requests, "head", lambda url, **kw: FakeResp(200, {}, {"content-type": "image/jpeg"}))
    monkeypatch.setattr(tp, "site_public", lambda: public)
    monkeypatch.setattr(tp, "open_issue", lambda title, body: (issues if issues is not None else []).append(title))
    summary = tmp_path / "summary.md"
    for k in ("GITHUB_TOKEN", "THREADS_SECRET_WRITER", "THREADS_APP_SECRET", "GITHUB_ACTIONS", "THREADS_START"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "TOKEN_ABC_123")
    monkeypatch.setenv("THREADS_MODE", "live")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    code = tp.main(argv)
    return code, summary.read_text(encoding="utf-8")


def published(fake):
    return [c[2] for c in fake.calls if c[0] == "POST" and c[1].endswith("/threads")]


def test_live_launch_posts_image_then_method_as_reply(monkeypatch, tmp_path):
    fake = FakeThreads()
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "noon", "--today", "2026-12-04"])
    assert code == 0
    first, reply = published(fake)
    assert first["media_type"] == "IMAGE" and first["image_url"].endswith("/og-image.jpg") and first["topic_tag"] == "九合一"
    assert reply["reply_to_id"] == "m1" and reply["media_type"] == "TEXT" and "網站怎麼判斷" in reply["text"]
    assert "已發布 launch" in summary and "TOKEN_ABC_123" not in summary


def test_live_evening_posts_next_county_with_card(monkeypatch, tmp_path):
    fake = FakeThreads(posts=[{"id": "m1", "text": f"開站 {SITE_POST}", "timestamp": "2026-12-04T04:31:00+0000"}])
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "evening", "--today", "2026-12-04"])
    assert code == 0
    (post,) = published(fake)
    assert post["media_type"] == "IMAGE" and post["topic_tag"] == "台北"
    assert post["image_url"].startswith("https://raw.githubusercontent.com/") and post["image_url"].endswith("/01_taipei.jpg")
    assert post["text"].startswith("【22 縣市政見追蹤 1/22】臺北市") and post["alt_text"].startswith("臺北市蔣萬安")


def test_token_is_refreshed_saved_and_never_printed(monkeypatch, tmp_path):
    saved = {}

    def fake_run(cmd, input=None, **kw):
        saved["cmd"], saved["value"], saved["pat"] = cmd, input, kw["env"]["GH_TOKEN"]
        return type("R", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(tp.subprocess, "run", fake_run)
    fake = FakeThreads(posts=[{"id": "m1", "text": SITE_POST, "timestamp": "2026-12-04T04:31:00+0000"}],
                       days_left=20, issued_days_ago=40)
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "evening", "--today", "2026-12-05"],
                            env={"THREADS_SECRET_WRITER": "PAT_789", "GITHUB_REPOSITORY": "owner/repo"})
    assert code == 0
    assert saved["value"] == "NEW_TOKEN_456" and saved["pat"] == "PAT_789"
    assert saved["cmd"][:4] == ["gh", "secret", "set", "THREADS_ACCESS_TOKEN"]
    assert published(fake)[0]["access_token"] == "NEW_TOKEN_456"  # posts with the refreshed token
    for secret in ("TOKEN_ABC_123", "NEW_TOKEN_456", "PAT_789"):
        assert secret not in summary


def test_dry_run_never_publishes(monkeypatch, tmp_path):
    fake = FakeThreads()
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "noon", "--today", "2026-12-04"],
                            env={"THREADS_MODE": "dry-run"})
    assert code == 0 and published(fake) == []
    assert "預覽：從 2026-12-04 起 7 天" in summary and "county:1" in summary


def test_image_meta_cannot_fetch_is_retried_as_text_without_double_posting(monkeypatch, tmp_path):
    fake = FakeThreads(posts=[{"id": "m0", "text": SITE_POST, "timestamp": "2026-12-04T04:31:00+0000"}])
    fake.broken = {"c1"}
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "evening", "--today", "2026-12-04"])
    assert code == 0
    first, second = published(fake)
    assert first["media_type"] == "IMAGE" and second["media_type"] == "TEXT"
    assert f"{SITE_POST}#taipei" in second["text"]  # the link card comes from the URL in the text
    assert second.get("link_attachment", SITE_POST).split("#")[0] == SITE_POST
    assert sum(1 for c in fake.calls if c[1].endswith("/threads_publish")) == 1
    assert "改發純文字" in summary


# ------------------------------------------------------------------ going live on inauguration day (THREADS_START)
def test_county_post_after_inauguration_shows_current_stage():
    m = json.loads(json.dumps(DATA["mayors"][0]))
    m["promises"][0]["status"] = "PLANNING"
    before = county_text(1, 22, m, D(2026, 12, 20))
    after = county_text(1, 22, m, D(2026, 12, 26))
    assert "目前進度" not in before and "12/25 就職後" in before
    assert f"目前進度：1 項規劃研議中、{len(m['promises']) - 1} 項尚未啟動" in after and "12/25 就職後" not in after
    assert threads_length(after) <= MAX_LEN


def test_inauguration_day_launch_replaces_the_separate_inauguration_post():
    day, data = D(2026, 12, 25), pre_term_data()
    (launch,) = tp.plan("noon", day, [], data, [], {})
    assert launch.text.startswith("今天 22 位縣市長宣誓就職") and "尚未啟動" in launch.text
    seen = [ex(launch.text, day)]
    assert [p.key for p in tp.plan("evening", day, seen, data, [], {})] == ["county:1"]


def test_series_starting_on_inauguration_day():
    sim = tp.simulate(D(2026, 12, 25), "noon", 25, [], DATA, [], {})
    when = {p.key: (d, s) for d, s, p in sim}
    assert when["launch"] == (D(2026, 12, 25), "noon")
    assert when["county:1"] == (D(2026, 12, 25), "evening") and when["county:22"] == (D(2027, 1, 15), "evening")
    assert when["feedback"] == (D(2026, 12, 26), "noon")
    assert "zero" not in when and "inauguration" not in when


def test_waiting_for_start_date_never_publishes(monkeypatch, tmp_path):
    fake = FakeThreads()
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "noon", "--today", "2026-12-10"],
                            env={"THREADS_START": "2026-12-25"})
    assert code == 0 and published(fake) == []
    assert "等待開始" in summary and "預覽：從 2026-12-25 起" in summary and "launch" in summary


def test_go_live_day_posts_the_launch(monkeypatch, tmp_path):
    fake = FakeThreads()
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "noon", "--today", "2026-12-25"],
                            env={"THREADS_START": "2026-12-25"})
    assert code == 0
    first, reply = published(fake)
    assert first["text"].startswith("今天 22 位縣市長宣誓就職") and reply["reply_to_id"] == "m1"


def test_never_posts_while_the_site_is_locked(monkeypatch, tmp_path):
    fake, issues = FakeThreads(), []
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "noon", "--today", "2026-12-25"],
                            env={"THREADS_START": "2026-12-25"}, public=False, issues=issues)
    assert code == 1 and published(fake) == []
    assert "網站目前不是公開狀態" in summary and issues == ["Threads 自動發文需要處理（2026-12-25）"]


def test_reminder_the_day_before_if_the_site_is_still_locked(monkeypatch, tmp_path):
    fake, issues = FakeThreads(), []
    code, _ = run_bot(monkeypatch, tmp_path, fake, ["--slot", "evening", "--today", "2026-12-24"],
                      env={"THREADS_START": "2026-12-25"}, public=False, issues=issues)
    assert code == 0 and published(fake) == []
    assert issues == ["明天（2026-12-25）開始自動發文：請先公開網站"]


# ------------------------------------------------------------------ scheduled runs go by the actual Taiwan time
# These describe the single daily window. They are skipped until agent/threads_post.py has it, so this file can be
# updated on GitHub before the program without a failing CI run in between.
daily_window = pytest.mark.skipif(not hasattr(tp, "POST_FROM"), reason="agent/threads_post.py not updated yet")


def tw(h, m, day=25):
    return dt.datetime(2026, 12, day, h, m, tzinfo=tp.TW_TZ)


@daily_window
def test_window_slot_follows_taiwan_time():
    def at(t, minutes=0):
        return dt.datetime.combine(D(2026, 12, 26), t, tzinfo=tp.TW_TZ) + dt.timedelta(minutes=minutes)
    assert tp.window_slot(tw(0, 28)) is None and tp.window_slot(tw(5, 30)) is None
    assert tp.window_slot(at(tp.POST_FROM, -1)) is None and tp.window_slot(at(tp.POST_FROM)) == "day"
    for h, m in ((9, 38), (16, 53), (23, 59)):  # hours GitHub has been starting the workflow, and the last minute
        assert tp.window_slot(tw(h, m)) == "day"
    # GitHub runs on UTC: 16:28 UTC on 12/25 is 00:28 on 12/26 in Taiwan → quiet
    assert tp.window_slot(dt.datetime(2026, 12, 25, 16, 28, tzinfo=dt.timezone.utc)) is None


def test_late_run_after_midnight_stays_quiet(monkeypatch, tmp_path):
    # the "20:30" run of 12/24 tends to start around 01:30 on 12/25, while the site is still locked: no false alarm
    fake, issues = FakeThreads(), []
    code, summary = run_bot(monkeypatch, tmp_path, fake, ["--slot", "window", "--now", "2026-12-25T01:30"],
                            env={"THREADS_START": "2026-12-25"}, public=False, issues=issues)
    assert code == 0 and fake.calls == [] and issues == []
    assert "不在發文時段" in summary


@daily_window
def test_go_live_day_by_the_clock(monkeypatch, tmp_path):
    monkeypatch.setattr(tp, "CHANGELOG_PATH", tmp_path / "no-changelog.json")
    env = {"THREADS_START": "2026-12-25"}
    fake = FakeThreads()
    code, _ = run_bot(monkeypatch, tmp_path, fake, ["--slot", "window", "--now", "2026-12-25T09:38"], env=env)
    launch, reply = published(fake)  # a run that posts the launch posts nothing else
    assert code == 0 and launch["text"].startswith("今天 22 位縣市長宣誓就職") and reply["reply_to_id"] == "m1"
    # the next run that day (GitHub's ~16:50 one): the first county; the launch already was the day's dated post
    fake = FakeThreads(posts=[{"id": "m1", "text": launch["text"], "timestamp": "2026-12-25T01:38:00+0000"}])
    code, _ = run_bot(monkeypatch, tmp_path, fake, ["--slot", "window", "--now", "2026-12-25T16:53"], env=env)
    (county,) = published(fake)
    assert code == 0 and county["text"].startswith("【22 縣市政見追蹤 1/22】")


@daily_window
def test_one_run_a_day_posts_everything_due_once():
    day = D(2026, 12, 26)
    seen = [ex(launch_text(DATA, D(2026, 12, 25)), D(2026, 12, 25))]
    log = [entry("2026-12-26")]
    first = tp.plan("day", day, seen, DATA, log, {})
    assert [p.key for p in first] == ["feedback", "county:1", "progress:2026-12-26"]
    seen += [ex(p.text, day) for p in first]
    assert tp.plan("day", day, seen, DATA, log, {}) == []  # later runs that day: nothing left
    assert [p.key for p in tp.plan("day", day + dt.timedelta(days=1), seen, DATA, log, {})] == ["county:2"]


def test_manual_run_has_no_quiet_hours(monkeypatch, tmp_path):
    fake = FakeThreads()
    code, _ = run_bot(monkeypatch, tmp_path, fake, ["--slot", "auto", "--now", "2026-12-25T09:30"],
                      env={"THREADS_START": "2026-12-25"})
    assert code == 0 and published(fake)[0]["text"].startswith("今天 22 位縣市長宣誓就職")


def test_one_dated_post_a_day_and_the_weekly_recap_goes_first():
    monday = D(2026, 12, 28)
    seen = [ex(SITE_POST, D(2026, 12, 25))]  # feedback call still pending (say, no afternoon run on 12/26–27)
    log = [entry("2026-12-26")]
    first = tp.plan("noon", monday, seen, DATA, log, {})
    assert [p.key for p in first] == ["weekly:2026-12-21"]
    seen.append(ex(first[0].text, monday))
    assert tp.plan("noon", monday, seen, DATA, log, {}) == []  # a second afternoon run posts nothing more
    assert [p.key for p in tp.plan("noon", monday + dt.timedelta(days=1), seen, DATA, log, {})] == ["feedback"]


# ------------------------------------------------------------------ 12/26: Threads rejected link_attachment ".../#newtaipei"
@pytest.mark.skipif(not hasattr(tp, "link_attachment_for"), reason="agent/threads_post.py not updated yet")
def test_text_posts_rely_on_the_link_in_their_text(monkeypatch, tmp_path):
    log = tmp_path / "changelog.json"
    log.write_text(json.dumps([entry("2026-12-26", county="newtaipei")], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tp, "CHANGELOG_PATH", log)
    posts = [{"id": "m1", "text": launch_text(DATA, D(2026, 12, 25)), "timestamp": "2026-12-25T01:01:00+0000"},
             {"id": "m2", "text": FEEDBACK_TEXT, "timestamp": "2026-12-26T03:10:00+0000"},
             {"id": "m3", "text": series_mark(1, 22) + "臺北市", "timestamp": "2026-12-26T03:10:30+0000"}]
    fake = FakeThreads(posts=posts)
    code, _ = run_bot(monkeypatch, tmp_path, fake, ["--slot", "auto", "--now", "2026-12-26T11:20"],
                      env={"THREADS_START": "2026-12-25"})
    (progress,) = published(fake)  # feedback and the day's county are already up: only the progress post is left
    assert code == 0 and progress["media_type"] == "TEXT" and "link_attachment" not in progress
    assert progress["text"].startswith("【今日政見進度】2026/12/26") and f"{SITE_POST}#newtaipei" in progress["text"]
    no_link_in_text = tp.Post(key="x", text="沒有網址", link=f"{SITE_POST}#taipei")
    assert tp.link_attachment_for(no_link_in_text) == SITE_POST
