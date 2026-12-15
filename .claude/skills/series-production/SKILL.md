---
name: series-production
description: 端到端執行與運維一個講道系列的「論證層 → 逐節聆聽 PPT → 查經資料入口」三階段生產線，並落實跨三階段共通的 major issue RCA、系統修復、回歸測試、盲跑重驗與多系列迭代不急著關票紀律。Claude Code、Codex、Antigravity 共用。
---

# 系列端到端生產線（論證層 → 逐節聆聽 PPT → 查經入口）

本 skill 統整三個首尾相連、結構同構的系列生產階段：

```text
階段 1：論證層生成（unit_argument → series_argument）
   └─ 人工審閱核准（/admin/wang/series/[seriesId]）
        ↓
階段 2：逐節聆聽 PPT 生成（series_slides_automatic → /admin/wang/slide-previews）
   ├─ 最後一單元進預覽（completed）→ 自動推進下一個 queued series
   └─ 最後一單元進預覽（completed）→ 立即自動喚醒階段 3 查經入口預備（暫存於 study/）
        ↓
階段 3：查經資料入口生成（scripture_study_automatic → 暫存／人工發布時原子上線）
```

每一階段都以「上一階段經過人工核准／發布的凍結快照」作為唯一輸入；任何一階段都不繞過獨立模型核對，也不得手改產物敷衍過關。

## 一、三階段共通的 5 步閉環

無論在哪一階段，只要出現失敗、`needs_attention`、`stage_blocked` 或獨立審核判定 `major`（`review_required`），一律走完整閉環：

1. **跑批與獨立核對**：由維護中的自動排程跑生成＋獨立模型審核。`minor` 走有界自動修訂；`major` 或程式異常立刻 fail-closed 暫停，不盲目重試。
2. **Triage & RCA（先找根因，不急著重跑）**：
   - 讀回該單元實際保存的輸入快照、模型候選輸出、審核意見與對應程式／prompt。
   - 明確區分三類根因：
     - **系統／prompt 缺口**（例如分窗超長截斷、經文匹配漏判、prompt 規則張力導致切頭／留空／照抄投影片經節）；
     - **上游來源／資料問題**（例如講次只在 `script_review/` 尚未進 `script_published/`）；
     - **真正的內容裁決**（才需要交由負責人定奪）。
   - 禁止手動修補產物文字或覆蓋舊審核收據。
3. **在自己的 worktree 修系統並補回歸測試（不必關票、不必另開票）**：
   - 沿用當前迭代票，在獨立 worktree（`scripts/work-on.sh <ticket> <slug>`）修改共用程式碼或 prompt，補上針對該失敗案例的回歸測試並用 `backend/.venv/bin/python -m pytest` 驗證。
   - 多系列持續迭代的管線修復 PR 一律用 `scripts/wrap-up.sh --part-of`（寫 `Part of #N` 而非 `Closes #N`），合併後用 `./scripts/deploy.sh` 部署到正式機。
4. **盲跑重驗（保留稽核紀錄）**：
   - 部署完成後，只對受影響單元執行該階段的正式重跑入口（保留既有失敗紀錄，如新 `attempt` 或 `--retry`），驗證新版系統能在無人工介入下**盲跑過關**。
   - 若仍暴露新缺陷，回到第 2 步直到該系列 100% 通過。
5. **人工閘門交接下一環，且不急著關票**：
   - 只有負責人完成人工核准／發布，才觸發下一階段（絕不自動發布到公開 `published/catalog.json`）。
   - **即使單個系列重跑全數通過，也不要急著關掉管線票**：後續還有更多系列會持續暴露邊角案例，這是持續迭代過程；直到負責人明確同意才關票。

---

## 二、各階段入口、狀態檢查與重跑命令

> 所有正式機執行都從當前 active release（`/opt/homebrew/var/www/smart-answer-deploy/releases/<sha>`）執行，並使用該 release 的 `backend/.venv/bin/python`。

### 階段 1：論證層生成（`unit_argument` → `series_argument`）
- **權威設計**：
  - `docs/wang-knowledge-platform/10-extraction/unit_argument_design.md`
  - `docs/wang-knowledge-platform/10-extraction/series_argument_design.md`
