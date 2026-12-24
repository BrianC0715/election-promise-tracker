# election-promise-tracker

追蹤 2026 九合一選舉 22 位縣市長當選人的政見落實進度：https://election-promise-tracker.vercel.app/

- **政見來源**：中央選舉委員會選舉公報（每條政見附公報原文引句與 PDF 連結，完整政見轉錄存於 `data/platforms/`）。連任者公報中已於就職前完成的首任政績不列管；仍在進行中的項目以 `context` 註明就職前背景與官方來源。
- **進度依據**：只採計政府官方網站（`.gov.tw`、`gov.taipei`）的正式施政資訊；新任期（2026/12/25 起）前的動態只列入時間軸、不計入進度。
- **每天自動查核**：GitHub Actions 每天台灣時間 07:00 執行，通過所有檢查的變更自動上線，有疑慮的開 Issue 由管理者決定（B 模式）。

## 每日流程

```
各縣市政府新聞稿 ──► 關鍵字篩選 ──► Gemini 判讀（免費版）──► 程式驗證 ──► 第二模型獨立覆核 ──► 寫入 data/ ──► Vercel 自動部署
                                                              │                      │
                                                              └──── 有疑慮 ───────────┴──► GitHub Issue（needs-review）
```

主流媒體 RSS 只保留約 3 小時的新聞，所以另有 `collect-leads.yml` 每 2 小時收集一次符合政見關鍵字的報導，放進 `state/pending.json`，由隔天的每日流程判讀（媒體屬 B 級，只會進人工審核）。

程式驗證（`agent/validate.py`，不靠 AI）：

1. AI 引用的句子必須**逐字**出現在官方原文中（擋掉捏造內容）。
2. 來源必須是政府網域（A 級）；媒體（B 級）只能送人工審核；其他來源一律排除。
3. 日期不得為未來、不得過舊；就職前的資料不能改變進度。
4. 一次最多前進一個階段；跳級、降級、標記「已落實」一律送人工審核。
5. 寫入前整份資料必須通過 `data/schema/mayors.schema.json` 與 `agent/validate_data.py` 的檢查。

## 資料涵蓋限制

部分縣市政府網站會擋下境外或機房 IP（GitHub Actions 的主機在美國），或設有機器人驗證。本專案**不繞過**這類限制，只改讀同縣市其他可連線的官方網站，或以媒體報導為線索。網站上會在首長卡片標示：

| 標示 | 意思 | 縣市（依 `config/sources.json` 自動計算） |
|---|---|---|
| （無） | 每日讀取縣市政府新聞稿 | 其餘縣市 |
| ◐ 部分涵蓋 | 主網站讀不到，只讀得到部分局處網站 | 桃園市、高雄市、新竹縣、雲林縣、臺東縣 |
| ⚠ 僅媒體線索 | 沒有可讀的官方網站，只能靠媒體報導，一律人工確認 | 新竹市、嘉義縣、屏東縣、連江縣（澎湖縣見下方） |

標示會**自動反映實際情況**：官方來源連續 2 次每日查核都連不上，就不再算進涵蓋程度（例如澎湖縣政府網站從 GitHub 主機連不上，會自動改標 ⚠，並改用媒體線索）；恢復連線後自動改回。連線狀態記在 `state/feed_health.json`。

