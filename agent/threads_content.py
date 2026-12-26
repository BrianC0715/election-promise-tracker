"""Threads post texts, built only from the site's own data (data/mayors.json, data/changelog.json).

No AI writes these posts: each one is a fixed template filled with the site's data, so a post can never
claim more than the site itself shows.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field

SITE = "https://election-promise-tracker.vercel.app/"
SITE_HOST = "election-promise-tracker.vercel.app"
FORM = "https://forms.gle/6yzv7FMX8TPPnpZQ7"
TERM_START = dt.date(2026, 12, 25)
MAX_LEN = 500  # Threads post limit (emoji count as their UTF-8 bytes)

# Same wording as the site's stage filter.
STATUS_LABEL = {
    "NOT_STARTED": "尚未啟動",
    "PLANNING": "規劃研議中",
    "LEGISLATION_PROCUREMENT": "預算/審議推進中",
    "PARTIAL_PILOT": "部分落實/試辦中",
    "COMPLETED": "已落實/達成指標",
}

# One topic tag per post: the name locals actually use for their city/county.
COUNTY_TAGS = {
    "taipei": "台北", "newtaipei": "新北", "taoyuan": "桃園", "taichung": "台中", "tainan": "台南",
    "kaohsiung": "高雄", "keelung": "基隆", "hsinchu_city": "新竹", "hsinchu_county": "新竹",
    "miaoli": "苗栗", "changhua": "彰化", "nantou": "南投", "yunlin": "雲林", "chiayi_city": "嘉義",
    "chiayi_county": "嘉義", "pingtung": "屏東", "yilan": "宜蘭", "hualien": "花蓮", "taitung": "台東",
    "penghu": "澎湖", "kinmen": "金門", "lienchiang": "馬祖",
}
DEFAULT_TAG = "政見追蹤"
LAUNCH_TAG = "九合一"

# First lines / phrases used to recognise posts that are already on the account (posted by the bot or by hand).
LAUNCH_MARK = "未來四年持續追蹤他們的政見做到哪裡"
FEEDBACK_MARK = "需要大家幫忙抓錯"
ZERO_MARK = "為什麼現在每項政見都是 0%"
INAUGURATION_MARK = "宣誓就職，政見追蹤正式開始計算"


@dataclass
class Post:
    key: str                      # "launch", "county:5", "feedback", "progress:2026-12-27", ...
    text: str
    topic: str | None = None
    image_file: str | None = None  # card file name under threads/cards/
    alt_text: str | None = None
    link: str | None = None        # link preview for text-only posts
    reply: "Post | None" = None    # posted as a reply right after this post
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ helpers
def threads_length(text: str) -> int:
    """Length as Threads counts it (conservative): emoji and symbols count as their UTF-8 bytes."""
    n = 0
    for ch in text:
        cp = ord(ch)
        if cp >= 0x1F000 or 0x2190 <= cp <= 0x2BFF or cp in (0x200D, 0xFE0F, 0x20E3):
            n += len(ch.encode("utf-8"))
        else:
            n += 1
    return n


def valid_topic(tag: str | None) -> bool:
    return tag is None or (0 < len(tag) <= 50 and not re.search(r"[.&]", tag))


def label(status: str) -> str:
    return STATUS_LABEL.get(status, status)


def card_fingerprint(m: dict) -> str:
    """Everything printed on a county card; a card is only used while this still matches the data."""
    payload = [m["city"], m["name"], m["party"], bool(m["incumbent"]), m.get("termLabel", ""),
               [p["title"] for p in m["promises"]]]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def promise_count(data: dict) -> int:
    return sum(len(m["promises"]) for m in data["mayors"])


def all_not_started(data: dict) -> bool:
    return all(p["status"] == "NOT_STARTED" for m in data["mayors"] for p in m["promises"])


# ------------------------------------------------------------------ fixed posts
def launch_text(data: dict, today: dt.date) -> str:
    n, total = len(data["mayors"]), promise_count(data)
    if today == TERM_START:  # going live on inauguration day: launch and inauguration in one post
        zero = "剛上任，所以現在每項都是「尚未啟動」；有政府官方文件才會往前。\n" if all_not_started(data) else ""
        return (
            f"今天 {n} 位縣市長宣誓就職，政見追蹤正式開始計算 📌\n\n"
            "我們做了一個網站，未來四年持續追蹤他們的政見做到哪裡：\n"
            f"✔ {total} 項政見全部出自中選會選舉公報，附公報原文\n"
            "✔ 只採計今天起政府的官方文件，每筆都附來源連結\n"
            "✔ 每天自動查核，媒體報導須有官方文件證實才採用\n"
            "✔ 不分黨派、不做評論，原始碼公開\n\n"
            f"{zero}"
            "看看你家縣市長承諾了什麼 👇\n"
            f"{SITE}\n\n"
            "資料有誤歡迎回報（免登入）：\n"
            f"{FORM}"
        )
    when = "12/25 就要上任" if today < TERM_START else "已在 12/25 上任"
    return (
        f"2026 九合一選出的 {n} 位縣市長，{when}。\n"
        "我們做了一個網站，未來四年持續追蹤他們的政見做到哪裡。\n\n"
        f"✔ {total} 項政見全部出自中選會選舉公報，附公報原文\n"
        "✔ 只採計就職後政府的官方文件，每筆都附來源連結\n"
        "✔ 每天自動查核，媒體報導須有官方文件證實才採用\n"
        "✔ 不分黨派、不做評論，原始碼公開\n\n"
        "看看你家縣市長承諾了什麼 👇\n"
        f"{SITE}\n\n"
        "資料有誤歡迎回報（免登入）：\n"
        f"{FORM}"
    )


METHOD_TEXT = (
    "網站怎麼判斷「政見做到哪裡」？\n\n"
    "1️⃣ 政見：只取中選會選舉公報，每項附公報原文與 PDF 連結\n"
    "2️⃣ 證據：只採計 12/25 就職後的政府正式作為；就職前的談話、重申承諾都不算\n"
    "3️⃣ 階段：尚未啟動 → 規劃研議中 → 預算/審議推進中 → 部分落實/試辦中 → 已落實/達成指標，每次最多前進一階\n"
    "4️⃣ 查核：AI 判讀後，程式確認引用句逐字出現在官方原文，再由第二個 AI 獨立覆核\n"
    "5️⃣ 把關：跳級只升一階、降級不自動套用；媒體報導須有政府官方文件證實才採用\n\n"
    "完整說明在網站上方「資料來源與查核方法」。\n"
    "（這個帳號的例行貼文由程式依網站資料自動產生並發布。）"
)

FEEDBACK_TEXT = (
    "自動化不可能 100% 正確，所以需要大家幫忙抓錯 🙏\n\n"
    "看到這些情況，歡迎用表單告訴我們（免登入）：\n"
    "・政見摘要和選舉公報不一致\n"
    "・進度判斷有誤\n"
    "・漏掉了政府的官方文件\n\n"
    f"{FORM}\n\n"
    "每則回報都會對照官方來源查證，確認後更新網站；所有資料異動都公開保留在 GitHub 紀錄。聯絡方式可留可不留，不會公開。"
)

ZERO_TEXT = (
    "為什麼現在每項政見都是 0%？\n\n"
    "因為 22 位縣市長 12/25 才宣誓就職。網站只計算新任期的正式施政，所以就職前一律是「尚未啟動」。\n\n"
    "連任的縣市長，上一任已經在進行的相關計畫會標成「就職前背景（不計入進度）」並附官方來源，但不算進新任期的進度。\n\n"
    "12/25 起每天自動查核。先收藏，四年後回來對照 👀\n"
    f"{SITE}"
)


def inauguration_text(data: dict) -> str:
    return (
        f"今天 {len(data['mayors'])} 位縣市長宣誓就職，政見追蹤正式開始計算 📌\n\n"
        "從今天起，網站每天早上自動查核各縣市政府的官方資料：\n"
        "・有進展才更新，每筆附來源連結\n"
        "・媒體報導須有官方文件證實才採用\n"
        "・發現錯誤可以直接回報，查證後公開更正\n\n"
        f"{promise_count(data)} 項政見、四年任期，一起看下去：\n"
        f"{SITE}"
    )


# ------------------------------------------------------------------ county series
def series_mark(i: int, total: int) -> str:
    return f"【{total} 縣市政見追蹤 {i}/{total}】"


def stage_summary(m: dict) -> str:
    """e.g. 「目前進度：1 項規劃研議中、5 項尚未啟動」, most advanced stage first."""
    counts = {s: 0 for s in STATUS_LABEL}
    for p in m["promises"]:
        counts[p["status"]] = counts.get(p["status"], 0) + 1
    parts = [f"{n} 項{label(s)}" for s, n in reversed(list(counts.items())) if n]
    return "目前進度：" + "、".join(parts)


def county_text(i: int, total: int, m: dict, today: dt.date | None = None) -> str:
    is_city = m["city"].endswith("市")
    gov = "市府" if is_city else "縣府"
    status = "連任" if m["incumbent"] else "新任"
    in_term = today is not None and today >= TERM_START
    lines = [
        f"{series_mark(i, total)}{m['city']}",
        f"{m['name']}（{m['party']}・{status}）",
        "",
        f"選舉公報裡，網站追蹤的 {len(m['promises'])} 項政見（摘要）：",
    ]
    lines += [f"{k}. {p['title']}" for k, p in enumerate(m["promises"], 1)]
    lines.append("")
    if in_term:
        lines.append(stage_summary(m))
    when = "" if in_term else "12/25 就職後，"
    level = (m.get("coverage") or {}).get("level", "full")  # kept current by the daily run (◐ / ⚠ on the site)
    if level == "full":
        lines.append(f"{when}網站每天比對{gov}官方文件更新進度，每筆都附來源連結。")
    elif level == "partial":
        lines.append(f"{when}網站每天比對{gov}部分局處的官方文件更新進度，每筆都附來源連結。")
        lines.append(f"※ {m['city']}政府主網站目前無法自動讀取，其他局處的進展可能較晚反映。")
    else:
        lines.append(f"{when}網站以媒體報導為線索，有政府官方文件證實才更新進度，每筆都附來源連結。")
        lines.append(f"※ {m['city']}政府網站目前無法自動讀取，進度可能比實際慢。")
    lines.append(f"👉 {SITE}#{m['id']}")
    return "\n".join(lines)


def county_alt_text(m: dict) -> str:
    titles = "；".join(p["title"] for p in m["promises"])
    return f"{m['city']}{m['name']}（{m['party']}）選舉公報政見摘要：{titles}"[:1000]


def county_post(i: int, m: dict, total: int, manifest: dict, today: dt.date | None = None) -> Post:
    post = Post(key=f"county:{i}", text=county_text(i, total, m, today), topic=COUNTY_TAGS.get(m["id"], DEFAULT_TAG),
                link=f"{SITE}#{m['id']}")
    card = manifest.get(m["id"]) or {}
    if card.get("file") and card.get("fingerprint") == card_fingerprint(m):
        post.image_file = card["file"]
        post.alt_text = county_alt_text(m)
    else:
        post.notes.append("圖卡和目前網站資料不一致（或尚未產生），改發純文字；請重產 Threads 圖卡。")
    return post


# ------------------------------------------------------------------ progress posts
def _status_changes(entries: list[dict]) -> list[dict]:
    rows = [e for e in entries if e.get("type") == "status" and e.get("from") != e.get("to")]
    return sorted(rows, key=lambda e: (e.get("date", ""), e.get("time", "")))


def _fit_lines(head: list[str], lines: list[str], tail: list[str]) -> list[str]:
    """Keep as many change lines as fit in one post, then say how many more are on the site."""
    kept: list[str] = []
    for i, line in enumerate(lines):
        rest = len(lines) - i - 1
        more = [f"・…另有 {rest} 項，請見網站"] if rest else []
        if threads_length("\n".join(head + kept + [line] + more + tail)) > MAX_LEN:
            kept.append(f"・…另有 {len(lines) - i} 項，請見網站")
            return kept
        kept.append(line)
    return kept


def _change_line(e: dict) -> str:
    return f"・{e['city']}｜{e['promiseTitle']}：{label(e['from'])} → {label(e['to'])}"


def progress_mark(day: dt.date) -> str:
    return f"【今日政見進度】{day:%Y/%m/%d}"


def daily_progress_post(day: dt.date, changelog: list[dict]) -> Post | None:
    """Evening post on days when the site recorded at least one stage change (validated or human-approved)."""
    entries = [e for e in changelog if e.get("date") == day.isoformat()]
    changes = _status_changes(entries)
    if not changes:
        return None
    extra = len(entries) - len(changes)
    intro = f"今天有 {len(changes)} 項政見的進度變動" + (f"，另新增 {extra} 筆官方佐證" if extra else "") + "："
    counties = {e["county"] for e in changes}
    link = f"{SITE}#{changes[0]['county']}" if len(counties) == 1 else SITE
    head = [progress_mark(day), "", intro]
    tail = ["", "每一筆都附政府官方原文與連結 👉", link]
    text = "\n".join(head + _fit_lines(head, [_change_line(e) for e in changes], tail) + tail)
    return Post(key=f"progress:{day.isoformat()}", text=text, topic=DEFAULT_TAG, link=link)


def weekly_mark(start: dt.date, end: dt.date) -> str:
    return f"【政見進度週報】{start.month}/{start.day}–{end.month}/{end.day}"


def weekly_post(monday: dt.date, changelog: list[dict]) -> Post | None:
    """Monday recap of the previous Monday–Sunday."""
    start, end = monday - dt.timedelta(days=7), monday - dt.timedelta(days=1)
    entries = [e for e in changelog if start.isoformat() <= e.get("date", "") <= end.isoformat()]
    if not entries:
        return None
    changes = _status_changes(entries)
    extra = len(entries) - len(changes)
    if changes:
        intro = f"上週有 {len(changes)} 項政見的進度變動" + (f"，另新增 {extra} 筆官方佐證" if extra else "") + "："
    else:
        intro = f"上週新增 {extra} 筆官方佐證，進度階段沒有變動。"
    head = [weekly_mark(start, end), "", intro]
    tail = ["", "完整紀錄與官方來源 👉", SITE]
    lines = _fit_lines(head, [_change_line(e) for e in changes], tail) if changes else []
    return Post(key=f"weekly:{start.isoformat()}", text="\n".join(head + lines + tail), topic=DEFAULT_TAG, link=SITE)
