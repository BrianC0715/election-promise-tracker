"""End-to-end test of the daily run with fake sources and a fake Gemini (no network)."""
import json

import agent.run_daily as rd
from agent.collect import Item
from agent.common import STATUS_ORDER


def make_data():
    mayors = []
    for i in range(22):
        cid = "taipei" if i == 0 else f"c{chr(97 + i)}"
        prefix = "tpe" if i == 0 else f"p{chr(97 + i)}"
        mayors.append({
            "id": cid, "city": "臺北市" if i == 0 else f"縣市{i}", "region": "NORTH", "name": "測試人", "party": "中國國民黨",
            "incumbent": True, "termLabel": "測試", "promiseSource": {"type": "中選會選舉公報", "url": "https://bulletin.cec.gov.tw/x.pdf"},
            "promises": [
                {"id": f"{prefix}-01", "category": "育兒教育", "title": "新生兒臨托券", "target": "", "quote": "新生兒8小時免費臨托券",
                 "keywords": [["臨托券"]], "status": "NOT_STARTED", "progress": 0, "evidence": []},
                {"id": f"{prefix}-02", "category": "交通建設", "title": "自駕交通示範城市", "target": "", "quote": "打造自駕交通示範城市",
                 "keywords": [["自駕"]], "status": "NOT_STARTED", "progress": 0, "evidence": []},
            ],
        })
    return {"meta": {"electionDate": "2026-11-28", "termStart": "2026-12-25", "termEnd": "2030-12-24", "dataVersion": "t",
                     "lastUpdated": "2026-12-02T00:00:00+08:00", "lastRun": None, "lastRunSummary": None}, "mayors": mayors}


class FakeGemini:
    def __init__(self, cfg, api_key=None):
        self.enabled = True
        self.last_ok_model = None
        self.exhausted = {}

    def stats(self):
        return {"calls": 3}

    def generate(self, purpose, prompt, **kw):
        from agent.llm import LLMResult
        self.last_ok_model = f"fake-{purpose}"
        if purpose == "judge":
            out = {"assessments": [
                {"docIndex": 0, "promiseId": "tpe-01", "proposedStatus": "PLANNING", "quote": "成立專案小組，啟動新生兒8小時免費臨托券規劃作業",
                 "eventDate": "2027-01-08", "summary": "市府成立專案小組規劃臨托券", "reason": "正式啟動規劃", "confidence": "high"},
                {"docIndex": 1, "promiseId": "tpe-02", "proposedStatus": "PARTIAL_PILOT", "quote": "自駕巴士今日起於信義區試辦上路",
                 "eventDate": "2027-01-08", "summary": "自駕巴士試辦", "reason": "試辦上路", "confidence": "high"},
                {"docIndex": 1, "promiseId": "tpe-02", "proposedStatus": "PLANNING", "quote": "這句話根本不在原文裡面喔喔喔",
                 "eventDate": "2027-01-08", "summary": "捏造", "reason": "捏造", "confidence": "high"},
            ]}
            return LLMResult(text=json.dumps(out, ensure_ascii=False), model="fake-judge")
        return LLMResult(text=json.dumps({"supports": True, "agreedStatus": "PLANNING", "reason": "符合"}, ensure_ascii=False),
                         model="fake-reviewer")


