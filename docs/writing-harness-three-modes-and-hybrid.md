# 可研 Writing Harness 总体设计、双专家包评估与「方案 C：外重内轻」工程方案

> **阅读导航（先看全貌，再看细节）**：
> - **第 0 章（必读）**：用大白话讲清 **Writing Harness 是什么、整体 4 层结构长什么样**，以及对团队现有 **2 份专家 ZIP 包** 的客观评价（为什么不推倒重来、只需补哪几块）。
> - **第 1–9 章（架构与工程细节）**：三种架构模式对比、方案 C 目录结构、确定性计算与硬门禁设计。
> - **第 10–11 章（前端对齐与落地路线）**：类 Word 富媒体工作台、极简二态、12 个 `/` 命令与双专家融合路径。
>
> **业务约束基线**：主力模型 **DeepSeek Flash（90%）+ Reasoner（10% 盲审）**｜当前 **单垂类 MVP（学校可研）**｜未来 **多行业工程咨询平台**。
>
> **关联交付物**：
> - 可交互工作台原型：[writing-harness-workspace.html](./writing-harness-workspace.html)
> - 方案 A（强编排）：[writing-harness-architecture.md](./writing-harness-architecture.md) ｜ 方案 B（极简原生）：[writing-harness-minimalist-claude-code.md](./writing-harness-minimalist-claude-code.md)
> - 现有两份专家包：[抽取专家 ZIP](../experts/政府类投资可研项目客户信息输入抽取专家.expert.zip) ｜ [写作专家团 ZIP](../experts/政府投资类可研报告写作专家团.expert.zip)

---

## 0. 先看懂全貌：Writing Harness 整体结构与现有双专家 ZIP 评论

### 0.1 什么是 Writing Harness？（为什么写 200 页可研不能只靠聊天框）

写一份政府投资可行性研究报告（动辄 200+ 页、涉及 50+ 份标准与政策、历时 1–2 个月、客户反复改需求和补文件）有 4 个靠“纯聊天 AI”绝对解决不了的死穴：
1. **数字前后打架**（第 1 章写 2.32 亿，第 10 章串成旧项目的 1.60 亿；第 3 章写 1080 人，第 5 章写成 1020 人）；
2. **缺资料爱瞎编**（没拿到地勘报告就编地基承载力，或者留下一堆 `XXXX 万元`）；
3. **改一处漏十处**（客户把 36 班改 48 班、或评审纪要调增投资，建筑、给排水、暖通、造价、结论全要跟着变）；
4. **人工润色被 AI 冲掉**（总工辛辛苦苦改完的段落，AI 重跑一次又覆盖了）。

**Writing Harness（写作工程底座）** 的本质，就是把 **“AI 写作”变成一套有唯一数据底座、有确定性算账、有强制防错护栏、有人机共编界面的工程系统**。它自上而下分为 **4 层**：

```mermaid
flowchart TB
    L1["① 前端人机共编工作台（类 Word A4 富媒体编辑器 + 右侧 AI 副驾 + 12 个 / 命令）<br/>• 项目文件树与新旧差异裁决台 · 极简二态（🟠待处理 / 🔵已成稿）· 人工 🔒 锁定 · 红绿修订建议"]
    L2["② 唯一真相源与确定性引擎（绝不让大模型心算与猜数）<br/>• 报告上下文.db（slots / blanks / file_intake_diffs / interface_contracts）<br/>• calc.py（0.1s 重算容积率/人防/投资）· verify.py（V1–V10 硬伤机检：脏词/XXXX/废止标/打架）"]
    L3["③ 双专家协作引擎（上游抽准 + 中下游写审隔离）<br/>• 上游：客户信息输入抽取专家（按形包逐槽抽取 + 冲突并列 + 公开标准/政策 Web 补全）<br/>• 中下游：可研写作专家团（DeepSeek Flash 分波次写稿 + Reasoner 独立盲审 + 可复用审校清单）"]
    L4["④ 三源外部依据库与行业资产包（单垂类 MVP → 多行业平台）<br/>• 系统预设知识库（50+ 现行标准与政策）+ 用户上传红头文件（最高优）+ Web 实时检索<br/>• packs/<行业>/（形包、强条清单、算式模板、Word 样式，换行业零改底座）"]

    L1 <--> L2
    L2 <--> L3
    L3 <--> L4
```

**一句话理解它的工作方式**：
客户上传文件 → **上游抽取专家**按槽位抽数并与历史文件做 Diff → **人拍板确认** → 写入 **唯一真相源 + `calc.py` 0.1s 重算** → **中下游写作专家团**有据一步成稿、缺料诚实留白、人工锁定段不覆盖 → **统一审校台**扫除硬伤与专家质疑 → 导出报批 Word。

---

### 0.2 对团队现有 2 份专家 ZIP 包的客观评论（为什么直接复用而非重做）

我们对团队已有的两份 WorkDSH 专家包进行了逐行解包审计，结论是：**两份包的领域工程底子都非常厚（80–90 分），已构成“上游抽取 + 中下游写审”的完整双核，绝不需要推倒重来，只需针对 DeepSeek Flash 与前端交互做精准补强。**

