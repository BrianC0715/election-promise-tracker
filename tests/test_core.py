import datetime as dt

import pytest

from agent.collect import Item
from agent.common import find_dates, normalize_text, quote_in_text, source_tier
from agent.llm import Gemini
from agent.match import candidates_for_county
from agent.review_cmd import parse_command
from agent.validate import finalize, precheck
from agent.validate_data import validate_data

SOURCES = {"tiers": {"A": {"domainSuffixes": [".gov.tw", "gov.taipei"]}, "B": {"domains": ["cna.com.tw"]}}}
TODAY = dt.date(2027, 1, 10)
TERM = dt.date(2026, 12, 25)


def mayor(status="NOT_STARTED", evidence=None, incumbent=True):
    return {
        "id": "taipei", "city": "臺北市", "name": "測試", "party": "中國國民黨", "incumbent": incumbent,
        "promises": [{
            "id": "tpe-01", "title": "新生兒臨托券", "target": "", "quote": "新生兒8小時免費臨托券",
            "keywords": [["臨托券"], ["幼兒園", "補助"]], "status": status, "progress": 0,
            "evidence": evidence or [],
        }],
    }


def item(text="市府今日宣布成立專案小組，啟動新生兒8小時免費臨托券規劃作業，預計明年上路。", url="https://www.gov.taipei/News_Content.aspx?s=1",
         date="2027-01-08", tier="A", title="市府新聞稿"):
    return Item(county="taipei", feed="臺北市政府市府新聞稿", url=url, title=title, date=date, text=text, tier=tier)


def proposal(**kw):
    p = {"promiseId": "tpe-01", "proposedStatus": "PLANNING", "quote": "成立專案小組，啟動新生兒8小時免費臨托券規劃作業",
         "eventDate": "2027-01-08", "summary": "市府成立專案小組規劃臨托券", "reason": "正式啟動規劃", "confidence": "high"}
    p.update(kw)
    return p


# ------------------------------------------------------------------ text & dates
def test_normalize_is_lenient_on_presentation_only():
    assert quote_in_text("臺北市 「好孕」 方案", "台北市好孕方案今日上路")
    assert quote_in_text("ＡＩ算力", "建置AI算力中樞")
    assert not quote_in_text("市府已完成全部工程", "市府今日宣布成立專案小組")


def test_find_dates_gregorian_and_roc():
    assert find_dates("發布日期：115-12-02") == [dt.date(2026, 12, 2)]
    assert find_dates("2026年12月2日 及 2026/12/03") == [dt.date(2026, 12, 2), dt.date(2026, 12, 3)]
    assert find_dates("115年1月5日") == [dt.date(2026, 1, 5)]


@pytest.mark.parametrize("url,tier", [
    ("https://www.gov.taipei/x", "A"), ("https://www.ntpc.gov.tw/a", "A"), ("https://gov.tw/", "A"),
    ("https://fakegov.tw/a", "C"), ("https://www.gov.tw.evil.com/", "C"), ("https://www.cna.com.tw/n", "B"),
    ("https://example.com/", "C"),
])
def test_source_tier(url, tier):
    assert source_tier(url, SOURCES) == tier


# ------------------------------------------------------------------ matching
def test_keyword_groups_require_all_terms():
    m = mayor()
    assert candidates_for_county([item()], m)
    assert not candidates_for_county([item(text="幼兒園招生資訊")], m)  # group needs 幼兒園 AND 補助
    assert candidates_for_county([item(text="幼兒園學費補助加碼")], m)


# ------------------------------------------------------------------ validation
def test_one_step_up_with_verbatim_quote_is_status_change():
    v = precheck(proposal(), mayor(), item(), TODAY, TERM)
    assert v.kind == "status" and v.status_effect == "PLANNING" and not v.pre_term


def test_fabricated_quote_is_rejected():
    v = precheck(proposal(quote="市府已完成臨托券全面上路"), mayor(), item(), TODAY, TERM)
    assert v.kind == "reject"


def test_unknown_promise_low_confidence_and_duplicates_rejected():
    assert precheck(proposal(promiseId="tpe-99"), mayor(), item(), TODAY, TERM).kind == "reject"
    assert precheck(proposal(confidence="low"), mayor(), item(), TODAY, TERM).kind == "reject"
    dup = mayor(evidence=[{"url": item().url}])
    assert precheck(proposal(), dup, item(), TODAY, TERM).kind == "reject"