def patch_paths(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in ("mayors.json", "changelog.json", "seen.json", "queue.json", "run.json", "pending.json")}
    paths["mayors.json"].write_text(json.dumps(make_data(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(rd, "MAYORS_PATH", paths["mayors.json"])
    monkeypatch.setattr(rd, "CHANGELOG_PATH", paths["changelog.json"])
    monkeypatch.setattr(rd, "SEEN_PATH", paths["seen.json"])
    monkeypatch.setattr(rd, "REVIEW_QUEUE_PATH", paths["queue.json"])
    monkeypatch.setattr(rd, "REVIEW_LOG_PATH", tmp_path / "review_log.md")
    monkeypatch.setattr(rd, "RUN_LOG_PATH", paths["run.json"])
    monkeypatch.setattr(rd, "PENDING_PATH", paths["pending.json"])
    monkeypatch.setattr(rd, "FEED_HEALTH_PATH", tmp_path / "feed_health.json")
    import datetime as dt
    monkeypatch.setattr(rd, "today_tw", lambda: dt.date(2027, 1, 10))
    return paths


class DownGemini(FakeGemini):
    def generate(self, purpose, prompt, **kw):
        from agent.llm import LLMUnavailable
        raise LLMUnavailable("daily quota exhausted")


def test_quota_outage_keeps_items_for_retry(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    item = Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/a", title="臨托券規劃啟動", date="2027-01-08",
                text="市府今日宣布成立專案小組，啟動新生兒8小時免費臨托券規劃作業。", tier="A")
    monkeypatch.setattr(rd, "Gemini", DownGemini)
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None: ([item] if cid == "taipei" and item.url not in seen else [], []))
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    pending = json.loads(paths["pending.json"].read_text(encoding="utf-8"))
    assert [p["item"]["url"] for p in pending] == ["https://www.gov.taipei/a"]
    # next day the API works again: the pending item is judged even though its URL is already "seen"
    monkeypatch.setattr(rd, "Gemini", FakeGemini)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    data = json.loads(paths["mayors.json"].read_text(encoding="utf-8"))
    assert data["mayors"][0]["promises"][0]["status"] == "PLANNING"
    assert json.loads(paths["pending.json"].read_text(encoding="utf-8")) == []


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_full_run(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", FakeGemini)

    items = [
        Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/a", title="臨托券規劃啟動", date="2027-01-08",
             text="市府今日宣布成立專案小組，啟動新生兒8小時免費臨托券規劃作業。", tier="A"),
        Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/b", title="自駕巴士", date="2027-01-08",
             text="自駕巴士今日起於信義區試辦上路，市民可免費搭乘。", tier="A"),
        Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/c", title="無關新聞", date="2027-01-08",
             text="市長出席藝文活動。", tier="A"),
    ]
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None: (items if cid == "taipei" else [], []))

    assert rd.main(["--counties", "taipei", "--no-search"]) == 0

    data = load(paths["mayors.json"])
    p1, p2 = data["mayors"][0]["promises"]
    assert p1["status"] == "PLANNING" and p1["progress"] == 25 and p1["evidence"][0]["url"] == "https://www.gov.taipei/a"
    assert p1["evidence"][0]["verifiedBy"] == ["rule-checks", "fake-judge", "fake-reviewer"]
    # the document suggests 試辦 (two stages up): only one stage is applied; the fabricated quote is rejected
    assert p2["status"] == "PLANNING" and [e["url"] for e in p2["evidence"]] == ["https://www.gov.taipei/b"]
    assert p2["evidence"][0]["statusEffect"] == "PLANNING"
    queue = load(paths["queue.json"])
    assert queue["items"] == [] and queue.get("decisions", []) == []  # a fabricated quote is noise, not a decision
    changelog = load(paths["changelog.json"])
    assert [c["to"] for c in changelog] == ["PLANNING", "PLANNING"] and all(c["type"] == "status" for c in changelog)
    seen = load(paths["seen.json"])
    assert set(seen) == {"https://www.gov.taipei/a", "https://www.gov.taipei/b", "https://www.gov.taipei/c"}
    s = data["meta"]["lastRunSummary"]
    assert s["statusChanges"] == 2 and s["awaitingOfficial"] == 0 and s["rejected"] == 1 and s["candidates"] == 2
    assert all(st in STATUS_ORDER for st in (p1["status"], p2["status"]))
    assert data["meta"]["awaitingOfficial"] == 0  # the site's "待官方證實"
    assert "待官方證實（0 項）" in (tmp_path / "review_log.md").read_text(encoding="utf-8")

    # Second run: same items are now "seen" -> nothing new happens.
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None: ([i for i in items if i.url not in seen] if cid == "taipei" else [], []))
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    data2 = load(paths["mayors.json"])
    assert data2["mayors"][0]["promises"][0]["evidence"] == p1["evidence"]


def scripted_gemini(assessments, verdict=None):
    """FakeGemini whose judge returns ``assessments`` (docIndex = position in the run's candidates)."""
    class Scripted(FakeGemini):
        def generate(self, purpose, prompt, **kw):
            from agent.llm import LLMResult
            self.last_ok_model = f"fake-{purpose}"
            if purpose == "judge":
                return LLMResult(text=json.dumps({"assessments": assessments}, ensure_ascii=False), model="fake-judge")
            return LLMResult(text=json.dumps(verdict or {"supports": True, "agreedStatus": "PLANNING", "reason": "符合"},
                                             ensure_ascii=False), model="fake-reviewer")
    return Scripted


