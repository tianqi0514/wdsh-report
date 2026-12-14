# `1212zz-可研智写工作台` 完整工程设计方案（WorkDSH 8888 插件版）

> **定位**：基于团队沉淀的「方案 C：外重内轻 Writing Harness」与 `writing-harness-workspace.html` 原型，在 `<YOUR_WORKDSH_HOST>:8888` 上落地原生同级全屏工作台插件 **`workdsh-plugin-1212zz-writing`**（展示标题：**`1212zz-可研智写工作台`**）。
> **执行模式**：选定 **选项 A（混合直连）**——确定性计算、文件差异、V1–V10 机检与三源依据检索由内置 Python 引擎毫秒级完成；抽取、写稿、改写、盲审与副驾由后端直连 8888 宿主 DeepSeek API（Flash 90% + Reasoner 10%）并加载已发布的 `1212zz-*` 专家与技能资产，同时提供 WorkDSH 原生专家会话联动入口。
> **本文档用途**：经确认后，可直接通过 **`/goal`** 目标模式一次性完成开发、部署至 8888 及全链路自动化与浏览器实测验收。

---

## 1. 总体架构与 8888 运行时对齐

### 1.1 4 层系统架构

```mermaid
flowchart TB
    L1["L1 前端人机共编工作台 /apps/1212zz-writing/ (Apple 磨砂玻璃 UI + 4 主视图 + 13 条 / 命令 + 极简二态)"]
    L2["L2 WorkDSH 宿主插件壳 workdsh-plugin-1212zz-writing (鉴权代理 + 静态资源 + 守护进程 127.0.0.1:18912)"]
    L3A["L3-A 确定性引擎 (Python 3.11 kp_venv: doc_parser / calc.py / verify.py V1-V10 / FTS5 三源检索 / docx 导出)"]
    L3B["L3-B 混合直连 AI 编排 (DeepSeek Flash 90% 写抽改 + Reasoner 10% 盲审升级 + Tavily 实时政策检索)"]
    L4["L4 1212zz 隔离资产与单一真相源 (/data/dsh/1212zz/ 项目 DB + 4 专家 + 37 技能 + 2 MCP + packs/edu-school)"]

    L1 <--> L2
    L2 <--> L3A
    L2 <--> L3B
    L3A <--> L4
    L3B <--> L4
```

### 1.2 已核实的 8888 宿主运行时基线（零猜想、零额外 `pip install`）

| 宿主资源 | 实测路径 / 配置 | 在 `1212zz` 工作台中的用途 |
| :--- | :--- | :--- |
| **Python 运行时** | `/app/knowledge/knowledge-processing-expert/.venv/bin/python`（Python 3.11.2） | 内置 `pyyaml`、`python-docx`、`openpyxl`、`fitz (PyMuPDF)`、`httpx`、`requests`、`numpy`、`sqlite3`，可直接运行全部解析、计算、融合与 Word 导出，**无需联网装包** |
| **DeepSeek 凭据** | `/data/dsh/.credentials.yaml` (`refs.DEEPSEEK_API_KEY`，模式 `0600`) | 仅后端进程按需读取访问 `https://api.deepseek.com/v1/chat/completions`（`deepseek-chat` / `deepseek-reasoner`），严禁写入日志或返回前端 |
| **Tavily Web 检索** | 容器环境变量 `TAVILY_API_KEY` | 驱动「规范与政策」三源合一的实时 Web 政策与最新强标检索 |
| **插件挂载规范** | `/apps/1212zz-writing/` → 代理 `http://127.0.0.1:18912` | 复刻 8888 已验证的 `workdsh-plugin-zhongzi-1208` 规范；端口 `18912` 实测空闲；注册至 `profiles/preview/package.json` 的 `dsh.profile.bundles` |
| **隔离数据根** | `/data/dsh/1212zz/workbench/` & `/data/dsh/1212zz/可研项目/` | 工作台元库、项目级 `报告上下文.db`、上传原件、导出交付件全部物理隔离在 `1212zz` 下 |
| **隔离专家与技能** | `1212zz-extract` / `1212zz-writing-team` / `1212zz-audit` / `1212zz-shape-maker` + 37 个 `1212zz-*` 技能 + 2 个 `1212zz_*` MCP | 已导入发布并验证 `ready`；后端直接读取其提示词、形包、标准库与审校规则 |

