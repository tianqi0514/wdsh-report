# `feat/plate-editor` 分支：官方完整版 Plate AI（`@plate/editor-ai` 全量 34-Kit）接入工程设计方案

> **版本升级说明**：按全量工程编审需求，采用 **GitHub `udecode/plate` 官方完整版 Plate AI 编辑器（`platejs@53.5.8` + 32 个官方 `@platejs/*` v53 插件，注册 41 项套件覆盖官方 34-Kit 全能力 + 3 类可研领域节点）**，彻底移除官方模板中的所有 mock，100% 直连真实 DeepSeek（`deepseek-flash` / `deepseek-v4-pro`）、单一真相源槽位与 `<2ms` 标准图谱底座。
> **分支与版本**：`feat/plate-editor`（基于 `main @ a79e249`，API `v0.9.0` / WorkDSH 插件包 `0.9.3`）。

---

## 1. 完整版能力清单（覆盖官方 34-Kit + 3 类可研领域节点）

直接对齐 `udecode/plate`（`v53.5.8` 稳定线，MIT 开源）的官方 `editor-ai` 全部 **34 套官方 Kit** 能力 + **3 个可研专属领域节点**：

| 分组 | 官方完整版纳入的 Kit（100% 全量） | 解锁的核心能力 |
| :--- | :--- | :--- |
| **1. 官方 AI 双引擎（核心）** | **`AIKit`**（`@platejs/ai`：`AIPlugin` + `AIChatPlugin` + `AIMenu` + `streamInsertChunk` + `withAIBatch` + `applyAISuggestions`）<br/>**`CopilotKit`**（`CopilotPlugin` + `GhostText`） | - **`⌘J` / 工具栏 `AI (⌘J)` / 划词浮动栏呼出 AI 菜单**：流式生成正文（`generate`）、划词行内红绿修订改写（`edit`）、AI 行内审校批注（`comment`）、**表格单元格级 AI 更新**（`table`）；<br/>- **行内灰字自动续写（GhostText）**：中文输入停顿自动由 `deepseek-flash` 预测下文，按 **`Tab`** 一键采纳（0 mock） |
| **2. 协同修订与批注** | **`SuggestionKit`** + **`@platejs/diff`** + **`CommentKit`** + **`DiscussionKit`** | - **Track Changes（修订追踪模式）**：逐字增删绿/红标记 + 逐项/全段接受与拒绝；<br/>- 内联批注输入浮框与多轮讨论线程（零 `window.prompt()`，与 Word `.docx` 批注回读互通） |
| **3. 块级编排与拖拽** | **`DndKit`** + **`BlockMenuKit`** + **`BlockSelection`** + **`CursorOverlayKit`** + **`ExitBreakKit`** + **`TrailingBlockPlugin`** + **`BlockPlaceholderKit`** | - 每块左侧 **六点拖拽手柄**（拖拽重排段落/表格/公式块）；<br/>- 块级上下文菜单与多块框选 |
| **4. 完整富媒体元素** | **`TableKit`** + **`CalloutKit`** + **`ToggleKit`** + **`ColumnKit`** + **`CodeBlockKit`** + **`MathKit`**（KaTeX 本地字体）+ **`MediaKit`** + **`TocKit`** + **`LinkKit`** + **`DateKit`** + **`MentionKit`** | - 高级表格（加删行列、**合并/拆分 `colspan`/`rowspan` 单元格**、列宽调整）；<br/>- 高亮提示框（Callout）、折叠详情块（Toggle）、多栏排版（Column）、数学/工程公式（本地内联 KaTeX 零 CDN）、媒体、目录、超链接、日期 |
| **5. 完整字体与排版** | **`BasicBlocksKit`** + **`BasicMarksKit`** + **`FontKit`** + **`AlignKit`** + **`LineHeightKit`** + **`ListKit`**（`@platejs/list-classic`）+ **`AutoformatKit`** + **`EmojiKit`** | - 字体/字号/文字色/背景高亮、行距、对齐、上下标/删除线/下划线、真语义 `<ul>`/`<ol>`/`<li>` 列表；<br/>- **Markdown 自动格式化**（键入 `# ` / `- ` / `1. ` / `> ` 秒变排版） |
| **6. 官方工具栏与命令** | **`FixedToolbarKit`** + **`FloatingToolbarKit`** + **`SlashKit`** + **`@platejs/find-replace`** | - 共享单条固定工具栏（37 控件：撤销/重做/字体/字号/颜色/对齐/行距/列表/表格/Callout/Toggle/公式/修订开关/批注/查找替换/`AI (⌘J)`/`插参数`/`插规范`/`锁当前段`/`/`）+ 选区浮动栏；<br/>- `/` 斜杠菜单融合既有 13 条工程命令 |
| **7. 全套导入解析器** | **`DocxKit`** + **`MarkdownKit`** | - 从外部 Word 直接粘贴干净洗格式（剥离 `MsoNormal`/`mso-*`）、保留复杂表格与列表；完整 Markdown 序列化 |
| **8. 可研专属领域节点** | **`SlotChipElement`** + **`CitationPillElement`** + **`BlankInlineElement`** | - 深度嵌入 Plate AST 的 3 类 Inline-Void 原子节点，实时订阅 `slotMap`（改数 `<1ms` 刷全篇不丢光标与 Undo 栈），点击直达右侧 4 类全链路溯源与 `<2ms` 标准图谱 |

