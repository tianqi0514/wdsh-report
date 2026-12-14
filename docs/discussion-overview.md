# 可研报告技术标准知识库与 MCP 检索项目

本项目用于沉淀「AI 撰写可行性研究报告」场景下，基于标准 JSONL 运行时包（`STANDARD_JSONL_RUNTIME_V1`）的 Writing Agent 自动检索触发机制、MCP Server 索引与图谱扩展方案及后续代码实现。

## 目录结构

```text
feasibility-standard-mcp/
├── README.md                                  # 项目说明与同事接力指南
├── .gitignore                                 # 忽略派生索引缓存与运行期临时文件
├── .agents/
│   └── rules/
│       └── standard-retrieval.md              # Antigravity 项目级共享规则（打开仓库自动生效）
├── docs/
│   ├── feasibility-standard-mcp-design.md           # 标准 JSONL 结构与 MCP 检索设计方案
│   ├── writing-harness-architecture.md              # 方案 A（强编排模式）：Writing Harness 总体设计 + 插件体系
│   ├── writing-harness-architecture.svg             # 方案 A 高清矢量框架设计图
│   ├── writing-harness-minimalist-claude-code.md    # 方案 B（极简原生模式 v2）：Writing Harness 3 件套设计
│   ├── writing-harness-minimalist-claude-code.svg   # 方案 B 高清矢量框架设计图
│   ├── writing-harness-three-modes-and-hybrid.md    # 三种模式对比 & 方案 C（外重内轻：DeepSeek Flash + 单垂类 MVP → 多行业平台）
│   ├── expert-pack-audit-and-optimization.md        # 现有《政府投资类可研报告写作专家团》架构评估与瘦身改造方案
│   ├── writing-harness-executive.svg                # 面向非技术人员/汇报的高清精简架构图
│   ├── writing-harness-technical-bw.svg             # 面向技术人员的纯黑白中文架构图（统一方案 C）
│   ├── writing-harness-minimalist-bw.svg            # 面向技术人员的纯黑白中文架构图（极简原生模式 v2）
│   └── writing-harness-workspace.html               # 1:1 仿 Legora 风格的可交互前端工作台原型（直接浏览器打开）
├── samples/                                   # 存放轻量技术标准 JSONL 样本包（大库建议走对象存储/Git LFS）
└── src/
    └── mcp_server/                            # 后续 MCP Server 原型与实现代码目录
```

## 同事接力指南（Antigravity）

1. 克隆或拉取本仓库到本地，在 **Antigravity** 中将本目录设为当前 **Workspace / Project**（`.agents/rules/standard-retrieval.md` 会自动加载生效）。
2. 在对话框中直接 `@docs/writing-harness-three-modes-and-hybrid.md`（三种模式对比与方案 C 推荐落地）、`@docs/writing-harness-minimalist-claude-code.md`（方案 B 极简模式）、`@docs/writing-harness-architecture.md`（方案 A 强编排模式）或 `@docs/feasibility-standard-mcp-design.md` 即可基于完整上下文继续推进，例如：
   - **开发原型**：`@docs/feasibility-standard-mcp-design.md 请在 src/mcp_server/ 下用 Python (FastMCP + SQLite FTS5) 实现可运行的标准库 MCP Server 原型。`
   - **设计路由**：`@docs/feasibility-standard-mcp-design.md 请针对 50+ 本多行业标准，设计前置标准路由层与新旧版本冲突处理策略。`
   - **编写校验**：`@docs/feasibility-standard-mcp-design.md 请编写 Writing Agent 的 System Prompt 与写后引用核验脚本。`
