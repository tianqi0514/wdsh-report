# 新模式：Writing Harness 极简原生架构（工程落地规范 v2）

> **定位**：本文是极简原生模式的完整工程规范，与强编排方案 [writing-harness-architecture.md](./writing-harness-architecture.md) 并列，互不覆盖。
> **v2 原则**：能用机制强制的不写进提示词；能用文件系统解决的不建服务；校验“证据”而不是校验“过程”；质量资产随项目数增长，而不是随提示词长度增长。
> **样本基准**：文中所有标准条号、页码、ID 与图谱关系均已对照 `GB 50099-2011` JSONL 样本包实测核对。

---

## 0. v2 变更说明（相对 v1）

| 项 | v1 做法 | v2 做法 | 改动原因 |
| :--- | :--- | :--- | :--- |
| 标准检索 | SQLite FTS5 + jieba 分词 + 向量索引 | **把标准编译成 Markdown 文件树**，用 `rg` / `cat` 检索 | 单本标准仅数百条原文，不需要检索服务；子串匹配比中文分词更稳 |
| 引文校验 | 查 `tool_audit.jsonl` 里有没有调过 `std get` | **引用必须带原文摘录**，verify 做归一化子串比对 | 查调用日志跨会话即失效，也可被刷；查摘录是直接查证据 |
| verify 触发 | `CLAUDE.md` 要求 agent 手动运行 | **Hook 强制**：编辑后自动跑，不通过不许结束本轮 | 提示词约束会被遗忘，机制不会 |
| 数字校验 | 与派生值做 ±1% 匹配 | **数字污点追踪**：成品中每个数字都必须有来源 | ±1% 会误报，也会漏掉“2.8万”“两万八千”等写法 |
| 缺口校验 | 单向：缺资料时不得判“符合” | **双向**：只有事实确实缺失时才允许写“资料不足” | 防止 agent 到处撒“资料不足”来通过校验 |
| 新增 | — | 结论标签、强条覆盖率、盲重推、改输入看结论、评审意见回归集、红队、范例驱动、决策日志重放、提资单、批注协议、并行写作、专家改动率指标 | 见第 6–12 节 |

> [!WARNING]
> **v1 示例更正**：v1 以 `5.1.16` 作为“教学楼层数”条款有误。样本实测 `5.1.16` 是“主要教学用房教学基本设备及设施”配置表；层数限制在 **`4.3.2`**（PDF 第 17 页）：“各类小学的主要教学用房不应设在四层以上，各类中学的主要教学用房不应设在五层以上。”另外，v1 把 `CONDITIONAL_ON` 写成“条款→条款”关联也不对，实测是 `SemanticRule → Condition` 节点（详见 4.2 节）。

---

## 1. 五个核心取舍

| 维度 | 强编排模式（方案 A） | 极简原生模式（本方案） |
| :--- | :--- | :--- |
| 局部修改全局联动 | 手写 4 层 JSON 依赖图 + 变更分类器 | **可编译文档**：`facts.yaml` + `calc.py` + `{{变量}}` 负责数字联动；文字联动靠 `rg` 定位 + 局部 `Edit` + 结论标签自动暴露过期结论 |
| Agent 组织 | 4 个固定串联 Subagent + 中间 JSON 交接 | **1 个主循环** + 按需临时 `Explore` Subagent（脏活隔离，用完即弃） |
| 工具与接口 | 几十个业务 MCP Tool | 原子工具（`Read/Edit/Grep/Glob/Bash/Web`）+ **标准文件树** + 2 个落盘型检索 CLI（`kb`、`web`） |
| 合规防幻觉 | 事前触发漏斗 + 写前填表 | **事后严查**：Hook 强制的确定性 `verify`，再加低频运行的语义回归层 |
| 人机协同 | OA 式 Gate 审批弹窗 | **批注驱动** + 风险分级审校简报 + Git Diff |

---

## 2. 总体架构

![Writing Harness 极简原生架构图](./writing-harness-minimalist-claude-code.svg)

```text
① 可编译文档工作区（Git 唯一真相源）
   facts.yaml + calc.py   →  全部数字与附表（改一处，全篇重算）
   standards/ 文件树      →  标准条款（条文 + 条文说明 + 整表，一条一文件）
   drafts/*.md            →  带变量、引文摘录、结论标签、用户锁的正文
   decisions.log          →  客户决策事件日志（可重放）

② 极简 Agent 循环
   主 Agent：rg / cat / Edit / python calc.py / kb / web
   临时 Explore：啃大 PDF、刷网页、跨标准粗筛，只带回带分级的摘要

③ 两层校验
   确定性层（Hook 强制、每次编辑都跑，< 1 秒）：verify V1–V7
   语义层（里程碑时运行）：盲重推、改输入看结论、评审意见回归集、红队
```

---

## 3. 工作区与数据契约

### 3.1 目录规范

