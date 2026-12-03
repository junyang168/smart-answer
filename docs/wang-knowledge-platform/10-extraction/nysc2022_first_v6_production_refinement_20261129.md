# 系列九第一講：v6 正式稿精修交付（2026-11-29）

> **讀者**：負責人、Developer
> **類型**：記錄
> **狀態**：Editor 已提交並驗證；真實內容疑點待人工，下游已通知
> **與代碼對齊**：7eaffac6；使用已部署 v6 正常 process 入口，無程式修改
> **權威範圍**：系列九第一講當前正式校對稿的局部精修，不發布公開稿、不代替人工裁決

## 1 實際交付

負責人指出正在校對的稿件仍等著修訂，故立即對當前第 366 版啟動 v6 正式流程。來源 item 為「2022年 NYSC 專題 馬太福音釋經（九）王守仁 教授  第一堂」。核對 33 段有已准入投影片及有效講解綁定的文字，獨立覆核後原子提交第 367 版：9 段共 17 處局部替換。沒有手寫或直接 patch 稿件，全部由原流程的完整後像驗證及 journal 提交。

| 段落 | 實際局部替換 |
|---|---|
| 167 | syntheke → suntheke，4 次 |
| 174 | syntheke → suntheke，2 次 |
| 178 | syntheke → suntheke，1 次 |
| 190 | syntheke → suntheke；berit → berith |
| 193 | syntheke → suntheke，2 次 |
| 208 | diathēkē → διαθήκη |
| 217 | Israel de → Ἰσραὴλ δὲ；diokon nomon dikaiosynes → διώκων νόμον δικαιοσύνης |
| 239 | pistis → πίστιν |
| 259 | achris → ἄχρις；to sperma → τὸ σπέρμα |

17 計實際 proposal／替換 span，整個外文詞串可是一處 span。所有其他原文、軟刪除標記與手工修改按原 bytes 保留；未改段落的核對狀態保留，受影響段落原文字確認不冒充新文字已人工確認。PNG、分組、插入位置與段落時間不變，39 個有效講解綁定保留，6 組既有待核圖片未被自動批准。

## 2 範圍與疑點

原第 222 段「終身可服用的約」已帶 source_hold，按既有範圍規則不進本次自動精修，原 hold 保留。第 234 段「心靈的要求」經生成及獨立覆核確認仍有不同指涉，原文不改，新增真實內容疑點及 source_hold。待人工內容共兩段，不把未確定詞義交給下游作定論。未准入的圖片不作本次修訂依據；本次 33 段不是全篇 298 段已完成人工校對。

公開稿未發布或覆寫。Editor 交付回執 status 為 pending_human，表示可修正內容已提交、仍有真實問題需裁決；不是程序還在跑或修訂尚未保存。

## 3 執行與驗證

沿用 `media_batch process --manifest ... --config ... --out ... --actor ...`。凍結當前來源及有界上限 66 次，不改寫前一輪計畫或預算；實際新增 30 次 gpt-6.1-sol／codex_subscription 呼叫，復用 9 份完全相同生成與 4 份完全相同獨立覆核。refinement 和 delivery SQL 任務均 complete，所有新增呼叫均已知完成，無 unknown、Flash、音訊或 API fallback。

逐項回讀正式 journal 和第 367 版不可變快照，證明正文恰為全部獲批修改形成的後像；certificate、plan、case policy 一致且 committed revision 驗證通過。逐段核對未變手工文字、未變核對記錄、圖片及展示位置，沒有越出獲批寫集。來源影像和講解綁定驗證通過。

Chrome 以正式 URL 讀回第 367 版「已自動儲存」，第 190 段可見 suntheke／berith，第 217 段可見希臘原字；沒有操作人工確認按鈕或修改使用者正在開啟的頁面。

## 4 證據與下游交接

- 操作：`transcript-refinement-a90170fd464c719aaeefbf1540bc`
- 第 367 版 Editor version：`e1bbf0a26f56b2efac538ead59e893726235522a4f3a5cffb00bcc3faa6555f4`
- 原始 rows SHA：`d2e16a48f9736bb9c872be4aaf0a1078271c8ec0749f2eb2d6dcaf827440c278`
- 新 rows SHA：`96d26c743622d0d273195e5b2f89a3c508bea92638ac2bba74d6070447952792`
- 實際 revision SHA：`79ffceb4efbe9c6f28ed447b4a1aa01c26820b7f730130c52db6d60938d7dc8b`

原件在 `/Volumes/Jun SSD/sermon-media-batches/wkp886-nysc2022-transcript-refinement-20261129/production-v6/`：manifest/config/authorization、preflight、process、verification.json、verify.py、completion.json。回執和 certificate 位於 process/artifacts/721255d1ac69106218658b82/。批次 `B-762314ec1013d3b937872bde`。

依負責人先前明確授權，已直接通知 #889 論證層會話，提供 item、操作、版本、精確修改寫集的保存位置及第 234 段新增資格變動。source_handoff.status 仍為 pending_consumers，沒有冒稱 Claim／Evidence 已重建。第 234 段正文未變，新增 source_hold 仍須由消費端納入來源資格檢查。
