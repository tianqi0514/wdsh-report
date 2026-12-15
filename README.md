# 1212zz 可研智写工作台（`wdsh-report`）

对标《国家发展改革委关于印发投资项目可行性研究报告编写大纲及说明的通知》（**发改投资规〔2023〕304号**）的工程可行性研究报告智能编审一体化工作台，面向 **WorkDSH** 插件生态（`workdsh-plugin-1212zz-writing`，当前版本 **v0.9.0**）。

> **核心理念（「外重内轻 · 确定性内核 + 大模型编审」）**：所有工程指标计算、强制条文核查、专业附表闭合、财务模型（FIRR / FNPV / 专项债 DSCR）、高清统计图及版式排版均由确定性 Python 引擎 0 误差完成；大模型专注结构化提资抽取、深度工程论证、双核独立盲审与流式专业问答。

---

## 核心能力（v0.9.0）

- **全量 34-Kit Plate AI 工程富文本编辑器（`frontend/editor-plate/` → 离线自包含 `plate-editor.bundle.{js,css}`）**：
  - 逐段微挂载（单 React 18 Root + `createPortal`）直连真实 DeepSeek 流式 `POST /ai/plate-command`（`⌘J` AI 指令菜单：续写/扩写/润色/精简/合规改写/批注/表格更新）与 `POST /ai/plate-copilot`（GhostText 灰字续写），零 CDN、零外部依赖，自带 `?editor=native` 一键降级开关。
  - 原生支持真 Undo/Redo 历史栈、Word 洁净粘贴、合并/拆分单元格表格（`colspan`/`rowspan` 无损导出为 Word `w:gridSpan`/`w:vMerge`）、修订模式、行内批注、Callout/Toggle/KaTeX 公式，以及 `SlotChip` / `CitePill` / `BlankInline` 三大领域不可拆原子芯片（100% 对齐后端 V1–V10 与全链路溯源）。

- **三行业知识包零泄漏驱动（`packs/`）**：
  - `edu-school`（中小学及高校教育建筑可研）：GB 50099-2011、建标 109-2008、京教建〔2018〕11号、京人防发〔2020〕106号（9% 人防底线）、京发改〔2023〕1309号新能源 30% 补助，内置 **103 条**规范知识库及 **5 套** `STANDARD_JSONL_RUNTIME_V1` 条款图谱包。
  - `hospital`（综合医院及医疗卫生建筑可研）：建标 110-2021、GB 51039-2014、大型医疗设备单列、12 年全投资现金流与二分法 **FIRR / FNPV(5%) / 静态回收期**。
  - `industrial-park`（产业园区及标准厂房基础设施专项债可研）：自然资发〔2023〕72号（≤7% 行政配套红线、容积率与亩均投资强度）、财预〔2020〕94号地方政府专项债本息覆盖倍数 **DSCR ≥ 1.20×** 精确测算。
- **标准条文图谱引擎与两阶段优先剪枝（`backend/standards_graph.py`, `DERIVED_NOT_STORED`）**：
  - `<2ms` 内存加载 `STANDARD_JSONL_RUNTIME_V1` 条款图谱与 `standard_precedence.yaml`，自动展开 `EXPLAINS`（条文说明）、`USES_TABLE`（规范附表）、`USES_FORMULA`（计算公式）、`CONDITIONAL_ON` / `HAS_EXCEPTION`（前提与例外）及地方优先于国标规则（如 `京人防发〔2020〕106号` 优先于 `GB 50038-2005`）。
- **单一真相源与 0.1s 确定性引擎（`backend/calc.py`, `backend/verify.py`）**：
  - 严格 `MISSING` 传播（绝不静默填 0）；参数台账冻结锁（`POST /slots/freeze-all` / `POST /slots/unfreeze-all`，冻结后 `PATCH /slots/:sk` 严拒 `409 SLOT_LOCKED`，批量提资跳过锁定项）与人工定稿段落锁（🔒 V7，`POST /audit/lint/fix-all`、AI 改写、审校补强与盲审修订均严格生成非破坏性红绿 `PatchSuggestion` 建议卡，绝不覆写锁定正文）。
  - **V1–V10 硬伤门禁**（引用溯源、缺料防编造 V3、行业串词 V8、裸占位符 V9、废止旧标自动升级 V10）+ 一键修复 + 纯内存确定性蜕变测试（`MT-01..04` / `MT-H01..H04` / `MT-P01..P04`）+ 专家改动率北极星指标。
  - **5 张 CIECC 报批级专业附表（`T1–T5`）** + **3 幅高清工程/财务统计图（`C1–C3`，SVG + 180-DPI PNG）**。