---

## 2. 前置改造：`1212zz` 专家资产定向瘦身（仅改 `1212zz` 隔离副本）

在开发工作台前，按审计报告对 8888 上刚导入的 `1212zz-*` 副本执行 **3 项轻量无风险补强**（绝不改动原线上非 `1212zz` 资产）：

1. **修复 `1212zz-writing-team` 主理人边界串台 Bug**：清理 `1212zz-writing-team` 主理人中混入的 `chapter-writer` 写正文权限描述，重发布新修订。
2. **统一 `1212zz-extract` 的 v2 字段口径**：将旧版 `block_id / not_found / pending` 残留统一为 `slot` 与 `{filled, partial, conflict, gap, na, blocked}`，并将高频工程算式明确委托给确定性 `calc.py`。
3. **建立行业包目录 `packs/edu-school/`**（放在 `/data/dsh/1212zz/packs/edu-school/`，与通用底座 `core/` 物理隔离）：
   - `pack.yaml`（304 号文 10 章大纲、Wave 1→2→3 依赖、章节→强条映射、上下文 ≤28K Token 预算）；
   - `mandatory_official.yaml`（中小学/教育建筑现行强条与 `GB 55xxx` 替代映射）；
   - `industry_forbidden_terms.yaml`（V8 学校可研违禁脏词表，如“住院部/病房/床位数/手术室/洁净走廊”等）；
   - `review_rubric.yaml`（可沉淀复用的团队常驻专家审校清单，支持前端一键 `★ 存为团队常驻项` 回写持久化）。

---

## 3. 核心数据模型（单一真相源 + 方案 C 补齐表）

工作台元库位于 `/data/dsh/1212zz/workbench/workbench.db`，每个可研项目在 `/data/dsh/1212zz/可研项目/<project_id>/` 下拥有独立的 `报告上下文.db`（兼容现有 `_template/报告上下文.db` 表结构，并新增方案 C 所需的 6 张工作台核心表）：

| 表名 | 核心字段 | 职责 |
| :--- | :--- | :--- |
| **`projects`** (元库) | `id, name, pack_id, location, stage_summary, created_at, updated_at, is_demo` | 多项目管理；支持新建空白项目、一键载入「亮马J新建学校」完整示范项目，以及一键导入 `/srv/zhongzi-1208/mock_materials/` 真实提资文件包测试 |
| **`project_files`** | `id, project_id, folder_cat, filename, stored_path, ext, size_bytes, page_count, sha256, status[active\|superseded], uploaded_at, extracted_text_json` | 左侧「项目文件树」数据源（分类：立项与规划批复 / 方案设计提资 / 地勘与专项评估 / 专家评审纪要） |
| **`file_intake_diffs`** | `id, file_id, slot_key, slot_label, old_val, old_file, new_val, unit, page, quote, diff_kind[FILL_BLANK\|CONFLICT\|UNCHANGED], decision[pending\|adopt\|keep\|ask_client], decided_at` | **方案 C 补齐 1**：新文件抽取后只进暂存表，不静默覆盖报告；在「抽取清单与历史差异裁决台」由人拍板后才正式落入 `project_slots` 并标旧文件 `superseded` |
| **`project_slots`** | `slot_key, group_name, label, value, unit, status[confirmed\|missing\|conflict\|derived], owner[ai\|human], locked, source_file, source_page, source_quote, formula, updated_at` | **唯一真相源**：驱动正文 `SlotChip`、项目参数表、`calc.py` 重算与敏感性分析；`locked=1` 时 AI 联动只能出红绿建议态 |
| **`document_blocks`** | `id, chapter_id, seq, title, stage[pending\|ready], owner[ai\|human], locked, html_content, raw_summary_html, is_collapsed, slot_keys_json, ref_ids_json, blank_meta_json, verdict_json, suggestion_json, updated_at` | **方案 C 补齐 3 + 极简二态**：单页支持 🟠待处理（缺料留白/冲突/待签认）与 🔵已成稿（含 🔒 人工锁定）共存；`suggestion_json` 承载 AI 联动修改与审校补强红绿建议卡 |
| **`ref_sources`** (+ FTS5) | `id, ref_type[standard\|policy\|local\|uploaded\|web], code, title, status[current\|superseded\|draft], superseded_by, publisher, pub_date, url, adopted, clauses_json, full_text` | **方案 C 补齐 2（三源合一依据库）**：合并本地标准库（`1212zz/形包/mcp/标准库.json` + 扩充 50+ 强标政策）+ 用户上传红头文件（最高优）+ Tavily Web 实时检索结果 |
| **`interface_contracts`** | `id, from_discipline, from_chapter, to_discipline, to_chapter, param_key, old_val, new_val, impact_note, status[pending\|signed], signed_by, signed_at` | **Must-Have 3 跨专业接口条件单**：上游专业变更（如暖通地源热泵负荷变更）自动在下游章节（如电气变压器容量/造价）挂出待复核签认条 |
| **`review_rubrics`** & **`lint_findings`** | `id, category, question, scope_chapters, status[pending\|ok\|warn], finding_detail, suggested_patch_block_id, suggested_patch_html, is_team_pinned` | **Must-Have 1 统一审校台**：同时承载 V1–V10 确定性硬伤扫描结果与可沉淀复用的专家审校清单（勾选 `★ 存为团队常驻项` 同步写回 `packs/edu-school/review_rubric.yaml`） |
| **`wave_jobs`** & **`decisions`** | 任务状态机（Wave 1→2→3 每章状态、耗时、模型路由、报错自愈轮次）+ append-only 决策审计日志 | 支撑「生成进度」看板、失败自动升级至 Reasoner、操作回溯与一键回滚 |

