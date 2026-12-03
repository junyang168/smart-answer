# 系列單元投影片總入口：設計

> **讀者**：Solution architect、Developer
> **類型**：規範
> **狀態**：當前（已納入 2026-12-01 PR #938 評審裁定；#937）
> **與代碼對齊**：2026-12-01（對齊 `backend/pipeline/series_unit_slides_orchestrator.py` 與 `chapter_slide_eval.py`）
> **權威範圍**：給一個系列，自動把每個論證單元的同步投影片做到「通過並放進預覽區，或報告為什麼沒過」。不含發布。

## 目錄

- [一、問題](#一問題)
- [二、範圍](#二範圍)
- [三、做法](#三做法)
- [四、輸入與輸出](#四輸入與輸出)
- [五、模型呼叫、並行與停止條件](#五模型呼叫並行與停止條件)
- [六、重用的現有部件](#六重用的現有部件)
- [七、驗收（Eval）](#七驗收eval)
- [八、已拍板決定](#八已拍板決定)

## 一、問題

單元內部已自動：寫稿、程式檢查、分段評審、評審擋下後修一次（`--revise-from`）、格式小錯再改一次（`SUBUNIT_REPAIRS`）。但把一個系列的 16 個單元串起來，目前靠人手逐個下命令，且黏合的腳本只在試跑資料夾，不在代碼庫：

| 環節 | 現況 |
| --- | --- |
| 跨堂單元（U07、U11、U13、U15） | 臨時腳本逐堂跑 |
| 評審擋下後 | 人看原因，決定是否 `--revise-from` |
| 挑哪個資料夾算通過、放進預覽 | 人手 |
| 歸章（U01 放太 5 最前，U16 太 15 等）、U16 時間更正 | 手寫設定檔 |
| 哪些單元沒過、為什麼 | 人整理 |

結果是下一個系列要重做一遍，而且沒有一份可重現的「這個系列做到哪裡」。

## 二、範圍

**做**：論證層已存在的前提下，從單元到預覽區的全程；一份失敗與 RCA 報告。

**不做**：論證層本身（`series_unit_pipeline` 已有）；章摘要、軟刪除剪輯、備份、發布與部署（走 `chapter_unit_publish`、`chapter_listening_cuts`、`chapter_subunit_publish`，各有票）；任何改投影片可見文字的動作。

## 三、做法

一個命令，三個階段，每階段可單獨重跑：

1. **計畫**（不呼叫模型）：讀系列設定，列出每個單元的每一堂錄音，每條對應 `chapter_series_slide_input.compile_unit` 的輸入、目標章、已有的通過資料夾。顯式綁定 `unit_argument_sha256` 與 `decisions_sha256`（可選 `--check-db` 校驗本地 `unit-argument.json` 與 PostgreSQL 目前 active `change_set` 一致，不一致即 fail-closed）。印出「跳過哪些、因上游論證層變更失效重跑哪些、新跑哪些、需要幾次模型呼叫」。
2. **生成**（需明確指令 `--run`）：對尚未通過或已失效的單元錄音呼叫 `chapter_subunit_slides.run`。依評審回傳的 **`severity` 分級路由**：
   - **僅當全部阻塞項皆為 `minor`**（局部措辭精簡、格式微調、不影響論證結構與立場）時，自動以 `--revise-from` 修**一次**，新資料夾完整再審一次，原資料夾與判定不動；仍未過就停在該單元並記入報告。
   - **只要包含任意 `major` 阻塞項或程式拒絕（`generation_rejected`）**（遺漏核心論據、立場歸屬反轉、經文／時間錯配、與論證層衝突等）：**嚴禁自動 `--revise-from`**，立即停在該單元並標記 `needs_rca`，進入 Root Cause Analysis，避免退回多輪審修拉鋸。
3. **放進預覽**（`--stage` 或 `--run --stage`）：僅當一個單元的**所有堂次錄音全部通過**（跨堂單元採 **all-or-nothing**），才以 `chapter_series_slide_preview.stage` 放進預覽區，歸章依設定；不放半截跨堂單元進預覽區。

**狀態與續跑。** 每個單元錄音的狀態（`pending`／`stale_argument`／`passed`／`needs_rca`／`blocked`／`interrupted`）寫在系列執行資料夾的 `state.json`，內容是資料夾路徑、`unit_argument_sha256`、`decisions_sha256` 與收據雜湊，不複製內容。重跑時，收據仍綁得上目前輸入的就跳過；上游論證層或提示變了，收據自然失效，會重跑，不需手動清理。

**失敗與 RCA 報告。** `report.md` 為每個沒過的單元列出一行：單元、第幾堂、狀態（`needs_rca`／`blocked`／`interrupted`）、卡在哪一關、嚴重度（`severity`）、評審原文、資料夾路徑。報告只陳述，不自動改程式。

## 四、輸入與輸出

**輸入**是一份系列設定（取代現在手寫的散落檔案）：

```json
{
  "series": "2012-nysc-matthew-3",
  "series_dir": ".../unit_argument_series/2012-nysc-matthew-3",
  "units": {
    "U01": {"chapter": "mat-5-1-48", "position": "first"},
    "U16": {"chapter": "mat-15-1-39"}
  },
  "time_corrections": "time-corrections.json"
}
```

未列歸章的單元依經文所在章。`time_corrections` 沿用現有檔，只在來源仍是原值時生效。

**輸出**：系列執行資料夾（`state.json`、`report.md`、各單元錄音的執行資料夾）；預覽區裡的單元；退出碼（全過為 0，有 `needs_rca`、`blocked` 或 `interrupted` 為 1）。

## 五、模型呼叫、並行與停止條件

- **預設只做計畫**。生成階段要明確的 `--run`，與現行「模型呼叫等明確的跑」一致。計畫階段印出預估呼叫數。
- **多單元並行（`--workers N`，預設 1，上限 3）**：不同單元間可並行跑（`ThreadPoolExecutor`，超過 3 直接報錯拒絕）；跨堂單元內部的多堂錄音維持循序執行，避免同單元目錄鎖衝突。每個 worker 獨立持有模型客戶端；`state.json`、`stage` 寫預覽區與 `report.md` 由主執行緒加鎖／統一收口寫入。
- 寫稿與評審的模型、單次呼叫配額沿用現有（`RecordedClient(allowed=)`），總入口不新增多輪重試。
- 配額中斷或暫時性錯誤：預設記為 `interrupted`，續跑時從該單元錄音接著做，不算被擋；另提供可選 `--wait-on-quota`（複用 `#861` 的配額重置等待邏輯）以供無人值守長跑。
- 一個單元被擋或進入 `needs_rca`，不影響其他單元繼續跑；報告彙總。
- 評審輸出 schema 擴充 `severity`（`none`／`minor`／`major`），對舊收據向下相容（缺 `severity` 的歷史失敗項一律 fail-closed 視為 `major`，不自動修訂）。

## 六、重用的現有部件

`chapter_series_slide_input.compile_unit`、`time_corrections`；`chapter_subunit_slides.run`、`revision_request`；`chapter_series_slide_preview.stage`（含 `--as-chapter`）；`chapter_slide_eval.semantic_eval_problems`、`semantic_eval_findings`、`review_windows`。新代碼只有：讀設定、排程與並行控制、`severity` 路由、狀態檔、報告。不新建評審、寫稿或歸章邏輯。

## 七、驗收（Eval）

這一步沒有新的模型判斷，驗收看是否忠實重現人手做的結果並守住護欄：

1. **重現**：對 2012（三）U02–U16，計畫階段選出的「已通過資料夾」與目前預覽區裡的版本逐單元相同（15 個單元、含 U07/U11/U13/U15 跨堂）；計畫階段零模型呼叫。
2. **續跑與上游失效**：把一個單元的收據弄壞或模擬 `unit-argument.json` 變更後重跑，只重跑該單元。
3. **失敗報告與 `severity` 分流**：
   - 餵入含 `major`（或無 `severity` 歷史失敗）意見的失敗夾，確認**不觸發** `--revise-from`，直接標為 `needs_rca` 並在報告列出評審原文與資料夾；
   - 餵入全為 `minor` 意見的失敗夾，確認自動觸發**恰好一次** `--revise-from`。
4. **跨堂原子性與歸章**：跨堂單元僅部分堂次通過時不進預覽區；全通過後依設定歸章（如 U01 在太 5 最前、U16 在太 15）。
5. **並行上限與執行緒安全**：傳入 `--workers > 3` 被拒絕；`--workers 3` 並行跑完多單元後 `state.json` 與 `report.md` 完整無損。

## 八、已拍板決定

- **U06 重跑**：先不動，作為入口完成後的第一個真實重跑。
- **不順手跑論證層**：論證層維持獨立流程，總入口只消費既有論證層並綁定其版本雜湊。
- **範圍**：本卡（#937）止於預覽區與失敗／RCA 報告；發布後續（章摘要、軟刪除剪輯、發布）另走既有票。
