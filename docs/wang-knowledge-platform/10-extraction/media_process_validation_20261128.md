# 單命令串聯驗收記錄

> **讀者**：Developer
> **類型**：記錄
> **狀態**：2026-11-28 實測
> **與代碼對齊**：2026-11-28（核對到 cee58108）
> **權威範圍**：#886 單命令入口的工程回放結果；不新增模型內容 Key 或人工批准

## 凍結預期與執行

依[命令流程及 Eval](media_process_workflow.md)，從正常 `media_batch process` 入口以實際 PostgreSQL 佇列、worker 子行程和凍結程式快照執行。所有真實來源測試均設定 offline，資料庫是隔離的 wkp886_process_replay；模型 calls 表最後為空。現有正式資料只讀核驗；舊版恢復在隔離 Editor 副本執行。

| 案例 | 結果 |
|---|---|
| 系列八四講與系列九第一講 | 190 事件、171 Markdown、19 圖解、190 講解綁定、pending 0；正式 script_review、script_published、context、版本檔及目錄 metadata 的保存 SHA 全不變 |
| 系列九舊版 32＋遺漏 13 | 一個命令從保存對齊／新版原回答完成 45 事件、43 Markdown、2 圖解、45 綁定；missing／extra 0，無 SVG 重建 |
| 同一命令重跑 | 同 batch、同回執／版本，新增模型呼叫及 Editor 提交均為 0 |
| 口述及歷史 | 298 段原文、段落時間、9 筆 source_holds、說話者疑點均與原稿相同；32 個歷史 SVG 保留；未發布 |

真實回放產物在本卡工作樹的 output/886/process-eval，包含輸入設定、命令 checkpoint、初次失敗、恢復及重跑報告。這批回放驗證編排、材料資格及交付，沒有重新生成內容、ASR、影片變化篩選或模型對齊；不把它報成完整影片模型品質實測。

## 發現的缺陷與修復

首次五講並行時，三筆任務在建立程式快照前失敗。macOS 的目錄 rename 在其他 worker 已安裝同一快照時回傳 ENOTEMPTY；原碼只處理 FileExistsError。修復共用 runtime_snapshot，遇到 EEXIST／ENOTEMPTY 時核對勝出快照的 fingerprint，相同才沿用，其他錯誤仍拋出。新增確切 errno 反例。

失敗發生在模型發送前，當時 calls 為 0、正式稿件沒有寫入。保留三筆原錯誤及 recovery 記錄，以原批次的 retry 操作續跑，沒有重置來源、呼叫計數或預算。之後用修復後版本另作並行首次啟動與同命令重跑，兩次都通過。

## 檢查範圍

84 項後端測試通過，涵蓋單命令解析與佇列、一次 Sol 初稿及一次獨立覆核、原答重用、缺頁恢復、來源與認領漂移、未知請求不重送、提交後外層回執遺失、人工 pending 不外送材料，以及並行程式快照。真實來源檢查另核對上述 SHA 與完整口述欄位。

TypeScript 檢查在補齊本工作樹 package-lock 對應的現有依賴後通過；沒有修改套件宣告。文件檢查仍有既存的 notes-to-sermon-agent/functional_spec.md:120 附錄一錨點錯誤，此次未修改該獨立專案。