---

## 4. 核心引擎设计（确定性底座 + 混合直连 AI）

### 4.1 确定性计算引擎（`packs/edu-school/calc.py`，0 LLM 成本，<100ms）

- **输入**：`project_slots` 中所有原始输入槽位。
- **确定性公式链**（支持缺失值严格传播 `MISSING`，绝不静默填 0）：
  - 在校生规模 `total_students = class_count × students_per_class`（支持九年一贯制小学+初中分学段计算）；
  - 生均用地 `land_per_student`、生均地上建面 `area_per_student`、容积率 `far = above_ground_area / site_area`；
  - 地下建筑面积、人防面积（按北京/地方 9% 系数自动核算）、地上/地下建安造价、工程建设其他费、预备费（5% 系数）、**总投资（万元）**；
  - 新能源专项补助测算（命中 `京发改〔2023〕1309号` 时自动核算地源热泵/光伏 30% 市级资金补助额度）。
- **反向联动**：任意参数修改或差异裁决生效后，`calc.py` 0.1s 重算全部派生槽位，返回变更清单（含受影响章节、受影响块 ID、新旧值对比与跨专业接口单提醒）；前端 0 次 LLM 调用即刷新顶部灵动岛指标、正文所有蓝色 `SlotChip` 与参数表，对已锁定的人工段则生成红绿 `PatchSuggestion` 建议卡。

### 4.2 确定性硬伤门禁（`core/verify.py`，V1–V10）

每次 AI 写稿/改写提交前（`submit_draft` 硬拦截）及审校台一键复扫时自动执行：
- **V1 引文摘录比对**：归一化文本比对正文引文是否真实存在于 `ref_sources`；
- **V2 无来源数字追踪**：识别正文中未绑定 `SlotChip` 且非白名单（年份/章号/标准号）的硬编码关键指标；
- **V3 缺口双向诚实**：依赖槽位为 `missing` 时禁止写“符合/达标”，必须为“资料不足”；槽位已确认时不得残留“资料不足”；
- **V4 证据分级约束**：Tier 3 历史参考值禁止直接作为本项目事实；
- **V5 跨章口径一致**：全篇各章关键数值（班数、人数、面积、总投资）及同条款合规结论必须完全一致；
- **V6 强条覆盖检查**：对照 `mandatory_official.yaml` 检查本章强条是否均有结论；
- **V7 人工保护锁**：禁止任何 AI 写入覆盖 `locked=1` 块；
- **V8 行业违禁脏词拦截**：扫描 `industry_forbidden_terms.yaml`，拦截跨行业串词（学校报告混入“医院/病房/床位”等）；
- **V9 占位符与断链清零**：拦截 `XX`/`XXXX`/`待填` 裸占位符及失效的“详见表 X/第 X 章”交叉引用；
- **V10 废止旧标准拦截与自动升级**：识别 `GBJ50015-2003`、`GB 50015-2003`、`GB 50016-2014` 等废止或被全文强规替代标准，一键提供替换为 `GB 55020-2021` / `GB 55037-2022` 等现行强规的修复动作。

