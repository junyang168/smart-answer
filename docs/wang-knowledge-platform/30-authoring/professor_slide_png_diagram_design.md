# 教授原版投影片接入設計（PNG 結構圖與 Markdown 參考素材）

> **讀者**：神學編輯、Solution architect、Developer。
> **類型**：規範。
> **狀態**：當前（草案，待負責人審閱確認）。
> **與代碼對齊**：未核對（設計階段，尚未實作；對應工單 `#950`）。
> **權威範圍**：影片轉錄系列（如系列 8、系列 9 及後續影片講座）中，教授原版 PPT 如何分類、清理、進入論證層與聆聽投影片管線，以及前端渲染與驗收標準。

## 目錄

- [1. 背景與核心原則](#1-背景與核心原則)
- [2. 兩軌分類規則：PNG 結構圖 vs. Markdown 參考素材](#2-兩軌分類規則png-結構圖-vs-markdown-參考素材)
- [3. PNG 結構圖的產出、儲存與資料契約](#3-png-結構圖的產出儲存與資料契約)
- [4. Markdown 參考素材如何進入投影片生成與審閱](#4-markdown-參考素材如何進入投影片生成與審閱)
- [5. 後端管線與前端播放器改動](#5-後端管線與前端播放器改動)
- [6. 失敗模式與 Fail-Closed 防護](#6-失敗模式與-fail-closed-防護)
- [7. Eval（實作與首次量產前須負責人確認）](#7-eval實作與首次量產前須負責人確認)
- [8. 實施階段與待確認決策](#8-實施階段與待確認決策)

## 1. 背景與核心原則

系列 8（2021 馬太福音釋經八，4 堂共提取 145 張）與系列 9（2022 馬太福音釋經九，2 堂共提取 96 張）皆由影片轉錄，原版 PPT 截圖與 `explanation_binding` 已保存於 `DATA_BASE_DIR/transcript_review/<lecture>/`。

實測抽檢顯示教授原版 PPT 有兩個並存的事實：

1. **學術與結構價值極高**：包含帶完整重音符號的希臘文原詞（如 `βλέπετε`、`ἔννομος χριστοῦ`、`συνθήκη` 與 `διαθήκη`）、七十士譯本對照（`耶 34 (LXX 41):13, 18-19`），以及二維結構圖（`太 23` 的 `Xism` 交叉箭頭、`太 23:13-32` 的 `A-B-C-D-C-B-A` 四色對稱結構、`可 13:5 / 13:23` 的 `Inclusio`）。
2. **截圖本身不能直接作為最終成品**：解析度僅 `444×332` 至 `480×360`（4:3 標清截幀），多處殘留大號白色滑鼠指標與左下角 PowerPoint 播放控制列；且內容定位為「講台板書」，大多數頁面僅列經文與原詞，缺少教授口頭展開的推論步驟、反駁理由與問答結論。

據此確立三條不可交易的設計原則（見負責人 2026-12-03 裁定）：

- **論證層只使用 PNG 儲存結構圖（diagrams）**：不再讓大模型生成 SVG；既有已發布章節的 SVG 保持只讀相容，不中斷現行頁面。
- **其餘所有內容一律使用 Markdown**：經文引用、希臘文詞註、詞義對照、條列論點與一般表格皆以 Markdown／結構化文字保存，不存為圖片。
- **忠於教授原意，不增不減**：原版 PPT 的希臘文拼寫、重音符號與結構層次視為權威依據；同時保留既有同步投影片的口頭論證要點、和合本經文與獨立審閱把關。

## 2. 兩軌分類規則：PNG 結構圖 vs. Markdown 參考素材

每一張從影片提取的教授原版 PPT（位於 `transcript_review/<lecture>/assets/<asset_id>/original.png`）在進入論證層前，必須先經過明確的二元分類，加上過濾無效幀：

| 類別 | 判定條件 | 產出形態 | 進入管線的位置 |
| --- | --- | --- | --- |
| **結構圖（`diagram`）** | 含有**無法被純線性文字等價表達的二維空間關係**：交叉箭頭（`Xism`）、多層對稱縮排配色（`A-B-C-D-C-B-A`）、跨節括弧或連線（`Inclusio`）、時間軸、集合重疊圖、流程關係圖 | 清理或高清重製的 **PNG**（含來源雜湊與文字轉錄） | 論證層節點的 `diagrams[]` → 投影片 `diagram_spans` → 前端 `<Diagram>` |
| **文字參考（`markdown_reference`）** | 純經文投影、經文附括弧希臘文原詞、詞彙定義對照（如 `συνθήκη` vs `διαθήκη`）、純條列論點（如「時代論對太 24 解釋的困難 1. 2.」） | 結構化 **Markdown**（含經文出處、原詞清單、原文摘錄） | 論證層／`claims-context` 的 `professor_slide_notes` → 供寫手寫 `inline_notes` 與要點，供審閱員核對原詞 |
| **排除（`ignore`）** | 講員鏡頭、封面標題頁、空白過場、與前一張完全重複僅游標移動的重複幀 | 不產出 | 記錄於分類清單並標明原因，不進論證層 |

```mermaid
flowchart LR
    A["transcript_review 原始截圖 + explanation_binding"] --> B{"分類與去重"}
    B -->|"二維結構圖"| C["高清 PNG 產出與去雜訊"]
    B -->|"經文／希臘詞／條列"| D["權威 Markdown 轉錄"]
    B -->|"重複幀／非內容"| E["記錄略過"]
    C --> F["論證層 diagrams (PNG + SHA-256)"]
    D --> G["claims-context professor_slide_notes (Markdown)"]
    F --> H["chapter_slides + ChapterSlide.tsx 雙欄渲染"]
    G --> H
```

### 2.1 在聆聽 PPT 中的實際呈現方式

聽眾看到的始終是一套統一、高清的現代同步投影片，而不是「網頁排版與 360p 藍底截圖交替拼貼」。教授原版 PPT 的四類頁面分別以如下方式融入我們的投影片畫面：

1. **二維結構圖頁（`diagram`）**：如 `太 23` 的 `Xism` 交叉箭頭、`太 23:13-32` 的 `A-B-C-D-C-B-A` 四色對稱結構、`可 13:5 / 13:23` 的 `Inclusio`。
   - **呈現方式**：轉為深色高清重製版 PNG（去滑鼠與播放列），在教授講到該結構時出現於**共用展示區**（桌面為右欄、手機為下方，可點擊全屏放大）；左欄同步逐條亮起我們整理的口頭推論要點。
2. **經文＋括弧希臘文頁（`markdown_reference`）**：如 `林前 9:21`（`ἔννομος χριστοῦ`）、`太 24:34`（`ἡ γενεὰ αὕτη`、`ταῦτα`、`γένηται`）、`太 5:17-18`（`καταλῦσαι / πληρῶσαι`）。
   - **呈現方式**：**不貼截圖**（避免同時出現圖片經文與和合本經文卡）。由共用展示區照常顯示清晰和合本經文，並把教授原圖高亮的詞對應標亮，**節下短註 `inline_notes` 逐字採用教授原圖的希臘文原詞（含重音）與譯註**；左欄要點補齊教授口頭展開的論證。
3. **詞義對照／條列論點頁（`markdown_reference`）**：如 `約：συνθήκη 合同 / διαθήκη 遺命`、`時代論對太 24 解釋的困難 1. 2.`。
   - **呈現方式**：不貼截圖，保留教授原圖的精確希臘文、音譯與措辭，直接融進要點區，並接續補全教授口頭往下推的結論。
4. **口頭長段推論／問答／故事（原 PPT 停在舊頁不動）**：
   - **呈現方式**：完全由我們的同步投影片按話題正常換張、逐條亮出問答與結論，不再如原影片般停在同一節經文 3–5 分鐘不動。

## 3. PNG 結構圖的產出、儲存與資料契約

### 3.1 視覺清理與高清產出

由於原始截圖僅 `480×360` 且常帶滑鼠箭頭與 PowerPoint 控制列，結構圖 PNG 必須滿足以下品質下限才能進入論證層：

1. **無介面雜訊**：不得包含滑鼠指標、PowerPoint 左下角控制列或影片黑邊。
2. **解析度與可讀性**：寬度至少 `1200 px`（建議 16:9 或 4:3 依原圖比例自適應），中文與希臘文重音符號在手機與桌面皆清晰可辨。
3. **視覺適配深色投影片**：採用深色背景（對齊現行聆聽頁 `slate-950` / 深海軍藍）與高對比文字／箭頭，保留教授原本的顏色分組語義（例如對稱結構中同組字母同色），不套用前端反色濾鏡。
4. **雙軌產出方式**（實作時經 Eval 驗證後擇一作為預設）：
   - **確定性版面轉 PNG**（HTML/CSS 精準排版後無頭瀏覽器截圖為 2x PNG）：適合 `A-B-C-D-C-B-A` 對稱縮排、`Inclusio`、交叉箭頭等字形與希臘文重音要求 100% 零錯字的結構圖；
   - **影像模型清理／重繪 PNG**（以原圖為參考輸入）：僅在手繪或複雜示意圖需要時使用，且必須通過逐字人工／視覺核對，禁止出現希臘文亂碼或文字漂移。

### 3.2 儲存位置與內容定址

- 靜態圖檔存放於公開靜態目錄 `DATA_BASE_DIR/slide_diagrams/<sha256>.png`（透過既有 `/web/data/slide_diagrams/<sha256>.png` 或專用 `/web/slide-diagrams/<sha256>.png` 路由提供，不把數百 KB 的 PNG Base64 塞進預覽與目錄 JSON）。
- 檔名即圖檔位元組的 SHA-256，不可原地覆寫；任何重繪產生新的 SHA-256。

### 3.3 論證層與投影片資料契約

論證層節點（`unit-argument.json` 與 `claims-context.json`）中的 `diagrams[]` 項目擴充如下（與既有舊版 `svg` 欄位互斥並存，確保太 5–16 章零破壞）：

```json
{
  "title": "太 23:13-32 七禍對稱結構（A-B-C-D-C-B-A）",
  "origin": "professor_slide",
  "kind": "professor",
  "media_type": "image/png",
  "sha256": "<png_bytes_sha256>",
  "image_url": "/web/slide-diagrams/<sha256>.png",
  "width": 1600,
  "height": 1200,
  "alt_markdown": "太 23:13-32：A(13) ... D(23-24) ... A(29-32)",
  "source_asset_id": "a9327961...",
  "source_asset_sha256": "<original_png_sha256>",
  "source_lecture": "2021 NYSC 專題：馬太福音釋經（八）王守仁 教授 4之1",
  "explanation_span": {
    "paragraph_id": "101",
    "start_ms": 342000,
    "end_ms": 406000
  }
}
```

說明：

- `alt_markdown` 保存該圖的純文字結構描述，用於無障礙 `alt`、檢索與審閱核對，不在論證層內存任何 SVG。
- `source_asset_sha256` 將高清 PNG 綁定回 `transcript_review` 的原始提取截圖，滿足溯源與審計要求。
- `explanation_span` 承接既有 `context.json` 內已對齊的 `explanation_binding`，供 `chapter_series_slide_input` 自動計算該圖所屬的單元句號範圍（`diagram_spans`）。

## 4. Markdown 參考素材如何進入投影片生成與審閱

所有分類為 `markdown_reference` 的教授原版 PPT，依 `explanation_binding` 的時間／段落範圍歸入所屬單元的 `claims-context.json`（欄位 `professor_slide_notes`）：

```json
{
  "source_asset_id": "a4791e88...",
  "sentences": ["S0042", "S0055"],
  "scriptures": ["1co-9-21"],
  "greek_terms": [
    {"term": "ἔννομος χριστοῦ", "gloss": "在基督律法之下"}
  ],
  "markdown": "### 林前 9:21\n向沒有律法的人……在基督面前，正在律法之下（**ἔννομος χριστοῦ** 在基督律法之下）。"
}
```

在管線中的三個作用：

1. **寫手提示（`chapter_slides.user_prompt`）**：明確告知寫手 `professor_slide_notes` 是教授現場投影的原始文字，凡該區段涉及希臘文原詞拼寫、重音符號與 LXX／平行經文出處，**必須以此為準**，不得自行拼造希臘詞形；同時仍須從逐字稿補齊教授口頭講出的推論理由與結論。
2. **經文短註校驗（`inline_notes`）**：若教授原版 PPT 已明列某節的希臘原詞與短譯（如 `ἔννομος χριστοῦ`），寫手產出的 `inline_notes.original` 可直接對照核實。
3. **獨立審閱（`chapter_slide_eval`）**：將對應句號範圍內的 `professor_slide_notes` 一併提供給審閱模型，使審閱能核對投影片是否漏掉教授特別高亮的原文關鍵詞或弄錯希臘文拼寫。

## 5. 後端管線與前端播放器改動

### 5.1 後端管線

| 模組 | 改動內容 |
| --- | --- |
| `backend/pipeline/chapter_series_slide_input.py` | 1. 支援從 `unit-argument.json` 讀取 `media_type == "image/png"` 的 `diagrams`，並依 `explanation_span` 投影成 `diagram_spans`；<br>2. 彙整落在該單元句號範圍內的 `professor_slide_notes` 寫入 `claims-context.json`；<br>3. 修復系列 8 `2021-nysc-matthew-8` 指向已刪除 `wkp-889` worktree 的舊 `source_path`。 |
| `backend/pipeline/chapter_slides.py` | 1. 放寬所有 `if "svg" in d` 條件為支援 `("svg" in d) or (d.get("media_type") == "image/png" and d.get("image_url"))`；<br>2. `timed_diagrams()` 對 PNG 直接輸出 `image_src: item["image_url"]` 與 `media_type: "image/png"`（不轉 Base64 SVG）；<br>3. `user_prompt()` 在存在 `professor_slide_notes` 時附上精簡的 Markdown 參考區塊。 |
| `backend/pipeline/chapter_listening_eval.py` | `diagram_index_problems()` 同時驗證 PNG 圖檔：路徑必為 `/web/slide-diagrams/<sha256>.png`、磁碟檔案存在、位元組開頭為合法 PNG magic bytes（`\x89PNG\r\n\x1a\n`）、且實際 SHA-256 等於 `diagram["sha256"]`。 |
| `backend/pipeline/professor_slide_ingest.py`（新增） | 可重跑的系列級工具：讀取 `transcript_review/<lecture>/context.json` → 分類（`diagram` / `markdown_reference` / `ignore`）→ 產出 PNG 與 Markdown 清單 → 產出可綁入 `unit-argument.json` 的結構化索引，所有步驟皆可緩存與斷點續跑。 |

### 5.2 前端播放器與版面調整（經文與結構圖共用展示區）

現行 `ChapterSlide.tsx` 在有圖時將 `<Diagram>` 放右欄、又將 `<Verse>` 疊在兩欄正下方，造成縱向空間浪費；實務上結構圖與逐節經文極少需要同時佔滿畫面。本設計一併將版面改為**「主欄（標題＋要點）＋ 共用展示區（結構圖／經文二選一）」**：

- **只有要點（無圖、無已讀經文）**：主欄全寬顯示，保持大字閱讀體驗。
- **有結構圖或有已讀經文（絕大多數情況僅其一有效）**：桌面採左右雙欄（左欄標題＋逐條要點，右欄為**共用展示區**，顯示 `<Diagram>` 或 `<Verse>`）；手機維持上下分區（上方標題＋當前要點，下方共用展示區）。
- **少數同一張同時存在結構圖與已讀經文時**：共用展示區自動顯示**較晚出現／教授此刻正在講的那一個**（比較最新經文 `at` 與圖的 `at`，或當下正在朗讀經節時優先顯示經文），並在該區右上角提供輕量切換膠囊（`結構圖 | 經文`），讓聽眾可隨時一鍵切換、不再上下堆疊擠爆版面。

| 檔案 | 改動內容 |
| --- | --- |
| `web/src/app/resources/wang-repository/audio/ChapterSlide.tsx` | 1. 將 `<Diagram>` 與 `<Verse>` 整合進同一個共用展示區（桌面右欄、手機下方），僅在兩者同時有效時顯示 `結構圖 \| 經文` 切換膠囊；<br>2. `SlideDiagram` 型別新增可選 `media_type?: "image/svg+xml" \| "image/png"`；<br>3. `<Diagram>` 的 `default` 分支：允許 `image_src` 為 `/web/slide-diagrams/` 開頭的 `.png`（或 `data:image/png;base64,`），**不套用**舊白底 SVG 的 `invert hue-rotate-180 mix-blend-screen` 反色濾鏡，原色深底呈現並支援點擊放大檢視。 |
| 靜態資源路由（`web/` 或 nginx） | 確認 `/web/slide-diagrams/<sha256>.png` 在開發、預覽與生產環境皆可正確回傳 `image/png` 與長快取標頭（不可變雜湊檔名）。 |

## 6. 失敗模式與 Fail-Closed 防護

1. **PNG 檔遺失或雜湊不符**：`chapter_listening_eval.diagram_index_problems()` 與 `chapter_series_slide_preview.stage()` 直接阻擋預覽與發布，絕不顯示破圖。
2. **假副檔名或 SVG 偽裝成 PNG**：入庫與驗收皆檢查 PNG magic bytes 與實際圖片寬高（`>= 1200 px` 寬）。
3. **非結構圖誤入 PNG 通道**：若分類器把純經文頁判成 `diagram`，會在預覽雙欄出現「右欄貼經文圖片、下方又貼和合本經文」的重複畫面；透過分類 Eval 的 precision 指標（見第 7 節）與單一投影片不可重複呈現同節經文規則把關。
4. **希臘文重音或拼寫失真**：結構圖若採用 HTML→PNG 確定性渲染，文字直接取自人工核實或高準確 OCR 的 Unicode 字串，杜絕影像擴散模型把希臘字母畫糊。
5. **滑鼠箭頭或播放列洩漏**：若任何路徑直接裁剪原圖，未經清理不可入庫；原則上所有 `diagram` 皆經確定性重繪或驗收無雜訊。
6. **舊版章節相容性**：太 5–16 章既有 SVG 仍走原 `data:image/svg+xml;base64,` 分支與原反色濾鏡，既有單測與頁面行為零變動。

## 7. Eval（實作與首次量產前須負責人確認）

依專案規範，本功能中由模型執行的兩個步驟——(A) 原版 PPT 分類（`diagram` / `markdown_reference` / `ignore`）與 Markdown 轉錄；(B) 結構圖 PNG 產出——在量產系列 8、9 之前，必須先建立並通過以下 Eval：

### 7.1 評測標準（Criteria）

每項獨立可核對：

1. **分類準確率（Classification）**：
   - 真正的二維結構圖（`Xism`、對稱縮排、跨節 `Inclusio`、時間線等）不得漏判（Recall = 100%）；
   - 純經文頁與一般條列頁不得誤判為 PNG 結構圖（False Positive = 0）。
2. **Markdown 原文忠實度（Greek & Scripture Fidelity）**：
   - 希臘文原詞拼寫與重音符號、LXX／聖經章節引用與教授原版 PPT 100% 一致，不漏詞、不杜撰。
3. **PNG 結構圖品質（Visual & Structural Fidelity）**：
   - 所有節點文字、層次縮排、箭頭方向、同組配色關係與教授原圖一致；
   - 無滑鼠指標、無 PowerPoint 控制列、寬度 `>= 1200 px`、在深色底（`slate-950`）與手機寬度（`390×844`）下清晰可讀。
4. **時間綁定正確性（Timing）**：
   - 結構圖在教授開始講解該結構的句子出場，不延後超過 30 秒，且不漂移到無關投影片。

### 7.2 評測答案鍵（Key）

- 選取 **系列 8 第 1 堂（`2021 NYSC 專題：馬太福音釋經（八）王守仁 教授 4之1`，共 49 張提取截圖）** 作為黃金評測集。
- 先產出這 49 張的逐張分類草稿與 Markdown／PNG 樣張，交由**負責人簽核確認**作為正式 Key（同一 agent 寫的草稿不算 Key）。

### 7.3 計分方式（Grading）

每輪實驗回報具體數字，不憑主觀印象：

- 分類：`TP`（正確結構圖）、`FN`（漏掉的結構圖，目標 `0`）、`FP`（誤判為圖的文字頁，目標 `0`）；
- Markdown 轉錄：希臘文原詞精確匹配率（`exact_greek_match / total_greek_terms`）、經文出處匹配率；
- PNG 結構圖：逐張檢查 4 項視覺條件（文字零錯、結構一致、無雜訊、手機可讀），回報 `passed / total`；
- 只有在 Key 簽核且評測達標後，才對系列 8 其餘 3 堂與系列 9 的 2 堂執行量產。

## 8. 實施階段與待確認決策

### 8.1 實施順序

1. **Phase 1（設計確認 + Eval Key 簽核）**：確認本設計，並對 `2021 4之1`（49 張）跑出分類草稿請負責人簽核 Key。
2. **Phase 2（PNG 基礎設施）**：打通後端 `chapter_slides` / `chapter_series_slide_input` / `chapter_listening_eval` 與前端 `ChapterSlide.tsx` 的 PNG diagram 支援與靜態路由，補齊單元測試並部署。
3. **Phase 3（系列 8、9 接入與驗證）**：修復系列 8 舊路徑，執行 `professor_slide_ingest` 產出 PNG 結構圖與 Markdown 參考，待 Claude 配額恢復後跑 `series_unit_slides_orchestrator` 並於預覽區驗收。

### 8.2 請負責人確認的 2 個決策

1. **結構圖 PNG 的產出方式**：偏好預設採用**「HTML/CSS 確定性排版 → 無頭瀏覽器輸出高清 2x PNG」**（保證希臘文與中文字形 100% 零錯字、無滑鼠箭頭、風格統一適配深色背景），遇到極少數非幾何手繪圖再改用影像生成／人工修圖；還是有其他偏好？
2. **Eval 黃金樣本**：同意以 **系列 8 第 1 堂（`2021 4之1`，49 張）** 作為簽核 Key 嗎？
