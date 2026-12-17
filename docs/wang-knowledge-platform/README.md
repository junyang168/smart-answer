# 王守仁教授释经与思想知识平台文档

> **读者**：所有人。本文只是索引。
> **类型**：说明。
> **状态**：当前。
> **权威范围**：无。本文不定规则，只指路；规则在它指向的文档里。

本目录记录「王守仁教授圣经讲论文库」作为独立知识平台的使命、产品设计、技术架构、语料普查方法和出版蓝图。

它与 `notes-to-sermon-agent` 的关系是：后者负责把一份 notes 或 transcript 生成、审核并发布为 manuscript；本项目负责跨越全部讲道与笔记，保存可审核的主张、论证关系和精确来源，再由同一知识基础驱动释经、主题专论、智能问答、搜索、比较、微讲道和学习工具。

## 按你的身份进入

| 你是 | 从这里开始 |
| --- | --- |
| **普通基督徒** | [Project Mission Statement](./00-overview/project_mission_statement.md) —— 不需要技术背景，读完就知道这个平台在做什么。 |
| **教会同工（审稿）** | [Solution Architecture 第 5 节](./00-overview/solution_architecture.md#5-运营谁在用同工做什么) —— 你会拿到什么、要判断什么、什么不归你判断。再看[成書體例](./30-authoring/matthew_exposition_publication_profile_v1.md)和[审核工作台使用说明](./90-ops/reviewer_ui_guide.md)。 |
| **Solution architect** | [Solution Architecture](./00-overview/solution_architecture.md) → [知识库详细设计](./00-overview/knowledge_platform_design.md) → [共享知识模型](./00-overview/shared_knowledge_model_v1.md) → 下面各子系统。 |
| **Developer** | 先读该子系统的规范，再读对应流程文档。写文章相关的从 `30-authoring/` 开始。 |
| **要修改本目录文档的人** | [文檔維護約定](./CONVENTIONS.md)。 |

`AGENTS.md` 点名必读的四份，在下面用 **★** 标出。

## 设计治理顺序

本项目必须遵循：**Project Mission → 共享知识模型 → 205 篇全库普查、跨讲综合与结构级人工审核 → 多 use-case 验证 → 正式产品与公开 UI**。use case 验证发现的问题必须回写上游模型或候选基线，不能只在某个产品中修补。`/admin/thought-review` 等页面是可以提前建设的内部审核基础设施，不代表已经跳到正式产品阶段。详细规则见[知识库详细设计](./00-overview/knowledge_platform_design.md)的「不可倒置的上下游治理顺序」；这条顺序为什么存在，见 [Solution Architecture](./00-overview/solution_architecture.md)。

## 00-overview —— 平台级

| 文档 | 它回答什么 |
| --- | --- |
| [**Solution Architecture**](./00-overview/solution_architecture.md) | **先读这份。** 分层理由、质量属性、五条关键决策、同工的分工 |
| [Project Mission Statement](./00-overview/project_mission_statement.md) | 这个计划为什么存在，忠实与署名的底线在哪里 |
| [知识库详细设计](./00-overview/knowledge_platform_design.md) | 知识对象、双轴组织、问答设计、审核机制。原「总体设计」，已降为详细设计 |
| [共享知识模型 v1](./00-overview/shared_knowledge_model_v1.md) | Claim、EvidenceStep、Relation、TopicNode 的意义与边界 |
| [王守仁教授学术思想整理：核心 Use Case](./00-overview/scholarly_thought_reconstruction_use_case.md) | 把教授的学术思想整体重建出来，需要什么 |
| [同工反馈到产品需求与验收标准 v1](./00-overview/stakeholder_feedback_to_requirements_v1.md) | 同工的一句话怎样变成可验收的需求 |
| [文库 admin 重新设计：方案](./00-overview/library_admin_ui_solution.md) | `/admin/wang` 的页面分工、待处理首页、观点图与讲道论证图 |
| [独立 AI 复审、双模型仲裁与人工分歧处理 v1](./00-overview/independent_ai_review_v1.md) | 双模型仲裁政策（跨子系统通用） |

## 10-extraction —— 来源进入 claim 层

| 文档 | 它回答什么 |
| --- | --- |
| [論證層重建設計](./10-extraction/argument_layer_rebuild_design.md) | #787 草案：分步生成寫入新知識庫實例、Flash 在新實例驗證、重放、投影片讀新實例、試作代碼轉正式 |
| [从局部主张还原教授的整体论证](./10-extraction/unit_argument_design.md) | #845 设计草案、系列三长短双案例评测与盲测自审 |
| [系列三单元通读与局部抽取试验](./10-extraction/unit_argument_context_trial_20261122.md) | #845 首轮实现、可复查的试验入口与长短两题结果 |
| [系列三「耶稣为什么用比喻」整单元实测](./10-extraction/unit_argument_full_trial_20261122.md) | 20 条候选 Claim，跨讲推理、原句定位与长短两题验收 |
| [GPT 第 1 講首次評分 2026 11 16](./10-extraction/argument_layer_gpt_lecture1_20261116.md) | GPT 6.1 sol 對太5 第 1 講：定案答案 20／22 對，題外話正確提出 |
| [論證形態評測集](./10-extraction/argument_shape_eval_set.md) | prompt 改動怎麼驗證：按論證形態收的短案例、程式判的斷言、隨每講增長 |
| [GPT 論證層各輪評分 2026 11 16](./10-extraction/argument_layer_gpt_rounds_20261116.md) | 第 1 講 36／36 通過；第 2 講保留分數 24／33、第二輪 28／33；第 3 講暫停 |
| [論證層試作經驗 2026 11 16](./10-extraction/argument_layer_poc_lessons_20261116.md) | 太5 第一講試作的十二條經驗：發生了什麼、為什麼、因此怎麼改 |
| [錄像轉錄與投影片時間軸流程 v1](./10-extraction/video_transcription_pipeline_v1.md) | 繁體逐字稿、中文時間對齊、換頁與逐步顯示、原始投影片自動嵌入的待實作流程與驗收契約 |
| [錄像轉錄與投影片模型能力查證記錄 2026 10 27](./10-extraction/video_transcription_capabilities_20261027.md) | 官方能力、限制及本機舊流程觀察；不是新管線實測成績 |
| [第一遍普查格式 v1](./10-extraction/corpus_survey_format_v1.md) | 全库普查的 JSON 格式 |
| [圖文逐字稿同工審核設計](./10-extraction/transcript_human_review_design_v1.md) | 沿用認領與 Markdown 編輯，接入自動保存、slide 審核及精確版本發佈（待實作） |
| [逐句详细知识整理与双模型复审流程 v1](./10-extraction/detailed_knowledge_extraction_workflow_v1.md) | 一篇讲道怎样被逐句拆成主张与证据 |
| [來源逐句對帳與 claim 層完整性 v1](./10-extraction/source_to_claim_layer_ledger_v1.md) | 来源里的东西有没有真的进入论证图 |
| [講道口語抽取實測 v1](./10-extraction/transcript_extraction_on_spoken_sermon_v1.md) | 抽取在口语讲道上的实际表现（记录） |
| [投影片換頁辨識試跑](./10-extraction/slide_change_pilot_20261027.md) | 15 分鐘原片的換頁、逐步顯示、游標排除與雙模型實測（記錄） |
| [音訊轉錄與投影片組合試跑](./10-extraction/transcript_slide_pilot_20261027.md) | 15 分鐘 ASR、中文對齊、標點分段與 24 張原圖的私人圖文試稿（記錄） |
| [投影片可見性與空白輸出 v1](./10-extraction/slide_visibility_output_v1.md) | 教授單獨入鏡或無法判斷時清空圖片，保留口述與可見性時段 |
| [投影片文字與圖表證據抽取 v1](./10-extraction/slide_visual_evidence_v1.md) | 可見文字、原圖座標、SVG 派生與論證取材來源分軌 |
| [投影片文字與 SVG 試跑記錄](./10-extraction/slide_visual_evidence_pilot_20261027.md) | 24 張原圖的 124 個文字區域、獨立抽樣差異與遠端試稿（記錄） |
| [原聲校對與投影片提示初次試跑](./10-extraction/transcript_audio_correction_pilot_20261027.md) | 已停用的重複 ASR 否決試驗歷史（記錄） |
| [原聲與投影片校對重跑](./10-extraction/transcript_audio_slide_correction_v2_20261027.md) | 移除重複 ASR 否決，31 處 Gemini 修改及原聲回聽（記錄） |
| [S 210307 全片圖文校對](./10-extraction/full_video_transcript_s210307_20261027.md) | 71 分鐘全片、閱讀稿清理與重新對齊時間檢查（記錄） |
| [視頻轉錄與文庫接入 v1](./10-extraction/video_transcript_integration_v1.md) | 來源處理入口、圖文來源格式橋接與尚未接通的正式准入 |
| [未記錄人工編輯講道的全片試跑](./10-extraction/unedited_video_20190901_20261028.md) | 成聖（II）全片、實體投影、全片清理上下文及文庫格式橋接（記錄） |
| [分節抽取後獨立複審的價值 v1](./10-extraction/independent_review_value_after_section_extraction_v1.md) | 分节之后 AI 复审还抓得到什么（记录） |
| [论证层视图 v1](./10-extraction/argument_layer_view_v1.md) | 怎样查看单篇来源的论证层 |
| [講道目錄分類與 ingestion 邊界](./10-extraction/sermon_catalog_ingestion.md) | 目录导航、内容分类与跨讲归组的分界 |
| [候选基线 v3](./10-extraction/candidate_baseline_v3.md) | 205 篇普查后经批准的 8 个候选领域与 3 条轴 |
| [经文角色与释经覆盖格式 v2 校准](./10-extraction/scripture_roles_v2_pilot_validation.md) | 经文角色能否无损抽取（记录） |

## 20-knowledge —— 知识库

| 文档 | 它回答什么 |
| --- | --- |
| ★ [CanonicalViewpoint 设计](./20-knowledge/canonical_viewpoint_design.md) | 观点身份、论证路线、观点关系：怎样判断两条主张是同一个观点，以及谁能读什么 |
| [Claim／CVP Management 2.0 主控设计](./20-knowledge/claim_cvp_management_2_design.md) | #357 两管理域的目标职责、Claim 多轮修订与独立终审、必要人工出口及完整生命周期验收；尚未启用 |
| [新知識庫實例與題外話標記：方案](./20-knowledge/knowledge_instance_and_asides_solution.md) | #787 草案：Claim 層寫入新實例並在條件滿足後取代舊實例；無依據的評論與個人插曲經編輯批准後不出投影片、播放時跳過 |
| [CVP 3.0：主题式 CVP Agent](./20-knowledge/topic_cvp_agent_solution.md) | 主题式 Agent 取代 CVP 2.0 的分批生成：一次处理一个主题，召回、按需读原文、提议、多轮复核修订，拿不准的转负责人；关系须附教授原话；写库后再生成论证路线。2026-10-26 批准 |
| [主题式 CVP 试跑记录（2026-10-25／26）](./20-knowledge/topic_cvp_agent_pilot_record_20261025.md) | 「人子」九次试跑与一次合并试验的经过和数字 |
| [CVP 2.0 执行入口与恢复](./20-knowledge/cvp2_recall_preparation_v1.md) | 完整 action、增量召回、共同材料、多轮、维护权限、SQL 提交／恢复及独立质量状态；真实模型验收另行进行 |
| [Claims → CVP 現行完整流程](./20-knowledge/cvp_production_process_v1.md) | 正常生成、唯一纠正、來源／Claim／連接例外、完整審計、人工出口與恢復；區分已實作與尚未自動接通 |
| [CVP 特殊案例索引](./90-ops/cvp_special_cases_20261007.md) | #357 實際 special cases 如何改變流程；歷史特批不等於永久授權（記錄） |
| [来源修订 → Claim → CVP 更新流程](./20-knowledge/source_reconciliation_workflow_v1.md) | 已授權來源變更及 deferred Claim 修訂，如何傳遞到完整受影響範圍 |
| [Claim 设计](./20-knowledge/claim_design.md) | 单篇之内的主张：结构、怎样产生、与证据步骤的关系 |
| [问题的提问者标记 `asked_by` 设计与 Eval](./20-knowledge/question_asked_by_design_v1.md) | 教授自问、会众发问、转述他人的问题怎样区分（草案，Eval Key 待签认）；第 0 轮基线见 [记录](./20-knowledge/question_asked_by_eval_round0_20261217.md) |
| [跨讲道主张比较与双模型归并流程 v1](./20-knowledge/cross_sermon_relation_workflow_v1.md) | 不同讲道的主张怎样比较成关系 |
| [母题—子专题—篇章段落自动发现与双模型复核 v1](./20-knowledge/topic_structure_discovery_workflow_v1.md) | 主题层级怎样从主张与关系里长出来 |
| [PostgreSQL 共享知识主库 v1](./20-knowledge/postgresql_authoring_store_v1.md) | 谁是编辑权威，ChangeSet 怎么写入 |
| [CVP 交易與恢復設計 v2](./20-knowledge/cvp_transaction_workflow_v2.md) | 待實作的簡化設計：transaction 內驗證、SQL changelog、按已提交狀態恢復；先驗收第 57 組完整續跑入口 |
| [文库 Functional Specification](./20-knowledge/exegesis_topic_repository_functional_spec.md) | 面向读者的文库：canonical unit、圣经/主题索引、来源可追溯 |
| [文库 Technical Specification](./20-knowledge/repository-tech-spec/README.md) | 文库的实现架构、存储布局与标识符。原为一份 1,994 行文档，已拆成五个： |
| &nbsp;&nbsp;└ [Data Models](./20-knowledge/repository-tech-spec/data-models.md) | 23 个存储记录类型，开头有速查表 |
| &nbsp;&nbsp;└ [Compiler & Read Model](./20-knowledge/repository-tech-spec/compiler.md) | 来源怎样变成可查询状态，以及什么会让它失效 |
| &nbsp;&nbsp;└ [API & UI](./20-knowledge/repository-tech-spec/api-and-ui.md) | 对外暴露的接口、前端、来源定位与权限 |
| &nbsp;&nbsp;└ [Delivery](./20-knowledge/repository-tech-spec/delivery.md) | 可观察性、测试、实施阶段、部署与验收 |

## 30-authoring —— 写文章引擎

| 文档 | 它回答什么 |
| --- | --- |
| ★ [当前写作会话状态](./30-authoring/CURRENT_AUTHORING_SESSION.md) | 现在哪几篇已发布、SHA 是什么、边界在哪 |
| ★ [馬太福音釋經多 Agent 寫作流程 v1](./30-authoring/matthew_exposition_multi_agent_authoring_workflow_v1.md) | 写一篇文章的 agent 状态机 |
| ★ [篇章釋經快速路徑 v1](./30-authoring/fast_passage_editorial_workflow_v1.md) | 抽取已存在时的连续释经快速路径 |
| [馬太福音釋經教學文集：成書體例 v2](./30-authoring/matthew_exposition_publication_profile_v1.md) | 这套书的体例与编辑纪律 |
| [釋經文章寫作品質評分表 v1](./30-authoring/matthew_exposition_writing_quality_rubric_v1.md) | 正文的评分维度与 hard gates |
| [釋經初稿的程序化審計流程 v1](./30-authoring/editorial_draft_audit_workflow_v1.md) | 编排计划与初稿之间的程序化审计 |
| [篇章编排双模型审核 v1](./30-authoring/composition_ai_review_v1.md) | 编排计划怎样被双模型复核 |
| [文库入口：先选书卷和来源，再选章](./30-authoring/repository_book_source_navigation_solution.md) | 文库入口页怎样按书卷、来源、章导航到按章页面（待评审） |
| [馬太福音釋經：來源進入論證層與跨來源整合 v1](./30-authoring/matthew_source_to_argument_workflow_v1.md) | 笔记与讲稿两种来源怎样进入论证层 |
| [馬太福音十六章來源地圖 v1](./30-authoring/matthew_16_source_map_v1.md) | 十六章有哪些来源、哪些算独立证据 |
| [马太福音第 17 章释经篇章蓝图](./30-authoring/matthew_17_exposition_blueprint.md) | 太17 释经文章的结构（候选，应迁移为 CompositionPlan） |
| [马太福音文章进度页设计 v1](./30-authoring/matthew_exposition_progress_design_v1.md) | `/admin/wang/matthew-progress` 只读进度页的设计 |
| [马太福音按章释经页：方案](./30-authoring/matthew_chapter_exposition_page_solution.md) | NYSC 马太系列：一章的原声与同步幻灯从哪些主张取材、怎样组成一页 |

## 40-qa-search —— 智能问答与搜索

| 文档 | 它回答什么 |
| --- | --- |
| [知识驱动的 Search 与 QA Specification](./40-qa-search/sermon_search_functional_spec.md) | 有来源依据的搜索与问答功能规范 |
| [独立问答产品验证 v1](./40-qa-search/qa_product_validation_v1.md) | 问答作为独立产品的三种答案状态与读者要求 |
| [问答答案双模型诊断与上游修复协议 v1](./40-qa-search/qa_answer_diagnostic_protocol_v1.md) | 一个坏答案怎样定位到最早出错的那一层 |

## 50-micro-sermon —— 微讲道（后续 phase）

| 文档 | 它回答什么 |
| --- | --- |
| [微讲道：三至五分钟短篇教导 Use Case](./50-micro-sermon/micro_sermon_product_use_case.md) | 微讲道产品的目标设计。**不在 Phase 1 之内**，见 [Solution Architecture D5](./00-overview/solution_architecture.md#d5implementation-phasesphase-1-只做文章与问答) |

## 60-reference-commentary —— 参考释经书

教授之外的释经书。不进文库，与教授的讲论分开署名。

| 文档 | 它回答什么 |
| --- | --- |
| [参考释经书：Carson 马太福音扫描页的 OCR 与研读](./60-reference-commentary/reference_commentary_solution_v1.md) | 扫描页怎样变成可校对的文字、放在哪里、谁能读、与文库的分界 |
| [查经准备：从 Carson 与教授讲道到逐字稿和 PPT](./60-reference-commentary/bible_study_prep_solution_v1.md) | 讨论纪要怎样进逐字稿、逐字稿怎样追到来源、PPT 只放重点 |
| [查經工具：按經文研讀，接上王教授的講解與其他釋經書](./60-reference-commentary/bible_study_tool_solution_v1.md) | 查經工具在網站上的定位（草案），與文庫、團契查經回顧、參考釋經書的分界 |

## 90-ops —— 运营与工作台

| 文档 | 它回答什么 |
| --- | --- |
| [王教授文庫營運總表 v1](./90-ops/operational_dashboard_v1.md) | 讲道线与文章线的运营台账 |
| [思想与篇章审核工作台使用说明](./90-ops/reviewer_ui_guide.md) | 非技术同工怎样使用 `/admin/thought-review` |
| [Claim–Evidence 互反修复流程](./90-ops/claim_evidence_reciprocity_repair_v1.md) | 历史单向 Claim/Evidence 投影怎样冻结、分流并原子修复 |
| [base-contract-coverage/](./90-ops/base-contract-coverage/README.md) | 基础契约覆盖率量测输出（由代码生成） |
| [observation-argument-coverage/](./90-ops/observation-argument-coverage/README.md) | observation→argument 覆盖率量测输出（由代码生成） |
| [library-audit/](./90-ops/library-audit/README.md) | 文库独立完整性与正确性审计：怎么跑、四层查什么、输出长什么样 |

## archive —— 已被取代或已结束

保留供审计，**不代表当前做法**。详见各文件头部的状态说明。

[候选基线 v2](./archive/candidate_baseline_v2.md)（已由 v3 取代）· [全语料第一遍普查发现 v1](./archive/full_corpus_survey_findings_v1.md)（111 篇阶段的历史结果）· [代表样本普查 v1](./archive/corpus_survey_sample_v1.md) · [205 篇总体设计验证 v1](./archive/full_corpus_205_design_validation_v1.md) · [205 篇 17 个候选归组结构审核 v1](./archive/candidate_group_review_205_v1.md) · [第三、第四讲多用途验证规范 v1](./archive/two_lecture_multi_use_validation_spec_v1.md) · [双轴纵向验证 v1](./archive/dual_axis_vertical_validation_v1.md) · [太16:13-20 写作诊断 v1](./archive/matt16-13-20_writing_diagnostic_v1.md) · [数据权威与路径迁移审计 2026-08-16](./archive/data_authority_and_path_migration_audit_2026-08-16.md) · [实施进度日志 2026-08](./archive/implementation_progress_log_2026-08.md) · [实施验证记录 2026-08](./archive/implementation_validation_notes_2026-08.md) · [CVP Registry 设计 v1](./archive/canonical_viewpoint_registry_design_v1.md)（已被新版取代） · [文库 TS 实施状态 2026-08](./archive/repository_tech_spec_implementation_status_2026-08.md)

## 文档边界

- 本目录定义跨讲道知识平台、论证层、双轴文库及其产品投影。
- `../notes-to-sermon-agent/` 定义单个 Project 的 notes/transcript → manuscript 生产与审核流程。
- 两者可以共享 Evidence Inventory、canonical unit、citation 和索引能力，但不得把单篇 manuscript 当作完整思想知识库。

共享知识模型的类型定义、关系验证、幂等迁移和版本保护位于 `backend/api/canonical_repository/knowledge_models.py`、`knowledge_importer.py` 与 `store.py`。`$DATA_BASE_DIR/wang-knowledge-platform/staging/claim-layer/shared_knowledge_pilot_v1.json` 是 legacy 候选交换包，不等于 PostgreSQL authoring authority，也不会直接进入公开文库。