高雄市政府、嘉義縣政府的入口網站從 GitHub 主機也連不上，已停用（`disabled`）。若要完整涵蓋，可在一台位於台灣的電腦上安裝 [GitHub self-hosted runner](https://docs.github.com/actions/hosting-your-own-runners)，再把 workflow 的 `runs-on` 改成 `self-hosted`。

## 管理者操作

| 要做的事 | 怎麼做 |
|---|---|
| 審核有疑慮的變更 | 到 [Issues（needs-review）](../../issues?q=is%3Aissue+is%3Aopen+label%3Aneeds-review) 留言 `/approve r20261226-01` 或 `/reject r20261226-01`（可一次多個編號） |
| 立刻手動跑一次 | Actions → **Daily promise update** → Run workflow（可指定縣市與回溯天數） |
| 看每次執行結果 | Actions 頁面每次執行的 Summary；或 `state/last_run.json` |
| 新增或修正新聞來源 | 編輯 `config/sources.json`，本機用 `python -m agent.collect --county <id> --days 5` 測試 |
| 調整模型、預算、回溯天數 | 編輯 `config/agent.json` |
| 預覽／暫停 Threads 自動發文 | Actions → **Threads auto-post** → Run workflow（預設只預覽）；儲存庫變數 `THREADS_MODE` 設 `live` 才會發文，設 `off` 暫停 |

## Threads 自動發文

`.github/workflows/threads-post.yml` 透過 Threads 官方 API 發文，內容全部由網站資料套固定範本產生（不經 AI 改寫）：

- 12:00–16:59：開站文、就職日（12/25）、每週一週報、回報管道（12/6 起）、「為什麼都是 0%」（12/10–12/24，且仍全部未啟動時），每天最多一篇。
- 17:00–23:59：22 縣市系列（每天一篇，依網站順序），之後在有進度階段變動的日子發「今日政見進度」。
- 00:00–11:59 不發文。GitHub 的排程常延遲好幾個小時（實際大約一天只跑 4 次、間隔 6–7 小時），所以排程每 30 分鐘觸發一次，由程式依實際台灣時間決定要發什麼（`--slot window`）；晚上時段有 7 小時，幾乎每天都會有一次排程落在裡面。手動 Run workflow 不受時段限制。
- 發文前會讀回帳號最近的貼文，已經發過的（包括手動發的）就跳過，重跑也不會重複發。
- 縣市圖卡在 `threads/cards/`，`manifest.json` 記錄產生時的資料指紋；資料變了而圖卡沒重產，就自動改發純文字。
- Secrets：`THREADS_ACCESS_TOKEN`（必要）、`THREADS_APP_SECRET`（把 1 小時權杖換成 60 天）、`THREADS_SECRET_WRITER`（只有本 repo Secrets 讀寫權限的 fine-grained token，用來自動延長權杖）。權杖不會出現在記錄裡。
- 變數：`THREADS_MODE`（`off`／`dry-run`／`live`）、`THREADS_START`（選用，例如 `2026-12-25`：這天之前只預覽，當天 12:00 起自動發文）。
- 網站不是公開狀態時（例如 Vercel 部署保護還開著）一律不發文，並開 Issue 提醒；開始日前一天若網站仍未公開，也會先開 Issue 提醒。

## 費用：0 元

- Gemini 只使用**免費方案**模型（`config/agent.json` 的清單）；某模型當日免費額度用完會自動換下一個，全部用完就停止呼叫，隔天再繼續。
- **請保持金鑰所屬的 Google Cloud 專案沒有連結帳單**：沒有帳單就不可能被收費，額度用完只會被拒絕。
- GitHub Actions 公開 repo 免費；Vercel Hobby 方案免費；Threads API 免費。

## 專案結構

```
index.html                 網站（讀取 data/*.json）
data/mayors.json           22 位首長、政見、進度與佐證（網站資料）
data/changelog.json        公開變更紀錄
data/platforms/*.json      各當選人選舉公報政見完整轉錄
data/schema/               資料格式定義
config/sources.json        官方新聞來源與來源分級
config/agent.json          模型、額度、回溯天數等設定
agent/                     每日 Agent（collect → match → judge → validate → apply）
agent/threads_*.py         Threads 自動發文（貼文範本、排程與 API）
threads/cards/             Threads 縣市圖卡與資料指紋
state/                     已讀網址、待審清單、最近一次執行紀錄
tools/build_baseline.py    由選舉公報轉錄建立初始資料
tests/                     單元測試與端到端測試
.github/workflows/         每日排程、審核指令、CI、Threads 發文
```

## 本機開發

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q                              # 測試
python -m agent.validate_data                    # 檢查資料
python -m agent.run_daily --no-llm --dry-run     # 不呼叫 AI、不寫檔，試跑蒐集與比對
GEMINI_API_KEY=... python -m agent.run_daily --counties taipei --dry-run
```

## 更正與回報

自動化流程無法保證 100% 正確，每筆紀錄都附官方原文與連結供查證。發現錯誤請填 [更正回報表單](https://forms.gle/6yzv7FMX8TPPnpZQ7)（不需帳號）或開 Issue；所有資料異動都保留在 git 歷史中。網站的「回報錯誤」連結設定在 `index.html` 的 `FEEDBACK_URL`。