---

## 2. 总体架构与前后端协同（零库表迁移 + 零 Mock + 100% 离线）

```mermaid
flowchart TB
    subgraph Shell["外围工作台壳 frontend/assets/app.js (保留0重写)"]
        CHROME["顶部导航 / 灵动岛 / 导出交付 / 左栏目录文件 / 右栏4-Tab抽屉"]
    end

    subgraph PlateFull["独立构建子包 frontend/editor-plate/ -> 离线打包 plate-editor.bundle.{js,css}"]
        ROOT["单 React 18 Root + createPortal (逐段微挂载)"]
        KIT["完整版 @plate/editor-ai (41 Kits: 34 Official + Domain)"]
        DOMAIN["3 个可研专属节点: SlotChip / CitationPill / BlankInline"]
        AI_UI["AIKit(⌘J AIMenu) + CopilotKit(GhostText) + SuggestionKit + CommentKit"]
        CODEC["htmlCodec.ts: 全元素 HTML <-> Plate AST 无损双向编解码"]
    end

    subgraph Backend["Python 确定性 + DeepSeek 真实后端 (0 DB 迁移)"]
        PCMD["POST /api/projects/:pid/ai/plate-command (AI SDK UI Message SSE: generate/edit/comment/table)"]
        PCOP["POST /api/projects/:pid/ai/plate-copilot (DeepSeek Flash 实时续写 JSON)"]
        SAVE["既有 PATCH /blocks/:bid + V7 锁护卫 + V1-V10 机检 + <2ms 标准图谱"]
        DOCX["升级 exporter.py: 真 colspan/rowspan 合并单元格 + Callout/Toggle/Math/Align/Underline/Strike"]
    end

    CHROME <-->|"window.PlateBlockBridge"| ROOT
    ROOT --- KIT & DOMAIN & AI_UI
    KIT & DOMAIN & AI_UI <--> CODEC
    AI_UI <-->|"AI SDK SSE (proxy 0 缓冲)"| PCMD & PCOP
    CODEC <-->|"标准语义 HTML (html_content)"| SAVE
    SAVE --- DOCX
```

### 关键架构决策说明

1. **锁定 `platejs@53.5.8`（稳定线）+ `react@18.3.1` + `vite@6.4.6`**：
   - `v53.5.8` 完整提供全部官方 Kit 且稳定匹配 `react@18.3.1` 与 `slate-react@0.147.9`；使用 `@platejs/list-classic` 输出真语义 `<ul>`/`<ol>`/`<li>` 以确保 Word 列表导出无损。
