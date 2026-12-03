"""Optional discovery via Gemini + Google Search grounding (free only on gemini-2.5-flash-lite).

Search results are used only as leads: every URL is resolved, fetched and must
be a government (tier A) page, then it goes through exactly the same matching,
judging and validation as press-release feed items.
"""
from __future__ import annotations

import datetime as dt

from .collect import Item, extract_article
from .common import fetch, log, response_text, sha256, source_tier, today_tw
from .llm import Gemini, LLMUnavailable


def discover(llm: Gemini, mayor: dict, since: dt.date, seen: set[str], sources_cfg: dict,
             max_urls: int = 6) -> list[Item]:
    titles = "\n".join(f"- {p['title']}" for p in mayor.get("promises", []))
    prompt = (
        f"請用 Google 搜尋 {since.isoformat()} 之後，{mayor['city']}政府（含所屬局處，網域為 .gov.tw 或 gov.taipei）"
        f"發布、與下列政見執行進度直接相關的官方新聞稿或公告。只要官方網站，不要新聞媒體。\n{titles}\n"
        "請列出找到的官方網頁標題與日期。"
    )
    try:
        res = llm.generate("search", prompt, search=True, temperature=0.0)
    except LLMUnavailable as exc:
        log.info("[%s] search skipped: %s", mayor["id"], exc)
        return []
    items: list[Item] = []
    for redirect in res.grounding_urls[: max_urls * 2]:
        try:
            resp = fetch(redirect, timeout=20)
        except Exception as exc:  # noqa: BLE001
            log.debug("search url failed: %s", exc)
            continue
        url = resp.url
        if resp.status_code != 200 or url in seen or source_tier(url, sources_cfg) != "A":
            continue
        title, text, date = extract_article(response_text(resp), url)
        if date is None or date < since or date > today_tw():
            continue
        it = Item(county=mayor["id"], feed=f"政府網站（{resp.url.split('/')[2]}）", url=url, title=title,
                  date=date.isoformat(), text=text, tier="A")
        it.sha256 = sha256(text)
        items.append(it)
        if len(items) >= max_urls:
            break
    log.info("[%s] search found %d official pages", mayor["id"], len(items))
    return items
