# 外文拼寫 master 的 v3 回歸記錄（2026-11-29）

> **讀者**：負責人、Developer
> **類型**：記錄
> **狀態**：完成；不採用 v3
> **與代碼對齊**：be554cc3 為本輪凍結 runtime
> **權威範圍**：v3 的 24 案結果，不代表後續修訂或全庫品質

## 1 結果

負責人要求繼續修正 v2 的兩處中文誤改及三個疑點漏報。v3 沿用相同輸入與已簽 Key，只調通用生成／覆核 prompt；共完成 41 次 Sol subscription 呼叫（24 生成、17 複核），零正式稿件寫入。

| 階段 | covered | missing | extra | 完整符合 Key | 疑點命中 | 正確控制被改壞 |
|---|---:|---:|---:|---:|---:|---:|
| v3 首稿 | 32 | 0 | 2 | 20／24 | 1／3 | 2／8 |
| 按整段批准規則可套用 | 28 | 4 | 1 | 20／24 | 1／3 | 1／8 |

v2 在第 193 段的兩處額外中文修改消失，第 222 段「終身可服用的約」疑點恢復；但第 132／234 段仍漏報。新退步為第 65 段「亞拿→亞那」及第 136 段「哈利路→Hallel」；後者也漏過獨立複核。第 190 段的正確修正又遭整段保留，因此實際 covered 只有 28。不能把 32 處首稿命中當成可套用 32 處，也不能拼接跨輪最好的答案當成一次全對。

## 2 後續與證據

v3 不通過原採用門檻。按負責人「繼續……解決……不要停」的要求，下一版根據新失敗收緊漢字音譯／中文人名與外文 master 的邊界，並針對未決時間範圍及抽象術語指涉作明確的中文指引；不更改 Key 或來源。具體流程及版本規則見[校準流程](slide_master_spelling_calibration.md)。

原件位於 `/Volumes/Jun SSD/sermon-media-batches/wkp886-slide-master-calibration-20261129/rounds/v3/`：round-authority.json 綁定原 Key 批准及前一輪完成回執；input.json、key-draft.json 與上一輪 byte 相同。原請求、回覆、prompt、程式快照與機械評分分別保存在 model、generations、cases、runtime、receipt.json、audit-report.json。v3 呼叫上限與結果不因後續修訂重置。