### 4.3 混合直连 AI 编排引擎（`core/ai_engine.py`）

- **双模型路由**：
  - `fast` = `deepseek-chat`（温度 `0.2`，承担 ~90% 流量）：上传文件槽位抽取、单章/三波次生成（确定性装配上下文 ≤28K Tokens，强条原文预注入）、局部段扩写/精简/改写、13 个 `/` 命令与 AI 副驾问答；
  - `strong` = `deepseek-reasoner`（温度 `0.1`，承担 ~10% 高风险流量）：独立盲审（不带写作过程上下文，仅给事实槽位 + 强条原文 + 成稿正文）、V1–V10 自愈第 3 轮失败自动升级、自定义专家审校清单深度核查与补强段起草。
- **加载 `1212zz` 资产**：启动时从 `/data/dsh/storages/workdsh_experts/` 与 `/data/dsh/agents/skills/1212zz-*/` 动态加载 `1212zz-extract`、`1212zz-writing-team`、`1212zz-audit` 提示词及 `1212zz-writing-core/references/` 形包与 `shape_fusion.py`，确保工作台与 WorkDSH 原生专家同源一致。
- **WorkDSH 原生会话联动**：顶部与副驾栏保留「在 WorkDSH 打开 `1212zz` 专家对话」快捷按钮（跳转至 `?workdsh-view=experts` 对应专家），兼顾工作台极速可控与原生 Agent 自由探索。

### 4.4 真实文档解析与报批交付导出

- **入库解析（`core/doc_parser.py`）**：
  - `.pdf` → `fitz` 按页提取正文与表格文本，保留真实页码 `P{n}`；
  - `.docx` → `python-docx` 提取段落与表格，按约 1200 字估算逻辑页码并保留标题定位；
  - `.xlsx` → `openpyxl` 提取多 Sheet 表格结构与指标键值；
  - `.md` / `.txt` → 直接解析。
  - 上传后立即调用 `deepseek-chat` + `1212zz-extract` 槽位规范抽取候选值，与当前 `project_slots` 比对写入 `file_intake_diffs`。
- **交付导出（`core/exporter.py`）**：
  1. **报批 Word 报告（`.docx`）**：`python-docx` 生成规范公文样式（封面、项目概况表、10 章正文、自动渲染最新 `SlotChip` 数值、主要技术经济指标与投资估算汇总表、附表《编制依据与待核原 PDF 页码清单》）；
  2. **客户《补充提资与确认单》（`.docx` + `.md`）**：按“影响强条数 × 2 + 影响章节数”排序汇总全部 🟠 留白块与未决冲突；
  3. **《风险分级审校简报》（`.md`）**：按“强条盲审分歧 → V1–V10 硬伤 → 数值变更与敏感性 Top 5 → 专家审校清单结论”分级呈现。

---

## 5. 前端人机共编工作台设计（1:1 对齐并产品化原型）

完整沿用 `discussion/docs/writing-harness-workspace.html` 的 **Apple Liquid Frosted Glass** 视觉体系（曜石黑 `#141515` + 雾蓝灰 `#648695` + 陶土橙 `#D86843`）与零跳转单页体验，并将原型中的全部静态模拟升级为真实后端驱动：