#### ① 评论：[政府类投资可研项目客户信息输入抽取专家.expert.zip](../experts/政府类投资可研项目客户信息输入抽取专家.expert.zip)（综合评价：88 分）
- **做得极好的地方**：
  1. **槽位驱动、铁面守界**：严格按冻结的 `形包-抽取.yaml` 逐槽抽进 `报告上下文.db`，不写正文、不判 PASS/FAIL、**不编数**、**多来源冲突只并列 `candidates[]` 交人拍板**；
  2. **历史参考报告物理隔离**：明确禁止历史案例进入抽取，从源头杜绝“把老项目 13,928m² 串进新报告”；
  3. **Web 检索红线极其专业（第十七节）**：明确 `客户资料 → 项目库 → 标准库 → 公开 Web → gap` 顺序，严禁用 Web 补客户事实、严禁泄露项目名、搜索摘要不算证据必须抓逐字原文 + hash；
  4. **自带代码级自查循环**：配了 `gen/extract_selfcheck.py`（X1–X7）与 2 轮无改善止损机制，并消费写作侧回流的 `W-` 缺口队列。
- **存在的 3 个短板（需微调）**：
  1. **v1 / v2 口径混写残留**：第十六节已升级为 `slot / fusion.json / gap / na`，但第三～七节仍残留旧版 `block_id / submit_block / not_found / pending`，DeepSeek Flash 容易字段漂移；
  2. **缺少按“新上传文件”聚合的差异视图**：目前按槽位输出冲突，需加一层按 `file_id` 聚合的 `file_intake_diffs`，才能直接喂给前端「单文件差异确认台」；
  3. **让大模型自己立式算派生值**：文档自曝曾踩过“漏除 100 差百倍”的坑，高频工程公式必须移交给确定性 `calc.py`。

#### ② 评论：[政府投资类可研报告写作专家团.expert.zip](../experts/政府投资类可研报告写作专家团.expert.zip)（综合评价：82 分）
- **做得极好的地方**：
  1. **严格的 4 角色权限隔离**：`lead`（调度/论证计划，不写不判）、`chapter-writer`（通用写手按 `skills/index.yaml` 路由 10 章，不自审）、`qa-selfcheck`（只跑机检不判生死）、`audit-reviewer`（禁读评分脚本与修复记录，独立盲审）；
  2. **人工修改保护意识强**：已有 `propose_patch` 保护 `human-owned` 段落的契约、3 轮止损与《错误模式库》。
- **存在的 4 个短板（必须结合方案 C 瘦身补强）**：
  1. **10 阶段流程对 DeepSeek Flash 过长**：`wf-chapter` 串了 10 步，Flash 来回传话易丢状态 → 方案 C 将确定性机检（`selfcheck + precheck + readiness`）合并进 `submit_draft` 一条命令，压缩为 4 阶段；
  2. **缺少独立抽取层与增量文件差异流**：原包假设上游 `_pipeline/` 已就绪，需与上面的抽取专家包正式接通；
  3. **`agents/lead.md` 存在串台 Bug**：主理人文档里混入了 `chapter-writer` 的边界段落，上线前须清理；
  4. **缺少面向真实草稿的硬伤拦截与跨专业接口单**：真实 221 页可研里常见的“学校报告混入医院/病房脏词”、“`XXXX` 占位符”、“废止旧国标”、“暖通与电气负荷打架”，需在 `verify.py` 补 V8–V10 与 `interface_contracts`。

> **总评一句话**：把这 **2 份 ZIP** 接入 **方案 C（外重内轻底座 + 极简二态工作台）**，就是 **“保留你们最值钱的领域契约与隔离思想，用确定性 Python 替 DeepSeek Flash 扛下算账、机检和调度，再用苹果级磨砂玻璃富媒体编辑器让人机协作顺滑到极致”**。

---

## 1. 三种架构模式全景对比

| 维度 | 方案 A：强编排模式 | 方案 B：极简原生模式 v2 | **方案 C：外重内轻融合模式（推荐）** |
| :--- | :--- | :--- | :--- |
| **核心假设** | 中小模型，靠固定多 Agent 流水线 + DAG 扶稳 | 顶级旗舰模型，靠单主循环 + `Bash/rg` 自主规划 | **DeepSeek Flash（90%）+ 强模型兜底（10%）+ 确定性外框 + 极简内核** |
| **跨章调度** | 显式多阶段固定流水线 | 自由推进 | **双契约冻结（`facts.yaml` + `section_contract.yaml`）+ 3 波次（Wave 1→2→3）调度** |
| **单章执行** | 4 个固定 Subagent 传 `brief.json` | 1 个开放主循环 + 临时 `Explore` | **确定性上下文装配器（≤32K）+ 单章 Flash 循环 + 强条预注入 + 临时 `Explore`** |
| **标准库访问** | SQLite FTS5 + 向量 + 5 个 MCP Tools | 标准编译成文件树 + `rg` / `cat` | **标准文件树 + `rg/cat`**（零检索服务，零工具选型负担） |
| **数值与联动** | 手写 4 层语义 DAG + 变更分类器 | `facts.yaml` + `calc.py` + `xref_index.json` | **`facts.yaml` + `calc.py` + `xref_index.json`**（0.1s 确定性重算，绝不让 Flash 心算） |
| **防幻觉与质检** | 事前 3 层漏斗 + 独立盲审 | Hook 强制 `verify`（V1–V7）+ 盲重推 + 蜕变测试 | **Hook 强制 `verify`（V1–V7）+ 自愈第 3 轮自动升级强模型 + 强条盲重推** |
| **人机交互** | Gate 1/2/3 审批流 + 钉钉/飞书 | `git diff` + `@agent` 批注 | **内核 Git + 外衣企业化**（Word 只收批注、风险分级审校简报、客户提资单） |
| **多行业扩展** | 第一天建完整插件体系（偏重） | 靠 `examples/` + `CLAUDE.md`（难规模化） | **目录物理隔离（`core/` vs `packs/<industry>/`）**：MVP 不写插件市场，第 2 个行业零重构接入 |

