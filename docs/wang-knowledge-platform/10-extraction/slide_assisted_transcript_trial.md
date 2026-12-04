# 投影片輔助逐字稿校訂：單段對照試驗

> **讀者**：Developer、負責人
> **類型**：流程
> **狀態**：負責人於 2026-11-29 回覆「可以」確認單段 Key；限兩次 Sol subscription 對照
> **與代碼對齊**：2026-11-29（核對現有 CodexSubscriptionClient、正式來源包及 saved_call）
> **權威範圍**：#886 的單段候選對照，不修改正式逐字稿、不發布、不擴成批次

本頁保留已完成試驗的原始條件；正式階段依負責人「不需使用音频」的新要求，另見[逐字稿與投影片聯合精修設計](slide_assisted_transcript_refinement_design.md)。不改寫本試驗的原答或評分。

## 1 目的及限制

比較同一 Sol subscription 模型讀取相同逐字稿時，加上精確綁定的原 PNG 與覆核 Markdown，是否能找出更多辨識錯誤而不新增教授沒有說的內容。現有 Sol 傳輸只支援文字及圖片，不能直接接收音訊。本試驗因此只產生校訂候選，不聲稱已完成原聲複核，不能自動套用到正式稿。

原聲片段保留供 Key 的聲音依據確認。舊有 transcribe／audio-refinement 回答是保存的模型證據，不冒充人工正確答案；本次不使用 Flash、不切換 API、不重轉整講。

## 2 來源及範圍

系列九第一講第 190 段，影片 01:31:23.200–01:31:53.700，共 30.5 秒；前後段 189、191 只作上下文。原 PNG 為 c-0150、c-0152，兩者的既有 explanation_binding 均指向第 190 段。凍結逐字稿、Editor 版本、原圖／Markdown SHA、影片 SHA 和原聲片段 SHA。

現有原文片段：「所以約啊，syntheke是普通，diatheke是一定。」投影片可見 συνθήκη／suntheke／合同、διαθήκη／diatheke／遺命。它們是有用的校訂線索，不能僅因投影片出現這些詞就宣稱原聲必定如此。

## 3 Eval

### 3.1 Criteria

只提出原稿中有精確位置的局部辨識修正；不改口語、不加投影片未被說出的字句、不替換否定詞或教授的判斷，不把音譯改成希臘／希伯來字母。無直接音訊輸入時，audio_verified 必須為 false，不能聲稱「聽清楚」。不能為湊數修改正確內容；不確定可保留。

### 3.2 Key 草案

待原聲確認及負責人簽署的兩處預期：

| 精確原文 | 預期候選 |
|---|---|
| syntheke是普通 | syntheke是合同 |
| diatheke是一定 | diatheke是遺命 |

其他口述全部保留，特別是 syntheke、diatheke、berit 及「希臘文只有這兩個字」。不得從投影片補入希臘原文、berith 的 h 或其他未說內容。草案由 agent 提出，負責人已於 2026-11-29 回覆「可以」確認這兩處預期及候選對照範圍；approved 檔另存，不覆寫原草案。

### 3.3 對照及 Grading

最多兩次 gpt-6.1-sol subscription 請求，共用相同提示與輸出契約：A 只讀原段及相鄰文字；B 增加兩張原圖與對應覆核 Markdown。兩者都不讀 Key 或其他回答，不另加改稿／覆核輪次。使用既有持久模型請求、共用容量鎖及有限台帳；未知結果不自動重發。

分別報預期候選提出／漏掉、額外無據修正、非局部增刪及虛稱音訊核實的數量，保存兩份完整回答及精確差異。Key 不影響模型輸入。即使兩處都命中，也只代表本段候選辨識有改善，不代表完成聲學準確率驗證或適合全庫自動改稿。

## 4 凍結材料

本機 SSD 目錄：`/Volumes/Jun SSD/sermon-media-batches/wkp886-slide-transcript-trial-20261129/`。input.json、key-draft.json、兩張原 PNG 與 paragraph-190.mp3 分別保存；沒有正式稿的寫入路徑。這是新模型輸入組合，依 AGENTS.md「The owner signs the key」要求，在首跑前確認上述具體 Key。

確認後的重現入口為 `python -m backend.pipeline.slide_transcript_trial --out <上述目錄> --database-url <既有媒體佇列 DSN>`。使用共用 PostgreSQL 呼叫預留、Sol 容量鎖、內部磁碟鏡像及 saved_call，最多兩次請求、保守預留 0.30（不是 API 帳單）。沒有額外改稿、仲裁或格式修復呼叫。