2. **Scoped CSS 零污染共存**：
   - 所有 Plate UI 样式严格限定在 `.plate-scope` 容器内（不注入全局 Tailwind Preflight Reset），与现有 Apple Liquid Glass 磨砂外壳、左栏、顶栏和右侧 4-Tab 抽屉 100% 兼容。
3. **直连真实 DeepSeek 双引擎（零 Mock）**：
   - **`POST api/projects/:pid/ai/plate-command`**：按 `ai@7.1.5` / `@ai-sdk/react@4.0.201` `DefaultChatTransport` UI Message Stream v1 协议（`x-vercel-ai-ui-message-stream: v1`）流式推送 `start` → `data-toolName` → `text-start` / `text-delta(id, delta)` / `text-end`（或 `data-comment` / `data-table` / `data-lockedSuggestion`）→ `finish` + `data: [DONE]`，自动注入实时槽位 + `<2ms` 标准图谱 + V7 人工锁护卫。
   - **`POST api/projects/:pid/ai/plate-copilot`**：直连 `deepseek-flash`（`reasoning_effort="low"`, `max_tokens=512`, `temperature=0.2`），返回 `HTTP 200 application/json` `{"text": "<续写或0>"}`，中文停顿即出精准工程续写灰字（缺数不编造）。
   - **安全芯片预览渲染**：`AIMenuOverlay` 使用纯 `DOMParser` 白名单映射 React 节点（零 `dangerouslySetInnerHTML`），实时渲染参数芯片与规范胶囊而不泄露原始 HTML 标签源码。
4. **逐段微挂载（Per-Block Portal）+ 零库表迁移 + 一键逃生舱**：
   - 每个 `document_blocks` 展开段通过单 React 18 Root `createPortal` 挂载独立 Plate 实例（共享顶部固定工具栏绑定当前焦点段），`/精简` 折叠段静态不挂载，`locked=1` 段强制 `readOnly={true}`；继续以 `document_blocks.html_content` 为唯一规范持久化列（**0 DB 迁移**），并通过 URL 参数 **`?editor=native`** 提供一键降级回原生编辑器的逃生舱。
5. **100% 离线自包含分发**：
   - 本地 `pnpm --dir frontend/editor-plate build` 编译产出 `frontend/assets/plate-editor.bundle.js`（`~2.42 MB` / gzip `~726 KB`）与 `plate-editor.bundle.css`（`~383 KB` / gzip `~267 KB`，仅内联本地 KaTeX `.woff2` 字体）；部署打包排除 `frontend/editor-plate/` 与 `node_modules/`，服务端 **0 `npm install`、0 外部 CDN 请求、整包 `.tgz` 约 `1.73 MB`**。

---

## 3. HTML ↔ Plate AST 无损契约与 Word 导出增强

- **3 类领域节点无损序列化**（与 `calc.py`/`verify.py`/`provenance.py` 100% 兼容）：
  - `<span class="slot-chip" data-slot-key="{key}">{当前值}</span>`（扁平 `<span>`，严禁嵌套 `<span>`；剥离 `missing`/`updated`/`ripple-pulse`/`title`/`contenteditable` 瞬态属性）
  - `<span class="cite-pill" data-ref-id="{ref_id}">{label}</span>`
  - `<span class="blank-inline" data-blank="true"[ data-missing-slot="{key}"]>{label}</span>`
- **完整版富元素 HTML 映射与 `backend/exporter.py` 增强**：
  - 表格真合并单元格：2D 占位矩阵追踪 `colspan` + `rowspan` 并调用 `table.cell(r0,c0).merge(table.cell(r1,c1))` 导出真 OOXML `w:gridSpan` + `w:vMerge`；
  - 支持 `<u>` 下划线、`<s>`/`<del>` 删除线、`<sup>`/`<sub>` 上下标、`<code>`、`style="text-align:..."`、`<blockquote>` 与 `.plate-callout`（浅底左边框强调框）、`<details><summary>`（折叠标题 + 缩进正文）、`.plate-math`/`.plate-equation`（优先读 `data-tex` 避免 KaTeX 双重输出）与安全 CSS `color`/`font-size` 降级。