---

## 2. 方案 C 总体架构（外重内轻）

```text
┌──────────────────────────────────────────────────────────────────────────┐
│  【宏观外层：确定性骨架 + 企业级交付外衣】（补齐 Flash 长程规划短板）      │
│  • 1. 行业包声明：packs/<industry>/pack.yaml（章节依赖、强条、计算、模板）│
│  • 2. 双契约冻结：facts.yaml + calc.py（数值） + section_contract.yaml   │
│  • 3. 3 波次调度器（core/wave_runner.py）：Wave 1 → Wave 2 → Wave 3      │
│  • 4. 确定性上下文装配器（≤28K Budget）：强制预注入本章强条与 1 份范例    │
│  • 5. 企业交付外衣：风险分级审校简报 + 客户提资单 + Word 只收批注回读     │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  【微观内核：纯极简执行 + 铁面校验】（释放 Flash 极速与低成本优势）       │
│  • 1. 标准文件树（standards/）+ rg/cat（无 SQLite/向量检索服务）         │
│  • 2. 单章轻量循环（DeepSeek Flash）+ 按需临时 Explore Subagent          │
│  • 3. 编译期倒排索引（build/xref_index.json）+ 0.1s 确定性重算           │
│  • 4. Hook 强制 verify（V1–V7，三段式报错自愈，第3轮自动升级强模型）      │
│  • 5. 10% 关键节点强模型路由（model_router.yaml）：强条盲重推与冲突裁决  │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## 3. 平台目录物理隔离设计（单垂类 MVP → 多行业平台零重构）

MVP 阶段**不写任何插件市场代码**，但从第一天就按 `core/` 与 `packs/` 物理隔离：

```text
writing-harness-platform/
├── core/                               # 【通用底座 · 100% 跨行业复用，严禁硬编码行业逻辑】
│   ├── model_router.yaml               # 双模型路由策略（Flash 90% + Reasoner 10%）
│   ├── std_export.py                   # 标准 JSONL → Markdown 文件树编译器
│   ├── context_assembler.py            # 确定性上下文装配器（严控 ≤28K Token + 强条预注入）
│   ├── wave_runner.py                  # 3 波次调度器（按 pack.yaml 自动分波次并行）
│   ├── verify.py                       # 确定性校验器（V1–V7 + 三段式机器可读报错）
│   ├── xref.py                         # 编译期正则扫描生成 build/xref_index.json
│   ├── builder.py                      # Jinja2 渲染 + Pandoc Word + 提资单 + 审校简报
│   └── import_comments.py              # Word 批注导入 → <!-- @agent -->
│
├── packs/                              # 【行业资产包 · 新增行业只需新增目录】
│   ├── edu-school/                     # [MVP 第1个垂类] 中小学/高校可研
│   │   ├── pack.yaml                   # 行业契约：标准清单、Wave 依赖、章节→强条映射
│   │   ├── CLAUDE.md                   # 本行业写作约定
│   │   ├── calc_template.py            # 面积定额 / 可比容积率 / 投资估算计算模板
│   │   ├── mandatory_official.yaml     # 官方强条清单（人工维护，防自动抽取误标）
│   │   ├── examples/                   # 2–3 份通过评审的脱敏范例（ch01.md..ch10.md）
│   │   ├── review_cases/               # 本行业历史专家评审意见回归集
│   │   └── reference.docx              # 政府报批 Word 样式模板
│   ├── hospital/                       # [未来扩展] 医院可研包（复用 100% core/）
│   └── industrial-park/                # [未来扩展] 产业园可研包（复用 100% core/）
│
└── projects/                           # 【项目实例 · 每个项目独立 Git 仓库】
    └── 2026-hz-no1-school/
        ├── project.yaml                # 仅 3 行：声明绑定 pack: edu-school 与项目元数据
        ├── inputs/                     # 客户原始文件（只读）
        ├── facts.yaml                  # 本项目原始事实单源
        ├── section_contract.yaml       # 本项目跨章方案契约
        ├── calc.py                     # 从 pack 复制并按本项目微调的计算脚本
        ├── decisions.log               # 客户决策事件日志
        ├── sources/                    # web_evidence.yaml + kb_evidence.yaml
        ├── drafts/                     # ch01.md..ch10.md
        └── build/                      # computed.json + xref_index.json + tables/ + report.docx