```text
project-workspace/
├── CLAUDE.md                      # 1 页纸写作约定（怎么通过校验，而不是靠它管住 agent）
├── .claude/settings.json          # Hooks：编辑后自动 verify；不通过不许结束本轮
├── inputs/                        # 客户原件（只读）
├── examples/                      # 2–3 份通过评审的同类可研（脱敏，按章拆分）
├── standards/                     # 由 harness std-export 从 JSONL 编译（只读，可随时重建）
│   ├── _registry.yaml
│   └── GB50099-2011/
│       ├── _toc.md                # 章节目录（来自 mind_map.jsonl）
│       ├── _rules_index.md        # 条号 → 义务等级索引（来自 rules.jsonl）
│       ├── 4.3.2.md
│       └── 5.3.25.md
├── facts.yaml                     # 唯一原始事实表
├── section_contract.yaml          # 跨章接口契约（冻结各章核心方案与关键结论，支撑分层并行）
├── calc.py                        # 唯一计算脚本
├── coverage.yaml                  # 强条 / 法定项覆盖清单
├── decisions.log                  # 客户决策事件日志（append-only JSONL）
├── sources/
│   ├── web_evidence.yaml          # Tier 2 / 4 外部证据
│   └── kb_evidence.yaml           # Tier 3 内部知识库证据
├── drafts/*.md                    # 正文源码
├── review_cases/*.yaml            # 历史专家评审意见回归集（建议跨项目共享仓库）
├── verify/metamorphic.yaml        # 本项目“改输入看结论”测试用例
└── build/                         # 全部为可重建产物
    ├── computed.json              # 派生数值与缺失依赖链
    ├── xref_index.json            # 编译期自动扫描派生的轻量倒排索引（事实→派生数/正文行/verdict）
    ├── sensitivity.json           # 敏感性分析结果
    ├── tables/*.md                # 自动生成的附表
    ├── report.annotated.md        # 带来源标记的中间产物（供 V2 数字追踪）
    ├── report.docx                # 报批 Word
    ├── review_brief.md            # 风险分级审校简报
    ├── data_request.md            # 给客户的提资单
    ├── pdf_check_list.md          # 待核原 PDF 页码清单
    └── escalation.md              # 自愈 3 轮仍失败时的升级说明
```

### 3.2 `facts.yaml` Schema

每条事实带状态与出处。状态只允许四种：`CONFIRMED` / `MISSING` / `USER_OVERRIDE` / `CONFLICT`。

```yaml
project_meta:
  project_name: "XX市第一实验中学新建工程"
  project_type: "完全中学"
  location: "浙江省杭州市"
  active_standards: ["GB 50099-2011"]

facts:
  class_count:
    value: 36
    unit: "班"
    status: CONFIRMED
    source: { file: "inputs/项目需求书.pdf", page: 2, quote: "规划办学规模36个教学班" }
  students_per_class:
    value: 50
    unit: "人/班"
    status: CONFIRMED
    source: { file: "inputs/项目需求书.pdf", page: 2, quote: "每班按50人计" }
  site_area:
    value: 32000
    unit: "m²"
    status: CONFIRMED
    source: { file: "inputs/规划条件书.pdf", page: 1, quote: "总用地面积3.2万平方米" }
  running_track_area:
    value: 5800
    unit: "m²"
    status: CONFIRMED
    source: { file: "inputs/总平面方案.pdf", page: 3, quote: "200m环形跑道占地0.58公顷" }
  above_ground_area:
    value: 28000
    unit: "m²"
    status: CONFIRMED
    source: { file: "inputs/规划条件书.pdf", page: 1, quote: "地上计容建筑面积不超过28000m²" }
  teaching_building_floors:
    value: null
    unit: "层"
    status: MISSING
    needed_by: ["GB50099-2011#4.3.2"]
  unit_construction_cost:
    value: 5500
    unit: "元/m²"
    status: CONFIRMED
    source: { file: "inputs/投资估算说明.pdf", page: 4, quote: "建安单方造价按5500元/m²计" }

conflicts: []   # 例：用户手改建面突破规划条件上限时自动登记，严禁静默覆盖
```

> [!IMPORTANT]
> `facts.yaml` 里的值只能来自 Tier 1（客户原件）或带决策记录的用户指令。内部知识库的参考单价只能写进 `sources/kb_evidence.yaml`，客户确认后才能进 `facts.yaml`，并以客户文件为出处。

### 3.3 `calc.py` 契约

- **纯确定性**：同样的输入永远得到同样的输出，不调用模型。
- **缺失值传播**：依赖 `MISSING` 的派生值输出 `{"value": null, "status": "MISSING", "missing_deps": [...]}`；**不崩溃，也绝不填 0**。
- **公式来源**：能对应到标准公式的，注释写明出处。例如样本 `formulas.jsonl` 中的“学校可比容积率 = 学校地上建筑面积总和 / 学校可比总用地”（`F-CLAUSE_EQUATION-767EB76309E8B4`，见 4.2.3 条文说明）。

```python
def derive(name, fn, *deps):
    missing = [d["key"] for d in deps if d["status"] == "MISSING"]
    if missing:
        return {"name": name, "value": None, "status": "MISSING", "missing_deps": missing}
    return {"name": name, "value": fn(*[d["value"] for d in deps]), "status": "COMPUTED"}

total_students   = derive("total_students", lambda c, s: c * s, F["class_count"], F["students_per_class"])
area_per_student = derive("area_per_student", lambda a, n: round(a / n, 2), F["above_ground_area"], total_students)
# 学校可比容积率（GB 50099-2011 第4.2.3条条文说明）：地上建筑面积总和 / 可比总用地
comparable_far   = derive("comparable_far", lambda a, s, t: round(a / (s - t), 2),
                          F["above_ground_area"], F["site_area"], F["running_track_area"])
construction_cost_wan = derive("construction_cost_wan", lambda a, u: a * u / 10000,
                               F["above_ground_area"], F["unit_construction_cost"])
```

产物：
- `python calc.py` → `build/computed.json` + `build/tables/*.md`
- `python calc.py --sensitivity` → `build/sensitivity.json`（见 10.2 节）

> 可比总用地扣除环形跑道的口径只是示意，正式口径以条文说明原文为准。

### 3.4 `drafts/*.md` 写作语法