def test_skipped_stages_are_capped_at_one_stage():
    v = precheck(proposal(proposedStatus="PARTIAL_PILOT"), mayor(), item(), TODAY, TERM)
    assert v.kind == "status" and v.status_effect == "PLANNING" and "capped at one stage" in v.reasons[0]


def test_completed_needs_high_confidence_and_exact_agreement():
    v = precheck(proposal(proposedStatus="COMPLETED"), mayor("PARTIAL_PILOT"), item(), TODAY, TERM)
    assert v.kind == "status" and v.status_effect == "COMPLETED"
    assert finalize(v, proposal(proposedStatus="COMPLETED"), {"supports": True, "agreedStatus": "COMPLETED"}).kind == "status"
    assert finalize(v, proposal(proposedStatus="COMPLETED"), {"supports": True, "agreedStatus": "PARTIAL_PILOT"}).kind == "reject"
    medium = proposal(proposedStatus="COMPLETED", confidence="medium")
    assert precheck(medium, mayor("PARTIAL_PILOT"), item(), TODAY, TERM).kind == "reject"


def test_downgrade_is_never_applied_automatically():
    v = precheck(proposal(proposedStatus="NOT_STARTED"), mayor("PLANNING"), item(), TODAY, TERM)
    assert v.kind == "reject" and v.reasons[0].startswith("downgrade")


def test_pre_term_evidence_never_changes_status():
    v = precheck(proposal(), mayor(), item(date="2026-12-10"), TODAY, TERM)
    assert v.kind == "timeline" and v.pre_term and v.status_effect is None


def test_pre_term_action_of_previous_administration_is_rejected():
    v = precheck(proposal(), mayor(incumbent=False), item(date="2026-12-10"), TODAY, TERM)
    assert v.kind == "reject"


def test_undated_item_without_status_change_is_rejected():
    v = precheck(proposal(proposedStatus="NOT_STARTED", eventDate=""), mayor(), item(date=None), TODAY, TERM)
    assert v.kind == "reject"


def test_media_report_waits_for_official_confirmation_and_untrusted_rejected():
    v = precheck(proposal(), mayor(), item(url="https://www.cna.com.tw/n/1", tier="B"), TODAY, TERM)
    assert v.kind == "confirm" and v.status_effect == "PLANNING"
    skip = precheck(proposal(proposedStatus="PARTIAL_PILOT"), mayor(), item(url="https://www.cna.com.tw/n/1", tier="B"), TODAY, TERM)
    assert skip.kind == "confirm" and skip.status_effect == "PLANNING"  # would only ever move one stage
    same = precheck(proposal(proposedStatus="PLANNING"), mayor("PLANNING"), item(url="https://www.cna.com.tw/n/1", tier="B"), TODAY, TERM)
    assert same.kind == "reject"  # media-only timeline entries are not published
    assert precheck(proposal(), mayor(), item(url="https://blog.example.com/1", tier="C"), TODAY, TERM).kind == "reject"


def test_dates_validated():
    assert precheck(proposal(), mayor(), item(date="2027-02-01"), TODAY, TERM).kind == "reject"  # future
    v = precheck(proposal(eventDate=""), mayor(), item(date=None), TODAY, TERM)
    assert v.kind == "reject" and v.reasons == ["publication date unknown"]


def test_finalize_requires_reviewer_agreement():
    v = precheck(proposal(), mayor(), item(), TODAY, TERM)
    assert finalize(v, proposal(), {"supports": True, "agreedStatus": "PLANNING"}).kind == "status"
    assert finalize(v, proposal(), {"supports": False, "agreedStatus": "NOT_STARTED"}).kind == "reject"
    assert finalize(v, proposal(), {"supports": True, "agreedStatus": "NOT_STARTED"}).kind == "reject"
    # the reviewer sees even more progress: the document proves at least the one stage we apply
    assert finalize(v, proposal(), {"supports": True, "agreedStatus": "LEGISLATION_PROCUREMENT"}).kind == "status"
    assert finalize(v, proposal(), {"supports": True, "agreedStatus": "???"}).kind == "reject"
    assert finalize(v, proposal(), None).kind == "retry"  # second model unavailable: judged again tomorrow
    t = precheck(proposal(), mayor(), item(date="2026-12-10"), TODAY, TERM)
    assert finalize(t, proposal(), {"supports": False, "agreedStatus": "NOT_STARTED"}).kind == "reject"