```

---

## 4. 核心工程契约设计（研发可直接照此编码）

### 4.1 行业包契约：`packs/edu-school/pack.yaml`

`core/wave_runner.py` 与 `core/context_assembler.py` **完全由 `pack.yaml` 驱动**，不写死任何章节名或规范号：

```yaml
pack_id: "edu-school"
display_name: "中小学及高校教育建筑可行性研究报告"
outline_standard: "发改投资规〔2023〕304号"
default_standards:
  - code: "GB 50099-2011"
    mandatory_file: "mandatory_official.yaml"
  - code: "建标 156-2016"

waves:
  - wave: 1
    name: "基础方案层"
    chapters: ["ch02_background", "ch03_demand", "ch04_site", "ch05_scheme"]
    post_wave_hook: "sync_facts_and_recalc"   # 若 ch05 细化出新工程量，回写 facts.yaml 并重跑 calc.py
  - wave: 2
    name: "测算与评估层"
    depends_on_waves: [1]
    chapters: ["ch06_operation", "ch07_finance", "ch08_impact", "ch09_risk"]
  - wave: 3
    name: "总纲收口层"
    depends_on_waves: [1, 2]
    chapters: ["ch01_overview", "ch10_conclusion"]

chapter_specs:
  ch05_scheme:
    title: "第五章 建设方案"
    example_file: "examples/ch05_scheme.md"
    required_clauses:                         # 确定性预注入，绝不赌 Flash 自己记得搜
      - "GB50099-2011#4.3.2"
      - "GB50099-2011#5.1.16"
      - "GB50099-2011#5.3.2"
      - "GB50099-2011#5.3.25"
    required_tables: ["build/tables/tech_econ_summary.md"]
    context_token_budget: 28000
```

### 4.2 跨章接口契约：`section_contract.yaml`

解决“各章之间有论证、方案、复用和引用依赖”的核心文件——**类似软件工程的 `.h` 头文件，先定死各章核心方案接口，再按 Wave 并行写实现**：

```yaml
contract_version: "1.0"
frozen_at: "2026-12-11T17:30:00+08:00"

scale_anchor:
  summary: "36班完全中学，在校生 {{ computed.total_students }} 人，地上建面 {{ facts.above_ground_area }} m²"
  owner_chapter: "ch03_demand"

technical_decisions:
  structure_system: "钢筋混凝土框架结构，抗震设防烈度7度"
  building_floors: "待定（MISSING，暂按资料不足处理）"
  green_building: "二星级绿色建筑"
  hvac_scheme: "空气源热泵 + 分体多联机"
  owner_chapter: "ch05_scheme"

investment_and_schedule:
  construction_period_months: 24
  funding_source: "市级财政全额拨款"
  owner_chapter: "ch07_finance"

cross_chapter_refs:
  - from: "ch07_finance"
    to: "ch05_scheme"
    topic: "主要工程量与设备清单"
  - from: "ch09_risk"
    to: "ch05_scheme"
    topic: "教学楼层数未定导致的合规不确定性"
