# 論證層系列核准與 PPT 自動排隊生成設計（#980）

> **讀者**：Solution architect、Developer
> **類型**：規範
> **狀態**：當前
> **與代碼對齊**：2026-12-05（#980 實作並通過 C1–C8 與 K1–K5 驗收）
> **權威範圍**：`/admin/wang/series` 系列論證層人工核准按鈕、PPT 生成隊列狀態機、`series_slides_automatic.py` 背景調度器，以及 `series_unit_slides_orchestrator.py` 的 `unit_mode` 整合。

## 目錄

- [1. 目標與邊界](#1-目標與邊界)
- [2. Eval（實作前凍結的驗收標準）](#2-eval實作前凍結的驗收標準)
- [3. 端到端架構與狀態機](#3-端到端架構與狀態機)
- [4. 資料契約與檔案佈局](#4-資料契約與檔案佈局)
- [5. 模組職責與介面變更](#5-模組職責與介面變更)
- [6. 失敗模式審查（實作前）](#6-失敗模式審查實作前)
- [7. 與既有流程的相容性](#7-與既有流程的相容性)

---

## 1. 目標與邊界

本設計將「系列論證層完成」與「逐節聆聽投影片（PPT）生成」透過**一次明確的人工核准**串接成可重複、可恢復的背景隊列：

1. 負責人在 `/admin/wang/series/[seriesId]` 檢視整套系列的論證層（並視需要補上教授結構圖 `professor-slides.json`）後，點擊「核准並排入 PPT 生成」。
2. 系統驗證全系列論證層皆已入庫，記錄核准人、時間與論證層指紋（`argument_fingerprint`），將系列加入 PPT 生成隊列並以非同步 `wake()` 喚醒背景 worker。
3. 背景 worker 依序處理隊列中的系列，呼叫升級後的 `series_unit_slides_orchestrator.py`（預設 `unit_mode=True`、Gemini Neon 獨立審核、增量窗口繼承），通過的單元自動 `stage` 進 `/admin/wang/slide-previews`。
4. **不可逾越的邊界**：
   - 自動流程最遠只到 **stage（進入預覽區）**，**絕不自動修改 `published/catalog.json` 或公開站**。發布仍由負責人在 `/admin/wang/slide-previews` 手動點擊（發布後再由既有的 `scripture_study_automatic.py` 自動準備查經入口）。
   - 不主動回頭重跑已完成的舊系列（如系列四、六、七、八、九），除非負責人手動點擊或該系列論證層指紋實質變更。
   - 保留 `series_unit_slides_orchestrator.py` 既有的 per-recording 路徑與所有已發布/已 staged 預覽的完整相容。

---

## 2. Eval（實作前凍結的驗收標準）

本需求不新增新的提示詞評分模型（投影片生成與評審沿用既有已驗證的 `chapter_subunit_slides.py` 與 `chapter_slide_eval.py`），其 Eval 重點在於**端到端編排、閘門、冪等性、錯誤隔離與斷點恢復**的機械正確性。以下標準於撰寫任何實作程式碼前凍結，待負責人簽核。

### 2.1 驗收判準（Criteria）

每一條皆可獨立判定 `PASS` / `FAIL`：

| 編號 | 判準 | 通過條件 |
| --- | --- | --- |
| **C1** | **權限與入庫閘門（fail-closed）** | 非 `admin`/`editor` 呼叫核准 API 回 `403`；系列尚有未入庫或未完成論證的單元時回 `409`，且不寫入隊列檔。 |
| **C2** | **冪等與指紋綁定** | 以相同 `argument_fingerprint` 重複點擊核准，不建立重複任務、不重跑已 `passed`/`staged` 的單元（0 模型呼叫）。當某單元 `unit-argument.json` 或 `professor-slides.json` 變更時，僅該單元標為過期重跑。 |
| **C3** | **單實例互斥與並發上限** | 全機以 `fcntl.flock` 保證同時最多 1 個系列在執行 PPT 生成；系列內並發度限制在 `1..3` workers；同時排入 2 個系列時嚴格 FIFO 依序執行。 |
| **C4** | **`unit_mode` 與增量修訂整合** | 跨堂單元以 `unit_mode=True` 編譯並由單次 orchestrator 執行生成、審核與 `_split_unit_by_source` staging；評審回傳可修補的 `unresolved` 時，以 `revise_from` 觸發增量窗口繼承。 |
| **C5** | **有界重試與單元錯誤隔離** | 每單元自動修訂上限為 2 輪（`attempt-1` → `attempt-2` → `attempt-3`），超過標為 `needs_attention` 並停止，絕不無限重試；缺影音檔或音訊 `hold` 標為 `stage_blocked` 且保留已通過 Eval 收據；任一單元失敗或受阻時，同系列其餘單元與隊列下一個系列皆照常推進。 |
| **C6** | **斷點續跑與重啟恢復** | worker 執行中途被中斷（或系統重啟）後，由 LaunchAgent 或再次 `wake()` 喚醒時，自動跳過已完成單元，只接續未完成單元，不覆寫既有已保存呼叫與收據。 |
| **C7** | **發布安全邊界** | 整個隊列跑完後，目標系列通過的單元出現在 `wang-slide-previews/`，`published/catalog.json` 內容與 SHA-256 維持完全不變。 |
| **C8** | **UI 真實狀態呈現** | `/admin/wang/series` 與 `/admin/wang/series/[seriesId]` 直接反映磁碟真實狀態（`not_approved` / `queued` / `running` / `completed` / `needs_attention` / `stage_blocked`）與各單元進度，重試按鈕僅重跑失敗或 `stage_blocked` 單元。 |

### 2.2 凍結基準測試集（Key）

實作完成後，必須以真實資料結構與自動化測試逐項核對以下 5 個基準案例（預期結果於此凍結）：

| 案例 | 輸入與前置條件 | 預期結果（Key） |
| --- | --- | --- |
| **K1：未完成系列拒絕** | 系列內 3 個單元僅 2 個已入庫，呼叫核准 API | HTTP `409`，回傳缺少入庫的單元清單；`slides-queue.json` 不變；不喚醒 worker。 |
| **K2：既有完成系列零重跑** | 以真實 `2022-nysc-matthew-9`（12 單元，含跨堂 `U08`）執行 orchestrator `--unit-mode` dry-run／複檢 | 全部 12 單元識別為已通過（`skip_count == 12`, `run_count == 0`, `estimated_model_calls == 0`），不發起任何模型呼叫。 |
| **K3：缺影音檔與重試隔離** | 3 單元合成系列：`U01` 正常通過並 stage、`U02` 通過但缺影音檔、`U03` 連續 3 輪未通過 | `U01 -> staged`、`U02 -> stage_blocked`（保留 `round1.semantic-eval.json`）、`U03 -> needs_attention`；系列狀態為 `needs_attention`；補上 `U02` 影音檔後點重試，`U02` 以 **0 模型呼叫** 轉為 `staged`。 |
| **K4：雙系列排隊與中斷恢復** | 同時核准系列 A、B；於系列 A 完成 `U01` 後模擬 worker 異常中止，再重新啟動 worker | 鎖檔正確釋放；重啟後跳過 A/`U01`，完成 A 剩餘單元後自動接續跑完 B；全程不觸碰 `published/catalog.json`。 |
| **K5：舊版單堂相容** | 以 legacy `unit_mode=False` 呼叫 `series_unit_slides_orchestrator` 既有測試套件 | 既有 `test_series_unit_slides_orchestrator.py` 與 `test_unit_first_slides.py` 100% 通過，零破壞性變更。 |

### 2.3 計分與簽核回報（Grading）

交付時必須逐條回報以下實測數字，不得以口頭印象代替：

- Criteria 通過數：`X / 8`（C1–C8 須 8/8 全過）。
- Key 案例通過數：`X / 5`（K1–K5 須 5/5 全過）。
- 機械檢查：`backend/.venv/bin/python -m pytest` 目標測試集全過、`cd web && ./node_modules/.bin/tsc --noEmit` 0 錯誤、`python3 scripts/check-docs.py docs/wang-knowledge-platform` OK。

---

## 3. 端到端架構與狀態機

```mermaid
flowchart TD
    A["論證層系列完成並全數入庫"] --> B["負責人在 /admin/wang/series/seriesId 點擊核准"]
    B --> C["POST /api/admin/lecture-argument/series/seriesId/approve-slides"]
    C --> D{"權限與全系列入庫檢查"}
    D -- "未通過" --> E["403 / 409 fail-closed"]
    D -- "通過" --> F["原子寫入 queue.json 為 queued 並呼叫 wake()"]
    F --> G["series_slides_automatic.py 取得全域 flock"]
    G --> H["依 FIFO 取出 queued 系列並標為 running"]
    H --> I["呼叫 series_unit_slides_orchestrator (unit_mode=True)"]
    I --> J{"所有單元皆 staged?"}
    J -- "是" --> K["系列標為 completed（前往 /admin/wang/slide-previews 發布）"]
    J -- "有單元 stage_blocked" --> L["系列標為 stage_blocked（保留收據，補檔後可重試）"]
    J -- "有單元 needs_attention" --> M["系列標為 needs_attention（列出錯誤，可單點重試）"]
```

### 3.1 系列隊列狀態定義

| 狀態值 | 意義 | 觸發轉換 |
| --- | --- | --- |
| `not_approved` | 尚未人工核准（預設，無 `queue.json`） | 負責人點擊「核准並排入 PPT 生成」→ `queued` |
| `queued` | 已核准，等待背景 worker 領取 | worker 取得鎖並開始處理 → `running` |
| `running` | worker 正在執行該系列 orchestrator | 依執行結果轉為 `completed` / `stage_blocked` / `needs_attention` |
| `completed` | 全系列所有單元皆已通過 Eval 並完成 stage | 若論證層或圖表變更後負責人重新核准 → `queued` |
| `stage_blocked` | 所有單元皆已通過 Eval，但至少 1 個單元因缺影音檔或音訊 `hold` 未能 stage | 補檔／解除 `hold` 後點「重試」→ `queued` |
| `needs_attention` | 至少 1 個單元超過自動修訂上限或發生程式錯誤 | 排查後點「重試失敗單元」→ `queued` |

---

## 4. 資料契約與檔案佈局

### 4.1 核准與隊列檔

每個系列在 `DATA_BASE_DIR/unit_argument_series/<series_id>/slides-orchestrator/queue.json` 保存自身的核准與排隊狀態（採 `tmp + os.replace` 原子寫入）：

```json
{
  "schema_version": "series_slides_queue_v1",
  "series_id": "2022-nysc-matthew-9",
  "status": "queued",
  "approved_by": "owner@dallas-hlc.org",
  "approved_at": "2026-12-05T21:10:00Z",
  "argument_fingerprint": "<sha256 of segmentation.json + each unit-argument.json>",
  "review_model": "gemini-4-neon-high",
  "unit_mode": true,
  "workers": 3,
  "retry_only_units": null,
  "started_at": null,
  "finished_at": null,
  "worker_pid": null,
  "error": null
}
```

### 4.2 全域鎖與日誌

比照 `scripture_study_automatic.py`，置於 `preview_root(data)`（`/opt/homebrew/var/www/church/wang-slide-previews/`）：

- 全域互斥鎖：`slides-worker.lock`（`fcntl.flock(LOCK_EX | LOCK_NB)`；已被鎖定時新喚醒的 worker 直接結束退出）。
- 背景日誌：`slides-worker.log`（append 模式）。

### 4.3 單元級狀態檔

沿用並擴充 `DATA_BASE_DIR/unit_argument_series/<series_id>/slides-orchestrator/state.json`，在 `unit_mode=True` 時每個單元記錄：

- `mode`: `"unit"`（或舊版 `"recording"`）
- `argument_fingerprint` / `input_sha256`（含 `professor-slides.json` 若存在）
- `status`: `"pending" | "running" | "passed" | "staged" | "stage_blocked" | "needs_attention"`
- `attempts`: 已嘗試次數與各 attempt 目錄
- `preview_version`: 成功 stage 後的 64 碼版本 hash
- `error`: 最後一次失敗或受阻原因摘要

---

## 5. 模組職責與介面變更

| 檔案 | 職責與變更內容 |
| --- | --- |
| `backend/pipeline/series_unit_slides_orchestrator.py` | 升級支援 `unit_mode: bool = True`、`review_model: str = "gemini-4-neon-high"`、最多 2 輪 `revise_from` 增量修訂、每單元 `try/except` 隔離與 `stage_blocked` 保留收據；保留 `unit_mode=False` 完整相容。 |
| `backend/pipeline/series_slides_automatic.py`（新增） | 提供 `approve_and_enqueue(data, series_id, approved_by, retry_failed_only=False)`、`series_slides_status(data, series_id)`、`wake(data)` 與 CLI 主迴圈（掃描 `queue.json`，以 `approved_at` FIFO 處理 `queued` 及異常遺留的 `running` 任務）。 |
| `scripts/install-series-slides-recovery-agent.sh`（新增） | 安裝 `com.smart_answer.seriesslidesrecovery` LaunchAgent（`StartInterval: 120` 秒，比照 `install-scripture-study-recovery-agent.sh`），用於重啟與配額冷卻後的自動恢復。 |
| `backend/api/lecture_argument.py` + `backend/pipeline/series_unit_reader.py` | 1. `GET /admin/lecture-argument/series` 與 `GET /admin/lecture-argument/series/{series_id}` 回傳 `slides_pipeline` 摘要。<br>2. 新增 `POST /admin/lecture-argument/series/{series_id}/approve-slides`（接受 `{retry_failed_only?: bool}`，由 Next.js 代理層傳入經驗證的 `X-Admin-User` header）。 |
| `web/src/app/api/admin/lecture-argument/[[...path]]/route.ts` | 對 `POST` 請求檢查 `getServerSession(authConfig)` 且 `role` 為 `admin` 或 `editor`（否則回 `403`），並注入 `x-admin-user: session.user.email` 供後端寫入 `approved_by`。 |
| `web/src/app/admin/wang/series/page.tsx` 與 `web/src/app/admin/wang/series/[seriesId]/page.tsx` | 列表頁顯示 PPT 狀態 badge；詳情頁顯示「核准並排入 PPT 生成」／「重試失敗單元」按鈕、各單元 PPT 狀態與直連 `/admin/wang/slide-previews` 連結；當系列處於 `queued` 或 `running` 時每 10 秒自動刷新狀態。 |

---

## 6. 失敗模式審查（實作前）

| 失敗模式 | 影響 | 防護措施 |
| --- | --- | --- |
| **Worker 執行中電腦重啟或進程被殺** | `queue.json` 停留在 `running`，系列卡死 | worker 啟動取得全域 `flock` 後，凡 `status == "running"` 但目前無持有鎖的活進程，自動視為待恢復任務從斷點續跑；LaunchAgent 每 2 分鐘巡檢一次。 |
| **訂閱模型配額耗盡（429 / quota）** | 任務中途失敗 | orchestrator 啟用 `--wait-on-quota`；若超過單次等待上限，寫入暫時錯誤並保留已保存呼叫與收據，下次巡檢或手動重試直接從斷點續跑。 |
| **Jev 或 Gemini API 402 中斷留下空請求檔** | 續跑時報 `has no saved reply` | 保持 fail-closed（不靜默刪除未知呼叫），明確把該單元標為 `needs_attention` 並將完整錯誤路徑回報到 UI，不阻擋同系列其餘單元。 |
| **系列缺少某堂影音檔或有音訊 `hold`** | 無法 stage | 保留該單元已通過的 `round1.semantic-eval.json`，標為 `stage_blocked`；補檔或解除 `hold` 後點重試直接執行 `stage()`（0 模型呼叫）。 |
| **誤點按鈕重跑已發布的舊系列** | 浪費模型呼叫或覆寫預覽 | 1. 需明確人工點擊核准；2. 核對 `argument_fingerprint` 與既有通過收據，相符者跳過不呼叫模型；3. 絕不自動覆寫 `published/catalog.json`。 |
| **未登入或非授權人員打 `POST` 代理** | 非授權觸發大量模型呼叫 | Next.js `route.ts` 對 `POST` 強制驗證 `getServerSession` 的 `admin`/`editor` 角色，未通過直接回 `403`。 |

---

## 7. 與既有流程的相容性

- **既有 per-recording 流程**：`series_unit_slides_orchestrator.py` 保留 `--no-unit-mode`（`unit_mode=False`）與原本 `rec-01` / `rec-02` 目錄結構支援，不影響任何舊版測試或舊系列資料。
- **既有發布與查經自動化**：本流程產出的 staged 預覽格式與 `#959` 完全一致，在 `/admin/wang/slide-previews` 點擊發布後，無縫銜接既有的 `scripture_study_automatic.py`。
- **部署整合**：`scripts/deploy.sh` 僅需比照 `scripture-study-recovery` 檢查或維持 LaunchAgent 綁定到 `active-release`，不改變既有服務埠號與回滾機制。
