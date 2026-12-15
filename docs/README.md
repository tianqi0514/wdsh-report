# 文档中心（Documentation Index）

本目录集中沉淀 **1212zz 可研智写工作台（`wdsh-report`）** 的顶层架构方案、技术标准 JSONL 图谱规范、WorkDSH 工程落地设计、交互原型及全流程实操图文演示手册。

---

## 1. Writing Harness 架构与原型（同步自上游 `discussion` 仓库）

| 文档 / 资产 | 说明 |
| :--- | :--- |
| [discussion-overview.md](./discussion-overview.md) | 原上游仓库总览与 Antigravity 同事接力指南 |
| [writing-harness-three-modes-and-hybrid.md](./writing-harness-three-modes-and-hybrid.md) | **三种模式对比 & 方案 C（外重内轻：DeepSeek Flash + 单垂类 MVP → 多行业平台）**（含最新段落级锁定与 4 类溯源设计） |
| [writing-harness-architecture.md](./writing-harness-architecture.md) | 方案 A（强编排模式）：Writing Harness 总体设计 + 插件体系 |
| [writing-harness-minimalist-claude-code.md](./writing-harness-minimalist-claude-code.md) | 方案 B（极简原生模式 v2）：Writing Harness 3 件套设计 |
| [feasibility-standard-mcp-design.md](./feasibility-standard-mcp-design.md) | 技术标准 `STANDARD_JSONL_RUNTIME_V1` 知识库与 MCP 检索图谱扩展设计 |
| [expert-pack-audit-and-optimization.md](./expert-pack-audit-and-optimization.md) | 《政府投资类可研报告写作专家团》架构评估与瘦身改造方案 |
| [writing-harness-workspace.html](./writing-harness-workspace.html) | 1:1 可交互前端工作台原型（直接浏览器打开预览，含段落锁定与上传范围选择） |
| **矢量架构图（SVG）** | [writing-harness-executive.svg](./writing-harness-executive.svg) · [writing-harness-technical-bw.svg](./writing-harness-technical-bw.svg) · [writing-harness-architecture.svg](./writing-harness-architecture.svg) · [writing-harness-minimalist-claude-code.svg](./writing-harness-minimalist-claude-code.svg) · [writing-harness-minimalist-bw.svg](./writing-harness-minimalist-bw.svg) |

---

## 2. WorkDSH 工程落地设计方案

| 文档 | 说明 |
| :--- | :--- |
| [design/1212zz-workbench-design.md](./design/1212zz-workbench-design.md) | `workdsh-plugin-1212zz-writing` 完整工程架构设计（SQLite 单一真相源、确定性计算、V1–V10 门禁、三波次写作、API 契约与插件部署拓扑） |
| [design/plate-editor-design.md](./design/plate-editor-design.md) | **v0.9.0 全量 34-Kit Plate AI 编辑器接入工程设计**（离线构建子包、HTML↔AST 无损契约、真实 DeepSeek SSE/GhostText 与合并表格 Word 导出） |

---

## 3. 实操图文演示手册（6 步新项目演示 + 5 份多格式提资全真模拟）

| 文档 | 说明 |
| :--- | :--- |
| [guides/new-project-walkthrough.md](./guides/new-project-walkthrough.md) | 从 0 新建学校可研项目全流程 6 步实操演示 + 5 份多格式提资（PDF/DOCX/XLSX + v2 变更冲突裁决）10 章成稿全真模拟（附 9 张高清界面截图） |
| [guides/images/](./guides/images/) | 实操演示截图原图（`walkthrough_01..06.png`、`sim_01..03.png`） |

---

## 4. 原生专家包与共享规则资产

| 路径 | 说明 |
| :--- | :--- |
| [../experts/](../experts/) | 原生专家包归档（`政府投资类可研报告写作专家团.expert.zip`、`政府类投资可研项目客户信息输入抽取专家.expert.zip`） |
| [../.agents/rules/standard-retrieval.md](../.agents/rules/standard-retrieval.md) | Antigravity 项目级共享标准检索规则（打开工作区自动加载） |
| [../mock-intake-kit/](../mock-intake-kit/) | 5 份可直接上传体验的学校模拟提资文件包（PDF / DOCX / XLSX / v2 评审变更纪要） |
