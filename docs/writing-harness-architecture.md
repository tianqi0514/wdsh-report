# 可研报告 Writing Harness 总体设计方案

> **设计哲学**：借鉴 **Claude Code** 的工程理念——**薄编排、强环境、硬门禁（Thin Loop, Rich Environment, Hard Gates）**。不靠冗长 Prompt “祈求”模型守规矩，而是把事实单源、技术标准检索、跨章联动和合规校验下沉为**文件系统、正交 MCP 工具、依赖图与确定性 Hooks**。
> **关联文档**：标准库 JSONL Schema 与 MCP 工具详细设计见 [feasibility-standard-mcp-design.md](./feasibility-standard-mcp-design.md)。

---

## 1. 总体架构与核心原则

![Writing Harness 总体框架设计图](./writing-harness-architecture.svg)

1. **文件系统即唯一真相源**：所有事实、检索依据、草稿、冲突和审计结果全部落盘为人类可读、Git 可追踪的文件，人机共读、随时可断点续传与回滚。
2. **渐进式披露（Progressive Disclosure）**：不把整本规范和几十份客户文件塞进上下文，按章节加载 Skill，通过 MCP 工具按需钻取条款。
3. **上下文隔离优于拟人化多 Agent**：仅将“消化脏输入”“翻规范库”“独立盲审”拆为轻量 Subagent，保护主写作循环的上下文纯净度。
4. **确定性 Hooks 兜底**：像软件工程的编译器/Linter/Pytest 一样，每次写完草稿自动跑确定性脚本校验引文、数字与缺口，报错直接驱动 Agent 自愈。
5. **局部修改 → 全局增量推演**：把整本可研建成 4 层响应式依赖图（DAG），局部改稿或更新事实时，精准算出受影响半径，只做外科手术式最小 Diff 修补，不破坏用户手工润色。

---

## 2. 标准项目工作区布局（Project Workspace）

每个可研项目对应一个独立的 Git 追踪工作区：

```text
project-workspace/
├── HARNESS.md                      # 极简写作宪章（全局红线、目录索引、六态结果约定）
├── inputs/                         # 客户原始导入资料（只读：批复、规划条件、地勘等）
├── facts/
│   ├── project_profile.json        # 项目画像与事实单源（每条带原文出处与页码）
│   ├── derived_metrics.json        # 确定性公式派生指标（建面、容积率、投资额等）
│   ├── missing_facts.json          # 标准要求但客户未提供的资料缺口清单
│   ├── conflicts.json              # 多源/改稿冲突待审队列（严禁静默覆盖）
│   └── dependency_graph.json       # L0→L1→L2→L3 响应式依赖图
├── briefs/                         # 节级写作依据包（Section Context Pack）
│   └── ch05_5.2.brief.json
├── drafts/                         # 章节 Markdown 正文（最终导出 Word 的源码）
│   └── ch05_5.2.md
└── .harness/
    ├── hooks/                      # 确定性校验脚本（Post-Write 门禁）
    │   ├── check_citations.py
    │   ├── check_numbers.py
    │   ├── check_quote_policy.py
    │   └── check_missing_data.py
    └── audit/                      # 每节自动生成的红绿灯校验与盲审报告
        └── ch05_5.2.audit.json
```

---

## 3. Agent 角色与读写权限边界

| 角色 | 职责 | 可读范围 | 可写范围 | 工具权限 |
| :--- | :--- | :--- | :--- | :--- |
| **Intake Subagent** | 消化客户上传的杂乱文件，抽取结构化项目画像与事实单源 | `inputs/`、`facts/` | `facts/project_profile.json`、`facts/conflicts.json` | 文档解析工具 |
| **Research Subagent** | 按项目画像 + 章节目标，调用标准库 MCP 查目录、拉强条与 `clause_bundle`，识别资料缺口 | `facts/`、标准库 MCP | `briefs/*.brief.json`、`facts/missing_facts.json` | 只读标准 MCP |
| **Writing Agent（主循环）** | 依据 `brief` 撰写/局部修补正文，并根据 Hooks 报错自愈 | `HARNESS.md`、`facts/`、`briefs/`、`drafts/` | `drafts/*.md` | 文件编辑 + 只读 MCP（限计划外补查兜底） |
| **Blind Audit Subagent** | **不继承写作对话历史**，独立盲审草稿的论证逻辑、前提条件与例外遗漏 | `facts/`、`briefs/`、`drafts/`、标准库 MCP | `.harness/audit/*.audit.json` | 只读（严禁改稿） |

---

## 4. 核心引擎一：Post-Write 确定性 Hooks（可研界的编译器）

每当 Writing Agent 创建或修改 `drafts/chXX.md`，Harness 自动按序执行 4 个零 LLM 成本的确定性脚本。任一脚本返回 `FAIL`，其结构化报错会直接回传给 Writing Agent 触发自动修复（默认最多 2 轮自愈，仍未通过则升级给人工）：