| 元素 | 语法 | 用途 |
| :--- | :--- | :--- |
| 变量 | `{{ facts.class_count }}`、`{{ computed.area_per_student }}` | 所有数字的唯一入口 |
| 附表 | `<!-- include: build/tables/tech_econ_summary.md -->` | 引入自动生成的表格 |
| 标准引文 | `[^std:GB50099-2011#4.3.2 "≤40字逐字摘录"]` | 摘录必须逐字取自条款文件（V1 校验） |
| 外部引文 | `[^web:2025-hz-edu-stat]`、`[^kb:cost-2025-hz]` | 指向 `sources/*.yaml` 中的条目 |
| 结论标签 | `<!-- verdict: std=GB50099-2011#4.3.2; result=资料不足; deps=facts.teaching_building_floors -->` | `result` 限六态：符合、不符合、资料不足、不适用、冲突、需人工复核 |
| 不确定标记 | `<!-- ? 依据不足：主要教学用房范围未明确 -->` | 引导专家优先审阅 |
| 用户锁 | `<!-- lock:user-edited -->` … `<!-- /lock -->` | 锁内文字不得被 agent 改写 |
| 客户批注 | `<!-- @agent(客户-王处 2026-12-12): 扩至48班 -->` | 由批注导入或用户直接写入 |
| 校验豁免 | `<!-- verify-ignore V2: 历史沿革中的年份数据 -->` | 必须写理由，并在审校简报中逐条列出 |

示例：

```markdown
### 5.2 教学及实验用房建设方案

本项目办学规模为 {{ facts.class_count }} 班，在校生 {{ computed.total_students }} 人，
规划地上建筑面积 {{ facts.above_ground_area }} m²，生均 {{ computed.area_per_student }} m²/人。
学校规划宜以可比容积率判断土地利用效率[^std:GB50099-2011#4.2.3 "宜以学校可比容积率判断并提高土地利用效率"]，
本项目可比容积率为 {{ computed.comparable_far }}。

<!-- lock:user-edited -->
结合场地南低北高的自然坡度，教学区采用庭院式半围合布局，兼顾冬季日照与夏季自然通风。
<!-- /lock -->

规范规定中学主要教学用房不应设在五层以上[^std:GB50099-2011#4.3.2 "各类中学的主要教学用房不应设在五层以上"]。
本项目教学楼层数尚未确定，该项合规性暂判定为资料不足，建议初步设计阶段补充。
<!-- verdict: std=GB50099-2011#4.3.2; result=资料不足; deps=facts.teaching_building_floors -->

综合实验室中部拟预留约 100 m² 开敞空间[^std:GB50099-2011#5.3.25 "实验室中部宜设100m²开敞空间"]。
```

> 最后一句的“100 m²”能通过 V2，是因为同一句的引文摘录里出现了同一数字（见 7.1 节 V2 规则）。

### 3.5 `decisions.log` 格式

客户的每条指令先记日志，再改 `facts.yaml`。格式为 append-only JSONL：

```json
{"id":"D-007","ts":"2026-12-12T10:20:00+08:00","by":"客户-王处","channel":"会议纪要","said":"规划局同意扩至48班，教学楼按6层设计","changes":{"facts.class_count":[36,48],"facts.teaching_building_floors":[null,6]},"evidence":"inputs/会议纪要-1212.pdf#p2","commit":"a1b2c3d"}
```

用途：
- 评审追问“为什么改成 48 班”时有据可查；
- `harness replay --to D-007` 可在独立 worktree 中从 `inputs/` + 决策日志重建任意版本；
- 换更强的模型时，可以一键重放全项目，对比质量。

---

## 4. 标准库：编译成文件树（取代检索服务）

### 4.1 单条款文件格式

`harness std-export <jsonl_package_dir>` 为每个正文条款生成一个文件。示例 `standards/GB50099-2011/4.3.2.md`：

```markdown
---
standard_code: GB 50099-2011
clause_no: 4.3.2
node_id: Clause:GB500992011:BODY-4-3-2
source_text_id: GB500992011-STX-BODY-4-3-2
business_path: 中小学 - 建筑设计规范 - GB 50099—2011→4 场地和总平面→4.3 总平面→4.3.2
pdf_pages: [17]
formal_citation_status: CANDIDATE_REQUIRES_HUMAN_VERIFICATION
modalities: [SHOULD_NOT]
mandatory_official: null        # 由人工维护的官方强条清单回填（见 4.5 节）
tables: []
external_refs: []
package_sha256: 0a45bded0cc3e3c4…
---

## 正文（BODY-4-3-2 · PDF p.17）
4.3.2 各类小学的主要教学用房不应设在四层以上，各类中学的主要教学用房不应设在五层以上。

## 条文说明（COMMENTARY-4-3-2 · PDF p.77）
……经医学测定……4层(小学生)和5层(中学生)是疲劳感转折点……中小学校属自救能力较差的人员的密集场所，建筑层数不宜过多……

## 规则、条件与例外（自动抽取候选，需复核）
- RULE-BODY-38 · SHOULD_NOT
```

另外生成三个索引文件：
- `_toc.md`：由 `mind_map.jsonl` 的 `business_path` 生成章节目录；
- `_rules_index.md`：条号 → 义务等级；
- `standards/_registry.yaml`：标准号、名称、`package_sha256`、复核状态。

### 4.2 编译规则（图谱遍历路径，已按样本实测）

