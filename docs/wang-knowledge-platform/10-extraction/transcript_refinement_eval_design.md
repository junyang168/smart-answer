# 音訊轉錄與精修管線 Eval-First 改造設計

> **讀者**：Solution architect、Developer、神學編輯
> **類型**：規範
> **狀態**：當前，#859 評測設計草案，待負責人確認後啟動第一輪基線與改造
> **與代碼對齊**：2026-11-26（核對到 `29f71eff` 的 `transcript_gemini_audio.py`、`transcript_gemini_proofreading.py` 與 `transcript_word_timing.py`）
> **權威範圍**：#859 轉錄與精修管線的評測標準（Criteria）、標準答案（Key）、計分方式（Grading）與改造次序；不覆寫正式逐字稿，不改變既有來源准入、Claim 或 CVP 規則。

本設計遵循 [Project Mission Statement](../00-overview/project_mission_statement.md) 與 [Solution Architecture](../00-overview/solution_architecture.md)，先建立可量化的評測基準，再針對實測失敗改造 [transcript_gemini_audio.py](../../../backend/pipeline/transcript_gemini_audio.py) 與 [transcript_gemini_proofreading.py](../../../backend/pipeline/transcript_gemini_proofreading.py)。

## 目錄

- [1 目標與範圍](#1-目標與範圍)
- [2 Eval 設計：Criteria Key 與 Grading](#2-eval-設計criteria-key-與-grading)
  - [2.1 Criteria](#21-criteria)
  - [2.2 Key](#22-key)
  - [2.3 Grading](#23-grading)
- [3 改造順序與驗證紀律](#3-改造順序與驗證紀律)

## 1 目標與範圍

現行 Gemini 音訊轉錄與精修管線建於導入 Eval-First 之前，尚未在真實人工精校講道上建立量化評測。本次改造對齊四項目標，最終確保下游論證層能準確抽取教授的主張、依據與限定：

1. **保持教授講話原意，尤其不能產生歧義**：不漏講、不潤飾、不以通行聖經譯本覆寫原話，否定詞、經文章節、專名外文與引語邊界不得致歧義。
2. **準確區分教授與聽眾的講話**：聽眾發言不得混入教授主張；教授自問自答或引述他人不得誤標為聽眾；原聲聽不清則保留「說話者未明」。
3. **軟刪除無意義的重複與非講道雜項**：口吃、未完成起頭與場務雜話以 `~~...~~` 軟刪除並保留原字可追溯；不得誤刪教授刻意強調的重複或有效論證。
4. **降低人工審核負擔**：減少真實錯誤與假警報，讓同工只處理真正需要人判斷的疑點。

## 2 Eval 設計：Criteria Key 與 Grading

### 2.1 Criteria

每一項標準皆可獨立核對，且直接對應上述四項目標：

| 編號 | 目標 | 什麼算對（逐條可檢） | 紅線（Hard Fail） |
| --- | --- | --- | --- |
| C1 | 保原意、零歧義 | 忠實保留口述原意、經文章節、專名、英文／希臘文／希伯來文與引語起止；標點不改變句義或歸屬 | 否定詞翻轉、經文章節數字錯、專名／神學術語改錯、引語邊界錯置導致引述變主張、精修擅自刪句或潤飾改寫 |
| C2 | 教授／聽眾區分 | 每段真實聽眾發聲標為 `audience`；教授自問自答與引述保持 `professor`；聽不清標為 `uncertain` | 聽眾發聲混入教授正文未被標出；快速問答黏在同一輪次未切開；將教授誤標為聽眾 |
| C3 | 軟刪除無意義重複 | 無意義口吃、相鄰重複字詞、未完成起頭與場務雜話標為 `~~...~~`，保留原字不硬刪 | 誤刪教授刻意強調的重複、正常疊詞、修辭排比、教學例子或有效論證 |
| C4 | 降低人工審核負擔 | 需人工手改的錯誤與無謂假警報同步下降；待核對項能準確跳回原聲位置 | 假警報過多導致同工必須逐段重聽，或隱匿真正疑點（如整段重寫未報異常） |

### 2.2 Key

第一份標準答案選用負責人已於 2026-11-13 精校並發布的 **2017 NYSC《馬太福音釋經（六）》第四講**（`2017 NYSC 專題：馬太福音釋經（六）4`／《太19 解經與生命》）。此講天然涵蓋密集聽眾問答、臺灣國語口音、英文混讀、經文解經與大量口吃軟刪除：

| 項目 | 凍結事實 |
| --- | --- |
| 來源音訊 | `/Volumes/Jun SSD/church-website-video/2017 NYSC 專題：馬太福音釋經（六）4.mp3`（3,181.8 秒，53.0 分鐘） |
| 音訊 SHA-256 | `4d7e666ab2eddc19a259bc1441db776d449d2d4ae1720cebbca2cd73cddfcdb3` |
| 發布稿路徑 | `/opt/homebrew/var/www/church/web/data/script_published/2017 NYSC 專題：馬太福音釋經（六）4.json` |
| 發布稿 SHA-256 | `e58b0a799601a15ce9a356d458565ff496ec467a4f700742de072cdd96ce6f39` |
| 結構統計（全片） | 175 段、13,920 字；`**教授**` 標記 46 處、`**聽眾**` 標記 38 處、`**說話者未明**` 0 處；`~~...~~` 軟刪除 108 處（分布於 76 段） |
| 快速迭代窗口（負責人確認） | 前 20 分鐘（`p1`–`p70`，`0.00s`–`1202.80s`，自然句界切斷）；共 70 段、5,532 字，含 17 處聽眾發言與 49 處軟刪除 |
| Round 0 基線產物 | `/Volumes/Jun SSD/sermon-media-batches/ny-sc-2017-matthew-6-124-20261110/lecture-4-timing-rerun-v1/layout.json`（同音訊 SHA、既有 `gemini-proofreading.v2` 完整執行結果，無須重複付費） |

各時段內容分布均勻（00–10 分 7 處聽眾／30 處軟刪；10–20 分 10 處聽眾／19 處軟刪；20–30 分 10 處聽眾／15 處軟刪；30–40 分 3 處聽眾／22 處軟刪；40–53 分 8 處聽眾／22 處軟刪）。此外，`transcript_review` 目錄保留了由機器初稿到終稿的 384 次人工修訂歷程，可直接對照負責人實際付出的人工修訂項目。

Key 簽署規則：

1. 負責人確認以全片 53 分鐘發布稿作為開發 Key（或指定其中特定時段作快速迭代子集，再以全片驗收）。
2. 從發布稿中抽出重點核對清單：容易產生歧義的否定／經文／專名／引語處，以及「教授刻意強調、不可軟刪」的反例，由負責人簽核後凍結為 Key 附件，不隨模型輸出修改。
3. 本講一旦用於調整提示或程式，即歸入開發集；驗證遷移能力時，須另取未參與調參的講道重跑同一套 Grading。

### 2.3 Grading

每一輪跑完必須輸出同一組可比較的量化數字，禁止只給主觀印象：

| 面向 | 必報指標 | 計算說明 |
| --- | --- | --- |
| 原意與忠實度（C1） | `critical_ambiguity_errors`、`omitted_spans`、`text_cer` | 去除軟刪除標記後與 Key 對齊計算 CER；另針對 Key 紅線清單與大幅差異處逐一判定是否造成歧義或漏句（目標 `critical_ambiguity_errors = 0`） |
| 教授／聽眾區分（C2） | `audience_recall`、`audience_precision`、`prof_as_audience`、`mixed_turn_errors` | 以時間與文字重疊把候選輪次配對到 Key 的 38 處聽眾與 46 處教授標記，分開統計漏標、誤標與未切開的問答 |
| 軟刪除品質（C3） | `soft_delete_precision`、`soft_delete_recall`、`critical_over_deletions` | 以原文字面區間配對 Key 的 108 處 `~~...~~`；優先嚴控誤刪有效內容（`critical_over_deletions = 0`） |
| 人工審核負擔（C4） | `estimated_human_edits`、`false_alarms`、`timing_review_count`、`cost_usd`、`elapsed_s` | 統計候選與 Key 之間的最小編輯區塊數，以及多餘的 `timing_review`／重複 `omissions` 假警報數，另報實際模型費用與耗時 |

## 3 改造順序與驗證紀律

只有經 Grading 證實的失敗，才能驅動程式或提示改動：

1. **Round 0（現狀基線）**：先寫好離線 Grading 腳本，不改現有管線，直接用現行的 `gemini-3.5-transcribe` + `gemini-3.8-flash` + `gpt-6.1-sol` 跑本講，產出 Round 0 完整分數表與失敗分類。
2. **Round 1（精修護欄與模型 A/B）**：針對 Round 0 的 C1／C4 失敗，補上 Flash 精修守恆護欄（或改為受控局部編輯），並在同一份凍結 `transcribe.json` 上做 `gemini-3.8-flash` 與 `gemini-4-hydrogen` A/B 比較。
3. **Round 2（切分時鐘、講員與軟刪除）**：依 Round 0–1 暴露的真實失敗，決定改造一次解碼 PCM + 停頓切窗、改善快速問答講員切分，以及評估軟刪除是否改由可聽原聲的模型處理。
4. **遷移驗證**：開發集達標後，另選一篇未參與調參的已精校講道跑同一套 Grading，確認沒有對單一講道過擬合。