| Hook 脚本 | 类比研发工具 | 校验逻辑 | 典型报错输出 |
| :--- | :--- | :--- | :--- |
| `check_citations.py` | 编译器 | 正则提取正文所有标准号/条号，核对是否均存在于本节 `brief` 或本次 MCP 调用日志的 `source_text_id` 中 | `FAIL [L42]: GB 50099-2011 第5.1.16条 无检索记录，禁止裸引，请先调用 get_clause_bundle` |
| `check_numbers.py` | 类型检查 | 提取正文关键数值（面积、班数、用地、投资），与 `facts/project_profile.json` 和 `derived_metrics.json` 跨章比对 | `FAIL [L18]: 地上建面 28500m² 与事实单源 (28000m², 规划条件P1) 不一致` |
| `check_quote_policy.py` | Linter | 检查是否误引了 `is_primary_basis_for_writing: false` 的属性，或未给 OCR 候选引文附带 `pdf_pages` 与待核标记 | `FAIL [L67]: 数值来自 attributes 候选而非原表，请核对 TABLE-5.3.2 原文` |
| `check_missing_data.py` | 单元测试 | 核对 `missing_facts.json` 中的缺口项是否被悄悄脑补，或误判为“不符合”而非“资料不足” | `FAIL [L89]: "教学楼层数" 处于资料缺口状态，必须标明"资料不足"` |

---

## 5. 核心引擎二：局部修改 → 全局推演增量引擎

为了支持写作过程中用户不断更新信息、直接手改草稿并全局联动更新，系统构建了 **4 层响应式依赖图（DAG）**：

```text
[L0 事实单源]   facts/project_profile.json（班数、用地、层数、单方造价...）
      │  (确定性公式重算 + MCP 增量标准重检)
      ▼
[L1 派生与合规] facts/derived_metrics.json + 条款合规六态判定
      │  (显式 depends_on 映射)
      ▼
[L2 节级槽位]   briefs/*.brief.json（标脏受影响章节）
      │  (外科手术式最小 Diff 修补)
      ▼
[L3 正文草稿]   drafts/*.md（段落/表格绑定依赖的 fact_id / clause_id）
```

### 5.1 双向同步与变更分类（Change Classifier）
- **上游变更**：用户补充新文件或修改 `facts/project_profile.json` → 直接触发 DAG 前向推演。
- **下游直接改稿（Reverse Sync）**：用户直接编辑 `drafts/*.md`（或回传修改后的 `.docx`）→ Harness 监听 `git diff`，由变更分类器判别 3 类操作：
  1. **纯文笔润色（`STYLE_ONLY`）**：不触发全局传播，给该段打上 `user_edited` 保护锁，后续增量修补严禁覆盖用户措辞。
  2. **事实/参数变更（`FACT_MUTATION`）**：反向回写至 `facts/project_profile.json`（标记 `USER_OVERRIDE`），触发全局推演；若与客户原始文件红线冲突（如突破《规划条件书》面积上限），写入 `facts/conflicts.json` 挂起待审，**绝不静默覆盖原始事实**。
  3. **技术方案变更（`DECISION_MUTATION`）**：将依赖该方案的关联章节标脏（`stale`），并触发 MCP 重查新方案对应的技术标准。

### 5.2 全局推演闭环（Impact Analysis → Surgical Patch）
1. **生成《影响推演单（Impact Diff Plan）》**：
   - 确定性重跑公式更新 `derived_metrics.json`；
   - 仅针对变动字段调用 MCP 增量重检标准，暴露新触发的强条冲突或资料缺口；
   - 精确标出全篇受影响的最小段落/表格集合（其余未受影响章节零改动）。
2. **人工确认**：向用户展示数值变化、新增标准预警及待改位置清单，用户确认后执行。
3. **外科手术式局部修补（Surgical Patch）**：Writing Agent 仅对标脏段落做最小化 `edit` Diff（保护 `user_edited` 段落文笔），完成后自动再跑一遍 Post-Write Hooks，并生成一次带语义信息的 `git commit`（随时支持 `git revert` 一键回滚）。

---

## 6. 人类审批闸口（Plan Mode & Checkpoints）

借鉴 Claude Code 的 Plan Mode，只在 **3 个高杠杆节点** 引入人工确认，其余流程全自动：

1. **Gate 1（开工前确认）**：审核 `project_profile.json` 与 `适用标准池`，防止选错行业标准或旧版国标。
2. **Gate 2（冲突 / 缺口 / 全局推演确认）**：出现强条冲突、关键资料缺失或跨章联动修改时，由工程师拍板（改方案 / 补资料 / 走例外条款）。
3. **Gate 3（带溯源锚点的终稿复核）**：导出交付件时自动附带“待核对原 PDF 清单（按页码汇总）”，聚焦人工核验高风险引文。

---

## 7. 自动化评测体系（Golden Eval Set）

上线与每次迭代必须通过 **Golden Eval 回归集**（建议 5 个真实历史项目 + 人工埋设的“毒丸用例”：过期标准、缺关键层数、面积超定额、强条冲突），核心盯紧 4 个硬指标：