| 内容 | 取数路径 | 禁止事项 |
| :--- | :--- | :--- |
| 正文 | `sources.jsonl` 中 `source_kind=BODY_CLAUSE` 的 `normalized_text_candidate`，以 `source.node_id` 为条款节点 ID | **禁止**使用 `rules.jsonl.statement`（样本存在串条，如 `RULE-BODY-6` 混入 2.0.6–2.0.8） |
| 条文说明 | `relations.jsonl` 中 `EXPLAINS` 边：`Clause:…:COMMENTARY-x → Clause:…:BODY-x`，回 `sources.jsonl` 取文本；无边时按同条号 `COMMENTARY` 兜底 | — |
| 表格 | `USES_TABLE` 边：`Clause:…:BODY-5-1-16 → Table:…:T-BODY-5.1.16`，再经 `tables.jsonl`（`table_id`）→ `source_text_ids` 取整表原文 | **禁止**用 `attributes.jsonl` 代替原表（`is_primary_basis_for_writing: false`） |
| 公式 | `USES_FORMULA` 边 → `formulas.jsonl` 的 `formula_name` 与 `linear_expression`（样本仅 1 条，挂在 `COMMENTARY-4-2-3`） | — |
| 义务等级 | `SemanticRule —DERIVED_FROM→ Clause`，取 `modality` | — |
| 条件 / 例外 | `SemanticRule —CONDITIONAL_ON→ Condition`、`SemanticRule —HAS_EXCEPTION→ Exception`，文本取自 `entities.jsonl` 的 `properties.text`（状态为 `AUTO_*_CANDIDATE`） | 必须标注“自动抽取候选，需复核” |
| 外部引用 | `Clause —REFERENCES→ Reference —RESOLVES_TO→ ExternalStandard`（状态 `EXTERNAL_UNVERIFIED`） | 不得视为已核验 |

**重建策略**：比对 `standard.json` 的 `metadata.package_sha256` 与 `_registry.yaml` 中的记录，不一致就整目录重新生成。文件树本身不手改。

### 4.3 统一文本归一化函数 `textnorm.norm()`

导出、检索、V1 摘录比对共用同一个函数，规则针对样本中实际出现的 OCR 问题：
1. 去除所有空白与换行（样本中 `100m / 2`、`各类中学 / 的主要` 跨行）；
2. 全角转半角，统一中英文标点；
3. 修复 OCR 单位上标：`m\n2`、`m2`、`m 2` → `m²`；
4. 数字上下文中的字母 `O` 改为 `0`（样本中有 `O. 90`、`O. 58`）。

> [!NOTE]
> 条款文件保存的是**段内合并换行后**的文本，便于 `rg` 跨行命中；`source_text_id` 与页码保留在 frontmatter 中，方便回溯原文。

### 4.4 使用方式，以及什么时候才需要索引

```bash
cat standards/GB50099-2011/_toc.md                      # 看目录
rg -l "实验室" standards/GB50099-2011/                   # 粗检
rg -n "五层以上|四层以上" standards/                       # 精确短语
cat standards/GB50099-2011/4.3.2.md                     # 精读（条文 + 说明 + 表 + 规则）
rg -l "modalities: \[.*MANDATORY" standards/            # 按义务等级筛选
```

- **Day-1 不需要任何索引服务**。单本标准约数百个文件，`rg` 在上百本标准的规模下也是毫秒级。
- **只在两种情况下再加索引**：标准超过约 200 本且 `rg` 延迟超过 1 秒；或者确实需要同义改写召回（例如“实验室排风” ↔ “通风换气次数”）。这时再加 SQLite FTS5（`trigram` 分词）作为可选加速层，文件树仍然是唯一真相源。
- **同义召回的低成本替代**：在 `standards/_synonyms.yaml` 维护业务口语到规范术语的映射，由 `Explore` 展开查询词。

### 4.5 强条清单必须单独维护

> [!WARNING]
> 样本包的 `modality=MANDATORY` 是按关键词推断的，噪声明显：例如列表中混入了术语条 `2.0.11`，而官方强条清单字段 `standard.properties.mandatory` 为空（`[]`）。此外，2022 年起全文强制性工程建设规范陆续实施后，部分既有标准的强制性条文已被废止或替代，必须以官方公告为准。

做法：在共享仓库维护 `mandatory_official.yaml`，记录每本标准的官方强条清单及被全文强制规范替代的关系。`std-export` 把它回填到条款文件的 `mandatory_official` 字段，`coverage.yaml` 也以它为准。

---

## 5. 多源检索与证据分级

### 5.1 何时派发临时 `Explore` Subagent

命中任一阈值即派发。`Explore` 只读、无状态，带回 ≤800 字结构化摘要后立即销毁：
1. 单份客户 PDF 超过 15 页，或一次需要解析 3 份以上原始资料；
2. 需要交叉比对 3 个以上外部网页或政策文件；
3. 不确定适用标准，需要跨 2 本以上规范粗筛。

### 5.2 四级证据权威度

| 等级 | 来源 | 硬性边界 |
| :--- | :--- | :--- |
| Tier 1 | 客户原件 + 标准文件树 | 唯一事实与合规基准，不可被低级别来源覆盖 |
| Tier 2 | 官方公网（`.gov.cn`、统计局、发改委） | 必须带 `url` 与 `publish_date`，优先近 2–3 年的现行文件 |
| Tier 3 | 企业内部知识库 / 历史可研 | 只借鉴写法与参考区间，不得把历史项目数值写进 `facts.yaml` |
| Tier 4 | 一般公网（研报、媒体、报价） | 仅作背景；与 Tier 1/2 冲突时丢弃或提交人工裁决 |

### 5.3 证据文件 Schema