1. **顶部单栏 Chrome**：
   - 左侧：品牌标识 `1212zz-可研智写` + **项目切换/新建下拉菜单**（内置「亮马J新建学校（示范）」+ 新建项目 + 导入模拟提资包）+ 4 主视图切换（**报告正文 / 项目参数表 / 规范与政策 / 生成进度**）；
   - 中央：**灵动岛核心指标胶囊**（班数 / 建面 / 总投资 / 待处理橙块数，改数时触发弹簧滚动动效）；
   - 右侧：快速查依据（`⌘K`）、提资单、导出报批 Word、左右侧栏折叠。
2. **左侧双栏导航**：
   - **项目文件树**：按 4 类文件夹分组展示已上传原件、版本状态（`最新` / `已替代`）及差异徽章；支持真实拖拽/选择 `.pdf/.docx/.xlsx` 文件上传，上传完成后自动弹出 **「抽取清单与历史差异裁决台」**（逐项选 采纳新值 / 保留原值 / 待甲方确认 → 一键确认并 0.1s 重算全篇）；
   - **章节目录**：发改 304 号文 10 章大纲，实时展示每章 🟠 待处理计数与成稿状态。
3. **中央 4 主视图**：
   - **① 报告正文（类 Word A4 富媒体工作台）**：
     - 3 步引导 **NBA（Next-Best-Action）胶囊**（自动指向当前最优先待处理项，清零后变绿提示可报批）；
     - 可折叠「⊞ 参数对照条」+ 可切换「格式工具栏」+「按依据聚焦」规范/政策透镜栏 + 极简二态筛选（全部 / 🟠待处理 / 🔵已成稿）；
     - 4 种块内富媒体组件：**`SlotChip`**（点击弹出就地微编辑气泡，改完 0.1s 全篇刷新）、**`BlankBlock`**（橙色留白卡，支持直接补录参数或上传补充资料解锁扩写）、**`CitationPill`**（点击在右侧展开条文原文/说明/表格）、**`PatchSuggestion`**（AI 修改/补强均以红绿修订建议卡呈现，逐条点接受/忽略）；
     - 选中文本弹出悬浮气泡（加粗 / 锁定 / 问副驾 / 精简 / 展开），正文编辑实时持久化并自动加 `🔒 人工已锁定`。
   - **② 项目参数表**：按工程/规模/经济分组的电子表格视图，支持就地编辑、单元格 🔒 锁定、悬停/点击查看原件出处与公式、一键重算与敏感性分析预览。
   - **③ 规范与政策（三源合一）**：按 技术标准 / 政策文件 / 地方导则 / 已上传红头文件 / Web 检索 筛选；支持搜索框实时 FTS5 查条款、上传本地红头文件（PDF/DOCX）、一键触发 **Tavily 实时政策检索**并勾选「采纳进本项目」。
   - **④ 生成进度**：Wave 1（基础方案）→ Wave 2（测算评估）→ Wave 3（总纲收口）实时看板，支持一键启动全篇波次生成或单章重跑，实时展示模型路由（Flash / Reasoner）、V1–V10 门禁灯与自愈轮次。
4. **右侧 4-Tab 智能抽屉**：
   - **AI 副驾**：流式/多轮对话（直连 DeepSeek，自动带入当前章与选中块上下文）+ 13 条 `/` 命令面板；
   - **依据原文**：查看被点击条款的完整正文、条文说明、关联表格、生效状态与 PDF 页码；
   - **统一审校台**：① V1–V10 确定性硬伤扫描与一键自动修复；② 可沉淀复用的专家审校清单（输入自然语言追加审校问题 → AI 扫描全篇生成补强建议卡 → 点 `★ 存为团队常驻项` 持久化）；③ 跨专业接口条件单待复核与一键签认；
   - **双核复核**：一键触发 `deepseek-reasoner` 独立盲审（不带写作上下文），逐条展示合规判定与补强插入按钮。
5. **13 条 `/` 快捷命令全实装**（编辑器与副驾通用）：
   `/查依据`、`/核现行`、`/查出处`、`/插参数`、`/比差异`、`/重算`、`/留白`、`/精简`、`/展开`、`/锁定`、`/审校`、`/提资单`、`/接口单`。

---

