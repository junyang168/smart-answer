# 單命令影音處理與投影片更新

> **讀者**：Developer
> **類型**：流程
> **狀態**：當前實作方案
> **與代碼對齊**：2026-11-29（本次核對 v6 精修預設、版本證明及命令接入；其他流程沿用先前核對）
> **權威範圍**：#886 的命令串聯、既有投影片更新與續跑；模型提示與內容判準依各專項設計及已簽 Key，發布政策不變

## 1 入口

`python -m backend.pipeline.media_batch process --manifest jobs.json --config pipeline.json --out run-directory --actor owner` 一次建立計畫、接受計畫、執行持久佇列、核對交付回執。同一命令及目錄重跑沿用已凍結批次，不能重建預算。`gemini-media-jobs.v1` 沿用既有影音全流程；`slide-refresh-jobs.v1` 處理已有逐字稿的投影片，jobs 每筆包含 item，可選 source_run 與 reuse_materials 目錄。source_run 是先前 editor_slide_runner 的保存輸出；reuse_materials 是有原請求及原回答的 original_slide_extraction 輸出。

既有 Editor 的 PNG／事件與有效講解綁定直接重用。保存影片流程中尚未插入的重要事件，必須核對原逐字稿、時間及圖片後恢復；不能只從當前插入位置推論講解綁定。已有新版材料與人工裁決保留，不重跑。需要的新材料仍沿用已核准 Sol subscription 分類、初稿、一次獨立覆核，無 Flash 或 API fallback。

## 2 交付與恢復

每筆更新凍結來源版本、事件、圖片及講解證明。提交前再次核對，新增 PNG 使用不覆寫的保存方式；一次 context 提交同時更新既有材料與補入事件，口述／發布檔與原有展示位置不變。提交回執可重放，不能因回執檔尚未落盤便二次寫入。來源漂移或其他人的認領會停止。關鍵疑點可在 Editor 待人工裁決，下游仍只收到 pending 身分；命令明示 pending，不能報全部已核實。

模型請求仍由共用 saved_call、PostgreSQL reservation、Sol 容量鎖及磁碟預留管理。unknown、拒絕或人工 hold 不因重跑命令自動重送／清除；同一 process 目錄的輸入或設定改變直接報錯。成功回執後核對實際 Editor 版本及原圖，無須追加模型。

## 3 實作前設計檢查

分離命令編排、來源凍結、材料驗證與 Editor 提交，不新增工作流服務。主要失敗模式是：只更新已插入頁而遺漏舊 hold、用插入位置冒充講解綁定、已有新版仍付出模型呼叫、重試重置預算、提交後崩潰導致第二次提交，以及把模型未報疑點冒充人工批准。上述情形都列為反例；不得透過改模型提示解決命令串聯。

## 4 Eval

模型步驟、提示與負責人已簽署的系列八第一講 Key 均不改，本次為工程串聯驗收。執行前凍結以下預期：

| 來源 | 預期 |
|---|---|
| 已完成系列八四講＋系列九第一講 | 190 事件、171 Markdown、19 PNG 圖解、190 講解綁定；正常命令及重跑新增模型呼叫 0、Editor 寫入 0 |
| 系列九第一講舊 Editor 與保存影片流程 | 原 32 加回 13，共 45 事件、43 Markdown、2 圖解；298 段原文／時間與 9 筆 source_holds 不變；沿用已保存新版回答，不新增呼叫 |
| 新材料及關鍵疑點夾具 | 分類／初稿／獨立覆核串聯，僅待定事件進人工；缺 SVG 正常，段落綁定可回讀 |
| 故障反例 | PNG／正文／時間漂移、無對齊證明、未知請求、錯誤 provenance、變更命令設定、提交後中斷均不能重送、錯配或覆寫 |

報告逐項成功與失敗、事件 covered／missing／extra、模型呼叫／寫入增量、pending 及保存回執；模擬模型測試不冒充新的真實內容 Eval。真實來源僅讀取或在隔離副本回放，不重跑已完成生產稿件。

## 5 使用設定

先設定 `MEDIA_BATCH_DATABASE_URL`，使用既有 media_ingest 資料庫；首次建置用 `media_batch install`。config 文件至少包含 review_root、media_root、capacity_root、max_calls、budget_usd。完整影音流程另外沿用既有 aligner_python 等設定；process 自動將 artifact_root 放在所指定 out 之下。capacity_root 必須與同一資料庫的其他批次一致。

僅更新既有投影片的 jobs.json：

```json
{"schema_version":"slide-refresh-jobs.v1","jobs":[{"item":"講道的精確 item ID"}]}
```

同一 jobs 可列多講。需要補回舊流程尚未插入的重要頁時，該筆加上 `"source_run":"/path/to/editor-slides"`；已有完整新版模型產物時加上 `"reuse_materials":"/path/to/extraction"`。後者逐項核對保存請求、回答、圖片與初稿，不能拿只有 Markdown、只有評分或缺原答的目錄冒充已複核。config 的 `"offline":true` 禁止缺材料時發出新模型呼叫，可用於離線回放。

```bash
backend/.venv/bin/python -m backend.pipeline.media_batch process \
  --manifest jobs.json --config pipeline.json --out /path/to/run \
  --actor junyang168@gmail.com
```

同一行重跑即續跑。退出碼 0 代表佇列完成且無投影片待核，1 代表未完成／錯誤，2 代表投影片仍需人工裁決。未知請求、明確拒絕、來源變動及已失敗的內容步驟不會自動重試；錯誤原因與既有 batch ID 會保留。正常中斷且沒有未知模型請求的任務，經原有鎖／心跳查核後續跑；暫停中的批次不會被命令自行恢復。已完成的其他同工稿件可只讀核驗；更新其材料仍受認領限制，不會自行接手。