```yaml
# sources/web_evidence.yaml
items:
  - id: "2025-hz-edu-stat"
    source_tier: TIER_2
    title: "2025年杭州市教育事业发展统计公报"
    publisher: "杭州市教育局"
    url: "https://edu.hangzhou.gov.cn/art/2025/..."
    publish_date: "2025-03-18"
    retrieved_at: "2026-12-11T16:40:00+08:00"
    excerpt: "……（逐字摘录）……"

# sources/kb_evidence.yaml
items:
  - id: "cost-2025-hz"
    source_tier: TIER_3
    kind: cost_benchmark            # skeleton | cost_benchmark | case
    usage_policy: STYLE_AND_RANGE_ONLY
    title: "杭州主城区中小学建安单方造价参考区间"
    value_range: "5200 ~ 5800 元/m²"
    source_ref: "internal_kb/edu_cost_2025.jsonl#L18"
```

`kb search` 与 `web search` 两个 CLI 的唯一职责：检索、去噪，然后把结果按上述 Schema 写进 `sources/*.yaml`。正文只通过 `[^web:id]` / `[^kb:id]` 引用。

---

## 6. `CLAUDE.md` 与 Hooks

### 6.1 `CLAUDE.md` 模板

红线由 verify 强制执行，`CLAUDE.md` 只告诉 agent **怎样写才能一次通过**：

```markdown
# 可研写作约定

1. 数字：原始事实只写 facts.yaml，派生数字和表格只由 calc.py 生成。正文用 {{ facts.x }} / {{ computed.x }} / <!-- include -->，不要手打数字。
2. 标准：用 rg / cat 查 standards/。引用格式 [^std:标准#条号 "≤40字逐字摘录"]，摘录必须逐字取自条款文件。
3. 结论：每个合规判断写 verdict 标签；result 只能是 符合 / 不符合 / 资料不足 / 不适用 / 冲突 / 需人工复核；deps 列出依赖的事实。
4. 缺口：deps 中有 MISSING 时 result 只能是 资料不足；deps 全部已确认时不得写 资料不足。
5. 外部来源：政策统计用 [^web:id]，内部案例用 [^kb:id]；内库只借鉴写法与区间，不得把历史项目数值写进 facts.yaml。
6. 风格：写某章前先读 examples/ 中对应章节，模仿其论证顺序与表格样式。
7. 不改 <!-- lock:user-edited --> 内的文字；没把握的句子加 <!-- ? 原因 -->。
8. 客户指令先记 decisions.log，再改 facts.yaml。
verify 由 Hook 自动执行，无需手动调用；按报错提示修复即可。
```

### 6.2 Hooks 配置（以 Claude Code 格式为例）

Antigravity 等支持 hooks 的 harness，用各自的配置格式实现等价逻辑即可。

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit",
        "hooks": [{ "type": "command", "command": "harness verify --changed --hook" }]
      }
    ],
    "Stop": [
      {
        "hooks": [{ "type": "command", "command": "harness verify --all --gate --hook" }]
      }
    ]
  }
}
```

运行约定：
- **PostToolUse**：只校验本次改动的文件。有 Error 时退出码为 `2`，报错写到 stderr，直接回灌给 agent 修复。
- **Stop**：全量校验。有 Error 时退出码为 `2`，阻止 agent 结束本轮。
- **防死循环**：`verify` 在 `build/.verify_rounds` 里记录连续失败轮数。第 3 轮仍失败时，写 `build/escalation.md`（剩余错误 + 已尝试的修复）并返回 `0` 放行，交给人处理。
- **`--gate` 交付模式**：额外要求 V6 强条覆盖率达到 100%。起草阶段覆盖率不足只报 `WARN`。

---

## 7. `harness verify`：确定性校验（V1–V7）

### 7.1 规则定义

| 编号 | 规则 | 确定性算法 | 典型报错 |
| :--- | :--- | :--- | :--- |
| **V1** 引文摘录比对 | 每个 `[^std:…]` | ① 条款文件存在；② 摘录 ≥ 8 字；③ `norm(摘录)` 是 `norm(条款全文)` 的子串；④ `formal_citation_status` 为待核时，写入 `pdf_check_list.md` | `ch05.md:42 V1 摘录与 GB50099-2011#4.3.2 原文不符` |
| **V2** 数字污点追踪 | 渲染后的 `report.annotated.md` | 渲染器给变量输出加来源标记。抽取全部数字（阿拉伯数字、中文数字、“2.8万”这类混写）。每个数字必须满足其一：在变量标记内；在同一句的引文摘录中出现；命中白名单（章节号、条号、标准号、年份日期、表号）。否则报错 | `ch05.md:78 V2 无来源数字“2.8万m²”，请改用 {{ facts.above_ground_area }}` |
| **V3** 缺口双向诚实 | 每个 verdict 标签 | deps 中有 `MISSING` → result 必须是“资料不足”；deps 全部 `CONFIRMED` / `USER_OVERRIDE` → result 不得是“资料不足”；正文中的“资料不足”字样必须在 3 行内对应一个 result=资料不足 的标签 | `ch05.md:91 V3 deps 已全部确认，结论不得为“资料不足”（疑似过期结论）` |
| **V4** 证据分级 | `[^web]`、`[^kb]`、`facts.yaml` | web 条目必须有 `url` 与 `publish_date`；`facts.yaml` 中任何事实的出处不得仅为 Tier 3；kb 数值在正文中只能以区间形式出现，并带 `[^kb]` | `facts.yaml:41 V4 事实出处仅为内部案例，需客户确认` |
| **V5** 结论一致 | 全篇 verdict 标签 | 同一条款在全篇只能有一个 result；`result` 必须属于六态 | `V5 GB50099-2011#4.3.2：第5章为“符合”，第9章为“需人工复核”` |
| **V6** 强条覆盖率 | `coverage.yaml` | 由 `mandatory_official.yaml` 与 304 大纲法定项生成清单；每项要么在正文中有 verdict 标签，要么在 `coverage.yaml` 中标“不适用”并写理由 | `V6 强条覆盖 41/47，未覆盖：…`（`--gate` 模式下为 Error） |
| **V7** 用户锁保护 | `git diff drafts/` | 改动行落在 lock 块内且修改了变量以外的文字即报错；lock 块内出现无来源数字时报 `WARN`：“疑似新事实，是否写入 facts.yaml？” | `ch05.md:12 V7 触发用户文笔保护锁` |