MEDIA = Item(county="taipei", feed="中央社地方新聞（媒體線索，須官方證實）", url="https://www.cna.com.tw/news/aloc/202701090001.aspx",
             title="北市啟動臨托券規劃", date="2027-01-09", text="市長今日指示成立專案小組，啟動新生兒8小時免費臨托券規劃。", tier="B")
MEDIA_SAYS = {"docIndex": 0, "promiseId": "tpe-01", "proposedStatus": "PLANNING", "quote": "成立專案小組，啟動新生兒8小時免費臨托券規劃",
              "eventDate": "2027-01-09", "summary": "市長指示規劃臨托券", "reason": "正式啟動規劃", "confidence": "high"}
OFFICIAL = Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/a", title="臨托券規劃啟動", date="2027-01-10",
                text="市府今日宣布成立專案小組，啟動新生兒8小時免費臨托券規劃作業。", tier="A")
OFFICIAL_SAYS = dict(MEDIA_SAYS, quote="成立專案小組，啟動新生兒8小時免費臨托券規劃作業", eventDate="2027-01-10")


def feed_only(monkeypatch, *items):
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None:
                        ([i for i in items if i.url not in seen] if cid == "taipei" else [], []))


def on_day(monkeypatch, day):
    import datetime as dt
    monkeypatch.setattr(rd, "today_tw", lambda: dt.date.fromisoformat(day))


def test_media_report_waits_and_is_settled_by_the_official_document(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([MEDIA_SAYS]))
    feed_only(monkeypatch, MEDIA)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    data = load(paths["mayors.json"])
    assert data["mayors"][0]["promises"][0]["status"] == "NOT_STARTED"  # a media report never changes data by itself
    queue = load(paths["queue.json"])
    assert [q["targetStatus"] for q in queue["items"]] == ["PLANNING"]
    assert data["meta"]["awaitingOfficial"] == 1 and data["meta"]["lastRunSummary"]["awaitingOfficial"] == 1
    log_md = (tmp_path / "review_log.md").read_text(encoding="utf-8")
    assert queue["items"][0]["id"] in log_md and "待官方證實（1 項）" in log_md and "中央社地方新聞：北市啟動臨托券規劃" in log_md

    # next day the city's own press release arrives: it is judged on its own, then the media report is settled
    on_day(monkeypatch, "2027-01-11")
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([OFFICIAL_SAYS]))
    feed_only(monkeypatch, MEDIA, OFFICIAL)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    data = load(paths["mayors.json"])
    p1 = data["mayors"][0]["promises"][0]
    assert p1["status"] == "PLANNING" and [e["tier"] for e in p1["evidence"]] == ["A"]
    queue = load(paths["queue.json"])
    assert queue["items"] == [] and queue["decisions"][0]["result"] == "confirmed"
    assert data["meta"]["awaitingOfficial"] == 0 and data["meta"]["lastRunSummary"]["officialConfirmed"] == 1
    assert "官方已證實" in (tmp_path / "review_log.md").read_text(encoding="utf-8")


def test_unconfirmed_media_report_is_dropped_after_seven_days(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([MEDIA_SAYS]))
    feed_only(monkeypatch, MEDIA)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0  # 2027-01-10
    on_day(monkeypatch, "2027-01-16")
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    assert len(load(paths["queue.json"])["items"]) == 1  # 6 days: still waiting
    on_day(monkeypatch, "2027-01-17")
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    queue, data = load(paths["queue.json"]), load(paths["mayors.json"])
    assert queue["items"] == [] and queue["decisions"][0]["result"] == "dropped"
    assert "7 天內沒有找到政府官方文件證實" in queue["decisions"][0]["reason"]
    p1 = data["mayors"][0]["promises"][0]
    assert p1["status"] == "NOT_STARTED" and p1["evidence"] == []
    assert data["meta"]["awaitingOfficial"] == 0 and data["meta"]["lastRunSummary"]["notConfirmedDropped"] == 1
    assert "未採用" in (tmp_path / "review_log.md").read_text(encoding="utf-8")