- **多方案 What-If 沙盘比选与 Sheet 8 Excel（`backend/schemes.py`）**：
  - 纯内存沙盘对比基准方案与多套备选方案（绝不污染单一真相源），0.1s 核算三行业核心 KPI 差值与变动率，一键插入第 5 章比选正文（严格遵守 V7 人工锁保护），并自动为 Excel 底稿追加 **Sheet 8 `08_多方案比选分析`** 活公式对比表。
- **外部 `STANDARD_JSONL_RUNTIME_V1` 标准图谱包热导入（`POST /refs/import-jsonl-pack`）**：
  - 含 zip-slip 路径穿越、符号链接与 20MB 体积安全校验，支持一键导入新规范 `.zip`（内置 `mock-intake-kit/标准图谱包示例-DB11_685-2021海绵城市.zip`），即时刷新内存图谱与全链路溯源（`<20ms` 响应）。
- **扫描件 / 纯图片 PDF 自动识别与 OCR 钩子（`backend/doc_parser.py`）**：
  - 自动检测无文字层扫描件页码（`is_scanned_pdf` / `scanned_pages`），支持本地 Tesseract / 回调 OCR 恢复并在缺 OCR 引擎时给出清晰提示，绝不静默失败。
- **四类全链路溯源引擎（`backend/provenance.py`, `GET /api/projects/:id/provenance`）**：
  - 统一聚合 **数字溯源（`fact`）**（多轮 v1→v2 提资演进与页码原文）、**公式溯源（`formula`）**（实时数值代入、多跳上游递归依赖与合规对标）、**约束溯源（`constraint`）**（国标 JSONL 强条/上传红头文件/Web 政策优先规则与受影响正文段落）与 **其他溯源（`other`）**（跨专业提资单、人工定稿锁台账与锁审计日志），全面覆盖三行业知识包。
- **定向章节范围提资与增强段落锁定保护**：
  - 支持上传时选定目标章节/小节（`GET /scope-options` + `target_scope` 硬过滤），防止专项提资误抽跨章参数；支持单段带理由锁定/解锁（`POST /blocks/:bid/lock`）、整章一键批量锁定（`POST /chapters/:cid/lock-batch`）及全链路 `block_lock_logs` 审计追踪，AI 写稿严格保护所有锁定段落。
- **多文件批量提资与双核盲审闭环**：
  - 支持一次拖拽上传多份 PDF/DOCX/XLSX 提资并按文件名自动归档至 4 大目录（`POST /files/upload-batch`），支持历史版本 `CONFLICT` 差异裁决。
  - 支持 `deepseek-v4-pro` 强条独立盲审，并一键转为非破坏性红绿修订建议卡（`POST /audit/blind-review/apply-patch`）。
- **实时 SSE 流式 AI 副驾驶（`POST /api/projects/:id/ai/chat/stream`）**：
  - HTTP/1.1 分块 `text/event-stream` 增量推送 `meta` / `thinking` / `delta` / `done` / `error`，支持 13 条 `/` 斜杠命令与随时中止。
- **完整报批交付体系 + 版本快照安全回滚**：
  - **双模式报批 Word 详稿（`.docx?mode=clean|review`）**：支持 **送审清洁版**（剥离内部留白草稿框）与 **内部校审版**（保留留白提示并附《附表五：编制与三级校审质量追溯表》），内置自定义封面、OOXML 目录域、**《表目录与图目录》**、页眉页脚、原生表格、3 幅高清 PNG 图表，支持离线 Word 批注（`word/comments.xml`）回流。
  - **7/8 页活公式 Excel 财务底稿（`.xlsx`）**：蓝字输入 + 250~312 个实时联动公式（`=SUM` / `=IF` / `=IRR` / `=NPV` / DSCR / 双因素敏感性矩阵），保存多方案后自动追加 **Sheet 8 `08_多方案比选分析`**。
  - **一键报批归档包（`.zip`）**：打包 `manifest.json` + Word + Excel + 提资单 + 风险分级审校简报 + 3 幅高清图表原图。
  - **版本快照、差异对比与一键回滚**：支持手动快照、提资采纳前/波次自动备份与回滚前 `pre_restore` 保护。

---

## 目录结构