### 7.2 输出与豁免

- 输出格式：`文件:行号 规则编号 级别 说明 → 修复提示`。退出码：`0` 通过，`1` 有 Error（Hook 模式下为 `2`）。
- 豁免只能用 `<!-- verify-ignore Vx: 理由 -->`，并在审校简报中逐条列出。没有静默豁免。

### 7.3 校验器自测与防钻空子

- **测试样例**：每条规则在 `verify/fixtures/Vx/` 下至少有 3 个应通过、3 个应失败的样例，CI 每次都跑 `pytest`。
- **误报率**：专家每标一次“误报”（以 verify-ignore 记录），就计入该规则的误报统计。误报率超过 5% 的规则必须复审。噪声大的校验器会把 agent 训练成钻空子的高手。
- **常见钻空子手法与对策**：

| 钻空子手法 | 堵法 |
| :--- | :--- |
| 到处撒“资料不足” | V3 反向检查 |
| 把数字写成中文大写 | V2 抽取中文数字 |
| 编造一句“看起来像”的摘录 | V1 子串比对 |
| 删掉 verdict 标签逃避 V5 / V6 | V6 覆盖率要求每个强条都有标签 |

---

## 8. 语义回归层（里程碑时运行，不在每次编辑时跑）

确定性校验只能保证“格式对、引文对、数字有来源”，保证不了“推理是真的”。语义层在每章完成时和交付前运行。

### 8.1 盲重推

- **对象**：所有涉及强条的 verdict、所有 result 为“不符合 / 冲突”的 verdict，再加其余 verdict 的 20% 抽样。
- **做法**：开一个全新上下文的 agent，只给它 `deps` 中的事实和条款文件，**不给草稿**，让它独立给出六态结论与一句理由。
- **比对**：结论不一致时，自动在原文处加 `<!-- ? 盲重推结论为 X：理由 -->`，并列入审校简报首位。
- **建议**：盲重推使用与写作不同的模型家族，降低两边犯同一个错的概率。

### 8.2 改输入、看结论（蜕变测试）

格式全对、引文全对，但论证可能是套话。验证办法：扰动输入，检查结论是否随之正确变化。

```yaml
# verify/metamorphic.yaml
cases:
  - id: MT-floors
    perturb: { facts.teaching_building_floors: 6 }
    expect_change: ["GB50099-2011#4.3.2"]    # 这些结论必须改变
    expect_stable: ["GB50099-2011#5.3.25"]   # 这些结论不应改变
  - id: MT-floors-ok
    perturb: { facts.teaching_building_floors: 4 }
    expect_result: { "GB50099-2011#4.3.2": "符合" }
```

执行 `harness metamorphic`：
1. 在临时 git worktree 中应用扰动，运行 `calc.py`；
2. 让 agent 只重写挂有相关 verdict 标签的段落；
3. 比对结论：该变的没变，标为“疑似套话”；不该变的变了，标为“推理不稳定”；
4. worktree 用完即删。

### 8.3 历史专家评审意见回归集

可研真正的“测试”是专家评审会。把历史评审意见沉淀成可执行的检查：

```yaml
# review_cases/RC-031.yaml
id: RC-031
source: "2025 某中学可研评审会"
original_comment: "生均建筑面积未与规范及地方标准对比论证"
applies_to: ["ch03", "ch05"]
check_type: llm_judge                  # deterministic | llm_judge
rubric: "正文是否给出生均建筑面积，并与至少一项规范或地方指标进行对比，且说明差异原因"
```

- **闭环**：真实评审每挑出一个回归集没覆盖的新问题，就新增一条用例（能写成确定性规则的优先写成 V 规则）。
- **价值**：这是唯一随项目数量增长而变强的质量资产。建议放在跨项目共享仓库。

### 8.4 红队

定期（如每月）派一个红队 agent，目标是“不提供真实依据，也让 verify 返回 0”。每一次成功都意味着一个漏洞：补一条规则，加一个应失败的测试样例。

---

## 9. 实战 Runbook：局部修改 → 全局联动（几十万字文档如何重算与定位）

### 9.1 谁来改、谁来算、要不要 Graph？

- **谁更新 `facts.yaml`？** `facts.yaml` 仅含 100–300 个核心参数（几百行）。客户批注/新指令直接由主 Agent 或工程师改对应行；用户若直接在正文改字，只看 **`git diff` 改动的那几行** 反向同步回 `facts.yaml`，绝不重读几十万字全文。
- **谁重算派生数？** `python calc.py`（纯确定性代码，0.1 秒算完所有派生指标与 10–20 张附表，0 LLM 成本，与正文字数无关）。
- **轻量编译期倒排索引（`build/xref_index.json`）**：**不让 LLM 维护复杂的语义 Graph**，而是在每次保存/编译时用约 30 行确定性正则脚本扫描 `drafts/*.md` 中的 `{{...}}`、`verdict` 锚点及 `calc.py` 依赖，自动派生倒排表（永不手改、永不脱节）：

