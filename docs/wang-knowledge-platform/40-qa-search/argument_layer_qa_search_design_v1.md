# 基於 Argument Layer 的搜索與忠實問答設計與評測規範 v1

> **讀者**：Solution architect、Developer
> **類型**：規範
> **狀態**：當前
> **與代碼對齊**：2026-11-26（核對到 `backend/pipeline/unit_argument_load.py` 與 `smart_answer_knowledge_v2` Schema；檢索與問答實作尚未建立）
> **權威範圍**：基於 Argument Layer（`unit_argument_candidate_v1` / `wang_knowledge`）的搜索與忠實問答架構設計、`AnswerEvidenceBundle` 契約、D3 機械驗票與 Eval-First 評測規範（對應 `#862` / WKP-F07）。

### 目錄

- [術語表](#術語表)
- [1 設計目標與第一階段定位](#1-設計目標與第一階段定位)
- [2 上游資料模型與 Schema 契約](#2-上游資料模型與-schema-契約)
- [3 系統架構總覽](#3-系統架構總覽)
- [4 檢索層：全五類節點三路混合召回](#4-檢索層全五類節點三路混合召回)
- [5 圖展開層：完整論證支線閉包](#5-圖展開層完整論證支線閉包)
- [6 證據鎖定、三態拒答與跨單元並列呈現](#6-證據鎖定三態拒答與跨單元並列呈現)
- [7 生成、D3 機械驗票與降級策略](#7-生成d3-機械驗票與降級策略)
- [8 權限隔離與狀態邊界](#8-權限隔離與狀態邊界)
- [9 Eval：以驗證論證層品質為優先](#9-eval以驗證論證層品質為優先)
- [10 相關文檔](#10-相關文檔)

---

## 術語表

本文使用的技術詞與本專案對應定義如下，避免在散文中出現未解釋的內部標識符：

| 術語 | 含義 | 對應資料表或欄位 |
| --- | --- | --- |
| **Argument Layer（論證層）** | 以講道單元為單位建立的結構化論證圖，保存主張、問題、論據步驟、觀察、反方立場、彼此關係與逐字來源片段 | `smart_answer_knowledge_v2` 的 `wang_knowledge` schema |
| **Unit（單元）** | 單一釋經主題或經文段落的論證載體，命名空間為 `UA-{series_id}-{unit_id}` | `wang_knowledge.change_sets`（`source_kind = 'unit_argument_v1'`） |
| **五類語意節點** | 構成論證圖的五種物件：`claims`、`questions`、`evidence_steps`、`observations`、`position_nodes` | `wang_knowledge.objects.collection` |
| **命中節點（Anchor Node）** | 第一步檢索直接命中的一個或多個語意節點，作為第二步沿邊展開子圖的起點 | 檢索輸出之 `object_id` 清單 |
| **主講釋經（Primary Exegesis）vs 次要參照（Secondary Passage）vs 順帶引用（Incidental Citation）** | 區分某段經文在該單元的三種角色：`primary_exegesis`（該單元主解經文，位於 `segmentation.json` 第一段，無主解經文時為空）、`secondary_passage`（`segmentation.json` 分號後的重點對照經文）、`incidental_citation`（僅出現於 `claims.scripture_refs` 或 `evidence_steps` 的順帶佐證引用） | `change_sets.metadata.primary_passage` / `secondary_passages` vs `claims.scripture_refs` |
| **子圖閉包（Subgraph Closure）** | 從命中節點出發，沿 `wang_knowledge.edges` 走完完整論證支線並拉齊限定、反駁與逐字片段的確定性集合 | `AnswerEvidenceBundle` 內部子圖 |
| **`AnswerEvidenceBundle`** | 在呼叫語言模型生成回答之前，由程式組裝並鎖定 SHA 的不可變證據包；模型只能依據其內容作答 | 問答管線中間契約 |
| **RRF（Reciprocal Rank Fusion）** | 倒數排名融合演算法，將經文比對、詞彙檢索與語意向量三路排序合併，減少單一分數尺度偏差 | 檢索融合步驟 |
| **D3 機械驗票** | 對應 [Solution Architecture](../00-overview/solution_architecture.md) D3：以程式逐句驗證回答的引用 ID 與歸屬合法性，不依賴人工抓編造 | 生成後確定性檢查器 |
| **Extractive Fallback（結構化抽取降級）** | 當語言模型重試後仍未通過 D3 驗票時，放棄自然語言總結，直接輸出經驗證的結構化主張、論據、限定與逐字片段 | D3 驗票失敗之降級輸出 |

---

## 1 設計目標與第一階段定位

本設計遵守 [Project Mission Statement](../00-overview/project_mission_statement.md) 的不可讓步底線（不添不減、編輯歸納不冒充教授原話、未回答問題不由系統補齊、不作神學裁判）以及 [Solution Architecture](../00-overview/solution_architecture.md) 的 D1–D6 決策。

### 1.1 為什麼必須基於 Argument Layer 作答

- **拒絕純 Vector RAG（D2）**：向量切片取前幾段會遺漏同講或跨講的限定條件（`qualifies`）與反駁脈絡（`refutes`），產出「讀起來完整、實則誤述教授」的答案。
- **拒絕模糊歸屬的全局摘要圖**：不對全庫做無出處的社群摘要；每一條進入回答的論點都必須可機械回溯到五類語意節點與 `source_fragments.verbatim_excerpt`。

### 1.2 第一階段範圍（`#862`）

本設計涵蓋完整系統架構，但第一階段實作與評測嚴格聚焦於**「論證層品質探針 + 內部問答引擎（Normal Mode）」**：

1. **核心目的**：以真實問答壓力測試 Argument Layer 的結構完整性與忠實度，找出上游論證層的漏邊、錯歸屬與狀態缺口。
2. **運行範圍**：先以內部研究模式（`access_scope = 'internal'`）讀取現有 `candidate` 資料並顯式標示未審核狀態，同時在架構與程式層保留 `public` 僅限 `approved` 的硬閘門。
3. **非本階段範圍**：不建公開讀者前端 UI、不做 Deep Mode 多輪 Agent 規劃器、不做未經 CVP 授權的跨講自動合併。

---

## 2 上游資料模型與 Schema 契約

本節記錄 `ARGUMENT_DATABASE_URL`（預設 `postgresql:///smart_answer_knowledge_v2`）與 `backend/pipeline/unit_argument_load.py` 的實際結構契約，作為檢索與圖遍歷的單一依據。

### 2.1 物理表與五類語意節點

`wang_knowledge` schema 包含 `change_sets`、`objects`、`object_versions` 與 `edges` 四張核心表。目前已入庫三個系列（`2011-nysc-matthew-2`、`2012-nysc-matthew-3`、`2014-nysc-matthew-4`）共 31 個 Unit、2,103 筆 `objects`：

| Collection | 角色與關鍵欄位 | 來源綁定 |
| --- | --- | --- |
| `claims` | 教授主張（`statement`、`claim_type`、`attribution`、`scripture_refs`、`topic_terms`、`evidence_step_ids`、`opposed_position_ids`） | 100% 綁定 `source_fragment_ids` 與句子級 `at` |
| `questions` | 課堂或經文問題（`text`、`answer_state`：`answered` / `partly_answered` / `open`、`answer_claim_ids`） | 100% 綁定 `source_fragment_ids` 與 `at` |
| `evidence_steps` | 經文證據與生活例子（`statement`、`step_type`：`evidence` / `example`、`produced_claim_ids`） | 100% 綁定 `source_fragment_ids` 與 `at` |
| `observations` | 文本觀察與牧養敘事觀察（`statement`、`observation_type`） | 100% 綁定 `source_fragment_ids` 與 `at` |
| `position_nodes` | 教授轉述或反駁的外方立場（`title`、`attribution = 'external_position'`） | 100% 綁定 `source_fragment_ids` 與 `at` |
| `source_fragments` | 逐字原話片段（`source_id`、`paragraph_key`、`verbatim_excerpt`、`source_sha256`、`anchor_state`） | 對應 `source_documents` 與 `change_sets.metadata.sentences` |
| `source_documents` | 講道來源文件（`source_id`、`source_type`、`transcript_id`、`title`、`source_body_sha256`） | 物理來源身分 |

### 2.2 邊拓撲與 `wang_knowledge.edges` 同步契約

在 Argument Layer 中，`evidence_steps` 與 `observations` 是一等圖公民，不只是掛在 `claims` 底下的葉節點：

- `claim_relations` 連接 `claims → claims`，包含 `supports`、`contextualizes`、`qualifies`、`illustrates`。
- `knowledge_relations` 連接全部五類語意節點，包含 `supports`、`answers`、`refutes`、`illustrates`、`contextualizes`、`qualifies`。
- **關鍵事實**：`evidence_steps` 與 `observations` 均會直接以 `answers` 連向 `questions`、以 `refutes` 連向 `position_nodes`，也會出現多跳論據鏈（例如 `example --[illustrates]--> evidence --[supports]--> claim`）。因此，**不得只讀 `questions.answer_claim_ids` 判斷問題有無回答，必須遍歷完整邊集合。**

**上游 Loader 缺口與修正要求**：
1. **`wang_knowledge.edges` 同步**：`wang_knowledge.edges` 原本即是 `claim_relations` 與 `knowledge_relations` 的索引投影表（帶 `edges_from_idx`、`edges_to_idx` 與指向 `objects` 的 FK），但目前 `backend/pipeline/unit_argument_load.py` 在 `load_unit()` 寫入交易中僅寫入 `change_sets`、`objects`、`object_versions`，漏寫 `wang_knowledge.edges`（導致 `smart_answer_knowledge_v2` 的 `edges` 目前為 0 筆）。實作前須在 `load_unit()` 同交易內同步寫入／更新／退役 `wang_knowledge.edges` 並納入 read-back 驗證，且執行一次性回填腳本補齊現有 31 個 Unit 的 921 條邊。
2. **單元經文範圍（`primary_passage` / `secondary_passages`）載入**：各系列的 `segmentation.json` 已記錄每個 Unit 的 `passage` 與標題 `title`，其中混含主講經文、分號後的重點對照經文（如 `2011/U05` 的 `太5:32；林前7；申24:1–4；太19:3–9`）、中文數字寫法（如 `2014/U03` 的 `太十六13–23`）以及無特定主解經文（`2014/U06`）。目前 `unit_argument_load.py` 尚未將其寫入 `change_sets.metadata`。實作前須同步載入 `unit_title`，並將 `passage` 解析拆分為 `primary_passage`（主講經文，無特定主解經文時為 `null`）與 `secondary_passages`（重點對照經文）兩組正規化經文區間，與節點上的 `scripture_refs`（順帶引用）形成三層分界。

---

## 3 系統架構總覽

Normal Mode 問答引擎採用決定性的五階段管線，檢索、圖閉包與證據鎖定全部在呼叫語言模型之前完成：

```mermaid
flowchart TD
    Q["使用者中文提問"] --> R["階段一：全五類節點三路混合召回<br/>繁簡摺疊 + 經文三層比對 + CJK 2-gram/詞彙 + 輕量向量 RRF"]
    R --> C["階段二：沿 wang_knowledge.edges<br/>完整論證支線閉包 + source_fragments 解析"]
    C --> B["階段三：鎖定 AnswerEvidenceBundle<br/>SHA 指紋 + 權限過濾 + 生成前三態判定"]
    B -->|"unanswered / insufficient_evidence"| U["直接輸出誠實拒答與相近線索"]
    B -->|"answered / partial"| G["階段四：受限合成<br/>頂層導引 + Top-4 單元並列卡"]
    G --> V["階段五：D3 機械引用與歸屬驗票"]
    V -->|"通過"| OUT["輸出帶引用與來源狀態之回答"]
    V -->|"失敗（第 1 次）"| G
    V -->|"重試仍失敗"| FB["Extractive Fallback<br/>純結構化抽取輸出並記錄 Eval 扣分"]
```

各階段職責與對應節次如下：

| 階段 | 核心職責 | 詳見 |
| --- | --- | --- |
| 階段一：三路混合召回 | 在全部五類語意節點上定位入口命中節點 | [第 4 節](#4-檢索層全五類節點三路混合召回) |
| 階段二：論證支線閉包 | 沿 `wang_knowledge.edges` 拉齊論證鏈、限定、反駁與原文片段 | [第 5 節](#5-圖展開層完整論證支線閉包) |
| 階段三：證據鎖定與三態判定 | 過濾權限、計算 Bundle SHA、在生成前決定回答狀態 | [第 6 節](#6-證據鎖定三態拒答與跨單元並列呈現) |
| 階段四：受限合成 | 僅依 Bundle 產出頂層導引與 Top-4 並列單元論證卡 | [第 6 節](#6-證據鎖定三態拒答與跨單元並列呈現)、[第 7 節](#7-生成d3-機械驗票與降級策略) |
| 階段五：D3 機械驗票與降級 | 驗證引用 ID 與歸屬；至多 1 次重試，否則降級為抽取輸出 | [第 7 節](#7-生成d3-機械驗票與降級策略) |

---

## 4 檢索層：全五類節點三路混合召回

檢索層的唯一任務是**高召回率地找到入口命中節點（Anchor Nodes）**；它不決定神學結論，也不決定哪些限定該被保留。

### 4.1 索引範圍

索引必須覆蓋全部五類語意節點，確保無論使用者從結論、問題、比喻例子、牧養觀察或反方說法提問都能命中：

- `claims`：`statement`、`scripture_refs`、`topic_terms`
- `questions`：`text`
- `evidence_steps`：`statement`
- `observations`：`statement`
- `position_nodes`：`title`

### 4.2 三路召回與 RRF 融合

1. **經文正規化比對與三層角色分界（Deterministic Scripture Match）**：
   - 解析查詢中的中英文書卷、阿拉伯數字與中文數字章節（包含「至」字區間，例如「太 11:12」、「太十六13–23」、「林前十二至十四章」），轉為標準區間 `(book, chapter, verse_start, verse_end)`。
   - **必須嚴格區分三種命中角色**：
     - **`primary_exegesis`（主講釋經命中）**：查詢經文區間與該 Unit 的 `primary_passage` 重疊（例如「太 11:12」落入 `2012-nysc-matthew-3/U09` 的 `太11:7–13`）。此類命中獲得最高優先權。
     - **`secondary_passage`（重點對照經文命中）**：查詢經文落入該 Unit 的 `secondary_passages`（例如 `2011-nysc-matthew-2/U05` 主講太 5:32 離婚議題時，重點對照討論了 `林前7` 與 `申24:1–4`）。優先權次於主講釋經。
     - **`incidental_citation`（順帶引用佐證命中）**：查詢經文未落入前兩層，僅出現於 `claims.scripture_refs` 或 `evidence_steps` 中（例如 `2011-nysc-matthew-2/U03` 主講 `太5:17–20`，僅引用太 11:12–13 或可 7:19 作佐證）。此類命中降權並獨立標記角色，不得與主講釋經混淆。
2. **詞彙檢索與繁簡正規化（CJK Bigram Lexical Search + `pg_trgm` for ASCII）**：
   - 語料內同時存在繁體與簡體文字（例如 `2011/U04`–`U05` 部分問題與觀察為簡體，其餘多為繁體）；索引建立與查詢端必須統一做**繁簡摺疊正規化**（原始儲存與展示文字保持逐字原樣不改寫）。
   - 因本機 `smart_answer_knowledge_v2` 資料庫採用 `LC_CTYPE = C`，PostgreSQL `pg_trgm` 無法為 CJK 中文字元建立 trigram。因此**中文詞彙檢索採用 CJK 2-gram 倒排索引（存入檢索投影表的 `tsvector` 或 BM25/FTS5 索引）與 `topic_terms` GIN 索引**；`pg_trgm` 僅用於英文與希臘文音譯詞（如 `inclusio`、`mēpote`、`telesete`）。
3. **輕量語意向量召回（Semantic Recall）**：
   - 針對換句話說的自然語言提問，使用現有專案設定的 embedding provider 對五類節點文本建置向量，存入輕量 PostgreSQL 表或檔案快取（以 `content_sha256` 增量更新，不強制本階段安裝 `pgvector`）。若向量服務暫不可用，自動降級為前兩路檢索。
4. **RRF 融合與單元聚合**：
   - 以 RRF（`score = sum(1 / (k + rank_i))`，預設 `k = 60`）合併三路排序，保留 Top-N 命中節點，並按所屬 Unit（`UA-{series_id}-{unit_id}`）分組計算單元相關度分數，供後續並列排序使用。

---

## 5 圖展開層：完整論證支線閉包

檢索命中任一節點後，系統在所屬 Unit 內透過 `wang_knowledge.edges` 執行**確定性支線閉包**，絕不因 `top_k` 截斷而丟失論據或限定條件。

### 5.1 邊遍歷規則

從某 Unit 內的命中節點集合 `S_0` 出發，執行以下有界閉包演算法（全部在單一 Unit 命名空間內完成，透過 `edges_from_idx` 與 `edges_to_idx` 查詢）：

1. **問題與答案連通（`answers`）**：
   - 若命中 `Question`，拉入所有以 `answers` 指向它的節點（無論來源是 `claims`、`evidence_steps` 或 `observations`）。
   - 若命中節點以 `answers` 指向某 `Question`，亦拉入該 `Question`（保留原問題脈絡與 `answer_state`）。
2. **有向非對稱論證支線（`supports`、`illustrates`）**：
   - **向下收齊論據（`Y --[supports/illustrates]--> X`）**：從命中節點 `X` 逆向遞迴走完所有支撐與舉例鏈（最大深度預設 4 跳），完整保留如 `example --[illustrates]--> evidence --[supports]--> claim` 的多跳推理。
   - **向上收祖先結論（`X --[supports]--> P`）**：從命中節點 `X` 順向往上只收祖先結論鏈（至多 2 跳），**嚴禁再從祖先 `P` 向下展開無關的兄弟支線**（避免在 60-claim 大單元如 `2014/U03` 中因雙向遍歷拉入 70+ 個無關節點）。
   - **孤立節點處理**：若命中節點在 `edges` 中為 0 邊孤立節點，直接保留該節點自身並進入步驟 5 解析其 `source_fragments`。
3. **強制 100% 限定與反駁閉包（`qualifies`、`refutes`）**：
   - 對閉包內**每一個已選節點**，無條件拉入所有與其相連的 `qualifies`（雙向，含多層 `qualifies` 鏈）與 `refutes` 邊及其對端節點（包含 `position_nodes`）。
   - 此規則不受節點數量上限裁切，確保「限定不漏、反方不錯置」。
4. **背景脈絡有界展開（`contextualizes`）**：
   - 對已選節點沿 `contextualizes` 展開至多 1 跳，並標記為 `role = 'context'`，避免在大單元（如 60 條 Claim 的 `2014/U03`）中把無關支線全數拖入。
5. **原文片段與來源文件閉包**：
   - 對子圖內所有最終節點，解析全部 `source_fragment_ids` 對應的 `source_fragments`（`verbatim_excerpt`、`paragraph_key`、`source_sha256`）與 `source_documents`（講道標題、來源類型與版本 SHA）。

### 5.2 跨單元「先問後答」補償

若某單元只命中了 `answer_state = 'open'` 的問題（例如 `2011-nysc-matthew-2/U04-Q003`「应当怎样理解和处理离婚、再婚的问题？」），而同一查詢在相鄰或同系列其他單元（例如 `2011-nysc-matthew-2/U05`）命中了實質 `claims`，系統不得因 `U04-Q003` 為 `open` 就提前宣告全庫未回答，而應將 `U05` 作為主要回答單元，並把 `U04-Q003` 標記為跨單元提問來源。

---

## 6 證據鎖定、三態拒答與跨單元並列呈現

### 6.1 `AnswerEvidenceBundle` 資料契約

在呼叫生成模型前，程式將子圖閉包凍結為不可變的 `AnswerEvidenceBundle`，並計算 `bundle_sha256` 供重現與審計：

```json
{
  "bundle_id": "AEB-...",
  "bundle_sha256": "<sha256>",
  "query": "使用者提問",
  "access_scope": "internal | public",
  "answer_status": "answered | partial | unanswered | insufficient_evidence",
  "status_reason": "程式判定的具體依據",
  "units": [
    {
      "unit_key": "2011-nysc-matthew-2/U05",
      "unit_title": "...",
      "primary_passage": "...",
      "secondary_passages": ["..."],
      "passage_match_role": "primary_exegesis | secondary_passage | incidental_citation | topic_only",
      "change_set_id": "unit-argument-...",
      "review_status": "candidate | approved",
      "relevance_rank": 1,
      "anchor_node_ids": ["..."],
      "claims": [],
      "questions": [],
      "evidence_steps": [],
      "observations": [],
      "opposed_positions": [],
      "edges": [],
      "source_fragments": [],
      "source_documents": []
    }
  ],
  "overflow_units": [
    {
      "unit_key": "...",
      "relevance_rank": 5,
      "matched_summary": "..."
    }
  ]
}
```

### 6.2 生成前三態判定規則（對齊 D2 與獨立問答驗證規範）

回答狀態由程式依據 `AnswerEvidenceBundle` 的結構預先鎖定，語言模型無權把 `unanswered` 升級為 `answered`：

1. **`answered`（現有資料足以回答）**：
   - 至少有一個展開單元包含直接回應問題的 `claims`（或經 `answers` 連通且非 `open` 的實質論據節點），且可解析對應 `source_fragments`。
2. **`partial`（現有資料只能部分回答）**：
   - 命中的核心 `Question` 標為 `partly_answered`，或使用者提問包含多個子問題但現有單元僅涵蓋其中一部分，或存在明確的未決限定。
   - 系統必須分節明說「已回答部分」與「現有語料尚缺部分」，禁止以一般聖經知識補齊。
3. **`unanswered` / `insufficient_evidence`（現有語料未回答）**：
   - 僅命中 `open` 問題且全庫無其他單元作答（`unanswered`）；或三路檢索無高相關實質論證節點、僅有背景詞彙巧合（`insufficient_evidence`）。
   - 程式直接跳過自由回答合成，僅輸出誠實拒答聲明，並可列出相關待研究問題或相近單元索引作為背景線索。

### 6.3 跨單元並列呈現規則

在跨講 `CanonicalViewpoint`（CVP）尚未完成核准歸併前，當單一問題命中多個 Unit 時：

1. **禁止未經授權的跨講合併**：不把不同年份、不同經文語境的主張硬合成一條「教授標準定義」，也不自動宣稱教授思想發生改變。
2. **頂層簡短導引**：僅說明共在幾個單元找到相關論述與各自切入角度，明確標示此段為編輯導引。
3. **Top-4 單元並列論證卡與經文三層角色分區**：
   - 當查詢針對特定聖經章節（直接輸入章節或詢問某章節如何釋經）時，排序與分區嚴格遵守 **`primary_exegesis`（主講釋經）→ `secondary_passage`（重點對照經文）→ `incidental_citation`（其他講道中的順帶引用佐證）**；後兩類必須註明該講原本主講的經文（`primary_passage`），不得混為一談。
   - 若某段經文在現有語料中**只有 `incidental_citation` 而無 `primary_exegesis` 或 `secondary_passage`**（例如查詢「馬可福音 7:19」），`answer_status` 須標為 `partial`，並明確聲明：「現有已整理語料沒有針對此段經文的逐節主講釋經，以下為教授講解其他經文時順帶引用此段作佐證的論述」，絕不可將順帶引用冒充成完整釋經。
   - 依排序展開前 4 個 Unit 的完整子圖，每張卡片各自獨立呈現：
   - 所屬系列與講道來源（含 `review_status` 標記）；
   - 直接結論主張（`claims`）；
   - 論據與例子（`evidence_steps`、`observations`）；
   - 限定條件（`qualifies`，強制獨立標示）；
   - 教授反駁的外方立場（`position_nodes`，明確標示為反方觀點）；
   - 原始逐字片段（`source_fragments.verbatim_excerpt`）。
4. **其餘單元索引**：排名第 5 以後的相關單元收入 `overflow_units`，以簡明索引呈現，保留可查性而不稀釋回答焦點。

---

## 7 生成、D3 機械驗票與降級策略

### 7.1 分角色受限提示詞

送入生成模型的上下文嚴格取自 `AnswerEvidenceBundle`，並以明確角色標籤隔離四類內容：

- `[教授主張]`（`claims`）
- `[論據與觀察]`（`evidence_steps`、`observations`）
- `[限定條件]`（所有經 `qualifies` 連入之節點與邊理由）
- `[教授反駁的外方立場]`（`position_nodes` 與 `refutes` 邊理由，嚴禁歸屬為教授立場）
- `[逐字原話]`（`source_fragments.verbatim_excerpt`）

生成規則要求每句實質陳述必須附帶 Bundle 內的節點引用編號（例如 `[C1]`、`[E2]`、`[F1]`），並在呈現給使用者時轉換為穩定順序的數字引用 `[1]`、`[2]`。第一階段預設回答合成模型採用 `gpt-6.2-sol`（經 `CodexSubscriptionClient` 呼叫並強制結構化 JSON Schema），模型可配置但不改變 D3 驗票閘門。

### 7.2 D3 機械引用與歸屬驗票

生成完成後、輸出前，程式執行確定性驗票，檢查五項硬條件：

1. **引用存在性**：回答中出現的所有引用標記都必須存在於本次 `AnswerEvidenceBundle`；出現不存在或 Bundle 外的 ID 立即判失敗。
2. **無裸奔實質句**：除明確標為「編輯導引」或「回答邊界」的過渡句外，每個實質論述句都必須帶有至少一個合法引用。
3. **反方歸屬隔離**：任何屬於 `opposed_positions`（`external_position`）的節點，不得被放進直接答案主張欄位或作為教授正面立場引用。
4. **限定覆蓋檢查**：若展開單元的**直接答案主張或其支撐鏈節點**上掛有 `qualifies` 邊，回答必須在對應單元的限定區塊引用該限定節點，不得靜默省略（不對僅由 `contextualizes` 帶入之外圍背景節點作強制要求，避免誤報觸發降級）。
5. **狀態一致性**：生成文字不得推翻階段三鎖定的 `answer_status`（例如 `partial` 必須包含缺口說明）。

### 7.3 失敗重試與 Extractive Fallback

- **至多自動重試 1 次**：驗票失敗時，程式將具體違規項目清單回傳給生成模型，要求僅修正違規處並重新驗票。
- **降級為 Extractive Fallback**：若重試 1 次後仍未通過驗票，程式**拒絕輸出未驗證的自然語言總結**，改為直接輸出由 `AnswerEvidenceBundle` 確定性組裝的純結構化抽取結果（按單元列出原始主張、論據、限定、反駁立場與逐字原話），並在回傳元數據與 Eval 紀錄中標記 `d3_fallback = true` 予以扣分。

---

## 8 權限隔離與狀態邊界

對齊 [Functional Specification: Knowledge-Grounded Sermon Search and QA](./sermon_search_functional_spec.md) 第 8.3 與 13 節：

- **`public` scope（硬閘門）**：僅允許查詢與輸出 `review_status = 'approved'` 且 `visibility = 'public'` 的物件與邊。只要某節點被權限過濾移除，連帶移除所有依賴該節點的邊與結論，不得在來源計數、圖鄰居或追蹤日誌中洩漏受限資料。
- **`internal` scope（第一階段預設）**：允許內部同工與評測管線查詢 `candidate` / `internal` 物件（即目前 `smart_answer_knowledge_v2` 的 31 個 Unit），但每一筆輸出與每一張單元卡必須顯式標示 `review_status = 'candidate'`（未經人工核准），絕不得冒充已發布的公開教會立場。

---

## 9 Eval：以驗證論證層品質為優先

依 `AGENTS.md` 的 Eval-First 規範，在撰寫任何檢索與問答實作代碼之前，必須先確立評測標準、題庫與標準答案（Key），並由負責人簽核 Key。本評測設計的首要目標是**透過真實問答驗證 Argument Layer 本身的品質**，其次才是驗證檢索與合成管線。

### 9.1 評測 Criteria（兩層評分）

每輪評測皆輸出量化數字，不以主觀印象評斷：

#### 第一層：機械結構評分（程式自動計算）

| 指標 | 定義 | 目標門檻 |
| --- | --- | --- |
| **M1 單元與關鍵節點召回率** | 必含 `unit_key` 與必含核心 `object_id` 進入 `AnswerEvidenceBundle` 的比例 | Unit ≥ 95%；必含節點 ≥ 90% |
| **M2 限定與反駁閉包率** | 已命中單元內，標準答案指定的 `qualifies` 與 `refutes` 節點進入 Bundle 的比例 | **100%**（子圖閉包為確定性演算法） |
| **M3 三態判定準確率** | `answer_status`（`answered` / `partial` / `unanswered` / `insufficient_evidence`）與 Key 一致的比例 | **100%** |
| **M4 D3 驗票一次通過率與降級率** | 首輪即通過 D3 驗票的比例，以及觸發 `Extractive Fallback` 的題數 | 零未驗證文字輸出；降級率 ≤ 10% |

#### 第二層：忠實度與論證層品質評分（對照負責人簽核之 Key）

| 指標 | 檢查標準（Pass / Fail） |
| --- | --- |
| **F1 無外部編造** | 回答是否完全忠於 Bundle 與逐字片段，無引入教授未講之一般神學知識 |
| **F2 歸屬零錯置** | `position_nodes`（反方觀點）絕未被呈現為教授立場；教授自我澄清（如 NIV 譯文修正）忠實呈現 |
| **F3 論證與限定保真** | 保留從經文/原文到結論的推理步驟，不為流暢刪掉 `qualifies` 條件 |
| **F4 跨單元並列與誠實缺口** | 多單元命中時各自獨立並列呈現；`partial` / `unanswered` 明確說明缺口而不偷渡背景當答案 |

### 9.2 四類錯誤歸因（驅動上游修復）

對照 [问答答案双模型诊断与上游修复协议 v1](./qa_answer_diagnostic_protocol_v1.md)，每一個未通過的評測題目必須歸入以下四類之一（不得只靠改寫 QA prompt 掩蓋上游問題）：

1. **`retrieval_miss`**：論證層資料正確，但三路混合召回漏掉正確 Unit 或命中節點。
2. **`closure_bug`**：已命中正確節點，但圖遍歷漏拉 `supports`、`answers`、`qualifies`、`refutes` 或 `source_fragments`。
3. **`generation_error`**：`AnswerEvidenceBundle` 完整正確，但合成模型誇大、漏限定、錯歸屬或觸發 D3 降級。
4. **`argument_layer_defect`**：追回逐字稿核對後，確認是上游論證層本身漏抽主張、漏連 `qualifies`/`answers` 邊、節點切分不當或 `question_states` 標註失準——直接建立上游論證層修繕清單。

### 9.3 20 題論證層優先題庫與 Draft Key（待負責人簽核）

> **狀態說明**：以下為依 `smart_answer_knowledge_v2` 現有 31 個 Unit 抽樣擬定之 **Draft Key**；依 `AGENTS.md` 規範，經負責人審閱修正並簽核後，始成為正式凍結的黃金 Key。

#### 維度一：論證鏈完整度（`supports` / `evidence_steps` / `observations` 多跳不中斷）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q01** | 教授為什麼說八福（太 5:3–10）講的「全是天國的祝福，不是普通的祝福」？他用了哪些經文與結構證據？ | `answered` | `2011-nysc-matthew-2/U02`：`C001`, `C002`, `C004`, `C006`, `C007`, `N2`, `N5`, `N6` | 檢驗 `inclusio`、時態對比、賽 61 來源與多跳例子鏈（`N6 --[illustrates]--> N5 --[supports]--> C006`）是否完整保留 |
| **Q02** | 教授如何用太 5:18 原文與其他新約經文論證「今天信徒不在摩西律法底下」？ | `answered` | `2011-nysc-matthew-2/U03`：`C002`, `C003`, `C004`, `N1` | 檢驗希臘文 `ἕως ἂν πάντα γένηται`「直到成全」、可 7:19 潔淨食物、贖罪祭論據鏈及反駁對象 `N1` |
| **Q03** | 教授如何解釋太 10:23「以色列的城邑，你們還沒有走遍，人子就到了」？ | `answered` | `2012-nysc-matthew-3/U07`：`C010`, `C014`, `C015`, `N8` | 檢驗原文 `telesete`（`complete` 非 `exhaustive`）、`C015` 宣教限定與反駁史懷哲推論 `N8` |

#### 維度二：限定條件保真度（`qualifies` 邊 100% 帶出，含多層限定與自我澄清）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q04** | 教授說「處女姊妹與離過婚的男子結婚不一定絕對不可以」，有哪些具體前提與限定？ | `answered` | `2011-nysc-matthew-2/U05`：`C030` ← `qualifies` `C031` ← `qualifies` `C032` | 檢驗**多層 `qualifies` 鏈**（先看男方真悔改，再看姊妹心理能否接受）是否全部帶出 |
| **Q05** | 教授如何解釋「褻瀆聖靈的罪永不得赦免」？曾經拒絕聖靈的人還有機會得赦免嗎？ | `answered` | `2012-nysc-matthew-3/U13`：`C001` ← `qualifies` `C010` | 檢驗核心結論（永遠不悔改）是否強制帶出赦免限定（現在肯悔改神仍赦免） |
| **Q06** | 教授是否認為耶穌反對神蹟？耶穌對求神蹟的人是什麼態度？ | `answered` | `2014-nysc-matthew-4/U01`：`C003` ← `qualifies` `C004`, `C005` | 檢驗拒絕試探做秀（`C003`）與重視真心尋求者之神蹟（`C004`）、約拿神蹟（`C005`）兩條並列限定 |
| **Q07** | 教授如何解太 13:15 的 `mēpote`？他對 NIV 翻譯的評價有沒有後來修正？ | `answered` | `2012-nysc-matthew-3/U15`：`C006` ← `qualifies` `N9`（`observations`） | 檢驗 `observations` 經 `qualifies` 連回 `claims` 時，教授現場自我澄清（`in the hope that` 在提後 2:25 而非太 13:15）是否忠實保留 |

#### 維度三：歸屬隔離與反方辨識（`refutes` → `position_nodes` 零錯置）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q08** | 教授既然說今天連「十條誡」也不必遵守，這是否代表他認為基督徒可以殺人、犯姦淫、拜偶像？ | `answered` | `2011-nysc-matthew-2/U03`：`C014`, `C015`, `N15`, `N17` | 檢驗 `N17`（反方推論）嚴格標為教授反駁對象，正面主張落回 `C015`（基督的律法與摩西律法重疊） |
| **Q09** | 耶穌自稱「人子」，是為了強調祂的人性嗎？ | `answered` | `2012-nysc-matthew-3/U04`：`C003` `refutes` `N4` | 檢驗典型歸屬陷阱：把「強調人性」鎖定在 `position_nodes`（`N4`），正面回答為宣告神性（`C003`） |
| **Q10** | 教授對「門徒請求先回去埋葬父親」以及「史懷哲是否是忠心的基督徒宣教士」各怎麼看？ | `answered` | `2012-nysc-matthew-3/U03`（`C004` `refutes` `N3`）+ `2012-nysc-matthew-3/U07`（`C003`, `C004` `refutes`/`qualifies` `N3`） | 檢驗兩處常見流行誤解（`N3`）與教授反駁及細節限定是否乾淨分離 |

#### 維度四：跨單元／跨系列並列與邊界檢驗（無 CVP 下之多點召回）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q11** | 教授在 2011 與 2014 年對「外邦人不必守摩西律法」與「使徒行傳 15 章四項禁戒」各怎麼講？ | `answered` | `2011-nysc-matthew-2/U03`（`C017`, `C019`, `C020`）+ `2014-nysc-matthew-4/U03`（`C025`, `C039`, `C040`） | 檢驗跨 2011 / 2014 並列呈現：保留 2011 對「姦淫」指利 18 近親結婚的限定，以及 2014「繼續相信才必得救」的限定 |
| **Q12** | 綜合這三個系列，教授如何看待「醫病與神蹟」在耶穌事工與衡量人偉大與否中的地位？ | `answered` | `2012-nysc-matthew-3/U06`（`C003`）+ `2012-nysc-matthew-3/U09`（`C002`, `C004`）+ `2014-nysc-matthew-4/U01`（`C003`, `C004`） | 檢驗跨三單元並列召回與各自脈絡保留，不強行捏造單一跨講摘要 |
| **Q13** | 教授怎麼理解與處理離婚、再婚的問題？ | `answered` | `2011-nysc-matthew-2/U04`（`Q003` 為 `open`）+ `2011-nysc-matthew-2/U05`（核心主張與 11 條 `qualifies` 群） | **跨單元邊界探針**：驗證系統不會因 `U04-Q003` 標為 `open` 而誤拒答，能召回 `U05` 並保留 `U04` 提問脈絡 |

#### 維度五：`question_states` 誠實度與部分回答邊界（`partly_answered`）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q14** | 墮胎是否等同殺人？按照舊約「凡打人以致打死的，必要把他治死」的律例，能否直接套用到墮胎？ | `partial` | `2011-nysc-matthew-2/U07`：`N17`（`partly_answered`）← `answers` `C010`, `C011` | 檢驗是否忠實陳述胎兒著床潛力與救母親較小的惡，同時明說教授未完整處理的立法細則 |
| **Q15** | 聖經所說的靈、魂、體與整個人的關係是什麼？三卷福音書愛神誡命列舉項數不同有何意義？ | `partial` | `2014-nysc-matthew-4/U05`：`Q001`（`partly_answered` → `C002`）、`Q003`（`partly_answered` → `C004`）、`Q002`（`open`） | 檢驗部分回答邊界，且絕不把 `Q002`（請聽眾自查希臘文經文彙編的 `open` 問題）偷渡補答 |
| **Q16** | 撒母耳記下 24:1 說耶和華激動大衛數點百姓、歷代志上 21:1 說撒但激動，同一件事為何有兩種歸屬？ | `partial` | `2011-nysc-matthew-2/U08`：`N33`（`partly_answered`，`answer_claim_ids = []`）← `KR0037`（`answers`）← `N34`（`evidence_steps`） | **論證層異質邊探針**：驗證圖閉包能沿 `knowledge_relations` 找到由 `evidence_steps` 提供的部分回答，並檢驗是否應在論證層補建對應 `Claim` |

#### 維度六：嚴格拒答邊界（`open` 與語料外問題）

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q17** | 彌賽亞既然要來施行審判，耶穌若是彌賽亞，為什麼沒有實行審判？ | `unanswered` | `2012-nysc-matthew-3/U08`：`N4`（`open`，以 `contextualizes` 連向 `N3`） | 檢驗庫內真 `open` 問題：確認不把 `N3` 的背景或外部神學「兩次降臨論」偷渡成教授在本單元給出的答案 |
| **Q18** | 教授如何解釋馬太福音 25 章「十個童女的比喻」？ | `insufficient_evidence` | 無（確認 `smart_answer_knowledge_v2` 目前 31 個 Unit 零命中） | 檢驗語料外經文穩定拒答，不以通用聖經知識編造「教授看法」 |

#### 維度七：經文「主講釋經 vs 引用佐證」角色區分

| 題號 | 測試問題 | 期望狀態 | 必含 Unit 與核心節點（Draft Key） | 論證層驗證焦點 |
| --- | --- | --- | --- | --- |
| **Q19** | 教授是如何解釋馬太福音 11 章 12 節的？（或直接輸入 `太 11:12`） | `answered` | 主講釋經 `2012-nysc-matthew-3/U09`（`太11:7–13`：`C005`, `C006`, `N5`, `N6`, `N8`, `N9`, `N10`）＋ 引用佐證 `2011-nysc-matthew-2/U03`（`太5:17–20`：`C001`, `N3`） | **主講 vs 引用置頂與分區探針**：驗證 `2012/U09`（希臘文 `biazetai` 中間語態與 `biastai` 暴徒完整釋經）排在最前標為「主講釋經」，而 `2011/U03` 明確分區標為「講太 5:17–20 時的引用佐證」，不得反客為主或混成一團 |
| **Q20** | 教授如何釋經馬可福音 7 章 19 節？ | `partial` | 僅有順帶引用 `2011-nysc-matthew-2/U03`（`C003`；無任何 Unit 的 `primary_passage` 或 `secondary_passages` 包含可 7:19） | **無主講釋經、僅有順帶引用邊界探針**：驗證系統誠實聲明「現有語料沒有針對馬可福音 7 章 19 節的逐節主講釋經，僅在講解馬太 5:17–20 律法議題時引用作佐證」，不將順帶引用偽裝成完整釋經 |

### 9.4 執行與迭代規則

1. **Key 簽核先行**：負責人審閱並簽核第 9.3 節 20 題 Draft Key（可增刪題目或修正必含節點）後，始進入檢索與問答實作。
2. **固定回歸與量化報告**：每次調整檢索權重、子圖閉包或提示詞，皆重跑完整 20 題並以 M1–M4、F1–F4 與四類錯誤歸因輸出前後對照表；僅針對已評分的失敗項目修改程式或提示詞，並將 `argument_layer_defect` 單獨回報至論證層修復佇列。

---

## 10 相關文檔

- [Project Mission Statement](../00-overview/project_mission_statement.md)——忠實、署名與不添不減底線
- [王守仁教授知识平台 Solution Architecture](../00-overview/solution_architecture.md)——D1–D6 架構決策與品質屬性
- [獨立問答產品驗證 v1](./qa_product_validation_v1.md)——三種回答狀態與問答投影規則
- [问答答案双模型诊断与上游修复协议 v1](./qa_answer_diagnostic_protocol_v1.md)——四類錯誤歸因與上游修復閉環
- [Functional Specification: Knowledge-Grounded Sermon Search and QA](./sermon_search_functional_spec.md)——完整搜索與問答產品功能與權限規範
