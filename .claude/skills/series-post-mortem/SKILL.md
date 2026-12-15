---
name: series-post-mortem
description: 講道系列整卷書或批次收尾後的標準化 Post Mortem 復盤流程：實盤統計指標、敗因分層、殘留單元核查、高性價比改進提案，以及「Prompt 改動必跑真實失敗單元隔離盲測再合併」的防回歸紀律。Claude Code、Codex、Antigravity 共用。
---

# 系列批次 Post Mortem 復盤流程

本 skill 銜接 `series-production`（階段 1 論證層 → 階段 2 PPT → 階段 3 查經入口），確保每一卷書或批次完成後，都能用**實盤數據**檢視品質、抓出跨系列系統性問題，並在進入下一批之前完成低成本驗證與收口，避免錯誤延續到下一批浪費 token。

## 一、觸發時機（強制）

**每當一整組語料（整卷書或完整專題分組）全部做完後，必須執行一次本 Post Mortem 流程，完成復盤與必要修復／實測後，才可啟動下一組語料。**

具體觸發條件：
1. **整組／整卷書全部收尾時（必做）**（例如羅馬書、哥林多前書、哥林多後書、教牧書信、約翰福音、聖經與解經、專題講論、洗禮與見證、問答與雜題）。
2. **每完成 3～5 個系列**的階段性里程碑（若單組超過 5 個系列，可視需要加做中期檢查）。
3. 負責人明確要求「做 post mortem / 復盤」。

---

## 二、4 步標準復盤流程

### 第 1 步：實盤彙總指標（嚴禁憑記憶估計）

直接從磁碟檔案讀取該批次所有系列的實測紀錄：
- 初輪狀態：優先讀 `review_triage.initial.json`（若無則讀 `review_triage.json`）。
- 修後狀態：讀最終 `review_triage.json`（以及各單元 `repair-*-receipt.json`）。
- 系列主題：讀 `themes/T*/series-verify.json`。

產出與歷史卷別對比的總表，必須包含：
1. **系列數與單元數**（總載入率、Stage 2 入隊狀態）。
2. **首輪一次通過率**（`initial ready_for_db / total_units`），與先前已完卷別對照升降。
3. **修復全清率**（`repaired_clean / initial_blocked`）與 **`no_high` 殘留放行數**（必須確認 `0 high`）。
4. **系列主題品質**：主題總數、支持邊總數與 `holds / weak / wrong` 分佈（確認 `wrong = 0` 且 `read_back = matches`）。

### 第 2 步：敗因分層與殘留核查

1. **Fidelity 審核失敗分佈**：依 `(verdict, kind)` 聚合（如 `changed:Claim`、`added:Claim`、`changed:Evidence`、`added:Observation`），並抽樣 2–3 筆具體 `detail` 說明真實錯因（例如對象作用域漂移、ASR 錯字未對照投影片、投影片獨有資訊混入口述）。
2. **Roundtrip 回譯失敗分佈**：分列 `omissions`（`missing_logical_bridge`、`missing_premise` 等）與 `distortions` 的嚴重度（`high` vs `medium`）與類別。
3. **跨系列台帳對照**：核對 `unit_argument_series/one_off_repair_ledger.jsonl`，凡跨系列復現的模式標示是否需升格為系統性修復。
4. **殘留 `loaded_after_max_rounds_no_high` 單元清單**：逐一列出每個未完全 `repaired_clean` 的單元 ID 與具體剩餘 medium／fidelity 項目，確認無實質立場反轉或 `high` 遺漏。
5. **工程與運維事件**：記錄本批遭遇的執行異常（如 `bind_graph` 驗證失敗、超時、429 限流、缺 video slides、背景登出中斷）與已落地的修復 commit。

### 第 3 步：提出高性價比改進（區分 Prompt／確定性程式／運維）

