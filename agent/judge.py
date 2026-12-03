"""Prompts and parsing for the two LLM roles: judge (proposes) and reviewer (double-checks)."""
from __future__ import annotations

import json

from .collect import Item
from .common import STATUS_ORDER
from .llm import Gemini, LLMUnavailable, parse_json

STATUS_DEFINITIONS = """階段定義（只能依文件中的具體事實判斷）：
- NOT_STARTED 尚未啟動：沒有任何正式施政作為。
- PLANNING 規劃研議中：市府／縣府正式宣布啟動規劃、成立專案小組、委託規劃研究、召開工作會議並指派分工，或公布計畫草案。
- LEGISLATION_PROCUREMENT 預算／審議推進中：相關自治條例或法規草案已送議會審議或已預告；相關預算已編列、送審或通過；招標公告已發布。
- PARTIAL_PILOT 部分落實／試辦中：已開始受理申請、試辦上路、部分完成，或工程已開工。
- COMPLETED 已落實：文件明確顯示政見承諾的目標已全部達成。"""

JUDGE_SYSTEM = (
    "你是嚴謹、中立的政見追蹤查核員。你只能根據使用者提供的官方文件內容判斷，"
    "不可使用外部知識、不可推測、不可補充文件沒有寫的事實。有任何疑慮就不要列入。"
)

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "assessments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "docIndex": {"type": "integer"},
                    "promiseId": {"type": "string"},
                    "proposedStatus": {"type": "string", "enum": STATUS_ORDER},
                    "quote": {"type": "string"},
                    "eventDate": {"type": "string"},
                    "summary": {"type": "string"},
                    "reason": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["docIndex", "promiseId", "proposedStatus", "quote", "eventDate", "summary", "reason", "confidence"],
            },
        }
    },
    "required": ["assessments"],
}

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "supports": {"type": "boolean"},
        "agreedStatus": {"type": "string", "enum": STATUS_ORDER},
        "reason": {"type": "string"},
    },
    "required": ["supports", "agreedStatus", "reason"],
}


def _promise_brief(p: dict) -> dict:
    brief = {"id": p["id"], "title": p["title"], "target": p.get("target", ""), "政見原文": p.get("quote", ""),
             "目前階段": p["status"]}
    if p.get("context"):  # incumbents: steps already taken in the first term must not count again
        brief["就職前已完成（不可再計為新進度）"] = p["context"]["text"]
    return brief


def build_judge_prompt(mayor: dict, docs: list[tuple[Item, list[dict]]], today: str, term_start: str,
                       max_chars: int) -> str:
    promises = {p["id"]: p for _, ps in docs for p in ps}
    lines = [
        f"【首長】{mayor['name']}（{mayor['city']}，{mayor['party']}），新任期自 {term_start} 起。",
        f"【今日日期】{today}",
        "【可能相關的列管政見】",
        json.dumps([_promise_brief(p) for p in promises.values()], ensure_ascii=False, indent=1),
        "【待判讀的官方文件】",
    ]
    for i, (item, ps) in enumerate(docs):
        lines.append(
            f"[文件 {i}] 標題：{item.title}\n來源：{item.feed}（{item.url}）\n發布日期：{item.date or '未知'}\n"
            f"可能相關政見：{', '.join(p['id'] for p in ps)}\n內文：\n{item.text[:max_chars]}\n"
        )
    lines += [
        "【判斷規則】",
        "1. 只有文件內容「直接且具體」涉及某條政見的執行時才列入；只是主題相近、一般施政宣傳、或其他縣市的事，不列入。",
        "2. " + STATUS_DEFINITIONS,
        "3. 當選人就職前以個人身分發表的談話、重申競選承諾，都不算施政進度。",
        "4. proposedStatus 是依該文件認定這條政見「目前應處的階段」；若文件只顯示與目前階段相同的進度，就填目前階段。",
        "5. quote 必須從該文件內文「逐字複製」一段連續文字（20 到 150 字），且這段文字本身就足以支持判斷。不可改寫、拼接、刪字或翻譯。",
        "6. eventDate 為文件所述事件的日期（YYYY-MM-DD）；文件沒寫就用發布日期。",
        "7. summary 用一句繁體中文（40 字內）客觀陳述文件中的事實；reason 說明為何符合該階段定義（60 字內）。",
        "8. 沒有符合的就回傳空陣列 assessments: []。寧可漏列，不可誤列。",
    ]
    return "\n".join(lines)


def judge(llm: Gemini, mayor: dict, docs: list[tuple[Item, list[dict]]], today: str, term_start: str,
          max_chars: int) -> tuple[list[dict], str]:
    prompt = build_judge_prompt(mayor, docs, today, term_start, max_chars)
    res = llm.generate("judge", prompt, system=JUDGE_SYSTEM, schema=JUDGE_SCHEMA)
    data = parse_json(res.text)
    out = []
    for a in data.get("assessments", []) or []:
        idx = a.get("docIndex")
        if not isinstance(idx, int) or not 0 <= idx < len(docs):
            continue
        a["_item"] = docs[idx][0]
        a["_judgeModel"] = res.model
        out.append(a)
    return out, res.model


def review(llm: Gemini, mayor: dict, promise: dict, item: Item, proposal: dict, term_start: str,
           max_chars: int, exclude_model: str) -> tuple[dict, str]:
    """Independent second opinion, preferably from a different model than the judge."""
    prompt = "\n".join([
        f"請你獨立覆核另一位查核員的判斷。首長：{mayor['name']}（{mayor['city']}），新任期自 {term_start} 起。",
        "【政見】", json.dumps(_promise_brief(promise), ensure_ascii=False),
        "【官方文件】", f"標題：{item.title}\n來源：{item.url}\n發布日期：{item.date or '未知'}\n內文：\n{item.text[:max_chars]}",
        "【對方的判斷】",
        json.dumps({"proposedStatus": proposal["proposedStatus"], "quote": proposal["quote"],
                    "summary": proposal["summary"], "reason": proposal["reason"]}, ensure_ascii=False),
        "【覆核規則】",
        STATUS_DEFINITIONS,
        "只有同時符合以下條件才回答 supports=true：(1) 文件確實是該縣市政府的正式施政資訊；"
        "(2) 文件內容直接涉及這條政見，而不只是主題相近；(3) 引用文字確實支持對方的判斷；"
        "(4) 依階段定義，文件足以證明政見至少達到 agreedStatus。",
        "agreedStatus 填你自己認定的階段（不要照抄對方）。reason 用繁體中文 60 字內說明。",
    ])
    res = llm.generate("reviewer", prompt, system=JUDGE_SYSTEM, schema=REVIEW_SCHEMA, exclude=(exclude_model,))
    return parse_json(res.text), res.model


__all__ = ["judge", "review", "LLMUnavailable", "STATUS_DEFINITIONS"]
