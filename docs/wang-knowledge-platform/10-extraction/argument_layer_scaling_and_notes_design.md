# 論證層四類來源與全庫放量設計（音頻逐字稿／視頻逐字稿／釋經筆記／釋經講義）

> **讀者**：Solution architect、Developer、神學編輯
> **類型**：規範
> **狀態**：當前（設計審查中，關聯卡片 `#986`）
> **與代碼對齊**：2026-12-05（核對到 `d163216f`）
> **權威範圍**：定義論證層的四類來源（講道音頻逐字稿、講道視頻逐字稿、釋經筆記、釋經講義）在結構形態、切分、抽取、審查、溯源錨點上的差異與統一入庫設計，以及四軌放量閘門與 Eval 準則。

## 目錄

- [1. 四類來源全貌與語料盤點](#1-四類來源全貌與語料盤點)
- [2. 核心對比：四類來源在論證層生成時的結構差異](#2-核心對比四類來源在論證層生成時的結構差異)
- [3. 釋經筆記與釋經講義的專屬適配設計](#3-釋經筆記與釋經講義的專屬適配設計)
- [4. 四軌放量架構與前置閘門](#4-四軌放量架構與前置閘門)
- [5. 規模化工程改動範圍](#5-規模化工程改動範圍)
- [6. 失敗模式與防護邊界](#6-失敗模式與防護邊界)
- [7. Eval 設計（釋經講義、釋經筆記與純音訊放量）](#7-eval-設計釋經講義釋經筆記與純音訊放量)
- [8. 實作與放量順序](#8-實作與放量順序)

---

## 1. 四類來源全貌與語料盤點

論證層的輸入來源明確分為 **4 類**（均寫入同一套 `wang_knowledge` 倉儲，以獨立 `source_type` 保留各自形態與溯源錨點，跨來源觀點收斂交由下游 CVP 層處理）：

| # | 來源類別 | 代表資料與位置 | 現況規模 | 論證層現況 | 前置條件 |
| --- | --- | --- | --- | --- | --- |
| **1** | **講道音頻逐字稿**（`sermon_audio`） | `config/sermon_series.json` 中純音訊系列（NYSC 馬太、2007 馬太、聖經與解經、Ruxin 約翰／羅馬／專題／洗禮／問答等） | 約 174 講（扣除 3 個重複馬太系列） | 已入庫 33 講；待生成約 141 講 | 補 Step 1 單講分批與 `independent_lectures`；Ruxin 系列待負責人完成錄音品質 smoke test |
| **2** | **講道視頻逐字稿**（`sermon_video`） | `config/sermon_series.json` 中含影片系列（達拉斯羅馬書、哥林多前後書、教牧書信、部分專題／雜題） | 約 192 講 | 已入庫 6 講；待生成約 186 講 | **投影片（slides）尚未就緒，排程器必須 fail-closed 攔截，待確認就緒後逐書卷解鎖** |
| **3** | **釋經筆記**（`notes_manuscript`） | `notes_to_surmon/series_db.json` 中 `d5c55bdf-6375-49e9-a08d-22eda1eaf21d`（《馬太福音釋經》，22 份 `final.md`） | 22 份（依 `solution_architecture.md`，排除 `project_type = transcript` 的 6 份編輯視圖） | 待適配與 Eval | 完成第 3.1 節筆記適配與 Eval 簽核 |
| **4** | **釋經講義**（`exegesis_handout`） | `notes_to_surmon/series_db.json` 中 `3273f9d4-3071-4f4a-b24e-c65778471450`（《希伯來書釋經》，印刷講義掃描 OCR `unified_source.md` + `*.jpeg`） | 首批《希伯來書講義第27–30頁》，持續掃描增長 | 待適配與 Eval | 完成第 3.2 節講義適配與 Eval 簽核 |

---

## 2. 核心對比：四類來源在論證層生成時的結構差異

前兩類（音頻／視頻逐字稿）已驗證成熟；第 3 類（釋經筆記）與第 4 類（釋經講義）雖同屬無音檔書面材料，但**內部形態截然不同**——筆記內容豐富、推理完整、已整理成書面散文；講義則是教授印發的上課骨架，濃縮度極高且常留白待課堂口講：

| 維度 | 1. 音頻逐字稿 | 2. 視頻逐字稿 | 3. 釋經筆記（`final.md`） | 4. 釋經講義（`unified_source.md`） |
| --- | --- | --- | --- | --- |
| **文本形態與資訊密度** | 口語線性展開，重複多、有故事與場務過渡 | 同左，外加投影片圖文（`native_slides`） | **內容豐富完整的書面散文**，有 `## / ###` 標題樹、完整推理、結構圖與經文辨析，無場務廢話 | **上課濃縮骨架**：經文引文佔比極高、極短斷言（7–15 字）、希臘／希伯來文文法簡寫、對照表、邏輯步驟列點 |
| **推理顯性度** | 教授口語逐步講白 | 同左（部分邏輯在投影片上） | **高度顯性**：前提、推論、神學結論均已寫完整 | **高度跳步／故意留白**：常只並列三節 LXX 經文與同源希臘字（如 `來 4:1`、`創 2:2`、`詩 95:11`），口頭推演留給課堂 |
| **切分依據** | Step 1 段落卡 + Step 2 跨講 seam | 同左（含跨講投影片語境） | **顯式標題樹**（`## / ###`）劃分邏輯單元，保留交叉結構代碼塊完整 | **先跨掃描檔按印刷頁碼串接**（去頁眉、接跨頁斷句），再按**經文段落**切分；尾頁未完段標 `incomplete_tail` |
| **聲音與歸屬風險** | 聽眾插問、轉述他人、耶穌對某人說、課堂排程 | 同左 + 防把未講的投影片字當口語錨點 | 無聽眾與場務；須防**標題與正文重複抽 Claim**、防過渡語升格為主主張 | 混有**印刷正文（`printed`）與頁邊手寫筆記（`margin_note`）**；另須抓出**嵌在經文括號內的釋經判斷**（如 `(παρακαλεῖτε ἑαυτοὺς not ἀλλήλους 勸別人就是勸自己)`） |
| **結構化區塊** | 幾乎無 | 投影片圖片與文字綁定 | 交叉結構代碼塊（如 `A-B-C-B'-A'`）、多層條列 | 4 欄互文對照表（如 `來 3:16–18` 詩 95 vs 民 14）、教授親寫邏輯鏈（`來 4:1–11 的邏輯` 13 步） |
| **實體溯源錨點** | 錄音 `start_ms` / `end_ms` | 影片 `start_ms` / `end_ms` + `slide:event_id` | `final.md` SHA256 + `heading_path` + 區塊序號 + 逐字引文 | **印刷頁碼（`page_num`）+ 原始掃描圖路徑（`p0027.jpeg`）+ `layer` + 區塊序號 + 逐字引文** |
| **人工驗收方式** | 聽原音 | 聽原音＋看原投影片 | 對照 `final.md` 原段 | **對照原頁掃描圖**（同時核對希臘／希伯來文 OCR 與頁邊手寫筆記） |
| **審查首要紅線** | 反問誤寫、對象擴大、場務誤抽、重構元評論噪音 | 同左 + 投影片未確認阻斷 | 大綱／條列高密度漏抽、標題重複抽點、結構塊被切碎 | **嚴禁對留白處腦補課堂推論**、防括號內判斷與極短斷言漏抽、防頁邊筆記混冒印刷正文 |

---

## 3. 釋經筆記與釋經講義的專屬適配設計

四類來源共用同一套論證圖模型（`unit-argument.json`、`nodes`、`edges`、`question_states`、`gaps`）與 PostgreSQL `wang_knowledge` 倉儲，但在**輸入投影、切分、提示規則、審查與驗收介面**依 `source_type` 分流：

```mermaid
flowchart LR
    T1["1. 音頻逐字稿\nsermon_audio"] --> A1["argument_source 封包\n時間軸 start_ms/end_ms"]
    T2["2. 視頻逐字稿\nsermon_video"] --> A2["argument_source 封包\n時間軸 + 確認版 slides"]
    T3["3. 釋經筆記\nnotes_manuscript (final.md)"] --> A3["notes_source 封包\n標題樹 + 完整散文 + 結構塊"]
    T4["4. 釋經講義\nexegesis_handout (unified_source.md)"] --> A4["handout_source 封包\n串頁碼 / 去頁眉 / 分 printed 與 margin_note\n保表格與括號註記"]

    A1 --> SEG1["跨講切分 / 單講切分"]
    A2 --> SEG1
    A3 --> SEG2["標題樹切分"]
    A4 --> SEG3["經文段落切分\n(跨掃描檔串接)"]

    SEG1 --> EXT["共用論證抽取與連線\n依 source_type 載入專屬規則"]
    SEG2 --> EXT
    SEG3 --> EXT
    EXT --> REV["Fidelity + Round-trip + Triage\n(依來源類型套用對應審查準則)"]
    REV --> DB["wang_knowledge PostgreSQL\n獨立 source_type 寫入"]
```

### 3.1 釋經筆記（`notes_manuscript`）適配要點
1. **來源身分嚴格檢查**：僅接收 `meta.json` 中 `project_type != "transcript"` 且具備 `final.md` 的母本，拒絕 6 份 `project_type = transcript` 編輯視圖。
2. **Markdown 區塊投影**：區分 `heading`（只提供 `heading_path` 上下文，不單獨建 Claim）、`prose`（正常分句）與 `outline_block` / `table`（交叉結構代碼塊與對照表整塊保留作結構證據）。
3. **標題樹切分**：依 `##`（超長時下探 `###`）切分邏輯單元，無須跑跨講 seam 切分。
4. **抽取與審查規則**：標題不重複建 Claim；保留書面高密度條列中每一條核心判斷；無音檔時間戳，錨點綁定 `final.md` SHA256 與 `heading_path`。

### 3.2 釋經講義（`exegesis_handout`）適配要點
1. **跨掃描檔按印刷頁碼串接**：同一講義系列按 `p0001..p00NN` 串接；濾除印刷頁眉（如 `希伯來書 王守仁 28` + `---`），接合跨頁斷句（如 p.27→p.28 中斷的 `來 3:12–13` 與 p.29→p.30 中斷的 `申 3:20`），保留雙頁碼錨點 `[27, 28]`。
2. **雙層來源標記（`printed` vs `margin_note`）**：
   - `printed`：教授印製講義正文；
   - `margin_note`：`> **【頁首/頁邊筆記整合】**` 與 `➡️ *[補充：...]*` 等課堂手寫補充。附著於特定經文的限定補充（如 `4:3a` 旁「現在沒有真實嘗到安息，只是一部份的祝福」）以 `qualifies` 連向該點並標明 `layer = margin_note`；頁首獨立聯想（如創 3:22–24）保持獨立組件，不硬接正文。
3. **保留結構證據與經文內嵌註記**：
   - Markdown 對照表（`來 3:16–18`）與教授親寫邏輯鏈（`來 4:1–11 的邏輯`）整塊保留；
   - 經文括號內的原文釋經判斷（如 `(παρακαλεῖτε ἑαυτοὺς not ἀλλήλους 勸別人就是勸自己)`）在投影時顯式標出，防止被當成純經文忽略。
4. **核心底線——零課堂腦補（`HANDOUT_RULES`）**：對只並列經文／希臘字根未寫結論的區塊，只記錄講義明寫的經文與字根對應（`evidence` / `observation`），**嚴禁替教授補寫課堂上才展開的推論**；未明寫的橋接如實留 `gaps`。
5. **尾頁未完段防護**：若掃描尾頁（如 p.30）停在尚未展開的經文列舉，標記 `incomplete_tail`，待後續頁碼（p.31+）補齊再合併切分。
6. **審閱介面**：`/admin/wang/series` 對講義單元提供「展開原頁掃描圖（`p0027.jpeg`）」對照核查。

---

## 4. 四軌放量架構與前置閘門

| 軌道 | 對應來源 | 閘門條件（fail-closed） |
| --- | --- | --- |
| **軌道 1：音頻逐字稿** | 剩餘純音訊系列（約 141 講） | 系列內全數無影片檔；Ruxin 系列待負責人完成錄音／講稿品質 smoke test 後解鎖 |
| **軌道 2：視頻逐字稿** | 含影片系列（約 186 講） | 預設攔截跳過（`blocked: video_slides_not_ready`），直到該系列確認 slides 就緒才逐書卷解鎖 |
| **軌道 3：釋經筆記** | `notes_to_surmon` 中 22 份 `final.md`（馬太福音釋經） | 通過第 7.2 節筆記 Eval（負責人簽核 Key）並排除 `project_type = transcript` |
| **軌道 4：釋經講義** | `notes_to_surmon` 中課程講義掃描系列（首批希伯來書） | 通過第 7.1 節《希伯來書講義第27–30頁》Eval（負責人簽核 Key） |

---

## 5. 規模化工程改動範圍

實作按軌道拆為三個獨立、可單獨驗收的模組：
1. **軌道 1＋2 基礎（音頻放量＋視頻閘門）**：
   - `series_unit_segmentation.py` Step 1 單講分批（每批 ≤120 段，防 Ruxin 200–300 段長講截斷）；
   - `independent_lectures: true` 單講獨立切分模式（洗禮、問答、雜題、單篇專題）；
   - `series_batch_runner.py` 多系列斷點續跑排程器（自動跳過 `argument_excluded: true`、已入庫系列與 slides 未就緒的視頻系列；每系列自動輸出 `review_triage.json`）。
2. **軌道 4 適配（釋經講義）**：
   - `handout_source` 串頁解析器（去頁眉、併跨頁句、分 `printed`/`margin_note`、保 `table`/`logic_outline` 與括號註記、綁定 `page_num`/`page_image`）；
   - `HANDOUT_RULES` 抽取與審查適配，以及審閱介面原頁掃描圖檢視。
3. **軌道 3 適配（釋經筆記）**：
   - `notes_source` 標題樹解析與 `NOTES_RULES` 抽取／審查適配。

---

## 6. 失敗模式與防護邊界

| 失敗模式 | 對應來源 | 防護機制（fail-closed） |
| --- | --- | --- |
| 講義留白處被腦補課堂推論 | 4. 釋經講義 | `HANDOUT_RULES` 嚴禁補寫未寫推論；Fidelity 專檢 `added` |
| 經文括號內原文辨析／極短斷言漏抽 | 4. 釋經講義 | 預處理顯式標註經文內嵌註記；Eval 必檢 |
| 頁邊手寫筆記混冒印刷正文 | 4. 釋經講義 | 強制標記 `layer = margin_note`，入庫與介面分層顯示 |
| 頁眉與跨頁斷句汙染論證 | 4. 釋經講義 | 依 `<!-- Page: ... -->` 濾頁眉、併跨頁句、保雙頁碼錨點 |
| 掃描尾頁切斷半截論證 | 4. 釋經講義 | 未結尾段標 `incomplete_tail`，等後續頁補齊再切分 |
| 筆記標題重複建 Claim／交叉結構塊切碎 | 3. 釋經筆記 | `heading` 僅作上下文；`outline_block`/`table` 整塊保留 |
| 編輯視圖冒充釋經筆記母本 | 3. 釋經筆記 | 強制檢查 `meta.json` `project_type != "transcript"` |
| Ruxin 長講 Step 1 截斷 | 1. 音頻逐字稿 | Step 1 每批 ≤120 段分批並校驗 `pk` 1-to-1 |
| 視頻講道缺 slides 被偷跑 | 2. 視頻逐字稿 | 排程器檢查影片屬性，未標 `slides_ready` 一律攔截跳過 |

---

## 7. Eval 設計（釋經講義、釋經筆記與純音訊放量）

依 `A model step starts from its eval` 規範，每個新來源形態均先經量化 Eval 與負責人簽核 Key 後才放量：

### 7.1 釋經講義 Eval（軌道 4）
- **Criteria**：`C1 零課堂腦補`（Fidelity `added` = 0）、`C2 括號與極短斷言零漏抽`（如 `παρακαλεῖτε ἑαυτοὺς not ἀλλήλους`、`來 3:14` 有條件關係）、`C3 表格與 13 步邏輯鏈完整`、`C4 頁邊筆記分層正確`（p.29 頁首與 `4:3a` 補充均標 `margin_note`）、`C5 去頁眉與頁碼原圖錨點 100% 正確`。
- **Key**：以 `notes_to_surmon/希伯來書講義第27–30頁/unified_source.md` 建立標準答案，**經負責人簽核後凍結**。
- **Grading**：每輪量化回報 `covered`、`missing`、`over_inferred`、`margin_misattributed`、`fidelity_findings`、`rt_high_med_omissions`。

### 7.2 釋經筆記 Eval（軌道 3）
- **Criteria**：`C1 交叉結構塊完整`、`C2 標題零重複建 Claim`、`C3 高密度列點零漏抽`、`C4 零腦補`、`C5 final.md 區塊與標題路徑錨點正確`。
- **Key**：以 `notes_to_surmon/13_章/final.md`（《天國的比喻》）建立標準答案，**經負責人簽核後凍結**。
- **Grading**：每輪量化回報 `covered`、`missing`、`merged`、`extra_dup`、`fidelity_findings`、`rt_high_med_omissions`。

### 7.3 純音訊 Ruxin / 問答體裁 Smoke Test（軌道 1）
- **Criteria**：Ruxin 200–300 段長講 Step 1 零 `pk mismatch`；`Ruxin 問答` 聽眾提問零誤歸教授判斷；Fidelity 0 findings、Round-trip 0 `high`/`medium` distortions。
- **試跑樣本**：待負責人完成 Ruxin 錄音品質 smoke test 後，先抽 1 個純音訊小系列與 2 講 `Ruxin 問答` 試跑並以 `review_triage.json` 覆盤。

### 7.4 釋經講義論證層 → 投影片＋第一人稱講稿＋審閱 PDF（`handout_lecture_renderer`）
- **核心設計原則（論證驅動，而非頁序平鋪）**：
  1. **確定性圖拓撲前置分析（Stage 1）**：先從已通過忠實度審查的 `units/*/unit-argument.json` 計算各單元的入度（in-degree）樞紐節點（hub claims）、完整支撐子樹、顯性對比／共同原則訊號、原子表格／邏輯鏈、手寫頁邊筆記（行內 `qualifies` 與頁首獨立筆記），以及 `claims == 0` 的留白並列區塊。
  2. **嚴格溯源的結構化生成（Stage 2）**：由模型依圖拓撲與 `source_package.json` 生成結構化 `lecture_deck.json`（不輸出原始 HTML，每張投影片強制綁定 `source_unit_ids` 與 `source_node_ids`）；凡高入度對比樞紐（如「約書亞的迦南安息 vs. 大衛之後耶穌福音所應許的末世天上安息＋共同原則」）須獨立成對比專題頁，不可拆散或擠在半欄；口語講稿使用王教授第一人稱釋經課口吻，嚴禁「證明作者」等第三方評述，支援經文編號放括號或投影片框內不唸出，頁邊補充明確標記 `【頁邊補充：...】`，`claims == 0` 留白段嚴格零腦補。
  3. **教會查經延伸嚴格劃界（可選 `--include-discussion`）**：若啟用生活應用／小組討論頁，必須標記 `kind = "church_discussion"`、視覺改用青綠色版面、標題明示「教會查經延伸（非王教授原講義正文）」，且**禁止以王教授第一人稱口氣撰寫講稿**；左欄僅引用原講義已給出的經文依據，右欄放小組討論題。
  4. **獨立模型忠實度複核（Stage 3）＋ 確定性 PDF 渲染（Stage 4）**：由獨立訂閱審查模型逐頁核對 `added_theology`、`missing_hub`、`boundary_violation`、`voice_violation`，通過後以純 Python 模板渲染 HTML 並透過 Headless Chrome 產出附原始掃描件附錄之審閱版 PDF。
- **Criteria**：
  - `L1 樞紐對比獨立成頁`（高入度對比樞紐如 `C020 → C021 → C025` 獨立成對照專題頁，整合跨頁佐證）；
  - `L2 100% 節點溯源與 Claim 覆蓋`（所有 `source_node_ids` 均存在於 `unit-argument.json`，且全部 unit claims 100% 覆蓋）；
  - `L3 零課堂腦補與邊界保真`（`U02` 留白段零腦補、`margin_note` 明確標示、頁首獨立筆記不硬連主線、`church_discussion` 不冒充教授原話）；
  - `L4 第一人稱釋經課口吻`（零「證明作者／作者論證」等第三方語句，保留關鍵希臘文／希伯來文，無重複經文照唸）；
  - `L5 獨立審查零高／中風險缺陷` 且 PDF 逐頁無截斷重疊。
- **Key**：以負責人與同工審閱確認之《希伯來書講義第27–30頁》10 頁樣板結構（8 頁釋經投影片＋1 頁嚴格劃界之生活應用討論頁＋1 頁原件掃描附錄）作為基準。
- **Grading**：每輪量化回報 `claim_coverage_pct`、`hub_slides_dedicated`、`invalid_node_refs`、`forbidden_voice_hits`、`fidelity_passed`、`fidelity_findings_count`。

---

## 8. 實作與放量順序

1. **負責人審閱本設計文檔（`#986`）**，確認四類來源的差異邊界與各自 Eval 樣本。
2. **依您決定的優先順序推進**：
   - **軌道 4（釋經講義）**：實作 `handout_source` 與 `HANDOUT_RULES`，先產出《希伯來書講義第27–30頁》Eval Key 請您簽核；
   - **軌道 1＋2（純音訊放量＋視頻閘門）**：實作 Step 1 分批、`independent_lectures` 與斷點續跑排程器，先跑非 Ruxin 的 `聖經與解經`（3 系列 13 講），Ruxin 待您 smoke test 後開跑；
   - **軌道 3（釋經筆記）**：實作 `notes_source` 與 `13_章/final.md` Eval Key 簽核後放量。