def test_manual_ai_verified_approval_with_official_url(tmp_path, monkeypatch):
    import datetime as dt

    import agent.review_cmd as rc
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([MEDIA_SAYS]))
    feed_only(monkeypatch, MEDIA)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    for name, attr in (("mayors.json", "MAYORS_PATH"), ("changelog.json", "CHANGELOG_PATH"), ("queue.json", "REVIEW_QUEUE_PATH")):
        monkeypatch.setattr(rc, attr, paths[name])
    monkeypatch.setattr(rc, "REVIEW_LOG_PATH", tmp_path / "review_log.md")
    monkeypatch.setattr(rc, "today_tw", lambda: dt.date(2027, 1, 11))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    rid = load(paths["queue.json"])["items"][0]["id"]

    # only a government page can confirm a media report
    assert rc.main(["--body", f"/approve {rid} https://www.cna.com.tw/news/x AI查證", "--actor", "owner"]) == 0
    assert len(load(paths["queue.json"])["items"]) == 1
    assert load(paths["mayors.json"])["mayors"][0]["promises"][0]["status"] == "NOT_STARTED"

    official = "https://www.gov.taipei/News_Content.aspx?n=1&s=9"
    assert rc.main(["--body", f"/approve {rid} {official} AI查證", "--actor", "owner"]) == 0
    data, queue = load(paths["mayors.json"]), load(paths["queue.json"])
    p1 = data["mayors"][0]["promises"][0]
    ev = p1["evidence"][0]
    assert p1["status"] == "PLANNING" and ev["statusEffect"] == "PLANNING" and ev["tier"] == "B"
    assert ev["confirmedBy"] == {"url": official} and ev["reviewedBy"] == "ai" and ev["approvedBy"] == "owner"
    assert ev["source"] == "中央社地方新聞"  # maintainer notes in feed names are not shown to readers
    assert "official-confirmation" in ev["verifiedBy"] and "ai-review" in ev["verifiedBy"]
    assert queue["items"] == [] and queue["decisions"][0]["result"] == "approved"
    assert data["meta"]["awaitingOfficial"] == 0
    assert rc.main(["--body", f"/reject {rid}", "--actor", "owner"]) == 0  # already handled: reported, nothing breaks


class NoReviewerGemini(FakeGemini):
    def generate(self, purpose, prompt, **kw):
        if purpose == "reviewer":
            from agent.llm import LLMUnavailable
            raise LLMUnavailable("reviewer quota exhausted")
        return super().generate(purpose, prompt, **kw)