- **單系列推進紀律（系統性問題未解前嚴禁搶跑下一個系列）**：
  - 一次只跑 **1 個系列**（`series_batch_runner.py --max-series 1`）。
  - **在當前系列的系統性問題（與上游 ASR 錯字）完全解決前，絕不得啟動下一個系列**。
  - **一旦所有系統性問題皆已收口、僅剩零星 `one-off` 小瑕疵時，即可啟動下一個系列**；同時對該批 `one-off` 單元提供最多 **2 輪**受控定點修補（`--phase repair`，硬上限 2 輪）。**2 輪修補後若已無任何 `high` 嚴重問題（且無 `stance_inversion`），直接自動入庫並觸發 PPT 排隊**，避免無休止空轉；若仍殘留 `high` 嚴重問題，則維持 fail-closed 攔截交人工／RCA 處理。
- **偶發定點修補與跨系列台帳（必記、必對照）**：
  - 排除系統性缺陷後，對剩餘孤立偶發單元執行上限 **2 輪** 的受控定點修補：`backend/.venv/bin/python -m backend.pipeline.series_unit_pipeline --series <SERIES> --phase repair`（每輪自動歸檔 `.repair_r{N}_before/`、寫 `repair-r{N}-receipt.json`、重跑完整獨立審核、全綠才入庫）。
  - 每次定點修補的問題都會自動寫入跨系列台帳 `unit_argument_series/one_off_repair_ledger.jsonl`。**下一個系列跑完做 RCA 時，必須同時檢查此台帳**：凡先前當作「偶發」的問題在跨系列再次出現，立刻升格為 **systemic issue**，透過改 prompt 或改程式碼＋補回歸測試根治。
- **重點規則**：任何單元重做或重新入庫，系列論證自動標為過期；重跑按請求 SHA 重放未變步驟。
- **交接閘門（自動觸發 PPT）**：一旦該系列全部單元入庫 PostgreSQL（`allLoaded=True`），管線直接自動呼叫 `series_slides_automatic.approve_and_enqueue(..., approved_by="auto_all_units_loaded")` 排入階段 2 PPT 生成隊列，無需人工按鈕；最終公開發布（`/admin/wang/slide-previews` → `published/catalog.json`）仍保留人工抽查與發布閘門。

### 階段 2：逐節聆聽 PPT 生成（`series_slides_automatic`）
- **權威設計**：
  - `docs/wang-knowledge-platform/30-authoring/series_approval_to_slides_queue_design.md`
  - `docs/wang-knowledge-platform/30-authoring/series_unit_slides_orchestrator_design.md`
- **單系列推進與自動銜接紀律（deploy to preview 後即跑下一個 queued series）**：
  - `series_slides_automatic.process_queue()` 預設開啟 `block_on_unresolved=True`：
    - 只要當前系列的**所有單元皆已成功 deploy to preview**（`/admin/wang/slide-previews`，即 `status: completed`、`stage_blocked: 0`、`needs_attention: 0`），**立即自動開始跑下一個已入隊（`queued`）的系列**，不必等待人工點擊發布 `published/catalog.json` 或額外確認。
    - 只要前一個系列仍停在 `needs_attention` 或 `stage_blocked`，就 fail-closed 擋住佇列裡的下一個系列，絕不提前拉起，直到該系列完成 RCA／修復／重驗並全數進預覽為止。
- **核准後自動執行**：後端寫入 `slides-orchestrator/queue.json` 並喚醒 `series_slides_automatic`（含 LaunchAgent 恢復排程），以 `unit_mode=True`、`--review-model gemini-4-neon-high` 執行，每通過一單元即刻進預覽區。
- **常見 RCA 檢查點**：
  - `needs_attention`：查 `slides-orchestrator/report.md`（自動附帶 Writer vs 正規化經文差異及跨系列台帳升格警示）與 `slides-orchestrator/<UNIT>/attempt-N/round1.semantic-eval.json`、`calls/*/answer.json`。
  - `stage_blocked`：查 `state.json` 裡的 `preview.error`（例如 `script_published`／`script_review` 來源格式或音訊切分）。
- **偶發 1 輪受控定點修補與跨系列台帳（必記、必對照）**：
  - 排除系統性缺陷後，對剩餘孤立偶發單元執行上限 **1 輪** 的受控定點修補（保留既有 `attempt-*` 稽核、寫 `slides-repair-r1-receipt.json`、完整獨立重審並即時進預覽）：
    ```bash
    backend/.venv/bin/python -m backend.pipeline.series_unit_slides_orchestrator \
      --series-dir /opt/homebrew/var/www/church/web/data/unit_argument_series/<SERIES> \
      --repair <UNIT> [UNIT ...] --review-model gemini-4-neon-high
    ```
  - 每次 `--repair` 自動追加寫入跨系列台帳 `unit_argument_series/slides_one_off_repair_ledger.jsonl`；後續系列產出 `report.md` 時會自動比對台帳，凡跨 **≥2 個系列** 復現的同類問題立即升格為 **SYSTEMIC CANDIDATE**，必須改程式碼或 prompt＋補回歸測試根治。