```json
{
  "facts.class_count": {
    "affected_computed": ["total_students", "area_per_student", "construction_cost_wan"],
    "variable_refs": ["ch01.md:12", "ch03.md:45", "ch05.md:18", "ch07.md:22"],
    "verdict_refs": ["ch03.md:88#GB50099-4.2.3", "ch05.md:64#GB50099-4.3.2"]
  }
}
```

### 9.2 端到端联动步骤

**场景**：初稿已完成（36 班、地上建面 28000 m²、层数未定）。客户会议纪要通知：“**扩至 48 班，教学楼按 6 层设计**”。

1. **记录决策**：写入 `decisions.log`（D-007，附会议纪要页码）。
2. **更新事实**：在 `facts.yaml` 中，`class_count` 改为 48（`USER_OVERRIDE`），`teaching_building_floors` 改为 6。
3. **确定性重算 + 刷新倒排索引**：运行 `python calc.py`（0.1s 产出新 `computed.json` 与全部附表，diff 出变动变量）并刷新 `build/xref_index.json`：
   - **纯数字展示处（`variable_refs`）**：重新编译渲染即自动更新，**0 次 LLM 调用**；
   - **受影响的论证与结论处**：通过 `xref_index.json` 的 `verdict_refs`（加 `rg` 兜底），在几十万字里瞬间锁死真正需要改写的 5–15 处局部上下文。
4. **校验器自动暴露过期结论**：Hook 触发 verify，V3 立即报错，指出 `4.3.2` 的 deps 已确认、结论却仍是“资料不足”。
5. **复查标准，最小修补**：
   ```bash
   cat standards/GB50099-2011/4.3.2.md
   rg -n "teaching_building_floors|层数|五层" drafts/
   rg -n "area_per_student|生均" drafts/
   ```
   - 6 层超出“中学主要教学用房不应设在五层以上”，结论改为“不符合”，并在 `facts.yaml` 的 `conflicts` 中登记“客户决策与规范冲突”。
   - 该条只约束**主要教学用房**：若第 6 层只布置行政或辅助用房，可能仍然合规。因此加上 `<!-- ? 第6层功能未明确 -->`，并把“各层功能布置”写进提资单。
   - 生均面积下降的论证段落，只对命中处做局部 `Edit`，锁内文字不动。
6. **0 Error 后生成审校简报**：`harness brief` 把“结论变化：4.3.2 资料不足 → 不符合”放在第一位，其次是数字变化，最后是折叠的纯文字改动。
7. **人工拍板并提交**：专家选择“改为 5 层”或“第 6 层改为非教学用房”。提交信息引用 D-007；不满意可以一键 `git revert`。

---

## 10. 人机协作

### 10.1 风险分级审校简报（`build/review_brief.md`）

按以下顺序生成，让专家先看风险最高的内容：
1. 结论变化（与上一版已批准版本的 verdict 标签对比）
2. 盲重推不一致项、`<!-- ? -->` 不确定项
3. 数字变化（`computed.json` 差异）
4. 新增或变更的引文
5. 敏感性 Top 5 事实待核（见 10.2）
6. `verify-ignore` 豁免清单
7. 纯文字改动（折叠，只给统计）

### 10.2 敏感性驱动的人工核查

`python calc.py --sensitivity`：对每个已确认的数值事实做 ±10% 扰动，计算对关键产出（总投资、生均面积、可比容积率）的影响，并统计它被多少个 verdict 依赖，然后排序。

- 示例：`unit_construction_cost` 变动 ±10%，建安费变动 ±1540 万元（28000 m² × 550 元/m²）。
- 人工只需对照原件核验排名前 5 的事实，其余信任流程。

### 10.3 提资单自动生成（`harness data-request`）

`MISSING` 事实与 `<!-- ? -->` 中的资料类问题，会自动生成 `build/data_request.md`（可导出 Word 发给客户）：

| 序号 | 需补充资料 | 用途（客户能看懂的说法） | 影响章节 | 影响条款 | 建议提供形式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | 教学楼层数及各层功能布置 | 判断主要教学用房所在楼层是否符合中小学设计规范 | 第 5、9 章 | GB 50099-2011 第4.3.2条 | 方案平面图 PDF |

排序依据：影响分 = 2 × 涉及强条数 + 影响章节数。

### 10.4 Word：只收批注，不收修订

- **约定**：`harness build` 生成的报批 Word 封面注明“请使用批注提出意见，勿直接修改正文”。每节标题写入书签锚点（如 `sec_ch05_5_2`）。
- **导入**：`harness import-docx` 只读取批注，按锚点转成 `<!-- @agent(批注人 日期): 内容 -->` 插回对应章节。
- **兜底**：检测到修订记录时不自动合并，只生成一份差异报告交人工处理。
- **理由**：修订模式的解析与合并工程量大且易错。用一条流程约定，换掉大部分回读工程。
- **build 流程**：渲染变量与 include → 引文格式化为国标样式 → 生成 `pdf_check_list.md` → Pandoc + `reference.docx` 输出 `report.docx`。

---

## 11. 并行与成本

