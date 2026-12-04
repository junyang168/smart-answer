# 投影片生成改以 Unit 為單位與修訂版增量審核設計（#959）

> **讀者**：Solution architect、Developer
> **類型**：規範
> **狀態**：當前
> **與代碼對齊**：2026-12-03（分支 `wkp-959-unit-first-slides-and-incremental-eval`，#959 實作與回歸測試已對齊）
> **權威範圍**：跨堂 Unit 投影片編譯、生成、修訂版視窗增量審核與向下相容預覽投影。

## 目錄

- [1 目標與不相違背的邊界](#1-目標與不相違背的邊界)
- [2 向下相容保證（零遷移）](#2-向下相容保證零遷移)
- [3 以 Unit 為單位的編譯與生成](#3-以-unit-為單位的編譯與生成)
- [4 雙格式 Stage 與播放投影](#4-雙格式-stage-與播放投影)
- [5 修訂版增量視窗審核](#5-修訂版增量視窗審核)
- [6 失敗模式與不變量](#6-失敗模式與不變量)
- [7 Eval 驗收標準](#7-eval-驗收標準)

## 1 目標與不相違背的邊界

目前系列投影片生成管線在遇到「跨堂 Unit」（同一個釋經單元橫跨兩堂以上錄音，例如 Series 6 `U20`、Series 7 `U008`、`U012`、`U015`）時，仍以**單一錄音（lecture）**為單位切開編譯與寫作。這造成兩個結構性問題：

1. **跨堂脈絡斷裂**：第一堂的作者看不到第二堂的結論，第二堂的作者看不到第一堂的提問，必須靠 `argument_links` 兜底，且容易在第二堂重複標題或遺漏承接。
2. **修訂輪整份重審浪費 token**：長單元（20–25 張投影片、3–4 個審核視窗）在修訂版僅改動 1–2 張時，目前仍將全部視窗從頭重審，浪費 60–70% 的審核 token 與時間。

本設計將**編譯、生成、定時與審核的邊界統一改為 Unit**，並在修訂輪加入**以內容雜湊（SHA-256）為憑的視窗級增量審核**，同時維持既有的播放器格式與所有歷史產物 100% 相容。

```mermaid
flowchart LR
  U["unit-argument.json (完整 Unit)"] --> C["compile_unit (不指定 source_id)"]
  C --> S["單一 Unit selection + claims-context"]
  S --> W["作者一次看完整個 Unit 生成投影片"]
  W --> G["程式檢查: 投影片不跨錄音邊界"]
  G --> E["視窗化獨立審核 (修訂輪增量繼承未變動視窗)"]
  E --> P["stage() 依 source_id 拆回各錄音 sermon"]
  P --> V["既有 wang_original_audio_index_v4 播放格式"]
```

## 2 向下相容保證（零遷移）

本設計**不修改、不重跑、不遷移**任何既有投影片與預覽資產：

| 既有資產 | 處理方式 | 相容機制 |
| --- | --- | --- |
| 太 5–16 章已發布投影片 | 完全不動 | 維持原 `chapter_exposition_decisions_v1` 與 per-lecture 路徑 |
| Series 4 / 6 / 7 已 stage 的 43 個單元 | 完全不動 | `stage()` 維持支援傳入多個 per-lecture `run_dirs`（`[rec1_dir, rec2_dir]`） |
| 既有 `round1.semantic-eval.json` | 完全不動 | 驗證器同時接受舊格式（全視窗重審）與新格式（含 `inherited_windows` 記錄） |
| 前端播放器 `ChapterListener` / `ChapterSlide` | 完全不動 | 輸出仍為完全相同的 `wang_original_audio_index_v4`（一個 Unit `section` 下含依序排列的 `sermons`） |

## 3 以 Unit 為單位的編譯與生成

### 3.1 單一連續句序與錄音邊界標記

在 `backend/pipeline/chapter_series_slide_input.py` 新增（或擴充 `compile_unit(..., source_id=None)` 當 Unit 跨多堂且 `unit_mode=True`）：

1. 依 `segmentation.json` 的錄音順序，將該 Unit 所有錄音的 spoken 句子依序編號為單一連續序列 `S0001..S0NNN`。
2. 每個 `piece` 保留自己的 `source_id`、`transcript_file`、`transcript_sha256` 與該錄音內的本地時間 `(start, end)`；不再把整個 `selection` 寫死成單一 `source_id`（頂層保留 `sources: [{source_id, transcript_file, transcript_sha256, first_sentence, last_sentence}, ...]`，單堂 Unit 同時保留頂層 `lecture` 與 `source_id` 以維持 100% 舊欄位相容）。
3. 編譯器明確輸出 `recording_boundaries`（每個後續錄音的第一句 ID，例如 `["S0148"]`），寫入 `claims-context.json`。
4. 單堂 Unit（只含 1 個 `source_id`）的輸出與現行完全一致，不增加任何額外複雜度。

### 3.2 投影片不可跨錄音邊界（Hard Invariant）

因為前端播放時每個 `sermon` 對應一個獨立的音檔／影片檔（`media_url`）與獨立時間軸，**一張投影片不可橫跨兩個錄音**：

- 在 `chapter_slides.user_prompt()` 明確告知作者：遇到 `recording_boundaries`（例如 `S0148` 為下一堂錄音起點）必須另起新投影片，不可將上一堂與下一堂合併為同一張。
- 在 `chapter_slides.checked()` 強制程式檢查：每張投影片的 `first..last` 所有句子必須屬於同一個 `source_id`；若跨錄音邊界，直接 reject 並指出確切邊界句 ID（供 repair 一次修正）。
- 作者因此可以完整看到「上一堂的提問／鋪陳」與「下一堂的回答／結論」，寫出前後呼應的標題與要點，同時保持每張投影片都能乾淨落入單一音檔播放。

### 3.3 經文定時與要點定時

- `chapter_slide_scripture_timing.locate_readings()` 與 `chapter_slide_point_timing.prepare_record()` 均以句子 ID（`S0001..S0NNN`）與各張投影片的 `first..last` 運作；只要每張投影片不跨錄音邊界，同一張內所有句子的本地秒數皆嚴格單調遞增，既有定時邏輯無須改寫核心演算法，僅在計算跨句時間差時確認同屬一個 `source_id`。

## 4 雙格式 Stage 與播放投影

`backend/pipeline/chapter_series_slide_preview.py` 的 `stage(data_root, passage, unit_id, run_dirs)` 同時支援兩種輸入：

1. **舊模式（per-lecture，`len(run_dirs) >= 1` 且 `selection` 僅含單一 `source_id`）**：維持現行邏輯逐個 `run_dir` 呼叫 `_row()` 組成 `sermons`，一行不改。
2. **新模式（per-unit，`len(run_dirs) == 1` 且 `selection` 含多個 `sources`）**：
   - 先驗證整份 Unit 的 `round1.semantic-eval.json` 通過；
   - 在 `_split_unit_by_source(selection, slides)` 中，依 `piece["source_id"]` 將 `selection` 與 `slides` 精確切成各錄音的 `(rec_selection, rec_slides)`（因每張投影片已保證不跨錄音，切分是無損的 1-to-1 分組）；
   - 對每個錄音呼叫既有的 `_row(data_root, rec_selection, rec_slides)`，產生完全相同的 `wang_original_audio_index_v4`（`sermons: [rec1, rec2]`），並照常通過 `playback_alignment_problems()` 與 `diagram_index_problems(displayed, data_root=data_root)` 閘門。

`series_unit_slides_orchestrator.py` 在 `--unit-mode`（或對新系列預設開啟、對已有舊 `rec-01/rec-02` 狀態的舊系列自動維持舊模式）下，每個 Unit 只建立一個目錄 `slides-orchestrator/<unit_id>/attempt-1`，不再拆成 `rec-01`、`rec-02`。

## 5 修訂版增量視窗審核

### 5.1 什麼情況下一個視窗可以安全繼承？

當 `chapter_subunit_slides.run(..., revise_from=prev_dir)` 執行修訂版覆審時，`chapter_slide_eval.run_semantic_eval()` 先照常計算新版本的 `packet` 與全部 `windows = review_windows(packet)`，並計算每個新視窗的內容雜湊 `w_sha = _raw_sha256(window)`。

從上一輪已驗證的 `prev_receipt`（必須先通過 `semantic_eval_problems()` 的結構與簽章核對，僅允許「有未通過項目」而非「證據損毀」的 receipt）建立可繼承對照表：

一個視窗 `window` **必須同時滿足以下四條條件**，才允許繼承上一輪判定而不重呼評審模型：

1. **視窗輸入位元級一致**：`w_sha` 存在於上一輪 `prev_receipt["run"]["window_packets"]` 中。由於 `window` 本身已包含該視窗所有 `slides`、前後參考張 `context_slides`、`source` 原文、scoped `claims`、`argument_requirements` 與 `criteria`，只要該視窗或相鄰參考張有任何一字變動、`w_sha` 就會改變並強制重審。
2. **上一輪該視窗全數通過**：上一輪對該視窗內所有 `(slide, criterion)` 的判定皆為 `passed == True`（只要有一筆失敗或缺失就必須重審）。
3. **同一評審模型家族與相同評審標準**：`prev_receipt["run"]["model"] == model` 且 `prev_receipt["run"]["criteria"] == packet["criteria"]`。
4. **至少保留完整稽核軌跡**：新 receipt 的 `run` 明確記錄 `inherited_windows: {window_index: {"from_receipt_sha256": ..., "window_packet_sha256": ...}}`，並把該視窗原始 `raw_response` 複製進新 receipt 的 `raw_response["windows"]` 對應位置，確保新 receipt 仍可完全獨立通過 `_model_checks()` 與 `semantic_eval_problems()` 重放驗證。

### 5.2 Fail-Closed 邊界

- 若新舊版本的視窗切分改變（例如某張投影片被拆成兩張，導致後續所有視窗的 `slides` 或 `context_slides` 位移），所有位移視窗的 `w_sha` 都會不匹配，自動退回完整重審，絕不誤繼承。
- 若未傳入 `revise_from` 或 `prev_receipt` 不存在／無效，走既有全視窗審核流程。

## 6 失敗模式與不變量

| 失敗模式 | 偵測位置 | 處理方式（Fail Closed） |
| --- | --- | --- |
| 作者把跨堂兩段話合併到同一張投影片 | `chapter_slides.checked()` | 拒絕存檔，列出跨越的 `recording_boundaries` 句 ID 交由 repair 切開 |
| 某錄音在切分後沒有任何投影片 | `_split_unit_by_source()` | 拋出 `ValueError`，拒絕 stage |
| 修訂版改了相鄰參考張，導致推論銜接改變 | `w_sha = _raw_sha256(window)` | 因 `context_slides` 含相鄰張，`w_sha` 必然改變，自動觸發該視窗重審 |
| 舊系列（Series 4/6/7）混合舊 `rec-01/rec-02` 狀態重跑 | `series_unit_slides_orchestrator.py` | 偵測既有 `state.json` 含 per-recording 紀錄時維持舊模式；`stage()` 雙格式皆支援 |
| 增量繼承時誤繼承上一輪失敗視窗 | `run_semantic_eval()` | 只允許 `all(c["passed"] for c in prev_window_checks)` 的視窗繼承；否則強制重呼模型 |

## 7 Eval 驗收標準

### 7.1 Criteria（逐項可獨立核對）

1. **零跨錄音投影片**：跨堂 Unit 生成的每張投影片 `first..last` 100% 落在單一 `source_id` 內。
2. **播放格式等價**：Unit 模式經 `stage()` 產出的 `wang_original_audio_index_v4`，其 `sermons` 數量、播放順序、`media_url`、總秒數與既有 per-lecture 模式一致，且 `playback_alignment_problems()` 與 `diagram_index_problems()` 皆為 `[]`。
3. **舊格式 100% 回歸相容**：既有 Series 4/6/7 的 per-lecture `run_dirs`（2 個目錄）傳入 `stage()` 與 `semantic_eval_problems()` 全數通過，零修改。
4. **增量視窗審核精準省耗**：對一個 3–4 視窗的長單元修訂 1 張投影片時，僅重審受影響的視窗（1–2 個），其餘未變動視窗 100% 繼承，且最終 receipt 獨立通過 `semantic_eval_problems()` 驗證。

### 7.2 Key（真實跨堂單元基準）

- **跨堂 Unit 測試基準**：Series 7 **`U008`**（橫跨 `2018 NYSC 專題：馬太福音釋經（七）1` 與 `（七）2` 兩堂錄音，已有人工確認通過的兩堂產物可對照）。
- **增量審核測試基準**：Series 6 **`U01`**（22 張投影片、3 個視窗，`attempt-2` → `attempt-3` 僅修改 1 張 `S0224`；預期 3 個視窗中至少 1–2 個未變動視窗被直接繼承，減少 >= 33%–66% 審核呼叫）。

### 7.3 Grading（量化回報）

實作完成後以自動化測試＋真實樣本回報四項指標：
- 向下相容測試通過率（既有 `pytest` 全套 + 舊格式 `stage()` 測試）
- 跨堂 Unit（`U008`）邊界違規數（目標：`0`）與 `playback_problems`（目標：`0`）
- 增量審核實測：重審視窗數 / 總視窗數、繼承視窗數、新 receipt 獨立重放驗證結果（`passed` / `failed`）