```

### 4.3 确定性上下文装配器（`core/context_assembler.py`）— 专治 DeepSeek Flash 短板

DeepSeek Flash 上下文过长时会注意力稀释、忘记规则，因此 `context_assembler.py` 为每章组装**固定顺序（命中提示缓存）且严格 ≤ 28K Tokens** 的输入包：

| 槽位顺序（前 3 项固定以命中 Prompt Cache） | 来源文件 | Token 上限 | 作用 |
| :--- | :--- | :--- | :--- |
| 1. 写作宪章 | `packs/<id>/CLAUDE.md` | ≤ 1,200 | 固定红线与输出格式 |
| 2. 项目事实与派生值 | `facts.yaml` + `build/computed.json` | ≤ 3,500 | 唯一真相源 |
| 3. 跨章方案契约 | `section_contract.yaml` | ≤ 1,500 | 锁定与其他章节的接口口径 |
| 4. **本章强条原文（强制预注入）** | `pack.yaml` 指定条款的 `standards/*.md` | ≤ 6,500 | **直接喂给 Flash，彻底消除漏查强条** |
| 5. 本章脱敏范例 | `packs/<id>/examples/chXX.md` | ≤ 6,000 | 模仿论证结构、语气与表格样式 |
| 6. 本章已清洗外部证据 | `sources/web_evidence.yaml` + `kb_evidence.yaml` | ≤ 3,000 | 仅注入与本章相关的 Tier 2–4 摘录 |
| 7. 预留工作区 | 模型输出 + ≤3 轮 `verify` 报错自愈 | ~ 6,300 | 保证整章执行始终在 32K 黄金窗口内 |

### 4.4 双模型路由配置：`core/model_router.yaml`

90% 常规任务用 **DeepSeek Flash** 控成本提速度，10% 高风险推理节点自动路由到强推理模型（`deepseek-reasoner`），随时可配置切换：

```yaml
models:
  fast:
    provider: "deepseek"
    model: "deepseek-flash"
    temperature: 0.2
  strong:
    provider: "deepseek"
    model: "deepseek-reasoner"
    temperature: 0.1

routing:
  explore_pdf_and_web: "fast"
  chapter_drafting: "fast"
  verify_self_heal_round_1_2: "fast"
  verify_self_heal_round_3: "strong"        # Flash 连续 2 轮修不好，第 3 轮自动升级强模型
  blind_rederive_mandatory: "strong"        # 强条结论盲重推固定走强模型
  conflict_adjudication: "strong"           # 重大合规冲突与方案建议走强模型
  review_cases_llm_judge: "strong"          # 历史专家评审意见回归判分
  data_request_and_brief: "fast"
```

### 4.5 面向 DeepSeek Flash 的“三段式机器可读报错”（`core/verify.py`）

轻量模型面对模糊报错容易越改越乱，`verify.py`（复用方案 B 的 V1–V7 算法）的每条报错必须严格输出**位置 + 原因 + 精确动作**：

```text
[ERROR][V2] drafts/ch05_scheme.md:78
  原因: 检测到硬编码派生数字 "28000m²"
  动作: 请将该处替换为 "{{ facts.above_ground_area }} m²"，严禁手写具体数值

[ERROR][V1] drafts/ch05_scheme.md:42
  原因: 引文摘录与 standards/GB50099-2011/4.3.2.md 原文不匹配
  动作: 请先运行 `cat standards/GB50099-2011/4.3.2.md`，复制原文中连续 ≥8 字替换引号内摘录

[ERROR][V3] drafts/ch05_scheme.md:91
  原因: deps=facts.teaching_building_floors 当前为 MISSING，但 verdict 写为 "符合"
  动作: 请将 verdict 的 result 改为 "资料不足"，并删除正文中的肯定性合规结论
```

**自愈与升级状态机**：
- Round 1 & 2：`deepseek-flash` 按三段式报错定向 `Edit`；
- Round 3：若仍有 Error，自动切换 `deepseek-reasoner` 修复；
- Round 3 仍失败：写入 `build/escalation.md`（列出剩余错误与前 3 轮修改记录）并优雅放行交人工处理，绝不死循环。

### 4.6 局部修改 → 全局联动执行流（方案 C 完整闭环）

1. **入口统一**：客户新指令先入 `decisions.log`；客户 Word 意见统一通过 `import_comments.py`（只收批注、不收修订）转为 `<!-- @agent -->`；
2. **改事实 + 0.1s 重算**：更新 `facts.yaml` → 跑 `python calc.py` 刷新 `build/computed.json` 与 `build/tables/*.md`；
3. **查倒排表 + 最小修补**：扫描 `build/xref_index.json`：
   - 纯数字引用（`variable_refs`）：重新渲染即更新，**0 次 LLM 调用**；
   - 受影响的论证与 `verdict` 段落（通常 5–15 处）：仅把对应段落 + 新 `computed.json` 交给 `deepseek-flash` 做局部 `Edit`；
   - **单元格/段落级锁定 + 红绿建议态**：凡人工确认或修改过的事实单元格与正文段落自动上锁（`owner="human"` / `<!-- lock:user-edited -->`），AI 推演出的联动修改一律以**建议态（Suggestion Diff）**浮现，人点“接受”才生效，严禁静默覆盖。
4. **强条复检 + 简报交付**：涉及强条 `verdict` 变更时，自动触发 `deepseek-reasoner` 盲重推一次；最后跑 `builder.py` 输出风险分级审校简报 `build/review_brief.md` 与新版 `build/report.docx`。

---

## 5. 从单垂类 MVP 扩展到第 2 个行业的 6 步标准 SOP

当团队准备从 `edu-school` 扩展到第 2 个行业（如 `packs/hospital/`）时，`core/` 代码 **0 行修改**，业务与研发只需完成 6 个文件：

1. 将新行业的技术标准 JSONL 包跑一遍 `python core/std_export.py` 输出到标准树；
2. 人工核对并填写 `packs/hospital/mandatory_official.yaml`；
3. 编写 `packs/hospital/calc_template.py`（床均面积、门诊急诊配比、医疗专项投资估算等）；
4. 放入 2–3 份脱敏的优质医院可研到 `packs/hospital/examples/`；
5. 录入首批 20–30 条医院可研专家评审意见到 `packs/hospital/review_cases/`；
6. 配置 `packs/hospital/pack.yaml` 与政府报批样式 `reference.docx` → 即可上线。

---

## 6. 方案 C 专属验收标准（AT-C1 ~ AT-C6）

除继承方案 B 的 V1–V7 校验测试外，方案 C 交付必须通过以下 6 条平台与模型适配验收：

| 编号 | 测试内容 | 验收通过条件 |
| :--- | :--- | :--- |
| **AT-C1 上下文预算** | 运行 `context_assembler.py` 装配 `ch05_scheme` | 装配后总 Token ≤ 28,000，且前 3 项前缀字节级稳定（可命中 Prompt Cache），`pack.yaml` 声明的 4 条强条 100% 在上下文中 |
| **AT-C2 波次依赖门禁** | 运行 `wave_runner.py` 执行全篇生成 | Wave 2 必须在 Wave 1 全部通过 `verify` 且 `calc.py` 重算完成后才启动；Wave 3 必须在 Wave 1–2 完成后才启动 |
| **AT-C3 失败自动升级** | 故意构造一条 Flash 连续 2 轮无法修复的冲突报错 | 第 3 轮日志明确记录路由切换至 `strong`（`deepseek-reasoner`）；若第 3 轮仍失败，生成 `build/escalation.md` 并退出 |
| **AT-C4 强条盲重推** | 修改 `teaching_building_floors = 6`，草稿故意写“符合” | 盲重推（独立上下文 + `strong` 模型）输出“不符合”，并在 `build/review_brief.md` 第 1 位标红预警 |
| **AT-C5 全局联动零漏改** | 将 `class_count` 从 36 改为 48 | `calc.py` + `xref_index.json` 在 1 秒内标出全部受影响行；渲染成品中零残留旧值 `1800` 或 `15.56` |
| **AT-C6 零改底座切行业** | 新建最小化测试包 `packs/demo-park/` 绑定新项目 | 不修改 `core/` 任何一行代码，完整跑通 `std_export → wave_runner → verify → builder` 闭环 |


---

## 10. 方案 C 底座与前端交互能力双向对齐（缺口补齐与能力倒推）

为确保前端工作台（[writing-harness-workspace.html](./writing-harness-workspace.html)）的每一个交互都有真实的方案 C 底座契约支撑，本节做两件事：**① 核查并补齐方案 C 原有 3 处底座缺口**；**② 基于方案 C 底座倒推前端可落地的功能清单与单页三色触发机制**。

### 10.1 方案 C 原有缺口补齐（3 项新增底座契约）

| 序号 | 前端真实诉求 | 原方案 C 缺口 | 方案 C 补齐设计 |
| :--- | :--- | :--- | :--- |
| **补齐 1** | **项目文件树 + 新文件抽取与历史差异裁决台**（新资料不能静默覆盖报告） | 原方案仅定义“上传文件 → 写入 `slots`”，缺少新旧文件对比与人工拍板闸门 | 在 `报告上下文.db` 新增暂存表 **`file_intake_diffs`**（`file_id, folder_cat, slot_key, old_val, old_file, new_val, page, quote, diff_kind[FILL_BLANK/CONFLICT/UNCHANGED], decision[adopt/keep/ask_client]`）。新文件解析后只入暂存表，经人/甲方裁决后才正式写入 `slots` 并标记旧文件 `superseded` |
| **补齐 2** | **外部依据库不止“技术标准”，还包含“政策文件与地方导则”** | 原 `std_query` 仅面向 GB/JGJ 技术标准切片 | 扩展 L1/L2 索引为**三元外部依据库**（`ref_type: standard | policy | local`），统一纳入国家政策（如发改投资规〔2023〕304号、国务院令744号）、专项补助政策（如京发改〔2023〕1309号）与地方条例导则，沿用同一 `ref_id` 锚点协议 |
| **补齐 3** | **单页三色同屏（告别割裂的“骨架/核心/终稿”三视图切换）** | 原方案把 3 态定义在章节级，用户须来回切 Tab | 下沉为 **Block 级 `stage` 属性**（`skel` 陶土橙留白 / `core` 曜石黑核心初稿 / `full` 雾蓝灰完整定稿）+ `ref_ids[]` 数组，支持**同一张 A4 纸上三色共存、按段触发升级、按规范/政策标签高亮聚焦** |

### 10.2 三阶段（骨架留白 → 核心初稿 → 完整定稿）如何自然触发？

不要求用户记流程或切模式，所有阶段流转均由**真实业务动作直接触发**：

1. **创建项目 / 选定领域包 → 自动生成「陶土橙 · 骨架留白」**：系统按 `304号大纲 + packs/<领域>/` 预设各节必要槽位，有资料的段落直接生成「核心初稿」，缺资料的段落自动落为**陶土橙留白块**并同步写入《客户提资单》。
2. **补传文件并裁决差异 / 手工补录参数 → 自动触发「骨架留白 → 核心初稿」**：在左侧项目文件树导入新文件（如《正式地勘报告》或《专家评审纪要》）并点「确认裁决并填充」，系统 0.1s 重跑 `calc.py`，原陶土橙留白块自动转为有据可查的**曜石黑核心初稿**（或以红绿修订卡提示）。
3. **点击段内 `✨ 扩写本段` 或页顶 `✨ 一键扩写全部核心段` → 触发「核心初稿 → 完整定稿」**：调用 DeepSeek Flash 结合 L1/L2 规范政策与已锁定的 `slots` 补全详表、设备参数与合规论证，经 `submit_draft` 7 项硬门禁通过后转为**雾蓝灰完整定稿**；人工润色后自动标为 `🔒 人工已锁定`。

### 10.3 基于方案 C 底座倒推前端可落地功能清单

| 方案 C 底座能力 | 倒推出的前端原生功能（零跳转、易懂词） |
| :--- | :--- |
| **`file_intake_diffs` + `inputs/` 目录** | 左侧「项目文件」树（文件夹→文件→差异徽章）+ 点击文件弹出「抽取清单与历史差异确认台」 |
| **`报告上下文.db`（`slots` + `human-owned`）** | 「项目参数表」视图 + 正文顶部可折叠「⊞ 参数对照条」+ 点击蓝色参数芯片弹出「就地微编辑气泡」+ 单元格/段落 🔒 锁定 |
| **`calc.py` 确定性计算引擎** | 顶部常驻「核心指标体征条」+ 改一处 0.1s 全篇正文芯片、附表与投资估算表自动重算 |
| **Block 级 `stage` + `ref_ids[]`** | 类 Word A4 富媒体编辑器（格式工具栏/插图/插表/修订模式）+ **单页三色同屏筛选** + **「按依据聚焦」规范/政策透镜栏**（点不同标准高亮对应段落并展开原文） |
| **三元外部依据库（L1 + L2 `std_query`）** | 「规范与政策」库（按技术标准/政策文件/地方导则筛选）+ 正文内 `⌘K` 浮层查标并一键插入引文 |
| **三波次 + `submit_draft` 7 门禁 + Reasoner 盲审** | 「生成进度」看板 + 右侧「合规核查」抽屉（7 项硬门禁状态 + 独立复核结论）+ 客户提资单 & 报批 Word 一键导出 |

### 10.4 经评审收敛后的 3 项最终 Must-Have（零冗余补齐）

经与真实 221 页可研稿件交叉验证，剔除锦上添花功能（如多分支沙盘、外网微门户、PPT 自动派生，均后置至 V2），仅将以下 **3 项不可替代的 Must-Have** 补齐进方案 C 底座：

1. **统一审校台（内嵌硬伤拦截 + 可自定义复用的专家审校清单）**
   - **底层 V8–V10 确定性硬伤门禁（`verify.py`，0 模型成本）**：内嵌于 `submit_draft` 并在全篇合拢/人工改稿后支持一键复扫，专杀真实可研 5 大翻车点——① 行业违禁脏词（`industry_forbidden_terms.yaml`，拦截学校报告混入“医院/病房”）；② `XX/XXXX` 占位符清零；③ 废止标准自动升级映射（如 `GBJ50015-2003 → GB 55xxx`）；④ 图/表交叉引用断链修复；⑤ 跨章口径打架（如 `1020人 vs 1080人`）。
   - **可沉淀的专家审校清单（`packs/<领域>/review_rubric.yaml`）**：复用 Reasoner 10% 独立盲审通道；支持总工用自然语言随时追加审校问题，AI 定向查全篇并给出补强建议，点击 **`★ 存为团队常驻项`** 自动回写领域包，实现下个项目自动复用。
2. **「规范与政策」三源合一自动检索（告别硬编码政策规则）**
   - 不维护脆性的 `policy_triggers.yaml` 硬编码规则，改为**三源合一**：① 系统预设本地知识库（L1/L2）；② 用户自行上传的区级/专项政策文件（最高优先级）；③ **Search Agent Web 实时检索**（按项目画像 `地区 + 行业 + 规模/能源特征` 自动触发，命中最新强标与财政补助政策如 `京发改〔2023〕1309号` 30% 补助，附上官方来源由总工勾选确认后纳入本项目依据）。
3. **跨专业接口条件单（`报告上下文.db` 新增 `interface_contracts` 表）**
   - 记录上游专业共享参数变更（如暖通 5.2.7 地源热泵负荷 `414kW → 502kW`）对下游专业（电气 5.2.8 变压器容量 / 造价）的影响，自动在下游章节挂出待复核提醒条，签认即闭环。

### 10.5 极简二态收口与 `/` 快捷命令体系（最终定稿）

1. **砍掉「核心初稿」中间态，收敛为极简二态**：
   - 资料齐备的段落直接一步生成可报批完整正文与详表（**🔵 雾蓝灰 · 已成稿**，人工润色后加 🔒 锁定）；
   - 缺资料、新旧文件冲突或跨专业待签认的段落标为 **🟠 陶土橙 · 待处理**；
   - 总工只需“清零全部橙色块即可报批”，按需精简或展开统一由 `/精简`、`/展开` 局部触发。
2. **编辑器与副驾统一的 12 个 `/` 快捷命令（借鉴法律 AI）**：
   - **取证与查依据**：`/查依据`（三源检索插入引文）、`/核现行`（废止标准升级 `GB 55xxx`）、`/查出处`（精确溯源原件页码/公式）；
   - **控口径与算账**：`/插参数`（绑定单源参数芯片）、`/比差异`（新旧文件红线比对）、`/重算`（`calc.py` 0.1s 重算）；
   - **写作与保护**：`/留白`（诚实留白并同步提资单）、`/精简` & `/展开`（段级摘要/详表切换）、`/锁定`（`human-owned` 防覆盖）；
   - **审校与协同**：`/审校`（统一审校台：硬伤机检 + 可沉淀专家清单）、`/提资单`（客户补充提资与确认单）、`/接口单`（跨专业参数变更条件单）。

### 10.6 全链路「溯源依据」面板（4 类覆盖 + 逐级向上钻取）

右侧「溯源依据」面板不局限于“查规范原文”，而是覆盖可研报告中全部 **4 类可溯源对象**，并与方案 C 底层单源数据一一绑定：

| 溯源类型 | 对应后端单源 | 面板展示内容 | 向上钻取 / 原地操作 |
| :--- | :--- | :--- | :--- |
| **📄 数字溯源**<br>（客户文件输入） | `facts.json` + `file_intake_diffs` | 客户原件文件名、页码、逐字摘录、多轮文件变更记录（旧值→新值）与锁定状态 | 原地修改数值触发全篇联动重算、上锁/解锁 |
| **🧮 公式溯源**<br>（推导与计算值） | `calc.py` 元数据与依赖图 | 计算公式、实时代入数值、上游输入项列表、公式所依据的国家/地方标准、达标校验 | 点击任意上游输入项继续向上溯源至客户原件；点击标准徽章跳转至约束原文 |
| **📏 约束溯源**<br>（标准与政策硬杠） | 三源依据库（国标 JSONL / 上传政策 / Web） | 规范号/文号、效力级别、渠道来源、完整条文原文、本项目合规校核结论 | 一键插入引文；联动「§ 依据透镜」高亮受该约束影响的全篇段落 |
| **📝 其他溯源**<br>（跨专业签认 / 人工定稿） | 跨专业签认台账 + 逐段锁定日志 | 提出专业→接收专业签认状态（如暖通 `502kW` → 电气 `4000kVA`）、人工润色锁定段记录 | 一键执行专业签认或定位至锁定段落 |


---

## 11. 现有双专家 ZIP 资产盘点与方案 C 融合架构

项目仓库已同步纳入两份核心 WorkDSH 专家包，完整构成「上游抽取 + 中下游写审」的双专家底座：

| 专家包（仓库路径） | 定位 | 核心构成 | 声明依赖 Skill 数 |
| :--- | :--- | :--- | :--- |
| [政府类投资可研项目客户信息输入抽取专家.expert.zip](../experts/政府类投资可研项目客户信息输入抽取专家.expert.zip) | **上游资料入库与逐槽抽取专家**（`client-input-extraction`） | 单专家（`agents/expert.md`，第〇～十七节完整契约；与 `client-input-extraction.json` 核心正文完全一致） | 11 个（`document-parsing`、`fact/evidence/conflict-detection`、`gov-feasibility-304` 等） |
| [政府投资类可研报告写作专家团.expert.zip](../experts/政府投资类可研报告写作专家团.expert.zip) | **中下游写审专家团**（`wf-chapter` / `wf-audit-only`） | 4 角色隔离（`lead`、`chapter-writer`、`qa-selfcheck`、`audit-reviewer`） | 18 个（`writing-core`、`ch01`–`ch10`、`argument-brief/revision`、`report-readiness-check` 等） |

### 11.1 双专家在方案 C 中的端到端衔接

```text
客户多轮上传文件（PDF/Word/纪要）
       │
       ▼
【上游】client-input-extraction.expert.zip
  ├─ 按冻结《形包-抽取.yaml》逐槽定向抽取（绝不写正文、绝不裁决冲突、隔离历史参考报告）
  ├─ 按序闭合缺口：客户资料 → 项目库 → 标准库 → 公开 Web（仅限公开标准/政策/数据）→ gap
  ├─ 运行 gen/extract_selfcheck.py（X1–X7）自查自修，2 轮无改善止损转 blocked
  └─ 写入 报告上下文.db（slots / facts / fact_locations / blanks）+ 按 file_id 聚合 file_intake_diffs
       │
       ▼  （前端「项目文件树 → 差异确认台」由人/甲方拍板裁决）
【确定性底座】calc.py（0.1s 精准重算容积率 / 9%人防 / 5%预备费 / 总投资）
       │
       ▼
【中下游】政府投资类可研报告写作专家团.expert.zip（方案 C 瘦身版）
  ├─ 三波次并行写稿（DeepSeek Flash 90%），有据一步成稿，缺料诚实留白并向抽取侧发 W- 回流信号
  ├─ submit_draft 内嵌硬门禁 V1–V10（含脏词/XXXX/废止标/断链/跨章打架）
  └─ 独立盲审（DeepSeek Reasoner 10%）+ 可沉淀复用《专家审校清单》→ 导出报批 Word
```

### 11.2 融合落地前需做的 4 项轻量改造（面向 DeepSeek Flash）

1. **清理抽取专家 `agents/expert.md` 的 v1 / v2 混写残留**：将第三～七节残留的旧版 `block_id / submit_block / not_found / pending` 统一为第十六节（v2）的 `slot` 与 `{filled, partial, conflict, gap, na, blocked}` 六态枚举，防止 Flash 字段漂移。
2. **新增按 `file_id` 聚合的增量差异视图（`file_intake_diffs`）**：抽取专家落库后由确定性脚本按新上传文件聚合变更（`补齐留白 / 与旧文件冲突 / 一致`），直接驱动前端差异裁决台，裁决后将旧文件标记为 `superseded`。
3. **高频工程公式从抽取 Agent 移交 `calc.py`**：抽取专家只负责把原始输入槽位与逐字原文抽准，不再由模型自行立式心算（根除“漏除 100 差百倍”等算术风险）。
4. **文件上传新增「输入作用域（`target_scope`）」过滤**：用户在前端上传新文件时，可选择 **`🌐 全文（ALL）`** 或在章节/子章节目录树中多选 **`🎯 定向章节/子章节`**（如地勘报告仅定向作用于 `4.2.4` 与 `5.2.7.4`）；上游 `client-input-extraction` 仅扫描该作用域内绑定的槽位，既减少 Token 与耗时，又从源头杜绝专项文件误串其他章节口径。
