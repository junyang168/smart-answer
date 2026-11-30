# 纯经文参考页 Markdown 补齐

> **读者**：Developer
> **类型**：流程
> **状态**：当前
> **与代码对齐**：未核对
> **权威范围**：#886 复用既有 PNG／Markdown 抽取，将可选经文页的文字交付 Editor；不改变论证来源准入。

## 1. 已有缺口

可选纯经文页的旧目录只交付 PNG；普通投影片的详情精简没有覆盖该展示分支。
统一复用 `SlideDetail`，传入经独立复核的 Markdown，移除缩略图和时间说明。

## 2. 补齐流程

`python -m backend.pipeline.scripture_reference_materials` 冻结已提交的经文参考目录与原 PNG。
逐图复用现有 `original_slide_extraction.extract_originals`：Sol subscription 分类、初稿、独立请求对同一 PNG 复核。
沿用原有通用 prompt、Schema 与 Key，不加入经文特例，不使用音频，不从标准圣经或记忆补文字。
沿用保存调用、次数与预算上限、未知调用不重发和版本检查。

程序复核原请求、回答、PNG、材料哈希与复核输入。保存独立的已提交文字文件；不改逐字稿、审阅记录、
阅读位置或论证绑定。图片关键疑点未解决时不交付 Markdown，原图保留；不得编造已核实文字。
读取端校验目录与材料的提交凭证和内容哈希后才返回 Markdown。

## 3. Eval 与验收范围

这是对已批准原图抽取步骤的复用，不修改或重新校准模型提示词；[原抽取设计](./original_slide_extraction_design.md)及既有负责人批准 Key 继续适用。
工程验收检查：原 PNG／目录变动被拒绝、独立复核的文字才被读取、被篡改文字不展示、重复运行不增调用，
以及编辑文档与论证来源保持原样。初次补齐限定系列九第一讲目录已有的九页，最多九次保存调用。
UI 验收为展开后一张大原图及对应 Markdown，保留标色。没有 Markdown 的页面不伪造文字或使用旧 OCR 充数。