## 6. REST API 契约清单（`/apps/1212zz-writing/api/*`）

| 模块 | 接口 | 说明 |
| :--- | :--- | :--- |
| **系统与项目** | `GET /api/health`、`GET /api/projects`、`POST /api/projects`、`POST /api/projects/:id/clone-demo`、`POST /api/projects/:id/import-mock-materials` | 健康检查、多项目列表/新建、一键载入亮马J示范或导入真实模拟提资包 |
| **文件与差异裁决** | `GET /api/projects/:id/files`、`POST /api/projects/:id/files/upload`、`GET /api/projects/:id/files/:fid/diffs`、`POST /api/projects/:id/files/:fid/apply-diffs` | 多格式真实上传、DeepSeek 槽位抽取与 Diff 生成、人工裁决落库并触发重算 |
| **参数与计算** | `GET /api/projects/:id/slots`、`PATCH /api/projects/:id/slots/:key`、`POST /api/projects/:id/recalc`、`POST /api/projects/:id/slots/freeze-all` | 参数查询、就地编辑/加锁、`calc.py` 0.1s 重算 + 联动影响分析 + 敏感性 |
| **章节与块编辑** | `GET /api/projects/:id/chapters`、`GET /api/projects/:id/chapters/:cid`、`PATCH /api/projects/:id/blocks/:bid`、`POST /api/projects/:id/blocks/:bid/lock`、`POST /api/projects/:id/blocks/:bid/suggestion/accept\|dismiss` | 块级富媒体读写、人工锁定、红绿修订建议态接受/忽略、精简/展开切换 |
| **三源依据库** | `GET /api/projects/:id/refs`、`POST /api/projects/:id/refs/upload`、`POST /api/projects/:id/refs/web-search`、`POST /api/projects/:id/refs/:rid/adopt` | FTS5 混合检索、上传红头文件、Tavily 实时政策检索与采纳 |
| **审校与接口单** | `POST /api/projects/:id/audit/lint`、`POST /api/projects/:id/audit/lint/fix-all`、`GET\|POST /api/projects/:id/audit/rubrics`、`POST /api/projects/:id/audit/rubrics/:rid/pin`、`POST /api/projects/:id/audit/blind-review`、`GET\|POST /api/projects/:id/interfaces/:iid/sign` | V1–V10 机检与自动修复、自定义审校清单查询与团队常驻沉淀、Reasoner 独立盲审、跨专业接口单签认 |
| **AI 写稿与副驾** | `POST /api/projects/:id/ai/chat`、`POST /api/projects/:id/ai/slash`、`POST /api/projects/:id/ai/write-chapter`、`POST /api/projects/:id/ai/waves/start`、`GET /api/projects/:id/ai/waves/status` | AI 副驾、13 条 `/` 命令、单章生成/留白扩写、Wave 1→2→3 后台异步波次调度 |
| **交付导出** | `GET /api/projects/:id/export/docx`、`GET /api/projects/:id/export/data-request`、`GET /api/projects/:id/export/review-brief` | 真实报批 `.docx`、客户《补充提资单》、风险分级审校简报下载 |

---

## 7. 目标模式（`/goal`）一次性实施与验收路线

审批本设计后，`/goal` 将严格按以下 **6 个有序阶段** 自主执行直至全部验收项 100% 通过：