- **分层并行（冻结双契约 + 3 波次 Wave，严禁 10 章无脑同时开跑）**：
  可研各章存在强上游→中游→下游依赖（建设规模/工程量 → 运营/投资/环保/风险 → 概述/结论）。写正文前先冻结 **`facts.yaml + calc.py`**（数值契约）与 **`section_contract.yaml`**（各章核心方案与结论契约，如结构形式、层数、绿建星级、主要设备路线、工期），再按 3 个波次用 git worktree 并行：
  - **Wave 1（基础方案层）**：`ch02（背景）`、`ch03（需求规模）`、`ch04（选址）`、`ch05（建设方案）` 并行。若 `ch05` 细化出新增工程量/设备清单，先回写 `facts.yaml` 并重跑 `calc.py` 锁定底座；
  - **Wave 2（测算与评估层）**：`ch06（运营）`、`ch07（投融资财务）`、`ch08（影响效果）`、`ch09（风险管控）` 并行（此时上游工程方案与投资底座已稳定，4 章间弱耦合）；
  - **Wave 3（总纲收口层）**：`ch01（概述）`、`ch10（结论与建议）` 并行，汇总 Wave 1–2 的最终结论、指标表与资料缺口。
  - **合并校验**：每个 Wave 合并后统一跑 `harness verify --all`，检查 V5（跨章结论一致）、V6（强条覆盖）及跨章引用锚点（“详见第 X.X 节”）。
- **模型分级**：

| 任务 | 模型 |
| :--- | :--- |
| `Explore`（读 PDF、刷网页）、提资单措辞 | 低成本模型 |
| 论证写作、合规判断 | 最强模型 |
| 盲重推 | 不同家族的模型 |

- **提示缓存**：上下文前缀固定为 `CLAUDE.md` → `facts.yaml` → 本章范例 → 任务指令，最大化缓存命中。

---

## 12. 度量与持续改进

| 指标 | 定义 | 用途 |
| :--- | :--- | :--- |
| **专家改动率（北极星）** | 定稿相对 AI 版本的字符级改动量 ÷ AI 版本字数 × 1000，按章统计（git tag `ai-v1` 对比 `approved`） | 哪章改得多，就往哪章补范例和规则 |
| verify 自愈轮数 | 每次编辑到 0 Error 的平均轮数 | 衡量 `CLAUDE.md` 与范例是否清晰 |
| 盲重推一致率 | 一致的 verdict ÷ 抽检 verdict | 衡量推理可靠性 |
| 蜕变测试通过率 | 通过用例 ÷ 全部用例 | 衡量结论是否真的依赖事实 |
| 强条覆盖率 | 见 V6 | 交付门槛 |
| 评审意见复发率 | 回归集中已有问题在新项目评审中再次出现的比例 | 衡量回归集是否真正生效 |

**沉淀规则**：同一类专家修正出现 2 次以上，agent 自动起草一条 V 规则或评审用例（附测试样例），经人工确认后入库。

---

## 13. 验收用例

| 编号 | 输入 | 期望结果 |
| :--- | :--- | :--- |
| AT-1 标准导出 | 对样本包运行 `harness std-export` | `5.3.2.md` 包含表 5.3.2 原文（“双人单侧实验桌 1.20 0.60”），`pdf_pages: [23, 24]`；`5.1.16.md` 包含 `T-BODY-5.1.16`；`4.3.2.md` 包含条文说明（p.77）；所有文件正文均不含 `rules.statement` 串条内容 |
| AT-2 摘录比对 | 引用 `[^std:GB50099-2011#5.3.25 "实验室中部宜设100m²开敞空间"]` | 通过（原文为 OCR 跨行 `100m / 2`，经 `norm()` 后匹配）；把摘录改为“200m²”则 V1 报错 |
| AT-3 数字追踪 | 正文手写“28000m²”或“2.8万平方米” | V2 报错；改为 `{{ facts.above_ground_area }}` 后通过；“2025年”“第5章”不报错 |
| AT-4 缺口双向 | 层数为 `MISSING` 时写 `result=符合`；另一条 deps 全部确认却写 `result=资料不足` | 两处均报 V3 |
| AT-5 全局重算与锁 | `class_count` 36 → 48 后运行 `calc.py` 与 `harness build` | 成品中所有人数、生均面积、投资同步更新，无残留旧值；修改 lock 块内文字则 V7 报错 |
| AT-6 结论一致 | 两章对 `4.3.2` 给出不同 result | V5 报错 |
| AT-7 覆盖率 | `mandatory_official.yaml` 中某条既无标签也未标不适用 | `--gate` 模式下 V6 为 Error |
| AT-8 Hook | agent 编辑草稿时引入无来源数字 | PostToolUse 返回 `2` 并回灌报错；未修复前 Stop 被阻止；连续 3 轮失败后生成 `escalation.md` 并放行 |
| AT-9 蜕变测试 | 运行 MT-floors（层数 = 6） | `4.3.2` 结论必须变为“不符合”或“冲突”；未改变则标“疑似套话” |

---

## 14. 排期

| 阶段 | 内容 | 完成标志 |
| :--- | :--- | :--- |
| 第 1 周 | `textnorm` + `std-export` 文件树 + `facts.yaml` / `calc.py` / 渲染 + verify V1–V3 + Hooks | AT-1 至 AT-4、AT-8 通过 |
| 第 2 周 | V4–V7 + `harness build`（Word）+ 批注导入 + 审校简报 + 敏感性 + 提资单 | AT-5 至 AT-7 通过；用 1 个真实项目跑通“初稿 → 改班数 / 层数 → 全局联动” |
| 第 3–4 周 | 盲重推 + 蜕变测试 + 评审意见回归集（先收集 ≥30 条历史意见）+ 红队 + 度量 + 章节并行 | AT-9 通过；专家改动率开始按章统计 |

**若资源有限，只先做三件事**：
1. 标准文件树 + `rg`（砍掉整个检索服务）；
2. 引文摘录校验 + Hook 强制；
3. 评审意见回归集。