工程實測與曾發生的失敗見[單命令串聯驗收記錄](media_process_validation_20261128.md)。

## 6 投影片輔助逐字稿精修

`gemini-media-jobs.v1` 已支援 `deliverables: ["transcript_refinement"]`，job 包含 item、expected_version，可選 mode（candidate_only／apply_approved）、paragraph_ids 和 reuse_generation。只取已准入 PNG／Markdown 及明確講解綁定，不讀音訊、不重跑轉錄。既有稿件須由目前認領人啟動；不接管別人的稿件。完整新稿的 editor_draft＋slides 自動接續這一階段，無合格 slide 時記 no_eligible_slide。新稿若需認領，使用現有 claim 權限及版本化操作，不繞過 epoch。

仍使用同一 `media_batch process --manifest ... --config ... --out ... --actor ...`。模型是 Sol subscription 的 v6 生成／獨立複核；生成 prompt 沿用已通過的 v5 內容，外文按投影片 master 修正，漢字音譯與有效中文表達保留。保存的完全相同輸入及 prompt 回答可復用，跨版復用保留原請求／原答並重新核對所需覆核版本。原子 revision 同時提交正文、來源更動證明、重綁及精確下游交接；不更新公開稿件、不自動重建論證。未決內容只交人工，表面口語雜字作觀察。詳見[聯合精修設計](slide_assisted_transcript_refinement_design.md)。

## 7 講員標籤排版與舊稿清理

轉錄視窗中的臨時 speaker ID 不代表跨視窗換人。相鄰片段已判為 professor 時，`proofreading_speaker_text` 合併展示分區；整段都是教授就不加「教授」標籤。原始 speaker turns 與角色判定仍保留，聽眾插話後教授回答的標籤仍顯示，未明講員不由排版程序重新判為教授。此為確定性排版，不改模型提示、不呼叫模型。

新 layout 帶 `canonical-professor-turns.v2`；實作指紋涵蓋實際排版模組。新程式遇到缺此版本的舊 layout 不會直接當作新版交付；可在獨立輸出目錄從 `layout` 階段重建，復用上游保存回答，零模型呼叫，舊 checkpoint 不改寫。原已凍結的工作仍使用其原 runtime，不暗換正在執行的程式。

既有稿件使用 `backend.pipeline.transcript_speaker_label_cleanup`。命令必須指定 `--root`、精確 `--item`、目前認領人 `--actor`、`--expected-version` 及獨立 `--out`；加 `--apply` 才提交。輸出目錄保留計畫，原命令重跑沿用該計畫及操作回執，不覆寫新版本。舊來源中的完整 speaker turns 必須全為教授，且精確重建舊版程式產生的前綴，才刪除當前稿中相同結構的程式標籤；保留其餘 bytes、人工改字及刪除標記。人工核對過的段落、角色未明、多人對話及標籤結構已改者不自動清理。

清理透過原 Editor 鎖、認領 epoch、版本檢查及多檔 journal 提交；保留原始來源與歷史，附機械變換證明。有效講解綁定與疑點文字 SHA 隨純標籤變換更新，時間、原圖、Markdown、人工裁決與來源 hold 不變。原本缺證明的投影片仍待核，不因清理而取得自動通過。交接標記 `pending_consumers`，不宣稱下游已更新。

## 8 舊 ASR 提示的普通校對

`possible_omission` 與 `asr_coverage_unverified` 是粗轉錄產生的提示，Editor 顯示具體疑似漏字或覆蓋問題，不一律聲稱「音源不清」，也不因此禁用普通校對確認。依負責人指示，使用者直接改正文即可：真實文字修改保存時結清本段提示，或在原文正確時照常按「確認並下一段」。不增加原聲核驗或另一個確認按鈕，不因這些提示重跑模型。

沿用原認領、版本與段落內容／時間 SHA 校驗，保存 `source_hold_reviews`，保留舊提示及證據，記錄是 `human_text_edit` 或 `human_paragraph_review`；不宣稱已聽過原聲。空操作、過期確認或「有疑問」不結清提示，不清除別段狀態。實質內容歧義及未分類的來源問題不適用這個 ASR 提示規則；純程式排版清理亦不冒充人工改字。

## 9 可選經文參考頁

Editor 頂部「顯示純經文投影片」預設關閉，瀏覽器記住選擇。開啟後，原先已判為 `pure_scripture_only` 且非重要頁的原始 PNG，按保存的段落位置提供縮圖及展開原圖；封面或過場不因此顯示。載入失敗可單獨重試，不阻止文字編輯。

`scripture_slide_references` 核對保存流程的逐字稿、context、對齊結果、影片及圖片 SHA，只使用已有插入位置，不推斷新的講解綁定。資料保存在 ReviewStore 的獨立參考目錄與圖片資料夾，以原鎖、認領權限及 journal 提交，可重放；不修改 Editor 版本、正文、校對狀態、正式投影片數或論證層材料。其 `layout_anchor_only` 身分不是講解證明，模型原判決不改，無新增模型呼叫。

新影音流程在 slides 階段自動保存參考頁。對舊保存流程可執行：

```bash
backend/.venv/bin/python -m backend.pipeline.scripture_slide_references \
  --root /path/to/data --item '精確 item ID' \
  --source-run /path/to/editor-slides --actor owner
```

本步為確定性讀圖展示；測試須驗證開關預設與刷新記憶、原圖位置及可讀取性、來源漂移拒絕、權限、重放，以及安裝前後 Editor 文件與論證材料完全相同。
