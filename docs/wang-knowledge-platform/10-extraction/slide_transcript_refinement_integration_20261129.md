# 投影片輔助逐字稿：首輪單命令整合驗證

> **讀者**：負責人、Developer
> **類型**：記錄
> **狀態**：隔離驗證完成；正式資料啟用結果以本批 production/verification.json 為準
> **與代碼對齊**：2026-11-29，模型由凍結 runtime 執行；6ced0778 及其父提交的最新 adoption 另以保存回答零呼叫重放驗證
> **權威範圍**：#886 系列九第一講既有文字／PNG 的有界精修，不發布、不執行 Claim／CVP 生成

## 1 輸入與模型

負責人在 16 段試驗後裁定，未改壞原文而少報可能疑點作觀察，採用 v1 prompt，並指示先隔離驗證、串入單命令後用於第九講第一篇。原 16 段 Key／回答／評分保留，沒有把 v0 的 reviewer 批准當成 v1 的批准。

原稿 298 段、45 個投影片事件／講解綁定，43 Markdown、2 圖解、原有 9 個 source holds。40 段有可用投影片來源；16 個生成輸入與上輪完全相同，復用已保存 v1 回答，其餘 24 段新生成。11 段有候選或疑點，使用固定 Sol 獨立覆核。全部為 gpt-6.1-sol subscription、medium；新呼叫 35 次（24＋11），沒有音訊、Flash 或 API fallback。

## 2 實際改動

| 段 | 已套用的局部修正 |
|---|---|
| 14 | 主 → 指 |
| 70 | 亞拿為外邦人撤職 → 亞拿被外邦人撤職 |
| 165 | 這一部很 → 這一部分 |
| 190 | 普通 → 合同；一定 → 遺命 |
| 205 | 違揹 → 違背 |
| 210 | 記解一下 → 一節以下 |

共 6 段、7 處。第 132 段的範圍連接詞補字被 reviewer 否決，保留原答及原稿，不強制改為通過。第 193 段兩項提議一項被否決，按整段依賴組規則兩項均未套用。已確認 Key 的五處預期修改實際套用四處，漏改如實保留，不以 generation 的 5/5 冒充正式提交的 5/5。

兩個真正待判決處為第 32 段「他也是在地上所發生的事」的銜接，以及第 222 段「終身可服用的約」。第 178 段的單字「放」位於兩次相同長語句之間，模型理由僅為口語重複／中斷起語，保留字與原 needs_human 回答，程式列為 observation，不要求人工也不建立 source hold。否定等關鍵詞不能使用這條表面容差。

## 3 提交與回讀

第一輪凍結 runtime 完成正常 process、兩筆 SQL task 均 complete，35 個模型呼叫均 complete，unknown 0、活躍 lease 0。首次舊 writer 尚將口語雜字列為待核，原始輸出保留。新版 adoption 將其作觀察，並修正新 source hold 的 paragraph_state 保存／還原；使用全部保存回答在獨立資料副本重放，明確禁止任何新模型 dispatch。

最新 adoption 實測：298 段保留、7 處修正、45 個講解綁定、0 個 slide pending；舊 9 筆 hold 原樣保留，新增兩個實質文字 hold，共 11 筆。新文字及重綁證明在同一 ReviewStore journal 提交。修正影響的舊文字確認及字級對齊不冒充仍有效，播放段落邊界保留。argument-source-package 對新 hold 輸出 withheld，slide 事件保留定位但不輸出該段的 qualified paragraph_bindings。公開稿件未動。

正常單命令重跑及最新 adoption 重放均零新增呼叫、零重複改稿。正式資料啟用前，原稿、context 及目錄三個檔案 SHA 未改。131 項相關測試通過，前端 tsc --noEmit 通過；docs checker 只有另一個 notes-to-sermon-agent 專案既有附錄錨點錯誤。

## 4 證據及後續交接

批次 B-5e6f634629df46775bce0300。證據在 `/Volumes/Jun SSD/sermon-media-batches/wkp886-nysc2022-transcript-refinement-20261129/`：process 與 replay-log、完整 request/raw、逐段 cases、correction-certificate、refinement／delivery receipts、isolation-verification.json 及 current-adoption-validation/verification.json。正式啟用使用同一來源、同一保存生成與 reviewer 回答，預期新增模型呼叫為零，最終結果另存 production/verification.json。

已通知 #889 介面及來源修訂方向。source_handoff.status=pending_consumers 明示消費端還須依精確前後 SHA 接續；本階段不宣稱論證庫已重建，也不擴充其維護範圍或呼叫預算。原圖片依然是獨立來源，未決口述不得冒充合格來源。