- **重跑方式**：修完系統並 `./scripts/deploy.sh` 後，由 `series_unit_slides_orchestrator` 對未過關單元跑新 `attempt` 並 `do_stage=True`；已過關單元自動跳過。
- **交接閘門**：全部單元通過且通過預覽完整性檢查（`verify_completed_series_previews` 0 錯誤）後，系統**自動發布到公開目錄（`published/catalog.json`）**並立即喚醒階段 3 查經資料入口生成，同時自動開跑下一個已入隊系列。

## 三、跨系列系統性復盤與防打地鼠紀律（強制執行）

為了避免在不同系列間反覆對同一個模組打補丁、或讓同一個問題在多個單元重複耗掉定點修補輪次，所有 agent 在運維三階段生產線時必須主動落實以下三條紀律：

1. **強制觸發復盤門檻（滿足任一即立刻觸發，不必等負責人詢問）**：
   - **單一單元連續多輪死鎖（`DEADLOCK / SYSTEMIC SUSPECT`）**：凡任何單元走到 `attempt-3` 或 `needs_attention`，**嚴禁只看最後一輪就判成偶發**；必須並列比對 `attempt-1 / 2 / 3` 的失敗項目（`report.md` 頂部亦會自動標記連續 ≥2 輪同 `(slide, criterion)` 失敗）。只要同一項連續 ≥2 輪未消掉，一律先當系統／程式碼死鎖深挖，不准輕率重跑；
   - **同一檔案／模組連續修滿 ≥3 個 PR**（例如 `chapter_slide_scripture_timing.py` 連續打補丁）；
   - **同一類問題在多個單元或多次定點修補／`attempt-2/3`（或 `--repair`）中反覆出現**（即使仍在單一系列內，只要 ≥2 個單元反覆撞到同一類定點修補，就立刻拉警報做系統性復盤，不當作偶發忽略）；
   - **每完成 3～5 個系列或整卷書收尾時**（一律按 `series-post-mortem` skill 執行標準化整卷／批次 Post Mortem 復盤，並於進入下一批前完成高性價比修復與真實案例隔離對照實測）。
   - 觸發後必須跑兩份真實統計向負責人匯報：① `git log` 的模組修改聚集度（評估簡化重構而非繼續疊特例）；② 所有已通過單元的 `attempt-1/2/3` 比例與退回 criterion 分佈（區分是確定性程式缺陷，還是需要用 Eval Key 做 writer/prompt 加固）。
2. **修 code 前的「對稱分支＋全量掃描」檢查**：
   - 修改任何確定性檢查或對齊邏輯前，先查同一檔案或上下游是否有**對稱分支**（例如修了 `claim_id` 就必查 `evidence_step_id`；修了 `parse_unit_verses` 就必查 `chapter_books` 與預設章節）。
   - 放寬任何數值門檻（例如時間重疊秒數、覆蓋率比例）前，先對既有語料庫全量掃描分佈，一次定案，避免逐套微調。
3. **「啟發式規則只加分／消歧，不封殺模型候選」原則**：
   - 前置確定性規則只用於高把握直接命中或平手消歧；**不得靠猜測狀態（如舊章節 `active`、純書卷名、或他節已命中）把候選句從 JEV／獨立評審名單中封殺**。規則一旦過度自信誤殺正確句，會導致 writer 重跑 3 輪都修不掉。

### 階段 3：查經資料入口生成（`scripture_study_automatic`）
- **權威設計**：
  - `docs/wang-knowledge-platform/60-reference-commentary/bible_study_post_publication_automation.md`
- **發布後自動執行**：`chapter_preview_publish.publish_request` 提交公開聆聽目錄後自動喚醒 `scripture_study_automatic`，對每個 `study_prepare: true` 的單元做 `extract_entries` → 獨立核對 `_run_review` → 發布並驗證公開 API。
- **Triage & RCA 檢查點**：
  - 查 `scripture_study_automatic.state(data, StudyRelease(series, unit, version))` 與對應工作目錄裡的 `inputs.json`、`selection/*/answer.json`。
  - `minor` 會自動修訂 1 輪；`major` 立刻停在 `review_required` 供 RCA。
- **標準重跑命令（歸檔舊紀錄、不覆蓋稽核）**：
  ```bash
  backend/.venv/bin/python -m backend.pipeline.scripture_study_automatic \
    --data /opt/homebrew/var/www/church/web/data \
    --retry <SERIES> <UNIT> [UNIT ...]
  ```