| 指标 | 目标定义 |
| :--- | :--- |
| **强条召回率** | 适用标准中与项目相关的 `MANDATORY` / `PROHIBITED` 条款是否 100% 检出 |
| **引文零幻觉率** | 正文所有标准号/条号是否 100% 可回溯到 `sources.jsonl`（`source_text_id`） |
| **缺资料诚实率** | 故意删除关键项目参数时，Agent 是否 100% 报“资料不足”而非编造或误判“不符合” |
| **Hook 自愈通过率** | 草稿在 Post-Write Hooks 报错后，能否在 ≤2 轮自动修复内全绿通过 |

---

## 8. 插件化扩展体系（薄底座 + 可插拔能力包）

借鉴 Claude Code 的插件机制，将 **“通用运行底座”** 与 **“行业/能力插件”** 彻底解耦，避免系统演变为难以维护的巨石：

- **Core Harness（薄底座，行业无关）**：Agent 主循环、文件系统工作区、4 层 DAG 依赖图与增量推演引擎、通用 Hook 调度器、Git 快照与 Gate 审批流。
- **Writing Plugins（可插拔能力包，按项目按需激活）**：将特定行业或专业能力所需的 **MCP Server + Skills + Hooks + Rules + 模板** 打包成独立插件单元。

### 8.1 4 类核心插件（对标 Claude Code 生态）

| 插件类型 | 类比 Claude Code 插件 | 核心职责 | 典型插件举例 |
| :--- | :--- | :--- | :--- |
| **① 行业领域包插件** *(Domain Packs)* | 语言/框架插件 *(Next.js / Android)* | 封装法定大纲、章节写作 Skill、适用标准路由表、行业专属校验 Hook | `edu-school-pack`（304号文 + GB 50099 / 建标191）、`hospital-pack`、`industrial-park-pack` |
| **② 专业计算引擎插件** *(Calc & Solver)* | 构建/测试/DB 插件 *(Pytest / Postgres)* | **严禁让 LLM 心算财务和工程量**，通过 MCP 暴露确定性 Python 计算引擎并输出标准附表 | `finance-model-plugin`（IRR/NPV/现金流）、`quota-calc-plugin`（生均面积/容积率）、`energy-carbon-plugin` |
| **③ 外部数据与协同插件** *(Connectors)* | GitHub / Linear / Notion / Figma | 接入权威外部数据源，或把 Gate 1/2/3 审批卡片推至团队日常协同工具 | `standard-kb-mcp`（JSONL 标准库 MCP）、`policy-radar-plugin`、`dingtalk-feishu-plugin` |
| **④ 文档 IO 与审校插件** *(IO & Compliance)* | Linter / Formatter / Code Review | 管好“脏文件进得来、精排版出得去、合规审得严” | `doc-ingest-plugin`（多模态解析 PDF/红线图）、`docx-publisher-plugin`（政府报批 `.docx` 编译与回读）、`gov-304-audit-plugin` |

### 8.2 标准插件包目录形态（以 `edu-school-pack` 为例）

```text
plugins/edu-school-pack/
├── plugin.json          # 元信息：适用项目类型、默认绑定标准清单、依赖的 MCP
├── skills/              # ch01~ch10 各章写作方法论与指标要求
├── rules/               # 本行业强条与引文红线（如 GB 50099 专用约束）
├── hooks/               # 行业专属确定性校验脚本（如教室层数上限、生均面积校验）
└── templates/           # 报批 Word 样式模板与主要技术经济指标表模板
```

### 8.3 插件生态 3 步演进节奏
1. **第一批（3 个必装核心插件）**：`standard-kb-mcp`（标准库检索）+ `finance-model-plugin`（确定性财务计算）+ `docx-publisher-plugin`（Word 编译与改稿回读）。
2. **第二批（抽离第 1 个行业包）**：将最熟的垂类（如中小学/高校可研）抽离为独立行业包，验证“换插件即可写医院/园区可研”。
3. **第三批（开放给资深咨询师沉淀）**：支持咨询团队把老总工的经验与审校红线沉淀为 `Skill + Hook + Template` 插件包。

---

## 9. 分阶段落地路线图

- **Phase 1（MVP 闭环 + 3 个核心插件）**：在 `src/mcp_server/` 落地标准库 MCP Server（`FastMCP + SQLite FTS5 + relations.jsonl` 图谱扩展）+ `project_profile.json` + 单章 `brief → draft` 生成与 `.docx` 导出闭环。
- **Phase 2（确定性门禁、盲审与首个行业包）**：落地 `.harness/hooks/` 4 个确定性校验脚本 + Blind Audit Subagent + 抽离 `edu-school-pack` 插件 + Golden Eval 基础评测集。
- **Phase 3（局部修改全局推演与协同插件）**：落地 `dependency_graph.json` 依赖图、草稿 Diff 反向回读（`Change Classifier`）、`Impact Diff Plan` 交互、外科手术式 Patch 引擎及钉钉/飞书 Gate 审批插件。