def test_reviewer_outage_is_retried_not_dropped(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", NoReviewerGemini)
    feed_only(monkeypatch, OFFICIAL)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    assert [p["item"]["url"] for p in load(paths["pending.json"])] == [OFFICIAL.url]
    assert load(paths["mayors.json"])["mayors"][0]["promises"][0]["status"] == "NOT_STARTED"
    monkeypatch.setattr(rd, "Gemini", FakeGemini)  # next day the second model is back
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    assert load(paths["mayors.json"])["mayors"][0]["promises"][0]["status"] == "PLANNING"
    assert load(paths["pending.json"]) == []


def test_downgrade_is_logged_not_applied(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([OFFICIAL_SAYS]))
    feed_only(monkeypatch, OFFICIAL)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    on_day(monkeypatch, "2027-01-11")
    later = Item(county="taipei", feed="臺北市政府市府新聞稿", url="https://www.gov.taipei/z", title="臨托券檢討", date="2027-01-11",
                 text="市府表示臨托券規劃暫緩，將重新檢討。", tier="A")
    says = dict(OFFICIAL_SAYS, proposedStatus="NOT_STARTED", quote="臨托券規劃暫緩，將重新檢討", eventDate="2027-01-11")
    monkeypatch.setattr(rd, "Gemini", scripted_gemini([says]))
    feed_only(monkeypatch, OFFICIAL, later)
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    assert load(paths["mayors.json"])["mayors"][0]["promises"][0]["status"] == "PLANNING"
    d = load(paths["queue.json"])["decisions"][0]
    assert d["result"] == "dropped" and d["reason"] == "降級不自動套用" and d["url"] == later.url


def test_media_lead_is_queued_for_every_matching_county(tmp_path, monkeypatch):
    import agent.collect_leads as cl
    mayors_path = tmp_path / "mayors.json"
    mayors_path.write_text(json.dumps(make_data(), ensure_ascii=False), encoding="utf-8")
    feed = {"name": "中央社地方新聞", "type": "rss", "url": "https://feeds.example/cna", "leads": True, "tier": "B"}
    sources_path = tmp_path / "sources.json"
    sources_path.write_text(json.dumps({"feeds": {"taipei": [feed], "cb": [feed]}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cl, "MAYORS_PATH", mayors_path)
    monkeypatch.setattr(cl, "SOURCES_PATH", sources_path)
    monkeypatch.setattr(cl, "SEEN_PATH", tmp_path / "seen.json")
    monkeypatch.setattr(cl, "PENDING_PATH", tmp_path / "pending.json")
    story = "https://www.cna.com.tw/news/aloc/202612010001.aspx"

    def fake_collect(cid, feed, since, seen, sources, max_items):
        if story in seen:
            return [], {"oldUrls": []}
        return [Item(county=cid, feed=feed["name"], url=story, title="兩縣市合推臨托券", date="2026-12-01",
                     text="兩縣市今日宣布合作推出新生兒臨托券。", tier="B")], {"oldUrls": []}

    monkeypatch.setattr(cl, "collect_feed", fake_collect)
    assert cl.main() == 0
    pending = json.loads((tmp_path / "pending.json").read_text(encoding="utf-8"))
    assert sorted(p["item"]["county"] for p in pending) == ["cb", "taipei"]
    assert all(p["lead"] for p in pending)
    # next poll: the story is now seen and queued once per county -> nothing is added
    assert cl.main() == 0
    assert len(json.loads((tmp_path / "pending.json").read_text(encoding="utf-8"))) == 2


def test_feed_that_fails_twice_stops_counting_for_coverage(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    sources = {"tiers": {"A": {"domainSuffixes": [".gov.tw", "gov.taipei"]}},
               "feeds": {"taipei": [{"name": "市府新聞稿", "type": "html", "url": "https://www.gov.taipei/news"}]}}
    src_path = tmp_path / "sources.json"
    src_path.write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(rd, "SOURCES_PATH", src_path)
    monkeypatch.setattr(rd, "FEED_HEALTH_PATH", tmp_path / "feed_health.json")
    failing = [{"county": "taipei", "feed": "市府新聞稿", "url": "https://www.gov.taipei/news", "listed": 0, "new": 0,
                "kept": 0, "error": "list failed: timeout"}]
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None:
                        ([], [dict(s) for s in failing] if cid == "taipei" else []))
    assert rd.main(["--counties", "taipei", "--no-llm"]) == 0
    data = json.loads(paths["mayors.json"].read_text(encoding="utf-8"))
    assert data["mayors"][0]["coverage"]["level"] == "full"  # one failure may be a hiccup
    assert rd.main(["--counties", "taipei", "--no-llm"]) == 0
    data = json.loads(paths["mayors.json"].read_text(encoding="utf-8"))
    assert data["mayors"][0]["coverage"]["level"] == "leads"
    assert data["meta"]["lastRunSummary"]["feedsDown"] == ["taipei:市府新聞稿"]
    # the feed works again -> counts again immediately
    failing[0]["error"] = None
    assert rd.main(["--counties", "taipei", "--no-llm"]) == 0
    data = json.loads(paths["mayors.json"].read_text(encoding="utf-8"))
    assert data["mayors"][0]["coverage"]["level"] == "full"


class HalfDownGemini(FakeGemini):
    """The search model is gone (404) but the judge models work: the health check must still run."""
    def __init__(self, cfg, api_key=None):
        super().__init__(cfg, api_key)
        self.exhausted = {"gemini-2.5-flash-lite": "HTTP 404"}


def test_llm_health_check_runs_even_if_one_model_is_gone(tmp_path, monkeypatch):
    paths = patch_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(rd, "Gemini", HalfDownGemini)
    monkeypatch.setattr(rd, "collect_county", lambda cid, since, seen, src, mx=None: ([], []))
    assert rd.main(["--counties", "taipei", "--no-search"]) == 0
    s = json.loads(paths["mayors.json"].read_text(encoding="utf-8"))["meta"]["lastRunSummary"]
    assert s["llmHealth"]["ok"] is True and s["llmHealth"]["model"] == "fake-judge"
