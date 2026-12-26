"""Print a Markdown summary of the last run (used for the GitHub Actions job summary)."""
from __future__ import annotations

from .common import REVIEW_QUEUE_PATH, RUN_LOG_PATH, load_json


def main() -> None:
    run = load_json(RUN_LOG_PATH, {})
    s = run.get("summary") or {}
    q = load_json(REVIEW_QUEUE_PATH, {"items": []})
    print("## 每日政見查核結果\n")
    if not s:
        print("沒有執行紀錄。")
        return
    print(f"- 日期：{s.get('date')}（查核區間自 {run.get('since')} 起）")
    print(f"- 檢查來源：{s.get('sourcesChecked')} 個（失敗 {s.get('sourceErrors')}）")
    print(f"- 讀取文件：{s.get('itemsRead')} 則；關鍵字命中：{s.get('candidates')} 則")
    print(f"- 自動更新狀態：{s.get('statusChanges')} 項；新增時間軸：{s.get('timelineEntries')} 則")
    print(f"- 媒體報導待官方證實：新增 {s.get('awaitingOfficial', 0)} 項（目前共 {len(q.get('items', []))} 項）；"
          f"官方已證實 {s.get('officialConfirmed', 0)} 項；逾期未證實不採用 {s.get('notConfirmedDropped', 0)} 項")
    print(f"- 排除：{s.get('rejected')} 項（未通過程式驗證或第二模型覆核；涉及進度變更的判斷列在 state/review_log.md）")
    llm = s.get("llm") or {}
    if llm:
        print(f"- Gemini 呼叫：{llm.get('calls')} 次（暫停使用的模型：{', '.join(llm.get('exhausted', {})) or '無'}）")
    health = s.get("llmHealth") or {}
    if s.get("llmEnabled"):
        print(f"- AI 判讀：{'正常（' + str(health.get('model')) + '）' if health.get('ok') else '無法使用（請看下方問題）'}")
    else:
        print("- AI 判讀：未啟用（沒有 GEMINI_API_KEY）")
    if s.get("feedsDown"):
        print(f"- 連續連不上、暫不計入涵蓋的來源：{'、'.join(s['feedsDown'])}")
    errs = run.get("errors") or []
    failed = [f"{c}: {f['feed']} ({f['error']})" for c, v in run.get("counties", {}).items() for f in v.get("feeds", []) if f.get("error")]
    if errs or failed:
        print("\n### 問題\n")
        for e in errs + failed:
            print(f"- {e}")


if __name__ == "__main__":
    main()