```text
wdsh-report/
├── backend/                 # Python 3.8–3.11 确定性内核 + ThreadingHTTPServer + AI 引擎
│   ├── calc.py              # 三行业确定性计算、T1–T5 附表、FIRR/FNPV & 专项债 DSCR
│   ├── charts.py            # 双轨 SVG + 180-DPI PNG 发布级图表（基于 PyMuPDF/fitz）
│   ├── db.py                # SQLite WAL 持久化（含版本快照、封面配置与自动迁移）
│   ├── doc_parser.py        # PDF/DOCX/XLSX 解析与 OOXML Word 批注提取
│   ├── excel_exporter.py    # 7 页活公式 Excel 财务底稿（三行业全覆盖）
│   ├── exporter.py          # CIECC 报批级 .docx（自定义封面+图表）、.zip 归档包与提资单
│   ├── provenance.py        # v0.7.0 四类全链路溯源引擎（fact / formula / constraint / other）
│   ├── ref_engine.py        # SQLite FTS5 三源规范政策检索引擎
│   ├── schemes.py           # v0.8.0 多方案 What-If 沙盘比选引擎与章节插入器
│   ├── standards_graph.py   # <2ms STANDARD_JSONL_RUNTIME_V1 条款图谱、热导入与两阶段剪枝引擎
│   ├── verify.py            # V1–V10 门禁、专家改动率与内存蜕变测试
│   ├── ai_engine.py         # DeepSeek 多波次写稿、SSE 流式副驾驶、盲审与 Tavily 政策检索
│   ├── server.py            # REST + Chunked SSE API 服务
│   └── tests/test_core.py   # 28 项全覆盖确定性与 HTTP 单元测试
├── frontend/                # 无框架单页工作台（Apple Liquid Frosted Glass）+ editor-plate 离线富文本子包
├── packs/                   # 三行业知识包（edu-school [含5套JSONL图谱] / hospital / industrial-park）
├── plugin/                  # WorkDSH 插件壳、反向代理（SSE 零缓冲）与前端入口
├── deploy/                  # WorkDSH 容器热部署与零回归验收脚本（纯环境变量配置）
├── docs/                    # 完整文档中心（Writing Harness 架构、工程设计、实操图文手册与原型）
├── experts/                 # 上游原生专家包归档（*.expert.zip）
├── mock-intake-kit/         # 可直接上传体验的 5 份学校模拟提资包（PDF/DOCX/XLSX/v2变更）
├── tests/                   # 端到端验收脚本（e2e_verify_8888.py）
└── .agents/rules/           # Antigravity 项目级共享检索规则
```

---

## 本地快速启动与测试

### 1. 环境要求
- Python `3.8+`（推荐 `3.11`），安装依赖：`pyyaml`, `python-docx`, `openpyxl`, `PyMuPDF (fitz)`, `httpx`, `requests`, `Pillow`。

### 2. 运行确定性单元测试（无需外部 API Key）

```bash
python3 -m unittest -v backend/tests/test_core.py
```

### 3. 启动本地开发服务

```bash
export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
export TAVILY_API_KEY="<YOUR_TAVILY_API_KEY>"   # 可选：用于外网实时政策检索
export W1212_HOST="127.0.0.1"
export W1212_PORT="18912"

python3 -m backend.server
```

启动后在浏览器访问 `http://127.0.0.1:18912/` 即可使用完整工作台，或直接上传 [`mock-intake-kit/丰台丽泽九年一贯制学校-全套模拟提资包/`](./mock-intake-kit/) 中的 5 份模拟提资文件体验完整编审流程。

### 4. 部署到 WorkDSH 容器（环境变量配置）

```bash
export W1212_SSH_HOST="<YOUR_WORKDSH_HOST>"
export W1212_SSH_USER="root"
export W1212_SSH_PASS="<YOUR_SSH_PASSWORD>"

python3 deploy/deploy_to_8888.py --host "$W1212_SSH_HOST"
```

---

## 文档导航

完整架构文档、工程设计方案与图文操作指南请参阅 [**docs/README.md**](./docs/README.md)：
- [Writing Harness 三种模式与方案 C](./docs/writing-harness-three-modes-and-hybrid.md) · [可交互工作台原型](./docs/writing-harness-workspace.html)
- [技术标准 JSONL 与 MCP 图谱设计](./docs/feasibility-standard-mcp-design.md)
- [WorkDSH 工程架构设计](./docs/design/1212zz-workbench-design.md) · [Plate AI 编辑器接入设计](./docs/design/plate-editor-design.md)
- [从 0 新建项目 6 步实操图文手册](./docs/guides/new-project-walkthrough.md)