# ------------------------------------------------------------------ data & commands
def test_repository_data_is_valid():
    from agent.common import MAYORS_PATH, load_json
    assert validate_data(load_json(MAYORS_PATH)) == []


def test_status_without_evidence_is_invalid():
    from agent.common import MAYORS_PATH, load_json
    data = load_json(MAYORS_PATH)
    p = data["mayors"][0]["promises"][0]
    p["status"], p["progress"], p["evidence"] = "PLANNING", 25, []
    assert any("no supporting evidence" in e for e in validate_data(data))


def test_parse_review_command():
    a, r = parse_command("/approve r20270110-01 r20270110-02\n/reject r20270110-03")
    assert a == ["r20270110-01", "r20270110-02"] and r == ["r20270110-03"]
    assert parse_command("thanks!") == ([], [])


def test_parse_official_urls_and_ai_marker():
    from agent.review_cmd import is_ai_review, parse_official_urls
    body = ("/approve r20270110-01 https://www.yunlin.gov.tw/News_Content.aspx?n=1244&s=618200 "
            "r20270110-02 https://www.yunlin.gov.tw/News_Content.aspx?n=1244&s=618200， r20270110-03 AI查證\n"
            "/reject r20270110-04 https://www.gov.taipei/x")
    urls = parse_official_urls(body)
    assert urls == {"r20270110-01": "https://www.yunlin.gov.tw/News_Content.aspx?n=1244&s=618200",
                    "r20270110-02": "https://www.yunlin.gov.tw/News_Content.aspx?n=1244&s=618200"}
    assert is_ai_review(body) and is_ai_review("/reject r20270110-04 ai 查證") and not is_ai_review("/approve r20270110-01")


def test_daily_quota_detection():
    err = {"error": {"code": 429, "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                                "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}
    assert Gemini._is_daily_quota(err)
    minute = {"error": {"code": 429, "details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                                                 {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "21s"}]}}
    assert not Gemini._is_daily_quota(minute)
    assert Gemini._retry_delay(minute) == 22.0


def test_coverage_levels():
    from agent.common import coverage_for
    cfg = {"tiers": {"A": {"domainSuffixes": [".gov.tw"]}, "B": {"domains": ["cna.com.tw"]}},
           "notes": {"bureau": "portal unreachable", "media": "portal unreachable"},
           "feeds": {
               "full": [{"name": "縣府新聞", "url": "https://www.example.gov.tw/news"}],
               "bureau": [{"name": "縣府新聞", "url": "https://www.bureau.gov.tw/news", "disabled": True},
                          {"name": "衛生局新聞", "url": "https://health.bureau.gov.tw/news"},
                          {"name": "縣府新聞（待驗證）", "url": "https://www2.bureau.gov.tw/rss", "probe": True}],
               "media": [{"name": "日報", "url": "https://news.media.gov.tw/1", "tier": "B"},
                         {"name": "中央社", "url": "https://www.cna.com.tw/rss", "tier": "B", "leads": True}],
           }}
    assert coverage_for("full", cfg)["level"] == "full"
    partial = coverage_for("bureau", cfg)
    assert partial["level"] == "partial" and "衛生局新聞" in partial["note"] and "待驗證" not in partial["note"]
    assert coverage_for("media", cfg)["level"] == "leads"
    assert coverage_for("unknown", cfg)["level"] == "leads"


def test_coverage_ignores_feeds_that_keep_failing():
    from agent.common import coverage_for
    cfg = {"tiers": {"A": {"domainSuffixes": [".gov.tw"]}},
           "feeds": {"x": [{"name": "縣府新聞", "url": "https://www.x.gov.tw/rss"},
                           {"name": "中央社", "url": "https://www.cna.com.tw/rss", "tier": "B", "leads": True}]}}
    assert coverage_for("x", cfg)["level"] == "full"
    assert coverage_for("x", cfg, {"https://www.x.gov.tw/rss"})["level"] == "leads"
