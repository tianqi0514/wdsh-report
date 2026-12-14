---
description: 可研报告技术标准 JSONL 知识库检索与引用红线规则（对齐 STANDARD_JSONL_RUNTIME_V1 契约）
---

# 技术标准检索与引用约束

在本仓库内设计、开发或调试可研报告标准检索 MCP 与 Writing Agent 时，必须严格遵守以下规则：

1. **禁止凭记忆编造标准条款与数值**
   - 凡涉及国家/行业/地方标准编号、条号、强制性条文、定额指标或计算公式，必须先通过 MCP 检索拿到 `source_text_id` 后再写入正文。
2. **唯一原文来源约束（`quote_policy`）**
   - 返回给 Writing Agent 引用的标准原文必须以 `sources.jsonl`（`source_text_id`）为准，**严禁直接将 `rules.jsonl.statement` 作为正式引文**（防止局部 OCR 串条）。
   - 透传 `pdf_pages`、`evidence_line_ids` 及 `formal_citation_status`；未人工核对的 OCR 候选文本不得冒充已核正式引文。
3. **表格与属性边界约束**
   - `attributes.jsonl`（`is_primary_basis_for_writing: false`）不得单独作为正文写作依据；涉及表格指标时，必须沿 `USES_TABLE` 边返回 `sources.jsonl` 中 `source_kind == "TABLE"` 的完整表格原文。
4. **必扩关系边（`required_expansion_edges`）**
   - 精读条款（`get_clause_bundle`）时必须沿 `relations.jsonl` 自动扩展：`EXPLAINS`（条文说明）、`USES_TABLE`、`USES_FORMULA`、`CONDITIONAL_ON`、`HAS_EXCEPTION`、`DERIVED_FROM`。
5. **六态合规结果与缺资料红线（`report_contract.prohibitions`）**
   - 合规性判断严格使用六态：`符合`、`不符合`、`资料不足`、`不适用`、`冲突`、`需人工复核`。
   - **缺乏项目事实时必须输出“资料不足”，严禁自动判定为“不符合”**。
6. **只读事实包原则（`DERIVED_NOT_STORED`）**
   - MCP Server 派生的 SQLite FTS5 / 向量索引必须与原 JSONL 标准包分离，不得修改原始标准包目录内的任何文件。