1. 每項建議都必須附上**本批真實失敗單元樣本**作為證據（不憑印象調 prompt）。
2. 明確區分三類改動與優先序：
   - **確定性程式／診斷修復**（如重試邏輯、精準驗證錯誤訊息、快取清理邊界）——零副作用、優先度最高。
   - **Prompt 規則修補**——只針對高頻、邊界清楚的系統性模式；並檢視**對稱階段**（例如 `extract_claims` 與 `GRAPH_PROMPT` 的 `new_nodes` 是否都需同步約束）。
   - **收益遞減判斷**：若首輪通過率已達 70%–80%、修復全清率 >90%、且 `0 high`，應坦誠說明繼續堆疊 prompt 的邊際效益遞減，不強行過度特化。

### 第 4 步：Prompt 改動必跑「真實失敗單元隔離盲測」再合併（強制紀律）

> **單元測試（`pytest`）只驗證程式碼與規則字串，不代表模型實際行為已修正。**

凡本輪 post mortem 包含 **prompt 修改**：
1. **挑選樣本**：從剛完成的批次挑 2–4 個具代表性的首輪失敗單元（每個對應一項新加規則）。
2. **隔離環境**：將所選單元的凍結快照（`unit-manifest.json`、`unit-sources.json`、`unit-plan.json`、`unit-plan-receipt.json`、`plan/`）複製到臨時隔離目錄，**絕不觸碰正式目錄與資料庫**（`--no-load`）。
3. **盲跑對照**：用新版程式碼重跑抽取 + 完整獨立 `fidelity` 與 `roundtrip` 審核。
4. **誠實回報改前／改後對照表**：
   - 原目標問題是否真正消失；
   - 是否暴露漏補的對稱階段（例如 `extract_claims` 修好但 `GRAPH_PROMPT` 復發）；
   - 是否引入新的回歸或副作用。
5. 補齊發現的缺口並跑完 `backend/.venv/bin/pytest` 後，才在當前迭代票（`Part of #N`，不關票）發 PR 合併，並啟動下一組語料。

---

## 三、標準實盤統計腳本（快速參考）

在 worktree 或終端中可直接執行以下唯讀統計，取得精確數據後再撰寫報告：

```python
import json
from collections import Counter
from pathlib import Path

base = Path("/opt/homebrew/var/www/church/web/data/unit_argument_series")
series_ids = [
    # 填入本批 series_id 清單
]

fid_counts, om_counts, dist_sevs = Counter(), Counter(), Counter()
tot_u = tot_fp = tot_fc = tot_nh = tot_th = tot_e = tot_h = tot_w = tot_x = 0

for sid in series_ids:
    sdir = base / sid
    init_p = sdir / "review_triage.initial.json"
    fin_p = sdir / "review_triage.json"
    init_t = json.loads((init_p if init_p.exists() else fin_p).read_text())
    fin_t = json.loads(fin_p.read_text())
    u_cnt = len(init_t.get("ready_for_db", [])) + len(init_t.get("blocked_units", []))
    fp, fc, nh = len(init_t.get("ready_for_db", [])), len(fin_t.get("ready_for_db", [])), len(fin_t.get("blocked_units", []))
    tot_u += u_cnt; tot_fp += fp; tot_fc += fc; tot_nh += nh
    for u in init_t.get("blocked_units", []):
        for f in u.get("fidelity_findings", []):
            fid_counts[(f.get("verdict"), f.get("kind"))] += 1
        for o in u.get("rt_high_med_omissions", []):
            om_counts[(o.get("severity"), o.get("category"))] += 1
        for d in u.get("rt_high_med_distortions", []):
            dist_sevs[d.get("severity")] += 1
    tdir = sdir / "themes"
    if tdir.exists():
        for td in sorted(tdir.iterdir()):
            if td.is_dir() and td.name.startswith("T") and td.name[1:].isdigit():
                sv = json.loads((td / "series-verify.json").read_text())
                tot_th += 1; tot_e += sv.get("edges", 0); tot_h += sv.get("holds", 0)
                tot_w += len(sv.get("weak", [])); tot_x += len(sv.get("wrong", []))
```
