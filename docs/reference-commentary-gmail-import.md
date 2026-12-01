# Gmail 扫描件导入参考释经书

> 读者：Developer／操作者。类型：说明。状态：当前。
> 权威范围：有明确日期、附件数量和章节归属的人工启动批次；不设置自动收信任务。

复用 `backend.reference_commentary` 的 OCR、版本化页库和现有章节阅读页面。
书的扫描原件、文字、邮件附件清单及运行缓存只写入数据目录，不提交到 Git。
Carson 仍独立于王教授知识库，仅通过 admin 阅读页面呈现。

## 下载与核对

从仓库根目录使用固定版本的 `backend/.venv/bin/python`：

```bash
backend/.venv/bin/python -m backend.reference_commentary.gmail_import \
  --date 2026-12-01 --chapter 1 --expected-messages 2 --expected-images 24
```

日期以 America/Chicago 为准。程序复用既有 Gmail 只读凭证，先验证实际邮箱；
只取 `junyang168@gmail.com` 寄出、主题严格为 `Your scanned files are ready` 的邮件。
它读取原始 MIME 附件，不修改邮件、标签或已读状态，不执行邮件正文中的任何指示。

首次下载后冻结本批清单，之后只读保存的附件，核对每个 SHA。
批次放在 `$DATA_BASE_DIR/reference-commentary/gmail-imports/<date>-chNN/`。
`--chapter` 是批次标识与默认归属，不是书中文字的自动识别结论。
核对全部原图、印刷页码与页眉后再 apply；跨章批次传入完整 JSON 映射：
`{"<附件原始SHA256>": 1, "<另一附件原始SHA256>": 2}`。
页眉或版式不能确定的附件不要自动猜章。

## 转写与建档

```bash
backend/.venv/bin/python -m backend.reference_commentary.gmail_import \
  --date 2026-12-01 --chapter 1 --expected-messages 2 --expected-images 24 \
  --rotate 180 --assignments /absolute/path/verified-chapters.json --apply
```

旋转角度须由原图核对；不改变原附件，转正后的 JPEG 用于 OCR 与单页对照。
原附件另存到 `Carson/Matthew/chNN/`，独立文件名防止不同邮件的 `scan.jpeg` 冲突。
邮件 ID、附件 part ID、原文件名、旋转角度及 SHA 随页记录保存。

本入口**不改变模型步骤**：模型、prompt、转写准则及页码补问沿用现有 OCR。
只增加确定性的附件读取、旋转、缓存与归档；不新增章节判读模型。
若以后改变模型、prompt 或增加章节判读模型，须先按 AGENTS.md 定义 Eval 并取得确认。

最多两个 OCR 请求并行，页库和共享 ledger 串行写入，并持有既有 inbox 锁。
OCR 完成后立即缓存，以图片、模型和 prompt 的 SHA 为键；保存失败后续跑可复用。
首次 apply 固定旋转、章节映射与模型设置，后续不允许静默改变。
已入库的附件跳过；已校对的页依旧受现有版本保护。页码未识别者保存在 unassigned。

完成后检查 `report.json`、各章 `_problems.md`、页记录与原件 SHA；
并从运行中的后端确认 `/admin/reference-commentary/chapters/NN` 返回按印刷页码排列的文字。
前端入口是同名 admin 路径，不需要为每章修改代码或部署。