| 阶段 | 工作内容 | 交付与验证门禁 |
| :--- | :--- | :--- |
| **Phase 1** | **代码骨架 + `1212zz` 专家瘦身 + 行业包** | 在本地 `./` 建立 `plugin/`（WorkDSH 插件壳）、`backend/`（Python 引擎）、`frontend/`（Modular JS/CSS/HTML）；同步修复 8888 `1212zz-writing-team` / `1212zz-extract` 并创建 `/data/dsh/1212zz/packs/edu-school/` |
| **Phase 2** | **单一真相源 DB + 确定性引擎** | 实现 `db.py`、`doc_parser.py`、`calc.py`、`verify.py`（V1–V10）、`ref_engine.py`（FTS5 + 上传 + Tavily）、`exporter.py`（真实 `.docx`），本地单元测试全绿 |
| **Phase 3** | **混合直连 AI 编排引擎** | 实现 `ai_engine.py`（读取 `.credentials.yaml` DeepSeek Key + Flash/Reasoner 路由 + 加载 `1212zz` 专家提示词 + 上下文装配器 ≤28K + Wave 1→2→3 调度 + 13 条 `/` 命令后端处理 + 独立盲审） |
| **Phase 4** | **1:1 磨砂玻璃富媒体工作台前端** | 完整实现 4 主视图、左侧文件树与差异裁决台、右侧 4-Tab 抽屉、悬浮气泡、13 条 `/` 命令面板、动态 `SlotChip`/`BlankBlock`/`CitationPill`/`PatchSuggestion`、实时连接全部真实 API |
| **Phase 5** | **部署注册到 8888 线上 WorkDSH** | 上传至 `/srv/1212zz-writing/`，安装插件至 `profiles/preview/node_modules/workdsh-plugin-1212zz-writing/`，注册进 `profiles/preview/package.json`（先备份、验证 0 活跃会话后重启 `kenlin-dsh`），确认健康与 `/apps/1212zz-writing/` HTTP 200 |
| **Phase 6** | **端到端全链路验收（AT-1 ~ AT-10）** | 逐项实测并留存证据，不达标不收尾 |

### 端到端硬验收标准（AT-1 ~ AT-10）

- **AT-1 插件注册与零回归**：8888 容器 `healthy`，原有 18 个工作台插件摘要、`.credentials.yaml` 摘要与 19 个 MCP 连接器 `ready` 状态 100% 零回归；侧边栏出现 `1212zz-可研智写工作台`。
- **AT-2 真实文件上传与差异裁决**：向新项目上传真实 `.docx`/`.xlsx` 提资文件（来自 `/srv/zhongzi-1208/mock_materials/`），后端完成真实解析 + DeepSeek 槽位抽取并生成 `file_intake_diffs`，人工确认后写入 `project_slots` 并 0.1s 重算总投资与生均面积。
- **AT-3 参数芯片全篇联动与人工锁保护**：修改 `class_count` 或 `above_ground_area` 后，顶部灵动岛、参数表与正文中全部 `SlotChip` 实时刷新；已加 🔒 的人工段不被覆盖，仅浮现红绿修订建议卡。
- **AT-4 V1–V10 硬伤拦截与一键修复**：在测试段落中埋入学校违禁脏词（“病房”）、`XXXX` 占位符与废止旧标 `GBJ50015-2003`，机检 100% 检出并支持一键修复。
- **AT-5 真实 DeepSeek Flash 单章/波次写稿**：调用真实 `deepseek-chat` 按 `1212zz-writing-team` 约束生成章节，经 V1–V10 门禁校验通过后落地正文块，缺资料槽位诚实落为 🟠 留白卡。
- **AT-6 真实 DeepSeek Reasoner 独立盲审与审校清单沉淀**：触发独立盲审（不带写作对话历史）返回真实复核结论；追加自定义审校问题并点击 `★ 存为团队常驻项`，新建项目后自动继承该条常驻清单。
- **AT-7 三源合一规范政策检索**：本地 FTS5 命中现行国标；上传 1 份模拟政策文件立即检索命中；触发 Tavily Web 实时检索返回带真实官方 URL 的政策并可一键采纳。
- **AT-8 13 条 `/` 快捷命令与跨专业接口单**：验证全部 `/` 命令均可触发对应真实后端或 UI 动作；变更暖通负荷触发电气专业接口单提醒并可签认闭环。
- **AT-9 报批 Word 与提资单真文件导出**：导出 `.docx` 报批稿与《补充提资单》，使用 `python-docx` 回读验证文件可正常打开、包含最新重算数值、0 裸 `XXXX` 占位符。
- **AT-10 真实浏览器 UI 实测**：在浏览器中打开 `http://<YOUR_WORKDSH_HOST>:8888` 登录后切入 `1212zz-可研智写工作台`，验证 4 大主视图、差异裁决弹窗、参数芯片微编辑、统一审校台与 AI 副驾无控制台报错、无布局错位。
