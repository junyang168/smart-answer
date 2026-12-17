# `asked_by` Eval 第 0 輪：只用說話人標記的基線（2026-12-17）

> **讀者**：Developer、Solution architect
> **類型**：記錄
> **狀態**：當前
> **與代碼對齊**：核對到 `question_asked_by_eval.py` 現行版本（未提交時以工作樹為準）
> **權威範圍**：只說明這一次基線的結果，不含規則

規則與通過條件見 [`question_asked_by_design_v1.md`](./question_asked_by_design_v1.md)。本輪沒有呼叫任何模型。

## 一、設定

- Key：`question_asked_by_eval_key_draft.json`（草案、未簽認），51 題，其中 46 題計分。
- 方法：只讀逐字稿裡的說話人標記（`label_speaker()`，往前看三句），沒有標記就回報 `unknown`。
- 指令：`python -m backend.pipeline.question_asked_by_eval`。

## 二、結果

| 項目 | 數字 |
| --- | ---: |
| 計分題數 | 46 |
| 正確 | 16 |
| 錯誤 | 0 |
| `unknown` | 30 |
| `audience_as_self` | 0 |
| 有標記的題（Key 中 `basis: label`） | 14 題全對 |
| 沒有標記的題（`basis: context`） | 32 題，2 題正確、30 題 `unknown` |

`needs_owner` 的 5 題都是 `unknown`，不計分。

## 三、這輪說明了什麼

- 有標記的地方，程式判定是可靠的（14/14，0 錯）。
- 30 個沒有標記的題，Key 裡有 28 題是 `self`、2 題是 `quoted`，沒有 `audience`。也就是說，在這兩場講道裡，會眾的提問都有人工標記，沒標記的幾乎都是教授自己問的。這支持設計第三節第 2 條的預設，但樣本只有兩場，要在簽認 Key 時補更多講次再確認。
- 去標記測試（C4）和模型判斷（`quoted`、無標記講次）還沒測，要等 Key 簽認。
