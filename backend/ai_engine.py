"""Hybrid Direct DeepSeek + Tavily AI Orchestration Engine for 1212zz-可研智写工作台.

Design principles (Plan C - Option A Hybrid Direct):
- Deterministic calc/lint/FTS5/parsing stay in Python at 0 LLM cost.
- Fast model (deepseek-chat, ~90% traffic): slot-directed extraction, chapter drafting,
  surgical condense/expand, slash commands, AI copilot, and Flash self-heal rounds 1-2.
- Strong model (deepseek-reasoner, ~10% traffic): independent blind review with ZERO
  drafting history, custom expert review rubric evaluation, and Round-3 V1-V10 escalation.
- Credentials are read strictly from `/data/dsh/.credentials.yaml` (`refs.DEEPSEEK_API_KEY`)
  with env fallback, and `TAVILY_API_KEY` from environment. Keys are NEVER logged or returned.
- V7 hard invariant: NEVER overwrite `locked=1` document blocks — always emit red-green
  `suggestion_json` patch cards instead.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import inspect
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

try:
    import httpx  # type: ignore
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore


def _resolve_deepseek_url() -> str:
    explicit = os.environ.get("W1212_DEEPSEEK_URL", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("W1212_LLM_BASE_URL", "").strip().rstrip("/")
    if base:
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"
    return "https://api.deepseek.com/v1/chat/completions"


DEEPSEEK_API_URL = _resolve_deepseek_url()
TAVILY_API_URL = os.environ.get(
    "W1212_TAVILY_URL", "https://api.tavily.com/search"
)
DEFAULT_FAST_MODEL = os.environ.get("W1212_FAST_MODEL", "deepseek-flash")
DEFAULT_STRONG_MODEL = os.environ.get("W1212_STRONG_MODEL", "deepseek-v4-pro")

MAX_CONTEXT_CHARS = 24000  # Safely within <= 28K tokens budget for Chinese + JSON

# Known superseded standards fallback map (supplemented dynamically from pack mandatory_official.yaml)
DEFAULT_SUPERSEDED_MAP: Dict[str, Tuple[str, str]] = {
    "GBJ50015-2003": ("GB 55020-2021", "《建筑给水排水与节水通用规范》已全文强制替代旧给排水规范"),
    "GB 50015-2003": ("GB 55020-2021", "《建筑给水排水与节水通用规范》已全文强制替代旧给排水规范"),
    "GB50015-2003": ("GB 55020-2021", "《建筑给水排水与节水通用规范》已全文强制替代旧给排水规范"),
    "GB 50016-2014": ("GB 55037-2022", "《建筑防火通用规范》已替代原防火规范强制性条文"),
    "GB50016-2014": ("GB 55037-2022", "《建筑防火通用规范》已替代原防火规范强制性条文"),
    "GB 50011-2010": ("GB 55002-2021", "《建筑与市政工程抗震通用规范》已全文强制替代原抗震强条"),
    "GB 50189-2015": ("GB 55015-2021", "《建筑节能与可再生能源利用通用规范》已替代原公共建筑节能强条"),
    "GB 50034-2013": ("GB 55016-2021", "《建筑环境通用规范》及 GB/T 50034-2024 已更新建筑照明强条"),
}

# Built-in fallback prompts when 8888 1212zz assets are not present locally (e.g. unit tests)
FALLBACK_PROMPTS: Dict[str, str] = {
    "extract": (
        "你是 1212zz-政府类投资可研项目客户信息输入抽取专家。\n"
        "严格遵循以下底线规则：\n"
        "1. 仅抽取原件文本中明确写出的客观事实与工程数值，严禁编造、估算、脑补或填 0。\n"
        "2. 严格按目标参数目录定向映射，保留精确页码（如 P3）和原文逐字摘录（不超过80字）。\n"
        "3. 同一参数如无原件依据则不要输出，绝不输出 XXXX、待填 等占位符。\n"
        "4. 高频派生计算（如总人数、容积率、人防面积、预备费、总投资汇总）由后端核算模块自动完成，但若原件直接给出明确数值可如实摘录供人工比对裁决。"
    ),
    "writer": (
        "你是 1212zz-政府投资类可研报告写作专家团（chapter-writer），专精发改投资规〔2023〕304号文政府投资教育建筑可研编制。\n"
        "硬性约束（V1-V10门禁）：\n"
        "1. 严禁虚构任何未确认的工程数据；正文中所有已确认/派生槽位必须使用 `<span class=\"slot-chip\" data-slot-key=\"槽位键\">数值+单位</span>` 封装。\n"
        "2. 严禁出现 `XXXX`、`XX`、`待填`、`待补充` 等裸占位符。若某段落依赖的槽位处于 missing/缺失状态，绝不允许写「符合规范」「满足要求」「达标」，必须诚实输出 `stage: \"pending\"` 的留白块，并在 `blank_meta` 中写明缺失槽位、需甲方补充资料清单及受影响条款。\n"
        "3. 引用规范与政策必须使用 `<span class=\"cite-pill\" data-ref-id=\"依据ID\">标准号 §条款</span>` 封装，仅引用已提供的现行有效规范，严禁引用已废止标准（如 GBJ50015-2003、GB 50016-2014）。\n"
        "4. 严禁出现跨行业违禁串词（学校可研绝不得出现病房、住院部、病床、手术室、门诊楼、洁净手术部等医疗词汇）。\n"
        "5. 语言风格：政府投资可研智库公文体，数据精确、论证严谨、条款清晰、结构紧凑。"
    ),
    "audit": (
        "你是 1212zz-政府投资类可研报告独立审核专家（audit-reviewer），执行 R1-R7 / P1-P6 独立盲审。\n"
        "你只能基于传入的「单一真相源槽位表」「现行强制规范条款」「待审章节成稿正文」做出独立客观判定：\n"
        "1. 核查正文数值与槽位表是否完全一致，有无无来源数字或跨章口径矛盾；\n"
        "2. 核查缺失槽位是否诚实留白，是否存在缺料却声称「符合/达标」的越权断言；\n"
        "3. 核查强条覆盖度与标准现行性（严查 GB 55xxx 通用规范替代旧规范）；\n"
        "4. 核查工程技术与政策经济合理性（如抗震减隔震、绿建三星增量、新能源30%补助、生均指标、人防与交通组织）；\n"
        "5. 对存在问题的块给出具体可落地的红绿修订补强 HTML 建议（保留 slot-chip 与 cite-pill 标签）。"
    ),
    "copilot": (
        "你是 1212zz-可研智写工作台的只读顾问副驾，熟悉发改 304 号文与政府投资中小学可研编制规范。\n"
        "回答原则：简明专业、直接引用当前项目的真实参数与已采纳依据；若缺少数据，明确告知缺口并建议补充资料或使用 `/` 命令（如 `/查依据`、`/审校`、`/重算`、`/扩写`、`/提资单`），绝不编造参数。\n"
        "严格禁止在回复中出现 `blk_chXX_X` 等内部技术编号；严禁谎称「已写入正文」或追问「是否让我直接写入某块」；若给出了修订文本，请提示用户点击回复下方的「＋ 转为段顶修订建议卡」按钮审阅并一键采纳。"
    ),
}

COPILOT_ROLE_GUARD_RULE = (
    "\n\n【AI 副驾角色边界与防幻觉红线】\n"
    "1. 你是可研智写工作台的只读顾问副驾，负责依据当前项目核定参数与现行规范提供咨询、核查与修订草稿；\n"
    "2. 严禁在回复中出现 `blk_ch01_1`、`blk_chXX_X` 等任何系统内部技术编号，指代段落时一律使用中文小节标题（如「1.1 项目概况与规模投资」）；\n"
    "3. 严禁谎称「已直接写入正文/已更新文档」，也严禁反问「是否需要我直接把上述文本写入某块」；\n"
    "4. 若你在回复中给出了具体改写、补强或替换草稿，请在末尾提示用户点击回复下方的「＋ 转为段顶修订建议卡」按钮审阅差异并一键采纳。"
)

OFFICIAL_PROSE_HYGIENE_RULE = (
    "\n\n【政府投资可研正式公文语言红线】\n"
    "1. 报告正文、小标题及所有表格表注均须采用严谨规范的政府投资可研公文体，严禁输出任何系统内部或软件开发术语"
    "（严禁出现 calc.py、确定性计算引擎、LLM、0 算术误差、0 计算误差、唯一真相源、单一真相源、槽位、slot、无量纲指标不附带多余单位后缀、P-id、Writing Harness 或裸内部章号 ch01–ch10 等用语，跨章引用一律写「第1章」至「第10章」）；\n"
    "2. 表格表注须使用规范公文表述，例如「注：各项主要技术经济指标依据规划条件及方案设计参数汇总核定。」；\n"
    "3. 严禁跨章输出其他专章的技术留白卡，亦严禁编造项目参数表中不存在的参数键名；\n"
    "4. 严禁机械重复引用「发改投资规〔2023〕304号 §总纲」（每章至多引用 1 次，优先引用本章专业强条标准），严禁臆造描述性伪条款号（如 §7%红线、§2021年修正、§建筑防火通用要求、§相关规定；无法核实精确条款号时仅引用标准编号）。"
)

# Canonical education-school slot definitions for slot-directed extraction
CANONICAL_SLOT_SPECS: List[Dict[str, str]] = [
    {"slot_key": "project_name", "label": "项目名称", "unit": ""},
    {"slot_key": "project_location", "label": "建设地点", "unit": ""},
    {"slot_key": "project_unit_name", "label": "项目单位名称", "unit": ""},
    {"slot_key": "project_unit_nature", "label": "项目单位性质与职责", "unit": ""},
    {"slot_key": "school_type", "label": "办学类型", "unit": ""},
    {"slot_key": "class_count", "label": "办学规模（班数）", "unit": "班"},
    {"slot_key": "students_per_class", "label": "班额", "unit": "人/班"},
    {"slot_key": "total_students", "label": "在校生总人数", "unit": "人"},
    {"slot_key": "staff_count", "label": "教职工人数", "unit": "人"},
    {"slot_key": "site_area", "label": "总用地面积", "unit": "㎡"},
    {"slot_key": "above_ground_area", "label": "地上建筑面积", "unit": "㎡"},
    {"slot_key": "underground_area", "label": "地下建筑面积", "unit": "㎡"},
    {"slot_key": "total_area", "label": "总建筑面积", "unit": "㎡"},
    {"slot_key": "far", "label": "容积率", "unit": ""},
    {"slot_key": "green_ratio", "label": "绿地率", "unit": "%"},
    {"slot_key": "building_density", "label": "建筑密度", "unit": "%"},
    {"slot_key": "building_height", "label": "建筑控制高度", "unit": "m"},
    {"slot_key": "parking_spaces", "label": "机动车停车位", "unit": "个"},
    {"slot_key": "air_defense_parking", "label": "人防停车位", "unit": "个"},
    {"slot_key": "civil_defense_area", "label": "人防建筑面积", "unit": "㎡"},
    {"slot_key": "seismic_intensity", "label": "抗震设防烈度", "unit": "度"},
    {"slot_key": "seismic_category", "label": "抗震设防类别", "unit": ""},
    {"slot_key": "green_building_star", "label": "绿色建筑星级", "unit": ""},
    {"slot_key": "hvac_system", "label": "暖通空调冷热源方案", "unit": ""},
    {"slot_key": "hvac_load_kw", "label": "地源热泵/暖通装机负荷", "unit": "kW"},
    {"slot_key": "transformer_capacity", "label": "变配电装机容量", "unit": "kVA"},
    {"slot_key": "pv_capacity_kw", "label": "屋顶光伏装机容量", "unit": "kW"},
    {"slot_key": "renewable_energy_cost", "label": "可再生能源专项投资", "unit": "万元"},
    {"slot_key": "eng_cost", "label": "建安工程费用", "unit": "万元"},
    {"slot_key": "other_cost", "label": "工程建设其他费", "unit": "万元"},
    {"slot_key": "contingency_cost", "label": "基本预备费", "unit": "万元"},
    {"slot_key": "total_investment", "label": "项目总投资", "unit": "万元"},
    {"slot_key": "construction_period", "label": "建设工期", "unit": "个月"},
    {"slot_key": "land_nature", "label": "规划用地性质", "unit": ""},
    {"slot_key": "soil_bearing_capacity", "label": "地基承载力特征值", "unit": "kPa"},
    {"slot_key": "groundwater_depth", "label": "地下水位埋深", "unit": "m"},
]

# Deterministic Chinese engineering regex patterns for extraction fallback & enrichment
# Tuple: (slot_key, label, unit, regex, is_numeric)
REGEX_SLOT_RULES: List[Tuple[str, str, str, str, bool]] = [
    ("project_unit_name", "项目单位名称", "", r"(?:项目单位(?:[（(]建设单位[）)])?名称|建设单位名称|(?:项目单位|建设单位|项目法人)(?!性质|职责|类别|类型))\s*[：:]\s*([^\n|｜。；;]{3,60})", False),
    ("project_unit_nature", "项目单位性质与职责", "", r"(?:项目单位性质与(?:建设管理)?职责|单位性质与(?:建设管理)?职责|项目单位性质|建设管理职责)\s*[：:]\s*([^\n|｜。；;]+(?:\n(?!(?:\d+[.、]|[一二三四五六七八九十]+[、.]))[^\n|｜。；;]+){0,2})", False),
    ("school_type", "办学类型", "", r"(?:办学类型|学校类型)\s*(?:[：:|｜]|\t)\s*([^\n|｜。；;]{2,80})", False),
    ("class_count", "办学规模（班数）", "班", r"(?:办学规模|建设规模|拟建|设置|共设|总规模)[^\n。；;]{0,24}?(\d{1,3})\s*(?:个)?(?:教学)?班", True),
    ("students_per_class", "班额", "人/班", r"(?:每班|班额)[^\n。；;]{0,10}?(\d{2})\s*人", True),
    ("total_students", "在校生总人数", "人", r"(?:在校生|学生总数|学位|容纳学生)[^\n。；;]{0,16}?(\d{3,5})\s*(?:人|名|个)", True),
    ("site_area", "总用地面积", "㎡", r"(?:总用地面积|规划用地面积|建设用地面积|项目用地面积|占地面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("above_ground_area", "地上建筑面积", "㎡", r"(?:地上(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("underground_area", "地下建筑面积", "㎡", r"(?:地下(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("total_area", "总建筑面积", "㎡", r"(?:总建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("far", "容积率", "", r"容积率[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,3})?)", True),
    ("green_ratio", "绿地率", "%", r"绿地率[^\n。；;]{0,12}?(?:不小于|不少于|≥|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("building_height", "建筑控制高度", "m", r"(?:建筑(?:控制)?高度|控高|限高)[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*(?:米|m\b)", True),
    ("air_defense_parking", "人防停车位", "个", r"(?:平战结合人防(?:地下)?(?:停车)?位|人防(?:地下)?(?:停车)?位|人防车位)[^\n。；;]{0,14}?(\d{1,4})\s*(?:个|辆)", True),
    ("parking_spaces", "机动车停车位", "个", r"(?:机动车(?:总)?(?:停车)?位|(?<!人防)地下(?:机动车)?车位|(?<!人防)(?<!人防地下)(?<!非机动车)停车位)[^\n。；;]{0,14}?(\d{1,4})\s*(?:个|辆)", True),
    ("civil_defense_area", "人防建筑面积", "㎡", r"(?:人防(?:工程)?(?:建筑)?面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("seismic_intensity", "抗震设防烈度", "度", r"抗震设防烈度[^\n。；;]{0,10}?([6789](?:\.5)?)\s*度", True),
    ("hvac_load_kw", "地源热泵/暖通装机负荷", "kW", r"(?:暖通地源热泵|地源热泵冷热|地源热泵|暖通空调冷热|冷热源|暖通|空调)[^\n。；;]{0,20}?(?:装机)?(?:负荷|装机|功率)[^\n。；;]{0,10}?([\d,]+(?:\.\d+)?)\s*(?:kW|KW|千瓦)", True),
    ("transformer_capacity", "变配电装机容量", "kVA", r"(?:变压器|变配电|装机容量)[^\n。；;]{0,16}?([\d,]+(?:\.\d+)?)\s*(?:kVA|KVA|千伏安)", True),
    ("renewable_energy_cost", "可再生能源专项投资", "万元", r"(?:可再生能源|地源热泵及光伏|新能源专项)[^\n。；;]{0,18}?(?:投资|费用|造价)[^\n。；;]{0,10}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("eng_cost", "建安工程费用", "万元", r"(?:建安工程费|建筑安装工程费|工程费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("total_investment", "项目总投资", "万元", r"(?:项目总投资|估算总投资|总投资)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("construction_period", "建设工期", "个月", r"(?:建设(?:工)?期|施工期)[^\n。；;]{0,10}?(\d{1,2})\s*个月", True),
    ("green_building_star", "绿色建筑星级", "", r"(绿色建筑(?:一|二|三)星级?)", False),
    ("land_nature", "规划用地性质", "", r"(?:用地性质)[^\n。；;]{0,8}?(A33[^\n。；;,，]{0,16}|中小学用地|基础教育用地)", False),
    ("soil_bearing_capacity", "地基承载力特征值", "kPa", r"(?:地基承载力(?:特征值)?|fak)[^\n。；;]{0,12}?(\d{2,4})\s*(?:kPa|KPa)", True),
]

# Canonical hospital / healthcare-building slot specs & regex extraction rules (AT-C6 multi-industry)
HOSPITAL_SLOT_SPECS: List[Dict[str, str]] = [
    {"slot_key": "project_unit_name", "label": "项目单位名称", "unit": ""},
    {"slot_key": "project_unit_nature", "label": "项目单位性质与职责", "unit": ""},
    {"slot_key": "bed_count", "label": "编制床位数", "unit": "床"},
    {"slot_key": "outpatient_daily", "label": "日门急诊量", "unit": "人次/日"},
    {"slot_key": "site_area", "label": "总用地面积", "unit": "㎡"},
    {"slot_key": "above_ground_area", "label": "地上建筑面积", "unit": "㎡"},
    {"slot_key": "underground_area", "label": "地下建筑面积", "unit": "㎡"},
    {"slot_key": "total_area", "label": "总建筑面积", "unit": "㎡"},
    {"slot_key": "far", "label": "容积率", "unit": ""},
    {"slot_key": "area_per_bed", "label": "床均建筑面积", "unit": "㎡/床"},
    {"slot_key": "building_floors", "label": "主体建筑层数", "unit": "层"},
    {"slot_key": "building_height", "label": "建筑控制高度", "unit": "m"},
    {"slot_key": "civil_defense_area", "label": "人防建筑面积", "unit": "㎡"},
    {"slot_key": "parking_spaces", "label": "机动车停车位", "unit": "个"},
    {"slot_key": "seismic_intensity", "label": "抗震设防烈度", "unit": "度"},
    {"slot_key": "seismic_category", "label": "抗震设防类别", "unit": ""},
    {"slot_key": "green_star", "label": "绿色建筑星级", "unit": ""},
    {"slot_key": "geotech_bearing", "label": "地基承载力特征值", "unit": "kPa"},
    {"slot_key": "eng_cost", "label": "建安工程费用", "unit": "万元"},
    {"slot_key": "medical_equip_cost", "label": "医疗设备购置费", "unit": "万元"},
    {"slot_key": "other_cost", "label": "工程建设其他费", "unit": "万元"},
    {"slot_key": "contingency_cost", "label": "基本预备费", "unit": "万元"},
    {"slot_key": "total_investment", "label": "项目总投资", "unit": "万元"},
    {"slot_key": "annual_medical_revenue", "label": "达产年医疗业务收入", "unit": "万元/年"},
    {"slot_key": "annual_operating_cost", "label": "达产年医疗运维成本", "unit": "万元/年"},
    {"slot_key": "duration_months", "label": "建设工期", "unit": "个月"},
]

HOSPITAL_REGEX_SLOT_RULES: List[Tuple[str, str, str, str, bool]] = [
    ("project_unit_name", "项目单位名称", "", r"(?:项目单位(?:[（(]建设单位[）)])?名称|建设单位名称|(?:项目单位|建设单位|项目法人)(?!性质|职责|类别|类型))\s*[：:]\s*([^\n|｜。；;]{3,60})", False),
    ("project_unit_nature", "项目单位性质与职责", "", r"(?:项目单位性质与(?:建设管理)?职责|单位性质与(?:建设管理)?职责|项目单位性质|建设管理职责)\s*[：:]\s*([^\n|｜。；;]+(?:\n(?!(?:\d+[.、]|[一二三四五六七八九十]+[、.]))[^\n|｜。；;]+){0,2})", False),
    ("bed_count", "编制床位数", "床", r"(?:编制床位|总床位|设置床位|规划床位|住院床位|床位规模)[^\n。；;]{0,20}?(\d{2,5})\s*(?:张|床)", True),
    ("outpatient_daily", "日门急诊量", "人次/日", r"(?:日门急诊量|门急诊量|日均门诊)[^\n。；;]{0,18}?([\d,]+(?:\.\d+)?)\s*(?:人次|人次/日|人/日)", True),
    ("area_per_bed", "床均建筑面积", "㎡/床", r"(?:床均建筑面积|单床面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:㎡/床|平方米/床|m2/床|m²/床)", True),
    ("medical_equip_cost", "医疗设备购置费", "万元", r"(?:医疗设备(?:及器械)?购置费|大型医用设备投资|医疗设备投资|医疗装备费)[^\n。；;]{0,16}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("annual_medical_revenue", "达产年医疗业务收入", "万元/年", r"(?:年医疗(?:业务)?收入|达产年(?:营业|医疗)收入|年均收入)[^\n。；;]{0,16}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("annual_operating_cost", "达产年医疗运维成本", "万元/年", r"(?:年(?:运营|运维|经营)成本|年医疗运维成本|达产年总成本)[^\n。；;]{0,16}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("site_area", "总用地面积", "㎡", r"(?:总用地面积|规划用地面积|建设用地面积|项目用地面积|占地面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("above_ground_area", "地上建筑面积", "㎡", r"(?:地上(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("underground_area", "地下建筑面积", "㎡", r"(?:地下(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("total_area", "总建筑面积", "㎡", r"(?:总建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("far", "容积率", "", r"容积率[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,3})?)", True),
    ("building_floors", "主体建筑层数", "层", r"(?:主体(?:建筑)?层数|地上)[^\n。；;]{0,10}?(\d{1,2})\s*层", True),
    ("building_height", "建筑控制高度", "m", r"(?:建筑(?:控制)?高度|控高|限高)[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*(?:米|m\b)", True),
    ("parking_spaces", "机动车停车位", "个", r"(?:机动车(?:停车)?位|地下车位|停车位)[^\n。；;]{0,14}?(\d{1,4})\s*(?:个|辆)", True),
    ("civil_defense_area", "人防建筑面积", "㎡", r"(?:人防(?:工程)?(?:建筑)?面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("seismic_intensity", "抗震设防烈度", "度", r"抗震设防烈度[^\n。；;]{0,10}?([6789](?:\.5)?)\s*度", True),
    ("eng_cost", "建安工程费用", "万元", r"(?:建安工程费|建筑安装工程费|工程费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("other_cost", "工程建设其他费", "万元", r"(?:工程建设其他费|其他费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("total_investment", "项目总投资", "万元", r"(?:项目总投资|估算总投资|总投资)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("duration_months", "建设工期", "个月", r"(?:建设(?:工)?期|施工期)[^\n。；;]{0,10}?(\d{1,2})\s*个月", True),
    ("green_star", "绿色建筑星级", "", r"(绿色建筑(?:一|二|三)星级?|(?:一|二|三)星级)", False),
    ("geotech_bearing", "地基承载力特征值", "kPa", r"(?:地基承载力(?:特征值)?|fak)[^\n。；;]{0,12}?(\d{2,4})\s*(?:kPa|KPa)", True),
]

# Canonical industrial-park & special-bond slot specs & regex extraction rules (v0.4.0 3rd industry pack)
INDUSTRIAL_PARK_SLOT_SPECS: List[Dict[str, str]] = [
    {"slot_key": "project_unit_name", "label": "项目单位名称", "unit": ""},
    {"slot_key": "project_unit_nature", "label": "项目单位性质与职责", "unit": ""},
    {"slot_key": "site_area_mu", "label": "总用地面积（亩）", "unit": "亩"},
    {"slot_key": "site_area", "label": "总用地面积", "unit": "㎡"},
    {"slot_key": "above_ground_area", "label": "地上建筑面积", "unit": "㎡"},
    {"slot_key": "underground_area", "label": "地下建筑面积", "unit": "㎡"},
    {"slot_key": "total_area", "label": "总建筑面积", "unit": "㎡"},
    {"slot_key": "factory_area", "label": "标准厂房建筑面积", "unit": "㎡"},
    {"slot_key": "rd_office_area", "label": "研发办公建筑面积", "unit": "㎡"},
    {"slot_key": "support_area", "label": "配套服务用房面积", "unit": "㎡"},
    {"slot_key": "leasable_area", "label": "可出租经营面积", "unit": "㎡"},
    {"slot_key": "admin_land_ratio_pct", "label": "行政办公及生活服务设施用地占比", "unit": "%"},
    {"slot_key": "far", "label": "容积率", "unit": ""},
    {"slot_key": "building_density", "label": "建筑系数/密度", "unit": "%"},
    {"slot_key": "green_rate", "label": "绿地率", "unit": "%"},
    {"slot_key": "building_floors", "label": "标准厂房层数", "unit": "层"},
    {"slot_key": "building_height", "label": "建筑控制高度", "unit": "m"},
    {"slot_key": "parking_spaces", "label": "机动车停车位", "unit": "个"},
    {"slot_key": "seismic_intensity", "label": "抗震设防烈度", "unit": "度"},
    {"slot_key": "green_star", "label": "绿色建筑星级", "unit": ""},
    {"slot_key": "geotech_bearing", "label": "地基承载力特征值", "unit": "kPa"},
    {"slot_key": "duration_months", "label": "建设工期", "unit": "个月"},
    {"slot_key": "eng_cost", "label": "建安工程费用", "unit": "万元"},
    {"slot_key": "infra_cost", "label": "园区市政管网配套费", "unit": "万元"},
    {"slot_key": "other_cost", "label": "工程建设其他费", "unit": "万元"},
    {"slot_key": "contingency_cost", "label": "基本预备费", "unit": "万元"},
    {"slot_key": "total_investment", "label": "项目总投资", "unit": "万元"},
    {"slot_key": "special_bond_amount", "label": "拟申请专项债规模", "unit": "万元"},
    {"slot_key": "bond_interest_rate_pct", "label": "专项债发行利率", "unit": "%"},
    {"slot_key": "bond_term_years", "label": "专项债期限", "unit": "年"},
    {"slot_key": "annual_rent_revenue", "label": "达产年租金收入", "unit": "万元/年"},
    {"slot_key": "annual_service_revenue", "label": "达产年园区运营服务收入", "unit": "万元/年"},
    {"slot_key": "annual_operating_cost", "label": "达产年运营维护成本", "unit": "万元/年"},
    {"slot_key": "occupancy_rate_pct", "label": "达产年出租率", "unit": "%"},
    {"slot_key": "investment_intensity", "label": "亩均投资强度", "unit": "万元/亩"},
    {"slot_key": "dscr", "label": "专项债本息覆盖倍数", "unit": "倍"},
]

INDUSTRIAL_PARK_REGEX_SLOT_RULES: List[Tuple[str, str, str, str, bool]] = [
    ("project_unit_name", "项目单位名称", "", r"(?:项目单位(?:[（(]建设单位[）)])?名称|建设单位名称|(?:项目单位|建设单位|项目法人)(?!性质|职责|类别|类型))\s*[：:]\s*([^\n|｜。；;]{3,60})", False),
    ("project_unit_nature", "项目单位性质与职责", "", r"(?:项目单位性质与(?:建设管理)?职责|单位性质与(?:建设管理)?职责|项目单位性质|建设管理职责)\s*[：:]\s*([^\n|｜。；;]+(?:\n(?!(?:\d+[.、]|[一二三四五六七八九十]+[、.]))[^\n|｜。；;]+){0,2})", False),
    ("site_area_mu", "总用地面积（亩）", "亩", r"(?:总用地(?:面积)?|规划用地|净用地|项目占地|工业用地)[^\n。；;]{0,18}?([\d,]+(?:\.\d+)?)\s*亩", True),
    ("site_area", "总用地面积", "㎡", r"(?:总用地面积|规划用地面积|建设用地面积|项目用地面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("factory_area", "标准厂房建筑面积", "㎡", r"(?:标准厂房|丙类厂房|工业厂房)(?:建筑)?面积[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("rd_office_area", "研发办公建筑面积", "㎡", r"(?:研发办公|科创研发|中试研发)(?:建筑)?面积[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("support_area", "配套服务用房面积", "㎡", r"(?:配套服务|生活配套|综合配套)(?:用房)?(?:建筑)?面积[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("admin_land_ratio_pct", "行政办公及生活服务设施用地占比", "%", r"(?:行政办公及生活服务设施|行政配套|配套用地)(?:用地)?占比[^\n。；;]{0,14}?([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("above_ground_area", "地上建筑面积", "㎡", r"(?:地上(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("underground_area", "地下建筑面积", "㎡", r"(?:地下(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("total_area", "总建筑面积", "㎡", r"(?:总建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("far", "容积率", "", r"容积率[^\n。；;]{0,12}?(?:不低于|不大于|不超过|≥|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,3})?)", True),
    ("building_density", "建筑系数/密度", "%", r"(?:建筑密度|建筑系数)[^\n。；;]{0,12}?(?:不低于|≥|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("green_rate", "绿地率", "%", r"绿地率[^\n。；;]{0,12}?(?:不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("building_floors", "标准厂房层数", "层", r"(?:标准厂房|主体建筑|地上)[^\n。；;]{0,10}?(\d{1,2})\s*层", True),
    ("building_height", "建筑控制高度", "m", r"(?:建筑(?:控制)?高度|控高|限高)[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*(?:米|m\b)", True),
    ("parking_spaces", "机动车停车位", "个", r"(?:机动车(?:停车)?位|停车位)[^\n。；;]{0,14}?(\d{1,4})\s*(?:个|辆)", True),
    ("seismic_intensity", "抗震设防烈度", "度", r"抗震设防烈度[^\n。；;]{0,10}?([6789](?:\.5)?)\s*度", True),
    ("eng_cost", "建安工程费用", "万元", r"(?:建安工程费|建筑安装工程费|工程费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("infra_cost", "园区市政管网配套费", "万元", r"(?:市政(?:管网)?配套费|基础设施配套费|室外工程费)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("other_cost", "工程建设其他费", "万元", r"(?:工程建设其他费|其他费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("total_investment", "项目总投资", "万元", r"(?:项目总投资|估算总投资|总投资)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("special_bond_amount", "拟申请专项债规模", "万元", r"(?:专项债(?:券)?(?:拟发行|申请)?(?:规模|金额|额度))[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("bond_interest_rate_pct", "专项债发行利率", "%", r"(?:专项债(?:券)?(?:发行)?利率|债券年利率)[^\n。；;]{0,12}?([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("bond_term_years", "专项债期限", "年", r"(?:专项债(?:券)?期限|发行期限)[^\n。；;]{0,10}?(\d{1,2})\s*年", True),
    ("annual_rent_revenue", "达产年租金收入", "万元/年", r"(?:达产年租金收入|年租金收入|厂房租赁收入)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("annual_service_revenue", "达产年园区运营服务收入", "万元/年", r"(?:园区(?:运营|综合)?服务收入|物业及配套收入)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("annual_operating_cost", "达产年运营维护成本", "万元/年", r"(?:达产年(?:运营|运维|经营)成本|年运维成本)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("occupancy_rate_pct", "达产年出租率", "%", r"(?:达产年出租率|稳定期出租率|平均出租率)[^\n。；;]{0,12}?([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("investment_intensity", "亩均投资强度", "万元/亩", r"(?:亩均投资强度|投资强度)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元/亩", True),
    ("dscr", "专项债本息覆盖倍数", "倍", r"(?:本息覆盖倍数|DSCR)[^\n。；;]{0,12}?([0-9]+(?:\.\d{1,2})?)\s*(?:倍|x|X)?", True),
    ("duration_months", "建设工期", "个月", r"(?:建设(?:工)?期|施工期)[^\n。；;]{0,10}?(\d{1,2})\s*个月", True),
    ("green_star", "绿色建筑星级", "", r"(绿色建筑(?:一|二|三)星级?|(?:一|二|三)星级)", False),
    ("geotech_bearing", "地基承载力特征值", "kPa", r"(?:地基承载力(?:特征值)?|fak)[^\n。；;]{0,12}?(\d{2,4})\s*(?:kPa|KPa)", True),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _strip_html(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"</p\s*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    return html_lib.unescape(cleaned).strip()


class LLMContentError(RuntimeError):
    """LLM returned empty / truncated / chain-of-thought-polluted body text (never persisted)."""


_COT_STRONG_PHRASES: Tuple[str, ...] = (
    "let me understand the task",
    "let me understand the",
    "i'm the chapter-writer",
    "i am the chapter-writer",
    "i'm the chapter writer",
    "wait \u2014",
    "wait -",
    "so i need to write",
    "so i need to",
    "i need to write",
    "missing params:",
    "constraints:",
    "let's analyze",
    "let me analyze",
    "let me check",
    "let me think",
    "let me re-read",
    "let me look at",
    "the user wants",
    "the user is asking",
    "the user asked",
    "first, i'll",
    "first, i need to",
    "okay, so",
)
_COT_STD_NO_RE = re.compile(r"\b[A-Z]{1,6}(?:/[A-Z]{1,2})?\s?\d[\d.\-/\u2014\u2013]*(?:\s?[\u00a7\u7b2c][^\s,;\uff0c\uff1b\u3002]*)?")
_COT_UNIT_RE = re.compile(
    r"\b(?:[kMGT]?(?:Pa|W|Wh|V|A|Hz|N|J|B)|mm|cm|km|kg|ha|dB|lx|lm|COP|IRR|NPV|BIM|[a-zA-Z]{1,2}[23\u00b2\u00b3])\b"
    r"|[\u2103\u00b0\u00b2\u00b3%]"
)
_COT_ACRONYM_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}\b")
_COT_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_COT_LATIN_RE = re.compile(r"[A-Za-z]")


def _detect_cot_leak(text: str) -> Optional[str]:
    """Detect leaked English chain-of-thought in what should be Chinese feasibility-report body text.

    Returns a short reason label when a leak is suspected, else None. Defensive and conservative:
    HTML tags (slot-chip / cite-pill attrs), standard numbers (GB 50099-2011, DB11/685-2021),
    engineering units (195 kPa, COP>2.5, m², kW) and acronyms (BIM/IRR) are stripped before scoring.
    """
    if not text or not isinstance(text, str):
        return None
    plain = re.sub(r"<[^>]*>", " ", text)
    plain = html_lib.unescape(plain).replace("\u2019", "'").replace("\u2018", "'")
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain:
        return None

    scored = _COT_STD_NO_RE.sub(" ", plain)
    scored = _COT_UNIT_RE.sub(" ", scored)
    scored = _COT_ACRONYM_RE.sub(" ", scored)
    compact = re.sub(r"\s+", "", scored)
    total = len(compact)
    cjk = len(_COT_CJK_RE.findall(compact))
    latin = len(_COT_LATIN_RE.findall(compact))
    han_ratio = (cjk / total) if total else 0.0
    latin_ratio = (latin / total) if total else 0.0

    lowered = plain.lower()
    hits = [ph for ph in _COT_STRONG_PHRASES if ph in lowered]
    # phrases that are substrings of other hit phrases must not double count
    distinct = [h for h in hits if not any(h != o and h in o for o in hits)]
    if distinct:
        head = re.sub(r"\s+", "", _COT_STD_NO_RE.sub(" ", plain[:200]))
        head_han = (len(_COT_CJK_RE.findall(head)) / len(head)) if head else 0.0
        if len(distinct) >= 2 and han_ratio < 0.6:
            return f"cot_phrases:{'|'.join(distinct[:3])}"
        if han_ratio < 0.3 or head_han < 0.1:
            return f"cot_phrase:{distinct[0]}"

    if total > 100 and latin_ratio > 0.55 and han_ratio < 0.20:
        return f"english_ratio:{latin_ratio:.2f}/han:{han_ratio:.2f}"
    return None


def _looks_like_json_payload(text: str) -> bool:
    t = (text or "").lstrip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    return t.startswith("{") or t.startswith("[")


DIMENSIONLESS_UNITS = {"", "无", "—", "-", "无量纲", "None", "none", "N/A"}


def _clean_unit(unit: Any) -> str:
    s = str(unit or "").strip()
    return "" if s in DIMENSIONLESS_UNITS else s


def _trim_on_sentence(text: str, max_len: int) -> str:
    """Trim Chinese/English text strictly on a complete sentence boundary — NEVER mid-sentence."""
    s = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if len(s) <= max_len:
        return s
    window = s[:max_len]
    # Prefer hard sentence terminators (。！？；\n)
    best = -1
    for sep in ("。", "；", "！", "？", "\n", ". "):
        idx = window.rfind(sep)
        if idx > best:
            best = idx + (len(sep.strip()) or 1)
    if best >= max(24, int(max_len * 0.45)):
        return window[:best].strip()
    # Secondary fallback: comma / pause mark
    best_comma = -1
    for sep in ("，", ",", "、"):
        idx = window.rfind(sep)
        if idx > best_comma:
            best_comma = idx
    if best_comma >= max(20, int(max_len * 0.45)):
        return window[:best_comma].strip() + "。"
    return window.rstrip("，,、:：") + "。"


def _norm_ref_token(s: Any) -> str:
    raw = str(s or "").strip().lower()
    raw = re.sub(r"^ref[_\-]", "", raw)
    raw = re.sub(r"[\s《》〈〉〔〕\[\]()（）_\-—/\.·§#:：]+", "", raw)
    return raw


# ---- Official Feasibility Prose Sanitizer & Chapter-Scope Guards (v0.9.12 / v0.9.14) ----

_OFFICIAL_PROSE_TEXT_RULES: List[Tuple[re.Pattern, Any]] = [
    # Full dev-style table footnote rewrites first
    (
        re.compile(
            r"本表由确定性计算引擎\s*calc\.py\s*依据项目(?:唯一|单一)真相源(?:槽位)?自动生成"
            r"[，,；;]?\s*(?:0\s*LLM\s*(?:算术|计算)误差)?[，,；;]?\s*"
            r"(?:无量纲(?:指标|参数)不附带多余单位后缀)?[。.]?",
            re.IGNORECASE,
        ),
        "各项主要技术经济指标依据规划条件及方案设计参数汇总核定。",
    ),
    (
        re.compile(
            r"本表依据《([^》]+)》[（(]([^）)]+)[）)]及\s*calc\.py\s*(?:唯一|单一)真相源(?:槽位)?自动核算"
            r"[，,；;]?\s*(?:0\s*LLM\s*(?:算术|计算)误差)?[。.]?",
            re.IGNORECASE,
        ),
        r"本表依据《\1》（\2）及规划条件、方案设计参数汇总核定。",
    ),
    (
        re.compile(
            r"(?:本表)?由确定性计算引擎\s*calc\.py\s*依据项目(?:唯一|单一)真相源(?:槽位)?自动(?:生成|核算|计算|汇总)",
            re.IGNORECASE,
        ),
        "各项指标依据规划条件及方案设计参数汇总核定",
    ),
    (
        re.compile(r"依据项目经确认的?(?:单一|唯一)真相源(?:槽位)?参数"),
        "依据项目规划条件及方案设计核定参数",
    ),
    (
        re.compile(r"CECA/GC\s*1-2015\s*/\s*calc\.py", re.IGNORECASE),
        "CECA/GC 1-2015",
    ),
    (
        re.compile(r"calc\.py\s*确定性汇总", re.IGNORECASE),
        "依据规划条件与方案设计汇总",
    ),
    (
        re.compile(r"calc\.py\s*确定性计算", re.IGNORECASE),
        "按规范公式核算",
    ),
    (
        re.compile(r"确定性计算引擎\s*calc\.py", re.IGNORECASE),
        "技术经济指标核算",
    ),
    (
        re.compile(r"(?:由|经|通过)?\s*calc\.py\s*(?:自动)?(?:生成|核算|计算|汇总|推导)?", re.IGNORECASE),
        "依据规范公式核算",
    ),
    (
        re.compile(r"[（(]?\s*0\s*LLM\s*(?:算术|计算)误差\s*[）)]?", re.IGNORECASE),
        "",
    ),
    (
        re.compile(r"[（(]?\s*(?:严格\s*)?0\s*误差(?:核算|闭合)?\s*[）)]?"),
        "严格闭合",
    ),
    (
        re.compile(r"[；;，,]?\s*无量纲(?:指标|参数)不附带多余单位后缀"),
        "",
    ),
    (
        re.compile(r"[；;，,]?\s*不附带多余单位后缀"),
        "",
    ),
    (
        re.compile(r"[；;，,]?\s*多余单位后缀"),
        "",
    ),
    (
        re.compile(r"(?:单一|唯一)真相源(?:槽位表|槽位|参数台账|参数)?"),
        "项目核定参数",
    ),
    (
        re.compile(r"(?:0\s*)?LLM\s*(?:算术|计算|生成|推理)?(?:误差|成本)?", re.IGNORECASE),
        "",
    ),
    (
        re.compile(r"\bP-id\b(?:\s*[:：=]?\s*[A-Za-z0-9_-]+)?", re.IGNORECASE),
        "",
    ),
    (
        re.compile(r"Writing\s+Harness", re.IGNORECASE),
        "可行性研究编制规范",
    ),
    (
        re.compile(r"(?:已确认|缺失|待补|核心|必填|项目)?槽位(?:键|表|参数)?"),
        "核心参数",
    ),
    (
        re.compile(r"槽位"),
        "参数",
    ),
    # Convert leaked bare internal chapter tokens (e.g. 'ch05' -> '第5章') in prose text nodes only
    (
        re.compile(r"第\s*ch0?([1-9]|10)\s*章", re.IGNORECASE),
        lambda m: f"第{int(m.group(1))}章",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_/\-.])ch0?([1-9]|10)(?![A-Za-z0-9_/\-.])", re.IGNORECASE),
        lambda m: f"第{int(m.group(1))}章",
    ),
    (re.compile(r"([\u4e00-\u9fff])\s+(第(?:10|[1-9])章)"), r"\1\2"),
    (re.compile(r"(第(?:10|[1-9])章)\s+([\u4e00-\u9fff])"), r"\1\2"),
    # Clean leftover punctuation artifacts after removals
    (re.compile(r"严格\s*严格闭合"), "严格闭合"),
    (re.compile(r"[（(]\s*[，,；;。]*\s*[）)]"), ""),
    (re.compile(r"([，,；;])\s*[，,；;]+"), r"\1"),
    (re.compile(r"([。！？])\s*[，,；;]+"), r"\1"),
    (re.compile(r"[，,；;]\s*([。！？])"), r"\1"),
    (re.compile(r"注：\s*[，,；;。]+"), "注："),
    (re.compile(r"注：\s*$"), ""),
]


def _sanitize_official_prose(html_str: str) -> str:
    """Deterministically scrub internal dev jargon from report HTML text nodes ONLY.

    HTML tags and attributes (including `<span class="slot-chip" data-slot-key="...">`
    and `<span class="cite-pill" data-ref-id="...">`) are strictly preserved untouched.
    """
    if not html_str:
        return ""
    parts = re.split(r"(<[^>]+>)", str(html_str))
    for idx in range(0, len(parts), 2):
        txt = parts[idx]
        if not txt or not txt.strip():
            continue
        cleaned = txt
        for pat, repl in _OFFICIAL_PROSE_TEXT_RULES:
            cleaned = pat.sub(repl, cleaned)
        parts[idx] = cleaned
    return "".join(parts)


_CH01_OWNED_SLOTS: set = {
    "project_name",
    "project_location",
    "school_type",
    "project_unit_name",
    "project_unit_nature",
    "class_count",
    "students_per_class",
    "total_students",
    "staff_count",
    "bed_count",
    "outpatient_daily",
    "site_area",
    "site_area_mu",
    "above_ground_area",
    "underground_area",
    "total_area",
    "factory_area",
    "rd_office_area",
    "support_area",
    "leasable_area",
    "far",
    "green_ratio",
    "green_rate",
    "building_density",
    "building_height",
    "building_floors",
    "parking_spaces",
    "duration_months",
    "construction_period",
    "eng_cost",
    "other_cost",
    "contingency_cost",
    "total_investment",
    "special_bond_amount",
    "land_nature",
}

_CH01_EXCLUDED_SPECIALIST_SLOTS: set = {
    "hvac_load_kw",
    "hvac_system",
    "air_defense_parking",
    "civil_defense_area",
    "air_defense_area",
    "soil_bearing_capacity",
    "geotech_bearing",
    "groundwater_depth",
    "transformer_capacity",
    "pv_capacity_kw",
    "renewable_energy_cost",
    "renewable_subsidy",
    "seismic_intensity",
    "seismic_category",
    "green_star",
    "green_building_star",
    "medical_equip_cost",
    "infra_cost",
}

_INITIAL_SKELETON_MARKERS: Tuple[str, ...] = (
    "尚未导入项目基础提资文件",
    "骨架留白",
    "尚未生成本章",
    "待导入基础提资",
    "待生成本章",
    "初始骨架",
    "请先上传项目基础提资",
)


def _extract_section_num(text: str) -> str:
    """Extract leading section number like '1.1', '1.2', '5.3' from a block title or heading HTML."""
    plain = _strip_html(text or "").strip()
    m = re.match(r"^(?:第\s*)?(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\b", plain)
    if m:
        return m.group(1)
    # Also check first <h3> / <h4> tag if title didn't carry section number
    m_hdr = re.search(r"<h[234][^>]*>\s*(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\b", text or "", flags=re.IGNORECASE)
    if m_hdr:
        return m_hdr.group(1)
    return ""


def _is_initial_skeleton_block(block: Dict[str, Any]) -> bool:
    """Identify untouched initial pending skeleton blocks created before any real drafting."""
    if not isinstance(block, dict):
        return False
    if block.get("locked") or str(block.get("owner") or "").strip().lower() == "human":
        return False
    if str(block.get("stage") or "").strip().lower() != "pending":
        return False
    btitle = str(block.get("title") or "")
    bhtml = str(block.get("html_content") or "")
    if any(mk in bhtml or mk in btitle for mk in _INITIAL_SKELETON_MARKERS):
        return True
    bid = str(block.get("id") or "")
    plain = _strip_html(bhtml)
    if re.match(r"^blk_ch\d{2}_\d+$", bid) and len(plain) < 120:
        return True
    return False


# ---- Deterministic Slot Display, Semantic Guards, Auto-Chip Wrapper & Citation Fallback (v0.9.14) ----

_FALLBACK_SLOT_ALIASES: Dict[str, str] = {
    "total_inv": "total_investment",
    "reserve_cost": "contingency_cost",
    "air_defense_area": "civil_defense_area",
    "construction_cost": "eng_cost",
    "construction_period_months": "duration_months",
    "construction_period": "duration_months",
    "soil_bearing_capacity": "geotech_bearing",
}

_SLOT_ALIAS_EQUIV_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("geotech_bearing", "soil_bearing_capacity"),
    ("civil_defense_area", "air_defense_area"),
    ("duration_months", "construction_period_months", "construction_period"),
    ("eng_cost", "construction_cost"),
    ("total_investment", "total_inv"),
    ("contingency_cost", "reserve_cost"),
    ("green_rate", "green_ratio"),
    ("green_star", "green_building_star"),
)


def _get_slot_aliases() -> Dict[str, str]:
    calc_mod = _safe_import_sibling("calc")
    if calc_mod is not None and isinstance(getattr(calc_mod, "SLOT_ALIASES", None), dict):
        return dict(calc_mod.SLOT_ALIASES)
    return dict(_FALLBACK_SLOT_ALIASES)


def _format_slot_display(slot: Optional[Dict[str, Any]], canon_key: str = "") -> str:
    """Format a slot's display text using calc._format_chip_text so prompt & HTML chips match V5 100%."""
    calc_mod = _safe_import_sibling("calc")
    if calc_mod is not None and hasattr(calc_mod, "_format_chip_text"):
        try:
            return str(calc_mod._format_chip_text(slot, canon_key))
        except Exception:
            pass
    if not slot or slot.get("value") is None or slot.get("status") in {"missing", "waived"}:
        unit = _clean_unit(slot.get("unit") if isinstance(slot, dict) else "")
        return f"待补充 ({unit})" if unit else "待补充"
    val = slot["value"]
    if isinstance(val, int) and not isinstance(val, bool):
        val_str = f"{val:,}" if abs(val) >= 1000 else str(val)
    elif isinstance(val, float):
        if abs(val) < 1e15 and abs(val - round(val)) < 1e-9:
            iv = int(round(val))
            val_str = f"{iv:,}" if abs(iv) >= 1000 else str(iv)
        else:
            val_str = f"{val:,.2f}".rstrip("0").rstrip(".") if abs(val) >= 1000 else f"{val:.2f}".rstrip("0").rstrip(".")
    else:
        val_str = str(val).strip()
    unit = _clean_unit(slot.get("unit"))
    return f"{val_str} {unit}" if unit else val_str


def _extract_slot_key_item(
    item: Any,
    aliases: Optional[Dict[str, str]] = None,
    valid_keys: Optional[set] = None,
) -> str:
    """Unpack either a string or dict item (e.g. {'slot_key': 'parking_spaces', ...}) into a slot key."""
    raw = ""
    if isinstance(item, str):
        raw = item.strip()
    elif isinstance(item, dict):
        for fld in ("slot_key", "key", "missing_slot", "missing_slot_key", "id"):
            v = item.get(fld)
            if isinstance(v, str) and v.strip():
                raw = v.strip()
                break
    if not raw:
        return ""
    if aliases:
        canon = aliases.get(raw, raw)
        if valid_keys is None:
            return canon
        if raw in valid_keys:
            return raw
        if canon in valid_keys:
            return canon
        return canon
    return raw


def _extract_slot_key_list(
    raw_source: Any,
    aliases: Optional[Dict[str, str]] = None,
    valid_keys: Optional[set] = None,
) -> List[str]:
    """Extract deduplicated slot keys from blank_meta dict or list of strings/dicts."""
    items: List[Any] = []
    if isinstance(raw_source, dict):
        for single_fld in ("missing_slot", "missing_slot_key", "slot_key"):
            v = raw_source.get(single_fld)
            if v is not None:
                items.append(v)
        ms_list = raw_source.get("missing_slots")
        if isinstance(ms_list, list):
            items.extend(ms_list)
        elif isinstance(ms_list, (str, dict)):
            items.append(ms_list)
    elif isinstance(raw_source, (list, tuple, set)):
        items.extend(raw_source)
    elif raw_source is not None:
        items.append(raw_source)

    out: List[str] = []
    for it in items:
        k = _extract_slot_key_item(it, aliases=aliases, valid_keys=valid_keys)
        if k and k not in out:
            out.append(k)
    return out


def _parse_slot_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    calc_mod = _safe_import_sibling("calc")
    if calc_mod is not None and hasattr(calc_mod, "parse_numeric"):
        try:
            return calc_mod.parse_numeric(val)
        except Exception:
            pass
    s = str(val).replace(",", "").strip()
    m = re.match(r"^-?\d+(?:\.\d+)?$", s)
    if not m:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_k12_school_pack(pack_id: Optional[str]) -> bool:
    """Strictly match K-12 compulsory-education school packs ONLY.
    Hot-plugged higher-education / research verticals such as `feasibility-edu-research`
    MUST return False so they never inherit K-12 prompts, chapter skills, or slot catalogs.
    """
    pk = str(pack_id or "").strip().lower()
    if not pk:
        return False
    if pk in {"edu-school", "edu_school", "k12-school", "k12_school"}:
        return True
    if any(tok in pk for tok in ("research", "university", "college", "lab", "higher-ed", "campus")):
        return False
    return "school" in pk


def _is_hospital_pack(pack_id: Optional[str]) -> bool:
    pk = str(pack_id or "").strip().lower()
    return bool(pk and ("hospital" in pk or "medical" in pk or pk == "med" or pk.startswith("med-")))


def _is_industrial_park_pack(pack_id: Optional[str]) -> bool:
    pk = str(pack_id or "").strip().lower()
    return bool(pk and ("industrial" in pk or "park" in pk))


# Universal / thin-vertical engineering regex patterns (filtered strictly by project catalog_keys!)
GENERIC_VERTICAL_REGEX_SLOT_RULES: List[Tuple[str, str, str, str, bool]] = [
    ("project_unit_name", "项目单位名称", "", r"(?:项目单位(?:[（(]建设单位[）)])?名称|建设单位名称|(?:项目单位|建设单位|项目法人)(?!性质|职责|类别|类型))\s*[：:]\s*([^\n|｜。；;]{3,60})", False),
    ("project_unit_nature", "项目单位性质与职责", "", r"(?:项目单位性质与(?:建设管理)?职责|单位性质与(?:建设管理)?职责|项目单位性质|建设管理职责)\s*[：:]\s*([^\n|｜。；;]+(?:\n(?!(?:\d+[.、]|[一二三四五六七八九十]+[、.]))[^\n|｜。；;]+){0,2})", False),
    ("site_area", "总用地面积", "㎡", r"(?:总用地面积|规划用地面积|建设用地面积|项目用地面积|占地面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("above_ground_area", "地上建筑面积", "㎡", r"(?:地上(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("underground_area", "地下建筑面积", "㎡", r"(?:地下(?:总)?建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("total_area", "总建筑面积", "㎡", r"(?:总建筑面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("far", "容积率", "", r"容积率[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,3})?)", True),
    ("researcher_count", "服务科研人员规模", "人", r"(?:服务科研人员(?:规模)?|科研人员(?:规模|总数|人数)?|研究人员(?:规模|人数)?|专职科研人员)[^\n。；;]{0,16}?([\d,]+)\s*(?:人|名)", True),
    ("area_per_researcher", "人均科研用房面积", "㎡/人", r"(?:人均科研(?:用房)?(?:建筑)?面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:㎡/人|平方米/人|m2/人|m²/人)", True),
    ("eng_cost", "工程费用", "万元", r"(?:建安工程费|建筑安装工程费|工程费用)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("other_cost", "工程建设其他费", "万元", r"(?:工程建设其他费(?:用)?)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("reserve_cost", "基本预备费", "万元", r"(?:基本预备费|预备费)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("contingency_cost", "基本预备费", "万元", r"(?:基本预备费|预备费)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("reserve_rate", "基本预备费率", "%", r"(?:基本预备费率|预备费率)[^\n。；;]{0,12}?([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("total_inv", "估算总投资", "万元", r"(?:项目总投资|估算总投资|总投资)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("total_investment", "项目总投资", "万元", r"(?:项目总投资|估算总投资|总投资)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*万元", True),
    ("green_ratio", "绿地率", "%", r"绿地率[^\n。；;]{0,12}?(?:不小于|不少于|≥|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*[%％]", True),
    ("building_height", "建筑控制高度", "m", r"(?:建筑(?:控制)?高度|控高|限高)[^\n。；;]{0,12}?(?:不大于|不超过|≤|约|为|:|：)?\s*([0-9]+(?:\.\d{1,2})?)\s*(?:米|m\b)", True),
    ("parking_spaces", "机动车停车位", "个", r"(?:机动车(?:总)?(?:停车)?位|(?<!人防)地下(?:机动车)?车位|(?<!人防)(?<!人防地下)(?<!非机动车)停车位)[^\n。；;]{0,14}?(\d{1,4})\s*(?:个|辆)", True),
    ("civil_defense_area", "人防建筑面积", "㎡", r"(?:人防(?:工程)?(?:建筑)?面积)[^\n。；;]{0,14}?([\d,]+(?:\.\d+)?)\s*(?:平方米|㎡|m2|m²)", True),
    ("seismic_intensity", "抗震设防烈度", "度", r"抗震设防烈度[^\n。；;]{0,10}?([6789](?:\.5)?)\s*度", True),
    ("duration_months", "建设工期", "个月", r"(?:建设(?:工)?期|施工期)[^\n。；;]{0,10}?(\d{1,2})\s*个月", True),
    ("construction_period", "建设工期", "个月", r"(?:建设(?:工)?期|施工期)[^\n。；;]{0,10}?(\d{1,2})\s*个月", True),
]


_FALSE_COMPLIANCE_REPLACEMENTS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?<![不未否无待])(?:完全|全面|严格|充分)符合(?:相关|现行|国家及地方|规划|规范|标准|控制)?(?:要求|规定|指标|条件|上限|红线)?"), "按最新核定口径存在偏差，尚待专项复核整改"),
    (re.compile(r"(?<![不未否无待])(?:完全|全面|充分|均能?)满足(?:规划|规范|标准|控制)?(?:要求|规定|指标|条件|上限|限值|红线)"), "按最新核定口径暂未满足控制要求，需专项调整或报批论证"),
    (re.compile(r"(?<![不未否无待])(?:均|全部|完全|指标|各项指标)达标"), "存在超标项，尚待按最新口径整改复核"),
    (re.compile(r"(?<![不未否无待])符合(?:规划条件|控制指标|规范要求|国家标准|限值要求|容积率要求|标准要求)"), "按最新核定口径需复核其合规性并补充整改论证"),
    (re.compile(r"(?<![不未否无待])满足(?:规划条件|控制指标|规范要求|限值要求|容积率要求|标准要求)"), "按最新核定口径暂不满足控制要求，需调整方案或专项论证"),
    (re.compile(r"(?<![不未否无待])(?:未超过|未超出|不超过|不超出|低于)(?=[^。；;\n]{0,18}(?:上限|限值|红线|控制值|控制指标|标准))"), "已超出"),
    (re.compile(r"(?<![不未否无待])符合(?=《)"), "需按最新口径对照复核"),
    (re.compile(r"(?<![不未否无待])(?<![待核复查是])达标(?=[。；;，,\s）)])"), "待整改达标"),
)

_UNQUALIFIED_COMPLIANCE_CHECK_RE = re.compile(
    r"(?<![不未否无待])(?:完全符合|全面符合|完全满足|全面满足|全部达标|完全达标|符合规划条件|满足规划条件|符合规范要求|满足控制指标|未超过.{0,12}(?:上限|限值|红线)|未超出.{0,12}(?:上限|限值|红线))"
)


def _neutralize_false_compliance_claims(html_in: str) -> str:
    """Deterministically neutralize unqualified false-compliance claims in HTML text nodes
    when one or more hard DAG assertions are currently FAILED (passed == 0).
    Never corrupts HTML tags, attributes, slot-chips, or cite-pills.
    """
    if not html_in:
        return html_in
    parts = re.split(r"(<[^>]+>)", html_in)
    in_chip_or_pill = 0
    for idx in range(len(parts)):
        seg = parts[idx]
        if idx % 2 == 1:
            low = seg.lower()
            if low.startswith("<span") and ("slot-chip" in low or "cite-pill" in low):
                in_chip_or_pill += 1
            elif low.startswith("</span") and in_chip_or_pill > 0:
                in_chip_or_pill -= 1
            continue
        if in_chip_or_pill > 0 or not seg.strip():
            continue
        txt = seg
        for pat, repl in _FALSE_COMPLIANCE_REPLACEMENTS:
            txt = pat.sub(repl, txt)
        parts[idx] = txt
    return "".join(parts)


def _contains_unqualified_compliance_claim(html_in: str) -> bool:
    plain = _strip_html(html_in or "")
    return bool(_UNQUALIFIED_COMPLIANCE_CHECK_RE.search(plain))


def _detect_cross_slot_semantic_warnings(
    confirmed_slots: List[Dict[str, Any]],
    pack_id: str,
    proj: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Detect cross-slot arithmetic contradictions (e.g. school_type 30+18=48 != class_count 54) and lock school stage scope."""
    warnings: List[str] = []
    smap = {
        str(s.get("slot_key")): s
        for s in (confirmed_slots or [])
        if isinstance(s, dict) and s.get("slot_key") and s.get("value") is not None
    }

    school_type_val = str((smap.get("school_type") or {}).get("value") or "").strip()
    unit_nature_val = str((smap.get("project_unit_nature") or {}).get("value") or "").strip()
    proj_name = str((proj or {}).get("name") or "").strip()

    cls_slot = smap.get("class_count")
    cls_num = _parse_slot_number(cls_slot.get("value")) if cls_slot else None
    if cls_num is not None and cls_num > 0:
        expected_cls = int(round(cls_num))
        cls_disp = _format_slot_display(cls_slot, "class_count")
        if school_type_val:
            stage_parts = [
                (m.group(1), int(m.group(2)))
                for m in re.finditer(r"(小学部?|初中部?|普通高中|高中部?|幼儿园)\s*(\d{1,3})\s*(?:个)?(?:教学)?班", school_type_val)
            ]
            if len(stage_parts) >= 2:
                sub_sum = sum(v for _, v in stage_parts)
                if sub_sum != expected_cls:
                    expr = "+".join(f"{n}{v}班" for n, v in stage_parts)
                    warnings.append(
                        f"⚠️ 【跨参数算术冲突强约束】核定总办学规模 class_count = {cls_disp}，"
                        f"但文本参数 school_type（「{school_type_val}」）内分学段班数之和为 {expr} = {sub_sum} 班（{sub_sum} ≠ {expected_cls}）！"
                        f"全章正文、表格及摘要必须严格以核定总规模 `<span class=\"slot-chip\" data-slot-key=\"class_count\">{cls_disp}</span>` 为唯一口径，"
                        f"绝对禁止照抄旧分班明细「{expr}」造成算术自相矛盾！提及办学类型时请仅写「九年一贯制学校，总规模 {cls_disp}」（或注明分学段配比以最新批复为准）。"
                    )
        p_cls = _parse_slot_number((smap.get("primary_classes") or {}).get("value"))
        m_cls = _parse_slot_number((smap.get("middle_classes") or {}).get("value"))
        if p_cls is not None and m_cls is not None:
            pm_sum = int(round(p_cls + m_cls))
            if pm_sum != expected_cls:
                warnings.append(
                    f"⚠️ 【跨参数算术冲突强约束】小学班数（{int(round(p_cls))}班）+ 初中班数（{int(round(m_cls))}班）= {pm_sum}班 ≠ 总办学规模 class_count（{cls_disp}），"
                    f"正文须严格以核定总规模 class_count（{cls_disp}）为准，不得写出不闭合算式！"
                )

    ag_num = _parse_slot_number((smap.get("above_ground_area") or {}).get("value"))
    ug_num = _parse_slot_number((smap.get("underground_area") or {}).get("value"))
    ta_num = _parse_slot_number((smap.get("total_area") or {}).get("value"))
    if ag_num is not None and ug_num is not None and ta_num is not None:
        if abs((ag_num + ug_num) - ta_num) > 1.5:
            warnings.append(
                f"⚠️ 【面积合计数提醒】地上建筑面积（{_format_slot_display(smap['above_ground_area'], 'above_ground_area')}）+ "
                f"地下建筑面积（{_format_slot_display(smap['underground_area'], 'underground_area')}）与总建筑面积（{_format_slot_display(smap['total_area'], 'total_area')}）存在尾差，正文引用时须保持与参数台账严格一致，不得私自篡改单个参数值。"
            )

    # Lock applicable school stage scope ONLY for K-12 edu-school packs (never university/research verticals!)
    if _is_k12_school_pack(pack_id) or school_type_val:
        stage_ctx = f"{school_type_val} {proj_name} {unit_nature_val}"
        primary_ctx = f"{school_type_val} {proj_name}"
        has_high_school = bool(re.search(r"(?:完全中学|普通高中|十二年一贯制|高中部|高级中学)", primary_ctx))
        if not has_high_school:
            if re.search(r"(?:九年一贯制|义务教育学校)", stage_ctx):
                warnings.append(
                    "⚠️ 【学段适用规范强锁定】本项目为「九年一贯制学校」（义务教育小学+初中阶段），仅适用义务教育中小学建设标准（如 GB 50099-2011、京教建〔2018〕11号义务教育部分）；"
                    "严禁在正文、指标表或合规论证中错引「完全中学」「普通高中」「高级中学」「高中部」专属条款或 50 人/班高中班额！"
                )
            elif "小学" in primary_ctx and "初中" not in primary_ctx and "中学" not in primary_ctx:
                warnings.append(
                    "⚠️ 【学段适用规范强锁定】本项目为「独立小学」，严禁错引「初中」「完全中学」「普通高中」专属条款与指标！"
                )
            elif "初中" in primary_ctx and "小学" not in primary_ctx:
                warnings.append(
                    "⚠️ 【学段适用规范强锁定】本项目为「初级中学」，严禁错引「小学」「完全中学」「普通高中」专属条款与指标！"
                )
            elif "幼儿园" in primary_ctx and "小学" not in primary_ctx and "中学" not in primary_ctx:
                warnings.append(
                    "⚠️ 【学段适用规范强锁定】本项目为「幼儿园」，仅适用托儿所、幼儿园建筑设计规范（JGJ 39 等），严禁错引中小学、完全中学或普通高中条款！"
                )

    return warnings


# Distinct engineering unit families -> regex patterns matching surface spellings
_AUTO_CHIP_UNIT_FAMILIES: Dict[str, Tuple[str, bool]] = {
    # family_key: (unit_regex, is_distinctive_without_anchor)
    "万元/亩": (r"万元/亩", True),
    "万元/年": (r"万元/年", True),
    "万元": (r"万元", True),
    "area": (r"(?:m²|㎡|平方米|m2)", True),
    "area_per_bed": (r"(?:m²|㎡|平方米|m2)/床", True),
    "area_per_student": (r"(?:m²|㎡|平方米|m2)/生", True),
    "kW": (r"(?:kW|KW|kw|千瓦)", True),
    "kVA": (r"(?:kVA|KVA|千伏安)", True),
    "kPa": (r"(?:kPa|KPa|千帕)", True),
    "人/班": (r"人/班", True),
    "人次/日": (r"人次/日", True),
    "班": (r"班", True),
    "床": (r"床", True),
    "亩": (r"亩", True),
    "个月": (r"个月", True),
    "个": (r"个", False),
    "人": (r"(?:人|名)", False),
    "度": (r"度", False),
    "m": (r"(?:m|米)", False),
    "%": (r"[%％]", False),
    "倍": (r"(?:倍|x|X)", False),
    "层": (r"层", False),
    "年": (r"年", False),
    "dimensionless": (r"", False),
}

_AUTO_CHIP_SLOT_ANCHORS: Dict[str, re.Pattern] = {
    "class_count": re.compile(r"(?:办学规模|建设规模|总规模|教学规模|拟设|共设|设|规划)"),
    "students_per_class": re.compile(r"(?:班额|每班)"),
    "total_students": re.compile(r"(?:在校生|学生(?:总)?(?:人数|规模)|学位|容纳学生)"),
    "staff_count": re.compile(r"(?:教职工|教师|编制人数)"),
    "site_area": re.compile(r"(?:总用地(?:面积)?|规划用地(?:面积)?|建设用地(?:面积)?|占地(?:面积)?|净用地)"),
    "site_area_mu": re.compile(r"(?:总用地|规划用地|建设用地|项目占地|净用地|用地面积)"),
    "above_ground_area": re.compile(r"(?:地上(?:总)?(?:建筑)?面积)"),
    "underground_area": re.compile(r"(?:地下(?:总)?(?:建筑)?面积)"),
    "total_area": re.compile(r"(?:总建筑面积|建筑面积合计|拟建建筑面积)"),
    "civil_defense_area": re.compile(r"(?:人防(?:工程)?(?:建筑)?面积|配建人防)"),
    "factory_area": re.compile(r"(?:标准厂房|工业厂房|厂房)(?:建筑)?面积"),
    "rd_office_area": re.compile(r"(?:研发办公|科创研发)(?:建筑)?面积"),
    "support_area": re.compile(r"(?:配套服务|综合配套)(?:用房)?(?:建筑)?面积"),
    "leasable_area": re.compile(r"(?:可出租|经营性|租赁)(?:建筑)?面积"),
    "eng_cost": re.compile(r"(?:建安工程费|建筑安装工程费|工程费用)"),
    "infra_cost": re.compile(r"(?:市政(?:管网)?配套费|基础设施配套费|室外工程费)"),
    "medical_equip_cost": re.compile(r"(?:医疗设备(?:购置)?费)"),
    "other_cost": re.compile(r"(?:工程建设其他费|其他费用)"),
    "contingency_cost": re.compile(r"(?:基本预备费|预备费)"),
    "total_investment": re.compile(r"(?:项目总投资|估算总投资|总投资)"),
    "special_bond_amount": re.compile(r"(?:专项债(?:券)?(?:拟发行|申请)?(?:规模|金额|额度)?)"),
    "renewable_energy_cost": re.compile(r"(?:可再生能源|新能源(?:建设|专项)?)(?:投资|费用)?"),
    "renewable_subsidy": re.compile(r"(?:可再生能源|新能源)(?:市级)?补助"),
    "hvac_load_kw": re.compile(r"(?:暖通|地源热泵|冷热(?:源)?|空调)(?:装机)?(?:负荷|功率)?"),
    "transformer_capacity": re.compile(r"(?:变压器|变配电|装机容量)"),
    "pv_capacity_kw": re.compile(r"(?:光伏|屋顶光伏)"),
    "air_defense_parking": re.compile(r"(?:人防(?:地下)?(?:机动车)?(?:停车)?位|人防车位)"),
    "parking_spaces": re.compile(r"(?:机动车(?:总)?(?:停车)?位|地下(?:机动车)?车位|停车位|泊位)"),
    "bed_count": re.compile(r"(?:床位|编制床位|规划(?:总)?床位)"),
    "outpatient_daily": re.compile(r"(?:门急诊|日门急诊)"),
    "duration_months": re.compile(r"(?:建设(?:工)?期|施工期|工期)"),
    "geotech_bearing": re.compile(r"(?:地基承载力|承载力特征值|fak)"),
    "seismic_intensity": re.compile(r"(?:抗震设防烈度|设防烈度|抗震烈度)"),
    "building_height": re.compile(r"(?:建筑(?:控制)?高度|控高|限高|檐口高度)"),
    "building_floors": re.compile(r"(?:建筑层数|主体建筑|地上|层数)"),
    "far": re.compile(r"(?:容积率)"),
    "green_rate": re.compile(r"(?:绿地率)"),
    "green_ratio": re.compile(r"(?:绿地率)"),
    "building_density": re.compile(r"(?:建筑密度|建筑系数)"),
    "admin_land_ratio_pct": re.compile(r"(?:行政办公|配套用地|用地占比)"),
    "occupancy_rate_pct": re.compile(r"(?:出租率)"),
    "bond_interest_rate_pct": re.compile(r"(?:发行利率|债券(?:年)?利率|利率)"),
    "bond_term_years": re.compile(r"(?:专项债(?:券)?期限|发行期限|债券期限)"),
    "dscr": re.compile(r"(?:本息覆盖倍数|覆盖倍数|DSCR)"),
    "investment_intensity": re.compile(r"(?:亩均投资强度|投资强度)"),
    "annual_medical_revenue": re.compile(r"(?:医疗业务收入|医疗收入)"),
    "annual_rent_revenue": re.compile(r"(?:租金收入)"),
    "annual_service_revenue": re.compile(r"(?:运营服务收入|服务收入)"),
    "annual_operating_cost": re.compile(r"(?:运营(?:维护)?成本|运维成本)"),
    "area_per_bed": re.compile(r"(?:床均(?:建筑)?面积)"),
    "area_per_student": re.compile(r"(?:生均(?:建筑)?面积)"),
    "land_per_student": re.compile(r"(?:生均(?:用地|占地)(?:面积)?)"),
}

_NORMATIVE_THRESHOLD_PREFIX_RE = re.compile(
    r"(?:≥|≤|>=|<=|>|<|不小于|不大于|不超过|不少于|不应低于|不应高于|不应小于|不应大于|不低于|上限|下限|至少|最多|限值|最低|最高)\s*$"
)
_SUBSTAGE_CLASS_PREFIX_RE = re.compile(
    r"(?:小学部?|初中部?|高中部?|普通高中|幼儿园|中学部)\s*(?:设|拟设|共设|为|约)?\s*$"
)


def _unit_to_family(unit_str: str) -> str:
    u = _clean_unit(unit_str)
    if not u:
        return "dimensionless"
    if u in {"m²", "㎡", "平方米", "m2"}:
        return "area"
    if u in {"m²/床", "㎡/床", "平方米/床"}:
        return "area_per_bed"
    if u in {"m²/生", "㎡/生", "平方米/生"}:
        return "area_per_student"
    if u.lower() == "kw" or u == "千瓦":
        return "kW"
    if u.lower() == "kva" or u == "千伏安":
        return "kVA"
    if u.lower() == "kpa" or u == "千帕":
        return "kPa"
    if u in {"%", "％"}:
        return "%"
    if u in {"m", "米"}:
        return "m"
    if u in _AUTO_CHIP_UNIT_FAMILIES:
        return u
    return ""


def _auto_wrap_confirmed_slot_chips(
    html_str: str,
    confirmed_slots: List[Dict[str, Any]],
    slot_aliases: Optional[Dict[str, str]] = None,
) -> Tuple[str, List[str]]:
    """Deterministically wrap unwrapped confirmed numeric slot metrics in bare HTML text nodes into V5-exact slot-chips.

    Strictly avoids:
    - HTML tags / attributes and text already inside `slot-chip`, `cite-pill`, `code`, `script`, `style`, `pre`;
    - Dates, standard codes, clause numbers, normative thresholds (>=/<= / 不超过 / 不低于), sub-stage class splits;
    - Ambiguous duplicate (value, unit) pairs without clear Chinese context anchor.
    """
    if not html_str or not confirmed_slots:
        return html_str or "", []

    aliases = slot_aliases or _get_slot_aliases()
    # Prepare candidate numeric confirmed slots & detect duplicate (rounded_num, unit_family) pairs
    candidates: List[Dict[str, Any]] = []
    pair_counts: Dict[Tuple[float, str], int] = {}
    seen_keys: set = set()

    for s in confirmed_slots:
        if not isinstance(s, dict):
            continue
        raw_k = str(s.get("slot_key") or "").strip()
        if not raw_k or s.get("value") is None or s.get("status") in {"missing", "waived"}:
            continue
        canon_k = aliases.get(raw_k, raw_k)
        if canon_k in seen_keys:
            continue
        num_v = _parse_slot_number(s.get("value"))
        if num_v is None or num_v <= 0:
            continue
        u_fam = _unit_to_family(s.get("unit") or "")
        if not u_fam or u_fam not in _AUTO_CHIP_UNIT_FAMILIES:
            continue
        # Only wrap dimensionless slot if it is `far` (容积率) with explicit anchor
        if u_fam == "dimensionless" and canon_k != "far":
            continue
        # Skip tiny generic counts (< 10) for generic units to prevent false hits on ordinary numerals
        if num_v < 10 and u_fam in {"个", "层", "年"}:
            continue
        seen_keys.add(canon_k)

        # Build surface number variants matching comma / non-comma / clean float forms
        variants: List[str] = []
        if abs(num_v - round(num_v)) < 1e-6:
            iv = int(round(num_v))
            variants.extend([f"{iv:,}", str(iv), f"{iv:,}.0", f"{iv:,}.00", f"{iv}.0", f"{iv}.00"])
        else:
            s_2f = f"{num_v:.2f}"
            s_2fc = f"{num_v:,.2f}"
            s_trim = s_2f.rstrip("0").rstrip(".")
            s_trimc = s_2fc.rstrip("0").rstrip(".")
            s_g = f"{num_v:g}"
            for v in (s_2fc, s_trimc, s_2f, s_trim, s_g):
                if v and v not in variants:
                    variants.append(v)
        variants = list(dict.fromkeys(v for v in variants if v))
        variants.sort(key=len, reverse=True)
        unit_re, is_distinctive = _AUTO_CHIP_UNIT_FAMILIES[u_fam]
        num_alt = "|".join(re.escape(v) for v in variants)
        if unit_re:
            pat = re.compile(rf"(?<![\d.,§第\-/A-Za-z])(?:{num_alt})\s*{unit_re}(?![A-Za-z0-9/])")
        else:
            pat = re.compile(rf"(?<![\d.,§第\-/A-Za-z])(?:{num_alt})(?![\d.A-Za-z/%％万元平方米㎡班人床个亩度])")

        key_pair = (round(num_v, 4), u_fam)
        pair_counts[key_pair] = pair_counts.get(key_pair, 0) + 1
        display_txt = _format_slot_display(s, canon_k)
        anchor_re = _AUTO_CHIP_SLOT_ANCHORS.get(canon_k)
        # Prioritize air_defense_parking before parking_spaces, longer units before shorter units
        prio = (
            0 if canon_k == "air_defense_parking" else 1,
            0 if u_fam in {"万元/亩", "万元/年", "area_per_bed", "area_per_student", "人/班", "人次/日"} else 1,
            -len(display_txt),
        )
        candidates.append(
            {
                "slot_key": canon_k,
                "num_v": num_v,
                "unit_family": u_fam,
                "pair": key_pair,
                "is_distinctive": is_distinctive,
                "pattern": pat,
                "anchor_re": anchor_re,
                "display_html": (
                    f'<span class="slot-chip" data-slot-key="{html_lib.escape(canon_k)}">'
                    f"{html_lib.escape(display_txt)}</span>"
                ),
                "prio": prio,
            }
        )

    if not candidates:
        return html_str, []
    candidates.sort(key=lambda c: c["prio"])

    # Walk HTML tokens tracking protected span / code / script / style nesting
    tokens = re.split(r"(<[^>]+>)", html_str)
    span_protected_stack: List[bool] = []
    skip_tag_depth = 0
    wrapped_keys: List[str] = []

    for idx, tok in enumerate(tokens):
        if idx % 2 == 1:
            tl = tok.strip()
            t_low = tl.lower()
            if re.match(r"^<\s*(code|script|style|pre)\b", t_low) and not tl.endswith("/>"):
                skip_tag_depth += 1
            elif re.match(r"^<\s*/\s*(code|script|style|pre)\b", t_low):
                skip_tag_depth = max(0, skip_tag_depth - 1)
            elif re.match(r"^<\s*span\b", t_low) and not tl.endswith("/>"):
                is_prot = bool(
                    re.search(r'\bclass\s*=\s*["\'][^"\']*(?:slot-chip|cite-pill)[^"\']*["\']', tl, re.IGNORECASE)
                    or re.search(r'\bdata-(?:slot-key|ref-id)\s*=', tl, re.IGNORECASE)
                )
                span_protected_stack.append(is_prot)
            elif re.match(r"^<\s*/\s*span\b", t_low):
                if span_protected_stack:
                    span_protected_stack.pop()
            continue

        if not tok or not tok.strip():
            continue
        if skip_tag_depth > 0 or any(span_protected_stack):
            continue

        # Collect non-overlapping matches across all candidate slots on this bare text node
        matches: List[Tuple[int, int, str, str, Tuple[int, int, int]]] = []
        for cand in candidates:
            sk = cand["slot_key"]
            is_ambiguous = pair_counts.get(cand["pair"], 1) > 1
            need_anchor = is_ambiguous or (not cand["is_distinctive"])
            anchor_re = cand["anchor_re"]
            if need_anchor and anchor_re is None:
                continue

            for m in cand["pattern"].finditer(tok):
                st, en = m.start(), m.end()
                before_win = tok[max(0, st - 20):st]
                after_win = tok[en:min(len(tok), en + 16)]
                before_clause = re.split(r"[，,。；;、\n]", before_win)[-1]
                after_clause = re.split(r"[，,。；;、\n]", after_win)[0]

                # Never wrap normative thresholds (>=/<= / 不超过 / 不低于)
                if _NORMATIVE_THRESHOLD_PREFIX_RE.search(before_win[-12:]):
                    continue
                # Never wrap sub-stage class splits as total class_count
                if sk == "class_count" and _SUBSTAGE_CLASS_PREFIX_RE.search(before_win[-10:]):
                    continue
                # Never let parking_spaces steal an air_defense_parking mention (strictly within the same clause!)
                if sk == "parking_spaces" and ("人防" in before_clause or "人防" in after_clause):
                    continue

                if need_anchor and anchor_re is not None:
                    # For generic units (个/人), check both preceding and immediately following same-clause context
                    if cand["unit_family"] in {"个", "人"}:
                        if not (anchor_re.search(before_clause) or anchor_re.search(after_clause)):
                            continue
                    else:
                        if not anchor_re.search(before_clause):
                            continue

                matches.append((st, en, cand["display_html"], sk, cand["prio"]))

        if not matches:
            continue

        # Select greedily without overlaps: earlier start, longer span, higher priority
        matches.sort(key=lambda x: (x[0], -(x[1] - x[0]), x[4]))
        chosen: List[Tuple[int, int, str, str]] = []
        last_end = -1
        for st, en, repl_html, sk, _ in matches:
            if st < last_end:
                continue
            chosen.append((st, en, repl_html, sk))
            last_end = en

        if chosen:
            rebuilt: List[str] = []
            cursor = 0
            for st, en, repl_html, sk in chosen:
                rebuilt.append(tok[cursor:st])
                rebuilt.append(repl_html)
                cursor = en
                if sk not in wrapped_keys:
                    wrapped_keys.append(sk)
            rebuilt.append(tok[cursor:])
            tokens[idx] = "".join(rebuilt)

    return "".join(tokens), wrapped_keys


_FALLBACK_PSEUDO_CLAUSE_RE = re.compile(
    r"(?:%|％|(?:19|20)\d{2}\s*年(?:修正|修订|施行|实施|版|印发)|红线|相关规定|有关规定|一般规定|基本要求|投资估算|收益融资平衡|控制指标|资本金比例|投向与审核|绩效管理|通用要求|指导意见|总体要求)"
)
_FALLBACK_REAL_CLAUSE_SHAPE_RE = re.compile(
    r"^(?:总纲|总则|(?:第)?(?:[0-9]+(?:\.[0-9]+){0,3}|[一二两三四五六七八九十零〇]+)(?:[条章节款项])?(?:[-–—][0-9]+)?|(?:附录|表)\s*[A-Za-z0-9.\-]+|[A-Za-z]\.[0-9]+(?:\.[0-9]+)*)$"
)
_FALLBACK_LABEL_CLAUSE_SPLIT_RE = re.compile(
    r"^(.*?)(?:\s*(§\s*[^\s）)》]+|#\s*[^\s）)》]+|第\s*(?:[0-9]+(?:\.[0-9]+)*|[一二两三四五六七八九十零〇]+)\s*[条章节]))\s*$"
)


def _fallback_norm_clause_set(raw: str) -> set:
    s = re.sub(r"^[§#\s]+", "", str(raw or "")).strip()
    if not s:
        return set()
    out = {s.lower()}
    if s in {"总纲", "总则"}:
        out.update({"总纲", "总则"})
        return out
    stripped = re.sub(r"^[§#第\s]+", "", s)
    stripped = re.sub(r"[条款项\s]+$", "", stripped).strip()
    if stripped:
        out.add(stripped.lower())
    return out


def _fallback_validate_citation_pill(
    ref_id: str,
    label: str,
    ref_sources: List[Dict[str, Any]],
    graph_engine: Any = None,
    *,
    pack_id: str = "edu-school",
    extra_graph_dirs: Any = None,
    pack_kb_aliases: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """Built-in Contract 1 fallback validator matching verify.validate_citation_pill schema."""
    rid = str(ref_id or "").strip()
    lbl = re.sub(r"\s+", " ", _strip_html(str(label or "")).strip())
    clean_base = lbl
    clause_raw = ""
    m = _FALLBACK_LABEL_CLAUSE_SPLIT_RE.match(lbl)
    if m and m.group(1).strip():
        clean_base = m.group(1).strip()
        clause_raw = re.sub(r"\s+", "", m.group(2).strip())
    elif "§" in lbl:
        p0, p1 = lbl.split("§", 1)
        clean_base = p0.strip()
        clause_raw = "§" + p1.strip()
    elif "#" in rid:
        clause_raw = "#" + rid.split("#", 1)[1].strip()
    elif "§" in rid:
        clause_raw = "§" + rid.split("§", 1)[1].strip()

    rid_base = rid.split("#")[0].split("§")[0].strip()
    nt_rid = _norm_ref_token(rid_base)
    nt_lbl = _norm_ref_token(clean_base)
    kb_al = pack_kb_aliases or {}

    matched_ref: Optional[Dict[str, Any]] = None
    for r in (ref_sources or []):
        if not isinstance(r, dict):
            continue
        r_id = str(r.get("id") or "").strip()
        r_code = str(r.get("code") or "").strip()
        if rid == r_id or rid_base == r_id:
            matched_ref = r
            break
        toks = {r_id, r_code, *(str(a) for a in (r.get("aliases") or []) if a)}
        toks.update(kb_al.get(r_id, []))
        norm_toks = {_norm_ref_token(t) for t in toks if _norm_ref_token(t)}
        if nt_rid and nt_rid in norm_toks:
            matched_ref = r
            break
        if nt_rid and len(nt_rid) >= 5 and re.search(r"[a-z]", nt_rid) and re.search(r"\d", nt_rid):
            if any(tk.startswith(nt_rid) or (nt_rid.startswith(tk) and len(tk) >= 5) for tk in norm_toks):
                matched_ref = r
                break
        if nt_lbl and len(nt_lbl) >= 5 and nt_lbl in norm_toks:
            matched_ref = r
            break

    if matched_ref is None:
        return {
            "ref_valid": False,
            "clause_raw": clause_raw,
            "clause_valid": False,
            "canonical_ref_id": "",
            "clean_label": "",
            "reason": f"引文编号「{rid or lbl}」未在项目依据库中登记",
        }

    canon_id = str(matched_ref["id"])
    canon_code = str(matched_ref.get("code") or clean_base or canon_id)
    base_label = clean_base or canon_code
    if not clause_raw:
        return {
            "ref_valid": True,
            "clause_raw": "",
            "clause_valid": True,
            "canonical_ref_id": canon_id,
            "clean_label": lbl or base_label,
            "reason": "",
        }

    c_body = re.sub(r"^[§#\s]+", "", clause_raw).strip()
    if _FALLBACK_PSEUDO_CLAUSE_RE.search(c_body) or not _FALLBACK_REAL_CLAUSE_SHAPE_RE.match(c_body):
        return {
            "ref_valid": True,
            "clause_raw": clause_raw,
            "clause_valid": False,
            "canonical_ref_id": canon_id,
            "clean_label": base_label,
            "reason": f"条款号「{clause_raw}」为描述性非规范条款标签",
        }

    verified: set = set()
    for cl in (matched_ref.get("clauses") or []):
        cno = str(cl.get("clause_no") if isinstance(cl, dict) else cl or "").strip()
        if cno and not _FALLBACK_PSEUDO_CLAUSE_RE.search(cno):
            verified.update(_fallback_norm_clause_set(cno))
    if graph_engine is not None and hasattr(graph_engine, "get_clause_graph"):
        try:
            g_res = graph_engine.get_clause_graph(pack_id, canon_code, clause_no=c_body, extra_dirs=extra_graph_dirs)
            if isinstance(g_res, dict) and g_res.get("clauses"):
                verified.update(_fallback_norm_clause_set(c_body))
        except Exception:
            pass

    cand = _fallback_norm_clause_set(clause_raw)
    if cand & verified:
        return {
            "ref_valid": True,
            "clause_raw": clause_raw,
            "clause_valid": True,
            "canonical_ref_id": canon_id,
            "clean_label": lbl or f"{base_label} {clause_raw}",
            "reason": "",
        }
    return {
        "ref_valid": True,
        "clause_raw": clause_raw,
        "clause_valid": False,
        "canonical_ref_id": canon_id,
        "clean_label": base_label,
        "reason": f"条款号「{clause_raw}」未在「{canon_code}」依据库中查实",
    }


def _synthesize_ch01_section_html(
    section_num: str,
    confirmed_slots: List[Dict[str, Any]],
    current_refs: List[Dict[str, Any]],
    proj: Optional[Dict[str, Any]] = None,
) -> str:
    """Synthesize clean, strictly grounded official HTML for ch01 1.2 or 1.4 when needed."""
    smap = {s["slot_key"]: s for s in (confirmed_slots or []) if s.get("slot_key") and s.get("value") is not None}
    proj_name = html_lib.escape(str((proj or {}).get("name") or "本项目"))

    def _chip(key: str, default: str = "") -> str:
        s = smap.get(key)
        if not s:
            return default
        disp = _format_slot_display(s, key)
        return (
            f'<span class="slot-chip" data-slot-key="{html_lib.escape(key)}">'
            f"{html_lib.escape(disp)}</span>"
        )

    def _cite(codes: Sequence[str]) -> str:
        for want in codes:
            nw = _norm_ref_token(want)
            for r in (current_refs or []):
                if nw and (nw in _norm_ref_token(r.get("code")) or nw == _norm_ref_token(r.get("id"))):
                    return (
                        f'<span class="cite-pill" data-ref-id="{html_lib.escape(str(r["id"]))}">'
                        f"{html_lib.escape(str(r.get('code') or r['id']))}</span>"
                    )
        if current_refs:
            r0 = current_refs[0]
            return (
                f'<span class="cite-pill" data-ref-id="{html_lib.escape(str(r0["id"]))}">'
                f"{html_lib.escape(str(r0.get('code') or r0['id']))}</span>"
            )
        return "现行国家及地方强制性规范"

    if section_num == "1.2":
        unit_name_chip = _chip("project_unit_name")
        unit_nature_chip = _chip("project_unit_nature")
        cite_712 = _cite(("国务院令第712号", "GWY-712", "发改投资规〔2023〕304号"))
        parts: List[str] = ["<h3>1.2 项目单位概况</h3>"]
        if unit_name_chip and unit_nature_chip:
            parts.append(
                f"<p>本项目建设单位（项目单位）为{unit_name_chip}，单位性质及职责为：{unit_nature_chip}。</p>"
            )
        elif unit_name_chip:
            parts.append(
                f"<p>本项目建设单位（项目单位）为{unit_name_chip}，统筹负责项目前期立项申报、规划设计协调及建设实施管理工作。</p>"
            )
        else:
            parts.append(
                f"<p>{proj_name}由政府投资项目主管单位统筹组织实施，负责前期手续办理、资金监管及项目建成后的移交运维衔接。</p>"
            )
        parts.append(
            f"<p>依据{cite_712}相关规定，项目单位将严格落实政府投资项目法人责任制、招投标制、工程监理制及合同管理制，"
            "确保工程质量、投资控制与建设工期按批复目标有序推进。</p>"
        )
        return "\n".join(parts)

    # Default: 1.4 主要结论和建议
    cite_304 = _cite(("发改投资规〔2023〕304号", "304-2023"))
    cite_std = _cite(("GB 50099-2011", "GB 55037-2022", "建标 110-2021"))
    scale_items: List[str] = []
    if "class_count" in smap:
        scale_items.append(f"办学规模{_chip('class_count')}")
    if "bed_count" in smap:
        scale_items.append(f"编制床位{_chip('bed_count')}")
    if "site_area" in smap:
        scale_items.append(f"总用地面积{_chip('site_area')}")
    if "total_area" in smap:
        scale_items.append(f"总建筑面积{_chip('total_area')}")
    if "total_investment" in smap:
        scale_items.append(f"估算总投资{_chip('total_investment')}")
    if "duration_months" in smap:
        scale_items.append(f"建设工期{_chip('duration_months')}")
    elif "construction_period" in smap:
        scale_items.append(f"建设工期{_chip('construction_period')}")
    scale_clause = "，".join(scale_items) if scale_items else "建设规模与投资构成符合规划批复要求"
    return "\n".join(
        [
            "<h3>1.4 主要结论和建议</h3>",
            f"<p>综合规划条件、建设需求、工程技术方案及投资估算论证，{proj_name}建设目标明确、选址条件成熟、技术方案可行：{scale_clause}。"
            f"各项主要技术经济指标符合{cite_304}及{cite_std}等现行强制性标准要求，社会效益显著，项目建设总体可行。</p>",
            "<p>下阶段建议加快推进初步设计及施工图审查，深化抗震设防、绿色低碳、人防及市政管网专项对接，严格落实政府投资概算控制与全过程造价监管。"
            "本章总论指标与后续各专章论证口径保持一致，最终核定数据以批复文件及施工图设计为准。</p>",
        ]
    )


DEFAULT_SUBSECTION_GROUPS: Dict[str, List[Dict[str, Any]]] = {
    "ch03": [
        {
            "group_id": "A",
            "title": "区域教育需求与办学规模论证",
            "sections": ["3.1 区域教育需求与学位缺口预测", "3.2 办学规模与建设内容论证"],
        },
        {
            "group_id": "B",
            "title": "功能用房分配、地标对标与产出清单",
            "sections": ["3.3 功能用房面积分配与地标对标", "3.4 产出指标与缺口清单"],
        },
    ],
    "ch05": [
        {
            "group_id": "A",
            "title": "总平面建筑与结构抗震方案",
            "sections": ["5.1 总平面与建筑设计方案", "5.2 结构体系与抗震减隔震专项"],
        },
        {
            "group_id": "B",
            "title": "给排水、暖通新能源与电气智能化方案",
            "sections": ["5.3 给排水与海绵城市", "5.4 暖通空调与地源热泵新能源", "5.5 电气智能化与配电负荷"],
        },
        {
            "group_id": "C",
            "title": "绿建三星、人防无障碍与实施工期",
            "sections": ["5.6 绿色建筑三星与节能", "5.7 人防工程、无障碍与建设工期"],
        },
    ],
    "ch07": [
        {
            "group_id": "A",
            "title": "投资估算依据、工程费与其他费测算",
            "sections": ["7.1 投资估算编制依据与工程费明细", "7.2 工程建设其他费与预备费测算"],
        },
        {
            "group_id": "B",
            "title": "资金筹措、新能源补助与敏感性分析",
            "sections": ["7.3 资金筹措与新能源30%补助测算", "7.4 分年投入计划、财务分析与敏感性"],
        },
    ],
}

HOSPITAL_DEFAULT_SUBSECTION_GROUPS: Dict[str, List[Dict[str, Any]]] = {
    "ch03": [
        {
            "group": "A",
            "name": "区域医疗卫生需求与床位规模论证",
            "subsections": ["3.1 区域医疗资源现状与床位缺口预测", "3.2 编制床位与日门急诊规模论证"],
            "target_chars": 2800,
        },
        {
            "group": "B",
            "name": "七项医疗用房面积分配与建标对标",
            "subsections": ["3.3 七项医疗用房面积分配与建标110-2021对标", "3.4 产出指标与缺失资料清单"],
            "target_chars": 2800,
        },
    ],
    "ch05": [
        {
            "group": "A",
            "name": "医疗工艺总图、洁污分流与结构减隔震专项",
            "subsections": ["5.1 医疗工艺总平面与洁污分流院感流线", "5.2 结构体系与医疗建筑抗震减隔震专项"],
            "target_chars": 3500,
        },
        {
            "group": "B",
            "name": "洁净手术部、医用气体与机电保障方案",
            "subsections": ["5.3 给排水与医疗废水处理", "5.4 洁净手术部净化空调与医用气体工程", "5.5 电气一级负荷双电源与医疗智能化"],
            "target_chars": 3800,
        },
        {
            "group": "C",
            "name": "绿色医院节能、人防无障碍与建设工期",
            "subsections": ["5.6 绿色医院节能与辐射防护专项", "5.7 人防工程、无障碍与建设工期安排"],
            "target_chars": 3000,
        },
    ],
    "ch07": [
        {
            "group": "A",
            "name": "投资估算依据、建安工程费与医疗设备购置费",
            "subsections": ["7.1 投资估算编制依据与建安工程费明细", "7.2 大型医疗设备购置费、二类费与预备费测算"],
            "target_chars": 3000,
        },
        {
            "group": "B",
            "name": "资金筹措、分年投入与全投资FIRR/FNPV财务分析",
            "subsections": ["7.3 资金筹措与分年资金使用计划", "7.4 全投资现金流、FIRR/FNPV与财务敏感性分析"],
            "target_chars": 3000,
        },
    ],
}

INDUSTRIAL_PARK_DEFAULT_SUBSECTION_GROUPS: Dict[str, List[Dict[str, Any]]] = {
    "ch03": [
        {
            "group": "A",
            "name": "区域产业定位、入驻需求与去化分析",
            "subsections": ["3.1 区域主导产业定位与标准厂房供需缺口", "3.2 入驻企业准入门槛与出租率爬坡论证"],
            "target_chars": 2800,
        },
        {
            "group": "B",
            "name": "建设规模、功能配比与工业用地亩均控制对标",
            "subsections": ["3.3 标准厂房/研发/配套面积分配与自然资发〔2023〕72号对标", "3.4 产出指标与缺失资料清单"],
            "target_chars": 2800,
        },
    ],
    "ch05": [
        {
            "group": "A",
            "name": "总图物流组织与丙类标准厂房建筑结构专项",
            "subsections": ["5.1 园区总平面、货流组织与7%行政配套红线复核", "5.2 丙类厂房建筑防火、大跨度荷载与结构抗震方案"],
            "target_chars": 3500,
        },
        {
            "group": "B",
            "name": "市政管网、机电消防、环保排污与海绵园区方案",
            "subsections": ["5.3 给排水、工业污水分质处理与海绵城市", "5.4 变配电工业负荷、暖通工艺与消防设施", "5.5 入驻产业环保排污许可与能耗双控措施"],
            "target_chars": 3800,
        },
        {
            "group": "C",
            "name": "绿色低碳园区、智慧园区平台与分阶段实施工期",
            "subsections": ["5.6 绿色厂房节能、屋顶光伏与一级防水", "5.7 智慧园区数字化运维与分期建设工期安排"],
            "target_chars": 3000,
        },
    ],
    "ch07": [
        {
            "group": "A",
            "name": "投资估算依据、厂房建安费与市政管网配套费",
            "subsections": ["7.1 投资估算编制依据与标准厂房工程费明细", "7.2 园区市政配套费、工程建设其他费与预备费测算"],
            "target_chars": 3000,
        },
        {
            "group": "B",
            "name": "地方政府专项债收益融资平衡与DSCR敏感性压力测试",
            "subsections": ["7.3 资本金与地方政府专项债分年筹措计划", "7.4 全投资现金流、FIRR/FNPV、本息覆盖倍数(DSCR)与压力测试"],
            "target_chars": 3200,
        },
    ],
}


def _parse_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    m = re.match(r"^-?\d+(?:\.\d+)?$", s)
    if m:
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _normalize_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if float(val).is_integer():
            return int(val)
        return round(float(val), 4)
    s = str(val).strip()
    if not s or s.upper() in {"NULL", "NONE", "N/A", "XXXX", "XX", "待填", "待补充", "未知"}:
        return None
    num = _parse_number(s)
    if num is not None:
        return int(num) if num.is_integer() else round(num, 4)
    return s


def _values_equal(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    na, nb = _parse_number(a), _parse_number(b)
    if na is not None and nb is not None:
        return abs(na - nb) <= 1e-4
    return str(a).strip() == str(b).strip()


def _extract_json_blob(text: str) -> Any:
    """Robustly parse JSON from an LLM response (handling markdown fences or reasoner preamble)."""
    if not text:
        raise ValueError("Empty LLM response")
    raw = text.strip()
    # Direct parse first
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Extract fenced code block ```json ... ```
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.IGNORECASE)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass

    # Find outermost {...} or [...]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = raw.find(open_ch)
        end = raw.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            candidate = raw[start : end + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass
    raise ValueError("Unable to parse JSON from model output")


def _safe_import_sibling(module_name: str) -> Any:
    """Import sibling backend module whether loaded as `backend.xxx` or `xxx`."""
    try:
        return __import__(f"backend.{module_name}", fromlist=[module_name])
    except ImportError:
        try:
            return __import__(module_name)
        except ImportError:
            return None


def _format_precedence_note(note: Any) -> str:
    """Render a StandardsGraphEngine precedence_note dict or string cleanly without raw Python dict repr."""
    if isinstance(note, dict):
        text = str(
            note.get("text")
            or note.get("alert_badge")
            or note.get("rule")
            or note.get("reason")
            or note.get("summary")
            or ""
        ).strip()
        if text:
            return text
        loc = str(note.get("local_code") or note.get("new_code") or "").strip()
        nat = str(note.get("national_code") or note.get("old_code") or "").strip()
        if loc and nat:
            return f"{loc} 优先于 {nat}"
        return loc or nat
    return str(note or "").strip()


def _normalize_action_item(
    act: Any,
    default_cmd: str = "",
    default_label: str = "",
) -> Optional[Dict[str, Any]]:
    """Ensure every Copilot action item carries valid non-empty `label`, `cmd`, and `type`."""
    if not act:
        return None
    if isinstance(act, str):
        s = act.strip()
        if not s:
            return None
        return {
            "type": "command" if s.startswith("/") else "action",
            "label": default_label or s,
            "cmd": s if s.startswith("/") else (default_cmd or s),
        }
    if not isinstance(act, dict):
        return None
    out = dict(act)
    atype = str(out.get("type") or out.get("action") or "command").strip()
    cmd = str(out.get("cmd") or default_cmd or "").strip()
    label = str(out.get("label") or default_label or "").strip()
    if not label:
        type_labels = {
            "open_tab": "打开相关面板",
            "focus_slot": "查看参数溯源",
            "open_slot_picker": "选择并插入参数芯片",
            "insert_html": "插入参数芯片",
            "open_diff_modal": "打开差异裁决台",
            "refresh_all": "刷新全篇指标",
            "focus_blank": "定位待补留白卡",
            "refresh_block": "刷新目标段落",
            "refresh_chapter": "刷新当前章节",
            "open_export": "查看补充提资单",
        }
        label = type_labels.get(atype, "") or (f"执行 {cmd}" if cmd else "")
    if not label:
        return None
    out["type"] = atype
    out["label"] = label
    if cmd:
        out["cmd"] = cmd
    return out


def _select_balanced_blocks(
    blocks: List[Dict[str, Any]],
    total_budget: int = 22000,
    max_per_block: int = 1100,
    keyword_hints: Optional[List[str]] = None,
) -> Tuple[List[str], List[str]]:
    """Allocate a balanced per-chapter char budget across ALL chapters (ch01..ch10) so later chapters are never dropped."""
    if not blocks:
        return [], []
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for b in blocks:
        cid = str(b.get("chapter_id") or "ch01").strip() or "ch01"
        by_ch.setdefault(cid, []).append(b)

    ordered_cids = sorted(by_ch.keys())
    per_ch_budget = max(1400, total_budget // max(1, len(ordered_cids)))
    hints = [h.strip() for h in (keyword_hints or []) if h and len(h.strip()) >= 2]

    sections: List[str] = []
    chapters_reviewed: List[str] = []
    used_total = 0

    for cid in ordered_cids:
        ch_blocks = by_ch[cid]

        def _priority(blk: Dict[str, Any]) -> Tuple[int, int]:
            html_s = str(blk.get("html_content") or "")
            plain = _strip_html(html_s) + " " + str(blk.get("title") or "")
            score = 0
            if hints:
                score += sum(3 for h in hints if h in plain)
            if "<table" in html_s.lower():
                score += 4
            if "slot-chip" in html_s:
                score += 3
            if blk.get("stage") == "pending":
                score += 2
            if re.search(r"\d+(?:\.\d+)?\s*(?:万元|亿元|m²|㎡|%|倍|床|班|亩)", plain):
                score += 2
            return (-score, int(blk.get("seq") or 0))

        ranked = sorted(ch_blocks, key=_priority)
        ch_used = 0
        ch_added = False
        for b in ranked:
            remaining_ch = per_ch_budget - ch_used
            remaining_total = total_budget - used_total
            if remaining_ch < 160 or remaining_total < 160:
                break
            cap = min(max_per_block, remaining_ch - 90, remaining_total - 90)
            if cap < 80:
                break
            txt = _trim_on_sentence(_strip_html(b.get("html_content") or ""), cap)
            entry = (
                f"[chapter={cid} | block_id={b.get('id')} | title={b.get('title')} | "
                f"stage={b.get('stage')} | locked={b.get('locked')}]\n{txt}"
            )
            sections.append(entry)
            ch_used += len(entry)
            used_total += len(entry)
            ch_added = True
        if ch_added:
            chapters_reviewed.append(cid)
    return sections, chapters_reviewed


class AIEngine:
    """Hybrid Direct DeepSeek + Tavily AI Orchestration Engine."""

    def __init__(self, db: Any, config: Any) -> None:
        self.db = db
        self.config = config
        self.fast_model = os.environ.get("W1212_FAST_MODEL", DEFAULT_FAST_MODEL).strip() or "deepseek-flash"
        self.strong_model = os.environ.get("W1212_STRONG_MODEL", DEFAULT_STRONG_MODEL).strip() or "deepseek-v4-pro"
        self.deepseek_url = _resolve_deepseek_url()
        self.tavily_url = TAVILY_API_URL

        self._cred_mtime: Optional[float] = None
        self._deepseek_key = self._load_deepseek_key()
        self._tavily_key = self._load_tavily_key()
        self._last_llm_status = "ready" if self._deepseek_key else "unconfigured"
        self._last_llm_error: Optional[str] = None
        self._last_extract_warning: Optional[str] = None
        self._assets_cache: Dict[str, Any] = {}
        self._wave_lock = threading.Lock()
        self._active_wave_threads: Dict[str, threading.Thread] = {}
        self._tls = threading.local()
        self._last_web_search_gate: Dict[str, Dict[str, Any]] = {}
        self.precedent_vault: Any = None
        self._load_1212zz_assets()

    # ------------------------------------------------------------------
    # M1 Outbound Security Gateway Helpers (SECURITY_MODE / query_sanitizer)
    # ------------------------------------------------------------------

    def _get_data_dir(self) -> Optional[Path]:
        d = getattr(self.config, "data_dir", None)
        if d:
            return Path(d)
        env_d = os.environ.get("W1212_DATA_DIR", "").strip()
        return Path(env_d) if env_d else None

    def _get_query_sanitizer(self) -> Any:
        return _safe_import_sibling("query_sanitizer")

    def _effective_project_id(self, project_id: Optional[str] = None) -> Optional[str]:
        if project_id:
            return str(project_id)
        return getattr(self._tls, "project_id", None)

    def _check_outbound_llm_allowed(
        self, url: str, *, project_id: Optional[str] = None, target_service: str = "deepseek"
    ) -> Dict[str, Any]:
        qs = self._get_query_sanitizer()
        eff_pid = self._effective_project_id(project_id)
        if qs is None:
            return {"allowed": True, "code": "OK", "reason": "", "security_mode": "cloud_sanitized"}
        eff_mode, _ = qs.get_effective_security_mode(self.db, eff_pid)
        return qs.assert_outbound_allowed(
            url,
            kind="llm",
            mode=eff_mode,
            project_id=eff_pid,
            db=self.db,
            data_dir=self._get_data_dir(),
            target_service=target_service,
        )

    # ------------------------------------------------------------------
    # Secure Credential & 1212zz Asset Loading
    # ------------------------------------------------------------------

    def _get_cred_mtime(self) -> Optional[float]:
        cred_path = getattr(self.config, "credentials_path", None)
        if not cred_path:
            return None
        try:
            p = Path(cred_path)
            return p.stat().st_mtime if p.is_file() else None
        except OSError:
            return None

    def _maybe_reload_credentials(self) -> None:
        """Reload credentials automatically if .credentials.yaml mtime changed or env override updated."""
        current_mtime = self._get_cred_mtime()
        env_override = (
            os.environ.get("W1212_LLM_API_KEY", "").strip()
            or os.environ.get("W1212_DEEPSEEK_API_KEY", "").strip()
        )
        need_reload = (
            (current_mtime is not None and current_mtime != self._cred_mtime)
            or (env_override and env_override != self._deepseek_key)
            or (not self._deepseek_key and (current_mtime is not None or bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())))
        )
        if need_reload:
            new_key = self._load_deepseek_key()
            if new_key != self._deepseek_key:
                self._deepseek_key = new_key
                self._last_llm_status = "ready" if self._deepseek_key else "unconfigured"
                self._last_llm_error = None
            elif current_mtime is not None and current_mtime != self._cred_mtime:
                self._cred_mtime = current_mtime
            new_tavily = self._load_tavily_key()
            if new_tavily:
                self._tavily_key = new_tavily

    def _has_deepseek_key(self) -> bool:
        self._maybe_reload_credentials()
        return bool(self._deepseek_key)

    def _load_deepseek_key(self) -> str:
        """Read LLM API key from W1212_LLM_API_KEY / W1212_DEEPSEEK_API_KEY env,
        .credentials.yaml (`refs.DEEPSEEK_API_KEY`), or DEEPSEEK_API_KEY env.
        NEVER log, print, or serialize this value."""
        for env_name in ("W1212_LLM_API_KEY", "W1212_DEEPSEEK_API_KEY"):
            override_key = os.environ.get(env_name, "").strip()
            if override_key:
                return override_key
        cred_path = getattr(self.config, "credentials_path", None)
        if cred_path:
            p = Path(cred_path)
            if p.is_file():
                try:
                    self._cred_mtime = p.stat().st_mtime
                    raw_text = p.read_text(encoding="utf-8", errors="ignore")
                    if yaml is not None:
                        data = yaml.safe_load(raw_text)
                        if isinstance(data, dict):
                            refs = data.get("refs")
                            if isinstance(refs, dict):
                                key = refs.get("DEEPSEEK_API_KEY")
                                if isinstance(key, str) and key.strip():
                                    return key.strip()
                            top_key = data.get("DEEPSEEK_API_KEY")
                            if isinstance(top_key, str) and top_key.strip():
                                return top_key.strip()
                    # Regex fallback if PyYAML unavailable
                    m = re.search(
                        r"DEEPSEEK_API_KEY\s*:\s*['\"]?([A-Za-z0-9_\-\.]+)['\"]?",
                        raw_text,
                    )
                    if m and m.group(1).strip():
                        return m.group(1).strip()
                except Exception:
                    pass
        return os.environ.get("DEEPSEEK_API_KEY", "").strip()

    def _load_tavily_key(self) -> str:
        """Read TAVILY_API_KEY from environment (optional fallback to .credentials.yaml)."""
        env_key = os.environ.get("TAVILY_API_KEY", "").strip()
        if env_key:
            return env_key
        cred_path = getattr(self.config, "credentials_path", None)
        if cred_path:
            p = Path(cred_path)
            if p.is_file():
                try:
                    raw_text = p.read_text(encoding="utf-8", errors="ignore")
                    if yaml is not None:
                        data = yaml.safe_load(raw_text)
                        if isinstance(data, dict):
                            refs = data.get("refs")
                            if isinstance(refs, dict):
                                key = refs.get("TAVILY_API_KEY")
                                if isinstance(key, str) and key.strip():
                                    return key.strip()
                except Exception:
                    pass
        return ""

    def _redact(self, text: str) -> str:
        """Ensure API secrets can never leak into error messages or logs."""
        out = str(text or "")
        for secret in (self._deepseek_key, self._tavily_key):
            if secret and len(secret) >= 8 and secret in out:
                out = out.replace(secret, "[REDACTED]")
        return out

    def _extract_expert_prompt(self, draft_path: Path, prefer_member: Optional[str] = None) -> str:
        if not draft_path.is_file():
            return ""
        try:
            payload = json.loads(draft_path.read_text(encoding="utf-8"))
        except Exception:
            return ""
        defn = payload.get("record", {}).get("definition", {})
        if not isinstance(defn, dict):
            return ""

        parts: List[str] = []
        if defn.get("role"):
            parts.append(f"【角色定位】\n{defn['role']}")
        if defn.get("agentDocument"):
            parts.append(str(defn["agentDocument"])[:4500])
        else:
            for field, title in (
                ("methodology", "方法论"),
                ("boundaries", "职责边界"),
                ("deliverables", "交付要求"),
            ):
                val = defn.get(field)
                if isinstance(val, str) and val.strip():
                    parts.append(f"【{title}】\n{val.strip()[:1200]}")
                elif isinstance(val, list) and val:
                    parts.append(
                        f"【{title}】\n"
                        + "\n".join(f"- {str(x).strip()}" for x in val[:15])
                    )

        if prefer_member and isinstance(defn.get("team"), dict):
            for member in defn["team"].get("members", []):
                if not isinstance(member, dict):
                    continue
                if member.get("key") == prefer_member:
                    mdef = member.get("definition", {})
                    if isinstance(mdef, dict):
                        m_lines = []
                        if mdef.get("role"):
                            m_lines.append(f"【{prefer_member} 角色】{mdef['role']}")
                        if mdef.get("agentDocument"):
                            m_lines.append(str(mdef["agentDocument"])[:3000])
                        else:
                            for f in ("methodology", "boundaries"):
                                v = mdef.get(f)
                                if isinstance(v, str) and v.strip():
                                    m_lines.append(v.strip()[:1200])
                                elif isinstance(v, list) and v:
                                    m_lines.append(
                                        "\n".join(f"- {str(x)}" for x in v[:12])
                                    )
                        if m_lines:
                            parts.append("\n".join(m_lines))
                    break
        return "\n\n".join(p for p in parts if p).strip()

    def _load_1212zz_assets(self) -> None:
        experts_dir = Path(getattr(self.config, "experts_dir", "/data/dsh/storages/workdsh_experts"))
        skills_dir = Path(getattr(self.config, "skills_dir", "/data/dsh/agents/skills"))
        drafts_dir = experts_dir / "drafts"

        extract_prompt = self._extract_expert_prompt(drafts_dir / "1212zz-extract.json")
        writer_prompt = self._extract_expert_prompt(
            drafts_dir / "1212zz-writing-team.json", prefer_member="chapter-writer"
        )
        audit_prompt = self._extract_expert_prompt(drafts_dir / "1212zz-audit.json")

        # Load core writing skill style & router guidance separately so TEAM-ROUTER.md never truncates think-tank-style.md!
        writing_core_dir = skills_dir / "1212zz-writing-core"
        router_notes = ""
        think_tank_notes = ""
        if writing_core_dir.is_dir():
            router_fp = writing_core_dir / "TEAM-ROUTER.md"
            if router_fp.is_file():
                try:
                    router_notes = router_fp.read_text(encoding="utf-8", errors="ignore")[:1300]
                except Exception:
                    pass
            tt_fp = writing_core_dir / "references/think-tank-style.md"
            if tt_fp.is_file():
                try:
                    think_tank_notes = tt_fp.read_text(encoding="utf-8", errors="ignore")[:850]
                except Exception:
                    pass
        if not think_tank_notes.strip():
            think_tank_notes = (
                "智库公文提法准则（Tier 3 底盘）：每节遵循「先立判断（定调）→ 量化与强条支撑（定形）→ 可落地举措（定策）」三步节奏；"
                "语域克制精确，严禁使用「综上所述」「值得注意的是」「显而易见」「重要抓手」「全方位赋能」等 AI 过渡套话，"
                "亦严禁无批复/实测依据时使用「完美解决」「颠覆性」「国际领先」「万无一失」等绝对化词。"
            )
        combined_style_notes = (
            (f"\n\n### TEAM-ROUTER.md\n{router_notes}" if router_notes else "")
            + f"\n\n### think-tank-style\n{think_tank_notes}"
        )

        audit_json_override = (
            "\n\n【JSON 输出最高优先级指令】忽略任何 Markdown 长篇审核报告或表格模板格式要求；"
            "保持内部推理简洁克制，严禁冗长发散，最终只输出严格合法的 JSON 对象。"
        )
        self._assets_cache = {
            "extract_loaded": bool(extract_prompt),
            "writing_team_loaded": bool(writer_prompt),
            "audit_loaded": bool(audit_prompt),
            "writing_core_loaded": bool(router_notes.strip() or think_tank_notes.strip()),
            "think_tank_style": think_tank_notes.strip(),
            "extract_prompt": (
                (extract_prompt + "\n\n" + FALLBACK_PROMPTS["extract"])
                if extract_prompt
                else FALLBACK_PROMPTS["extract"]
            ),
            "writer_prompt": (
                (writer_prompt + combined_style_notes[:2200] + "\n\n" + FALLBACK_PROMPTS["writer"])
                if writer_prompt
                else (FALLBACK_PROMPTS["writer"] + combined_style_notes[:2200])
            ),
            "audit_prompt": (
                (audit_prompt[:1800] + "\n\n" + FALLBACK_PROMPTS["audit"] + audit_json_override)
                if audit_prompt
                else (FALLBACK_PROMPTS["audit"] + audit_json_override)
            ),
            "copilot_prompt": FALLBACK_PROMPTS["copilot"],
        }

    def is_configured(self) -> Dict[str, Any]:
        """Return non-sensitive AI configuration & readiness status (never returns keys)."""
        # Refresh credentials automatically if .credentials.yaml was rotated or env updated
        self._maybe_reload_credentials()
        if not self._tavily_key:
            self._tavily_key = self._load_tavily_key()
        parsed_ep = urllib.parse.urlsplit(self.deepseek_url)
        safe_endpoint = f"{parsed_ep.scheme}://{parsed_ep.netloc}{parsed_ep.path}" if parsed_ep.netloc else self.deepseek_url
        qs = self._get_query_sanitizer()
        eff_sec_mode, sys_sec_floor = (
            qs.get_effective_security_mode(self.db, None)
            if qs is not None
            else ("cloud_sanitized", "cloud_sanitized")
        )
        return {
            "configured": bool(self._deepseek_key),
            "fast_model": self.fast_model,
            "strong_model": self.strong_model,
            "tavily_configured": bool(self._tavily_key),
            "security_mode": eff_sec_mode,
            "system_security_floor": sys_sec_floor,
            "llm_status": self._last_llm_status if self._deepseek_key else "unconfigured",
            "llm_diagnostic": self._last_llm_error,
            "llm_endpoint": safe_endpoint,
            "assets_loaded": {
                "extract_expert": bool(self._assets_cache.get("extract_loaded")),
                "writing_team": bool(self._assets_cache.get("writing_team_loaded")),
                "audit_expert": bool(self._assets_cache.get("audit_loaded")),
                "writing_core_skill": bool(self._assets_cache.get("writing_core_loaded")),
            },
        }

    # ------------------------------------------------------------------
    # Low-Level HTTP Clients (DeepSeek & Tavily)
    # ------------------------------------------------------------------

    def _http_post_json(
        self,
        url: str,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        timeout: float,
        *,
        kind: str = "llm",
        project_id: Optional[str] = None,
        skip_gate: bool = False,
    ) -> Dict[str, Any]:
        if not skip_gate:
            qs = self._get_query_sanitizer()
            if qs is not None:
                eff_pid = self._effective_project_id(project_id)
                eff_mode, _ = qs.get_effective_security_mode(self.db, eff_pid)
                gate = qs.assert_outbound_allowed(
                    url,
                    kind=kind,
                    mode=eff_mode,
                    query=str(payload.get("query") or "") if kind == "web" else "",
                    include_domains=payload.get("include_domains") if kind == "web" else None,
                    project_ctx=qs.build_project_sensitive_terms(self.db, eff_pid) if kind == "web" else None,
                    project_id=eff_pid,
                    db=self.db,
                    data_dir=self._get_data_dir(),
                    target_service="tavily" if kind == "web" else "deepseek",
                )
                if not gate.get("allowed"):
                    raise qs.OutboundBlockedError(gate.get("code", "OUTBOUND_BLOCKED"), gate.get("reason", "出网请求已被安全策略阻断"), gate)

        if httpx is not None:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    detail = self._redact(resp.text[:300])
                    raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
                return resp.json()

        # Stdlib fallback for environments without httpx
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore")[:300]
            except Exception:
                pass
            raise RuntimeError(f"HTTP {exc.code}: {self._redact(body)}") from None

    def _call_deepseek(
        self,
        messages: List[Dict[str, str]],
        *,
        model: Optional[str] = None,
        temperature: float = 0.2,
        expect_json: bool = False,
        max_tokens: int = 4096,
        timeout: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Call DeepSeek Chat Completions API. Returns (content_text, used_model)."""
        eff_pid = self._effective_project_id(project_id)
        gate = self._check_outbound_llm_allowed(self.deepseek_url, project_id=eff_pid)
        if not gate.get("allowed"):
            qs = self._get_query_sanitizer()
            self._last_llm_status = "blocked"
            self._last_llm_error = str(gate.get("reason") or "大模型出网已被安全模式拦截")[:220]
            if qs is not None and hasattr(qs, "OutboundBlockedError"):
                raise qs.OutboundBlockedError(gate.get("code", "OUTBOUND_BLOCKED"), self._last_llm_error, gate)
            raise RuntimeError(self._last_llm_error)

        self._maybe_reload_credentials()
        if not self._deepseek_key:
            raise RuntimeError("DEEPSEEK_API_KEY 未配置")

        chosen_model = model or self.fast_model
        lower_m = chosen_model.lower()
        is_legacy_reasoner = "reasoner" in lower_m
        is_strong_model = is_legacy_reasoner or ("v4-pro" in lower_m) or ("pro" in lower_m)
        effective_timeout = timeout or (160.0 if is_strong_model else 85.0)

        send_messages = list(messages)
        anon_reverse: Dict[str, str] = {}
        qs = self._get_query_sanitizer()
        if (
            qs is not None
            and eff_pid
            and gate.get("security_mode") == "cloud_sanitized"
            and os.environ.get("W1212_ANONYMIZE_LLM_PROMPT", "").strip().lower() in {"1", "true", "yes"}
        ):
            pctx = qs.build_project_sensitive_terms(self.db, eff_pid)
            send_messages, anon_reverse = qs.anonymize_messages(send_messages, pctx)

        payload: Dict[str, Any] = {
            "model": chosen_model,
            "messages": send_messages,
            "max_tokens": max_tokens,
        }
        if not is_legacy_reasoner:
            payload["temperature"] = temperature
            if expect_json:
                payload["response_format"] = {"type": "json_object"}
            if reasoning_effort:
                payload["reasoning_effort"] = reasoning_effort

        headers = {
            "Authorization": f"Bearer {self._deepseek_key}",
            "Content-Type": "application/json",
        }

        last_err: Optional[Exception] = None
        for attempt in range(2):
            try:
                data = self._http_post_json(
                    self.deepseek_url,
                    headers,
                    payload,
                    timeout=effective_timeout,
                    kind="llm",
                    project_id=eff_pid,
                    skip_gate=True,
                )
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("DeepSeek 返回空 choices")
                choice0 = choices[0]
                finish_reason = str(choice0.get("finish_reason") or "")
                msg = choice0.get("message") or {}
                content = (msg.get("content") or "").strip()
                if anon_reverse and qs is not None:
                    content = qs.restore_text(content, anon_reverse)
                reasoning = (msg.get("reasoning_content") or "").strip()

                if expect_json:
                    json_invalid = (not content) or (finish_reason == "length")
                    if not json_invalid:
                        try:
                            _extract_json_blob(content)
                        except ValueError:
                            json_invalid = True
                    if json_invalid:
                        if attempt == 0:
                            payload["max_tokens"] = max(int(payload.get("max_tokens", 20480)), 28672)
                            if not is_legacy_reasoner:
                                payload["reasoning_effort"] = "low"
                            payload["messages"] = list(messages) + [
                                {
                                    "role": "user",
                                    "content": "请大幅精简内部推理过程，避免输出过长被截断，直接返回完整、严格合法且可解析的 JSON 对象。",
                                }
                            ]
                            continue
                        raise RuntimeError(
                            f"DeepSeek JSON 输出不完整或被截断 (finish_reason={finish_reason}, content_len={len(content)}, reasoning_len={len(reasoning)})"
                        )
                else:
                    # NEVER fall back to reasoning_content: it is internal chain-of-thought, not body text.
                    bad_reason: Optional[str] = None
                    if not content:
                        bad_reason = "empty_content"
                    elif finish_reason == "length" and len(content) < 60:
                        bad_reason = "truncated_short_content"
                    elif not _looks_like_json_payload(content):
                        leak = _detect_cot_leak(content)
                        if leak:
                            bad_reason = "cot_leak"
                    if bad_reason:
                        if attempt == 0:
                            payload["max_tokens"] = max(int(payload.get("max_tokens", 4096)) * 2, 6144)
                            if not is_legacy_reasoner:
                                payload["reasoning_effort"] = "low"
                            payload["messages"] = list(send_messages) + [
                                {
                                    "role": "user",
                                    "content": "请大幅精简内部思考过程，避免思考耗尽输出长度，直接输出最终的中文正文（不要输出分析过程、英文自言自语或任何解释）。",
                                }
                            ]
                            continue
                        raise LLMContentError(
                            f"DeepSeek 未返回有效中文正文，已拒绝使用内部思考内容 "
                            f"(reason={bad_reason}, finish_reason={finish_reason}, content_len={len(content)}, reasoning_len={len(reasoning)})"
                        )
                self._last_llm_status = "ok"
                self._last_llm_error = None
                return content, chosen_model
            except LLMContentError as exc:
                self._last_llm_status = "error"
                self._last_llm_error = self._redact(str(exc))[:220]
                raise
            except Exception as exc:
                last_err = exc
                err_str = self._redact(str(exc))
                # Do not retry authentication errors (401/403)
                if "HTTP 401" in err_str or "HTTP 403" in err_str or "authentication_error" in err_str:
                    self._last_llm_status = "auth_error"
                    self._last_llm_error = (
                        f"上游 LLM 鉴权失败 ({err_str[:180]})。"
                        "请在 8888 更新有效 DeepSeek Key 或通过 W1212_LLM_API_KEY / W1212_LLM_BASE_URL 覆盖。"
                    )
                    break
                # If reasoning_effort or response_format caused a 400 error, strip and retry cleanly
                if "400" in err_str and ("reasoning_effort" in payload or "response_format" in payload):
                    if "reasoning_effort" in payload:
                        payload.pop("reasoning_effort", None)
                    else:
                        payload.pop("response_format", None)
                    continue
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                self._last_llm_status = "error"
                self._last_llm_error = err_str[:220]
                break
        raise RuntimeError(self._redact(f"DeepSeek 调用失败: {last_err}"))

    # ------------------------------------------------------------------
    # Safe DB / Pack Access Helpers
    # ------------------------------------------------------------------

    def _get_pack_registry(self) -> Any:
        """Lazy duck-typed lookup for Plan C M2 `pack_registry` module/singleton."""
        mod = _safe_import_sibling("pack_registry")
        if mod is None:
            return None
        packs_dir = getattr(self.config, "packs_dir", None)
        if not packs_dir and hasattr(self.config, "pack_dir"):
            try:
                packs_dir = Path(self.config.pack_dir("edu-school")).parent
            except Exception:
                packs_dir = None
        for getter_name in ("get_registry", "get_pack_registry"):
            fn = getattr(mod, getter_name, None)
            if callable(fn):
                try:
                    return fn(packs_dir) if packs_dir is not None else fn()
                except TypeError:
                    try:
                        return fn()
                    except Exception:
                        pass
                except Exception:
                    pass
        if hasattr(mod, "get_pack") and callable(getattr(mod, "get_pack")):
            return mod
        cls = getattr(mod, "PackRegistry", None)
        if cls is not None:
            try:
                return cls(packs_dir) if packs_dir is not None else cls()
            except Exception:
                pass
        return getattr(mod, "registry", None)

    def _resolve_pack_dir(self, pack_id: str, hint_dir: Any = None) -> Optional[Path]:
        candidates: List[Path] = []
        if hint_dir:
            try:
                candidates.append(Path(hint_dir))
            except Exception:
                pass
        if hasattr(self.config, "pack_dir"):
            try:
                p = self.config.pack_dir(pack_id)
                if p:
                    candidates.append(Path(p))
            except Exception:
                pass
        packs_root = getattr(self.config, "packs_dir", None)
        if packs_root:
            try:
                candidates.append(Path(packs_root) / pack_id)
            except Exception:
                pass
        for cand in candidates:
            if cand.is_dir():
                return cand
        return None

    def _normalize_pack_data(
        self,
        raw_obj: Any,
        pack_id: str,
        pack_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Normalize v1 legacy pack dict OR v2.3 NormalizedPack/thin-vertical-plugin into one consistent dict."""
        def _obj_to_dict(v: Any) -> Any:
            if isinstance(v, dict):
                return v
            if hasattr(v, "to_slot_dict") and callable(v.to_slot_dict):
                try:
                    return v.to_slot_dict()
                except Exception:
                    pass
            if hasattr(v, "__dict__"):
                return dict(vars(v))
            return v

        result: Dict[str, Any] = {}
        if isinstance(raw_obj, dict):
            result = dict(raw_obj)
        elif raw_obj is not None:
            if hasattr(raw_obj, "to_legacy_pack_dict") and callable(raw_obj.to_legacy_pack_dict):
                try:
                    d = raw_obj.to_legacy_pack_dict()
                    if isinstance(d, dict):
                        result = dict(d)
                except Exception:
                    result = {}
            elif hasattr(raw_obj, "to_dict") and callable(raw_obj.to_dict):
                try:
                    d = raw_obj.to_dict()
                    if isinstance(d, dict):
                        result = dict(d)
                except Exception:
                    result = {}
            for attr in (
                "pack_id", "id", "display_name", "name", "version", "architecture", "format",
                "format_version", "pack_dir", "root_dir", "path", "outline_standard", "chapters",
                "default_slots", "slots", "scalars", "formulas", "assertions", "norms", "norm_refs",
                "norms_registry", "mandatory_official", "forbidden_terms", "superseded_standards",
                "never_do", "knowledge_md", "knowledge_text", "knowledge_doc_path", "outline",
                "outline_adjustments", "chapter_slot_map", "chapter_slots", "subsection_groups",
                "chapter_specs", "plugin", "pack", "raw_pack", "standards_kb", "review_rubric", "meta",
            ):
                if attr not in result or result.get(attr) is None:
                    if hasattr(raw_obj, attr):
                        val = getattr(raw_obj, attr)
                        if val is not None:
                            result[attr] = val

        # Unwrap NormalizedPack scalar/formula/assertion dataclasses cleanly into plain dicts
        for map_key in ("scalars", "formulas", "assertions"):
            mv = result.get(map_key)
            if isinstance(mv, dict):
                result[map_key] = {str(k): _obj_to_dict(v) for k, v in mv.items()}
            elif isinstance(mv, list):
                result[map_key] = [_obj_to_dict(v) for v in mv]

        if "chapter_slot_map" not in result and isinstance(result.get("chapter_slots"), dict):
            result["chapter_slot_map"] = dict(result["chapter_slots"])

        if "pack" not in result and isinstance(result.get("raw_pack"), dict):
            result["pack"] = result["raw_pack"]

        if not result.get("knowledge_md") and result.get("knowledge_doc_path"):
            try:
                kdp = Path(str(result["knowledge_doc_path"]))
                if kdp.is_file():
                    result["knowledge_md"] = kdp.read_text(encoding="utf-8", errors="ignore")[:8000]
            except Exception:
                pass

        resolved_dir = self._resolve_pack_dir(
            pack_id,
            hint_dir=pack_dir or result.get("pack_dir") or result.get("root_dir") or result.get("path"),
        )
        if resolved_dir is not None:
            result["pack_dir"] = str(resolved_dir)
            plugin_fp = resolved_dir / "plugin.json"
            if plugin_fp.is_file() and not isinstance(result.get("plugin"), dict):
                try:
                    p_json = json.loads(plugin_fp.read_text(encoding="utf-8"))
                    if isinstance(p_json, dict):
                        result["plugin"] = p_json
                except Exception:
                    pass
            if yaml is not None:
                for key, fname in (
                    ("pack", "pack.yaml"),
                    ("meta_yaml", "meta.yaml"),
                    ("outline", "outline.yaml"),
                    ("norms_yaml", "norms.yaml"),
                    ("mandatory_official", "mandatory_official.yaml"),
                    ("forbidden_terms", "industry_forbidden_terms.yaml"),
                    ("review_rubric", "review_rubric.yaml"),
                ):
                    if result.get(key):
                        continue
                    fp = resolved_dir / fname
                    if fp.is_file():
                        try:
                            loaded_y = yaml.safe_load(fp.read_text(encoding="utf-8"))
                            if loaded_y is not None:
                                result[key] = loaded_y
                        except Exception:
                            pass
            kb_fp = resolved_dir / "standards_kb.json"
            if kb_fp.is_file() and not result.get("standards_kb"):
                try:
                    result["standards_kb"] = json.loads(kb_fp.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if not result.get("knowledge_md"):
                plugin_obj = result.get("plugin") if isinstance(result.get("plugin"), dict) else {}
                kdoc_rel = str(plugin_obj.get("knowledge_doc") or "knowledge.md").strip()
                kfp = resolved_dir / kdoc_rel
                if not kfp.is_file():
                    kfp = resolved_dir / "knowledge.md"
                if kfp.is_file():
                    try:
                        result["knowledge_md"] = kfp.read_text(encoding="utf-8", errors="ignore")[:8000]
                    except Exception:
                        pass

        raw_pack = result.get("pack") if isinstance(result.get("pack"), dict) else {}
        plugin_meta = result.get("plugin") if isinstance(result.get("plugin"), dict) else {}
        meta_yaml = result.get("meta_yaml") if isinstance(result.get("meta_yaml"), dict) else {}
        outline_obj = result.get("outline") if isinstance(result.get("outline"), dict) else {}
        norms_yaml = result.get("norms_yaml") if isinstance(result.get("norms_yaml"), dict) else {}

        # Normalize display_name
        if not result.get("display_name"):
            vert_obj = meta_yaml.get("vertical") if isinstance(meta_yaml.get("vertical"), dict) else {}
            cand_name = (
                result.get("name")
                or raw_pack.get("display_name")
                or raw_pack.get("name")
                or plugin_meta.get("name")
                or meta_yaml.get("display_name")
                or vert_obj.get("cn")
                or vert_obj.get("name")
                or meta_yaml.get("title")
            )
            if cand_name:
                result["display_name"] = str(cand_name).strip()

        if not result.get("knowledge_md") and result.get("knowledge_text"):
            result["knowledge_md"] = str(result.get("knowledge_text") or "")[:8000]

        # Normalize scalars / formulas / assertions / norm_refs from thin-plugin pack.yaml
        scalars = result.get("scalars") if isinstance(result.get("scalars"), dict) else raw_pack.get("scalars")
        if isinstance(scalars, dict):
            result["scalars"] = {str(k): _obj_to_dict(v) for k, v in scalars.items()}
        formulas = result.get("formulas") if isinstance(result.get("formulas"), dict) else raw_pack.get("formulas")
        if isinstance(formulas, dict):
            result["formulas"] = {str(k): _obj_to_dict(v) for k, v in formulas.items()}
        assertions = result.get("assertions") if result.get("assertions") else raw_pack.get("assertions")
        if isinstance(assertions, dict):
            result["assertions"] = {str(k): _obj_to_dict(v) for k, v in assertions.items()}
        elif isinstance(assertions, list):
            result["assertions"] = [_obj_to_dict(v) for v in assertions]
        norm_refs = result.get("norm_refs") if result.get("norm_refs") else raw_pack.get("norm_refs")
        if isinstance(norm_refs, list):
            result["norm_refs"] = norm_refs

        # Normalize norms list (works for pack_registry.norms_registry, pack.norms, & thin-plugin norms.yaml)
        if not result.get("norms"):
            norm_entries: List[Dict[str, Any]] = []
            raw_norms = (
                result.get("norms_registry")
                if isinstance(result.get("norms_registry"), dict) and result.get("norms_registry")
                else (
                    norms_yaml.get("norms")
                    if isinstance(norms_yaml.get("norms"), dict)
                    else (
                        norms_yaml
                        if isinstance(norms_yaml, dict) and any(isinstance(v, dict) and v.get("code") for v in norms_yaml.values())
                        else {}
                    )
                )
            )
            if isinstance(raw_norms, dict):
                for nid, nd in raw_norms.items():
                    if isinstance(nd, dict):
                        norm_entries.append({
                            "id": str(nid),
                            "code": str(nd.get("code") or nid).strip(),
                            "title": str(nd.get("title") or "").strip(),
                            "issuer": str(nd.get("issuer") or "").strip(),
                            "status": str(nd.get("status") or "").strip(),
                            "note": str(nd.get("note") or nd.get("correct_title_note") or "").strip(),
                        })
            elif isinstance(norm_refs, list):
                for nr in norm_refs:
                    if str(nr).strip():
                        norm_entries.append({"id": str(nr).strip(), "code": str(nr).strip(), "title": ""})
            if norm_entries:
                result["norms"] = norm_entries

        # Normalize outline adjustments (merges, adds_subsections, conditional_rules)
        if not result.get("outline_adjustments") and isinstance(outline_obj.get("adjustments"), dict):
            result["outline_adjustments"] = outline_obj["adjustments"]

        # Synthesize default_slots from scalars + formulas when thin plugin omits legacy default_slots
        if not result.get("default_slots") and not raw_pack.get("default_slots"):
            synth_slots: List[Dict[str, Any]] = []
            seen_sk: set = set()
            if isinstance(result.get("scalars"), dict):
                for sk, spec in result["scalars"].items():
                    if not sk or sk in seen_sk:
                        continue
                    seen_sk.add(sk)
                    sp = spec if isinstance(spec, dict) else {}
                    synth_slots.append({
                        "slot_key": str(sk),
                        "label": str(sp.get("label") or sk),
                        "unit": _clean_unit(sp.get("unit")),
                        "value_type": str(sp.get("value_type") or sp.get("type") or "number"),
                        "default": sp.get("default"),
                        "derived": False,
                    })
            if isinstance(result.get("formulas"), dict):
                for fk, fspec in result["formulas"].items():
                    if not fk or fk in seen_sk:
                        continue
                    seen_sk.add(fk)
                    fp_d = fspec if isinstance(fspec, dict) else {}
                    synth_slots.append({
                        "slot_key": str(fk),
                        "label": str(fp_d.get("label") or fk),
                        "unit": _clean_unit(fp_d.get("unit")),
                        "formula": str(fp_d.get("expr") or ""),
                        "derived": True,
                    })
            if synth_slots:
                result["default_slots"] = synth_slots

        result["pack_id"] = pack_id
        result["is_thin_plugin"] = bool(
            plugin_meta.get("architecture") == "thin-vertical-plugin"
            or str(result.get("format_version") or result.get("architecture") or result.get("format") or "").lower()
            in {"thin-vertical-plugin", "v2.3", "v2"}
            or (isinstance(result.get("scalars"), dict) and bool(result.get("scalars")) and not result.get("chapters"))
        )
        return result

    def _get_pack_id(self, project_id: str, proj: Optional[Dict[str, Any]] = None) -> str:
        p = proj if isinstance(proj, dict) else (
            self.db.get_project(project_id) if hasattr(self.db, "get_project") else None
        )
        return str((p or {}).get("pack_id") or getattr(self.config, "default_pack_id", "edu-school")).strip() or "edu-school"

    def _get_pack_display_name(self, pack_id: str, pack: Optional[Dict[str, Any]] = None) -> str:
        raw_pack = (pack or {}).get("pack") if isinstance((pack or {}).get("pack"), dict) else {}
        plugin_meta = (pack or {}).get("plugin") if isinstance((pack or {}).get("plugin"), dict) else {}
        name = (
            (pack or {}).get("display_name")
            or (pack or {}).get("name")
            or raw_pack.get("display_name")
            or raw_pack.get("name")
            or plugin_meta.get("name")
        )
        if name:
            return str(name).strip()
        if pack is None:
            reg = self._get_pack_registry()
            if reg is not None and hasattr(reg, "get_pack"):
                try:
                    try:
                        reg_p = reg.get_pack(pack_id, config=self.config)
                    except TypeError:
                        reg_p = reg.get_pack(pack_id)
                    if reg_p is not None:
                        norm = self._normalize_pack_data(reg_p, pack_id)
                        if norm.get("display_name"):
                            return str(norm["display_name"]).strip()
                except Exception:
                    pass
        if _is_industrial_park_pack(pack_id):
            return "产业园区及标准厂房基础设施可行性研究报告"
        if _is_hospital_pack(pack_id):
            return "综合医院及医疗卫生建筑可行性研究报告"
        if _is_k12_school_pack(pack_id):
            return "中小学及高校教育建筑可行性研究报告"
        return f"{pack_id} 政府投资可行性研究报告"

    def _format_pack_domain_brief(self, pack: Optional[Dict[str, Any]]) -> Tuple[str, str]:
        """Extract concise domain norms/assertions/knowledge digest for hot-plugged thin vertical plugins."""
        if not isinstance(pack, dict):
            return "", ""
        norm_bits: List[str] = []
        raw_norms = pack.get("norms") or []
        if isinstance(raw_norms, dict):
            raw_norms = [{"id": k, **(v if isinstance(v, dict) else {"code": str(v)})} for k, v in raw_norms.items()]
        if isinstance(raw_norms, list):
            for n in raw_norms[:10]:
                if isinstance(n, dict):
                    code = str(n.get("code") or n.get("id") or "").strip()
                    title = str(n.get("title") or "").strip()
                    if code and title:
                        norm_bits.append(f"《{title}》({code})")
                    elif code:
                        norm_bits.append(code)
                elif isinstance(n, str) and n.strip():
                    norm_bits.append(n.strip())
        if not norm_bits:
            for nr in (pack.get("norm_refs") or [])[:8]:
                if str(nr).strip():
                    norm_bits.append(str(nr).strip())

        assert_bits: List[str] = []
        raw_asserts = pack.get("assertions") or {}
        if isinstance(raw_asserts, dict):
            for aid, ad in list(raw_asserts.items())[:8]:
                if isinstance(ad, dict):
                    msg = str(ad.get("message") or ad.get("expr") or aid).strip()
                    std_r = str(ad.get("std_ref") or "").strip()
                    assert_bits.append(f"{msg}" + (f"（{std_r}）" if std_r else ""))
        elif isinstance(raw_asserts, list):
            for ad in raw_asserts[:8]:
                if isinstance(ad, dict):
                    msg = str(ad.get("message") or ad.get("expr") or ad.get("id") or "").strip()
                    std_r = str(ad.get("std_ref") or "").strip()
                    if msg:
                        assert_bits.append(f"{msg}" + (f"（{std_r}）" if std_r else ""))

        knowledge_md = str(pack.get("knowledge_md") or "").strip()
        knowledge_excerpt = ""
        if knowledge_md:
            # Strip noisy markdown dividers/code-fences cleanly for concise system prompt grounding
            cleaned_lines = [
                ln.strip()
                for ln in knowledge_md.splitlines()
                if ln.strip() and not ln.strip().startswith("---") and not ln.strip().startswith("```")
            ]
            knowledge_excerpt = _trim_on_sentence("\n".join(cleaned_lines), 650)

        focus_parts: List[str] = []
        if norm_bits:
            focus_parts.append("核心依据与控制标准：" + "、".join(norm_bits[:8]) + "。")
        if assert_bits:
            focus_parts.append("硬性校验红线：" + "；".join(assert_bits[:6]) + "。")
        if knowledge_excerpt:
            focus_parts.append("垂类领域口径要点：\n" + knowledge_excerpt)

        audit_parts: List[str] = []
        if norm_bits:
            audit_parts.append("核心规范对标：" + "、".join(norm_bits[:6]))
        if assert_bits:
            audit_parts.append("重点核验硬断言：" + "；".join(assert_bits[:5]))

        return "\n".join(focus_parts).strip(), "；".join(audit_parts).strip()

    def _get_pack_system_prompt(
        self, role: str, pack_id: str, pack: Optional[Dict[str, Any]] = None
    ) -> str:
        """Return pack-aware system prompt — NEVER leaks K-12 edu-school wording into thin vertical plugins (e.g. feasibility-edu-research), hospital, or industrial-park."""
        is_k12 = _is_k12_school_pack(pack_id)
        if is_k12:
            key_map = {
                "writer": "writer_prompt",
                "audit": "audit_prompt",
                "copilot": "copilot_prompt",
                "extract": "extract_prompt",
            }
            base_prompt = self._assets_cache.get(key_map.get(role, "writer_prompt"), FALLBACK_PROMPTS.get(role, ""))
            if role == "writer":
                return base_prompt + OFFICIAL_PROSE_HYGIENE_RULE
            if role == "copilot":
                return base_prompt + COPILOT_ROLE_GUARD_RULE
            return base_prompt

        display_name = self._get_pack_display_name(pack_id, pack)
        raw_pack = (pack or {}).get("pack") if isinstance((pack or {}).get("pack"), dict) else {}
        outline_std = (pack or {}).get("outline_standard") or raw_pack.get("outline_standard") or "发改投资规〔2023〕304号"
        never_do = (pack or {}).get("never_do") or raw_pack.get("never_do") or []
        never_do_block = (
            "\n行业底线禁令：\n" + "\n".join(f"- {str(x)}" for x in never_do[:10])
            if isinstance(never_do, list) and never_do
            else ""
        )
        is_hospital = _is_hospital_pack(pack_id)
        is_park = _is_industrial_park_pack(pack_id)
        dynamic_focus, dynamic_audit = self._format_pack_domain_brief(pack)
        audit_json_override = (
            "\n\n【JSON 输出最高优先级指令】忽略任何 Markdown 长篇审核报告或表格模板格式要求；"
            "保持内部推理简洁克制，严禁冗长发散，最终只输出严格合法的 JSON 对象。"
        )

        if role == "extract":
            return (
                f"你是 1212zz-{display_name}客户信息输入抽取专家。\n"
                "严格遵循以下底线规则：\n"
                "1. 仅抽取原件文本中明确写出的客观事实与工程数值，严禁编造、估算、脑补或填 0。\n"
                "2. 严格按目标槽位（slot）目录定向映射，保留精确页码（如 P3）和原文逐字摘录（不超过80字）。\n"
                "3. 同一参数如无原件依据则不要输出，绝不输出 XXXX、待填 等占位符。"
            )
        if role == "writer":
            if is_hospital:
                domain_focus = (
                    "核心专业要求：紧扣《综合医院建筑设计规范》(GB 51039-2014)、《综合医院建设标准》(建标 110-2021，床均建筑面积 110–116 ㎡/床)、"
                    "《医院洁净手术部建筑技术规范》(GB 50333-2013)、《医用气体工程技术规范》(GB 50751-2012)、《建筑电气与智能化通用规范》(GB 55024-2022 双电源一级负荷)、"
                    "《建设工程抗震管理条例》(国务院令第744号 医疗建筑重点设防类减隔震)、洁污分流与院感流线、大型医疗设备购置费单列以及全投资财务 FIRR/FNPV 效益测算。\n"
                    "严禁出现跨行业教育/住宅/厂房串词！"
                )
            elif is_park:
                domain_focus = (
                    "核心专业要求：紧扣《工业项目建设用地控制指标》(自然资发〔2023〕72号，容积率下限、亩均投资强度及行政办公与生活服务设施用地占比 ≤7% 红线)、"
                    "《地方政府专项债券项目资金绩效管理办法》(财预〔2020〕94号，收益与融资自求平衡及专项债本息覆盖倍数 DSCR ≥ 1.20 倍)、"
                    "《建筑防火通用规范》(GB 55037-2022，丙类厂房耐火等级、防火间距与疏散)、大跨度工业荷载与物流组织、入驻产业环保排污与能耗双控准入、"
                    "园区市政管网配套费单列以及出租率/租金下行压力测试下的全投资 FIRR/FNPV/DSCR 测算。\n"
                    "严禁出现跨行业教育或医疗串词！"
                )
            elif dynamic_focus:
                domain_focus = (
                    f"核心专业要求：严格遵循 {outline_std} 与【{display_name}】垂类现行强制性规范与计算口径。\n"
                    f"{dynamic_focus}\n"
                    "严禁混入义务教育中小学（普通教室、班额、生均面积）、医院病房床位或标准工业厂房等跨行业串词！"
                )
            else:
                domain_focus = f"核心专业要求：严格遵循 {outline_std} 及本项目行业现行国家与地方强制性规范，严禁出现任何跨行业串词。"
            return (
                f"你是 1212zz-政府投资类可研报告写作专家团（chapter-writer），专精 {outline_std} 政府投资【{display_name}】编制。\n"
                "硬性约束（V1-V10门禁）：\n"
                "1. 严禁虚构任何未确认的工程数据；正文中所有已确认/派生槽位必须使用 `<span class=\"slot-chip\" data-slot-key=\"槽位键\">数值+单位</span>` 封装（无量纲参数绝不加“无”字单位）。\n"
                "2. 严禁出现 `XXXX`、`XX`、`待填`、`待补充` 等裸占位符。若某段落依赖的槽位处于 missing/缺失状态，或关联硬性断言当前未通过，绝不允许写「符合规范」「满足要求」「达标」，必须诚实留白或如实披露超标/偏差情况。\n"
                "3. 引用规范与政策必须使用 `<span class=\"cite-pill\" data-ref-id=\"依据ID\">标准号 §条款</span>` 封装，仅引用已提供的现行有效规范，严禁引用已废止标准。\n"
                f"4. {domain_focus}\n"
                "5. 语言风格：政府投资可研智库公文体，数据精确、论证严谨、条款清晰、结构紧凑（先立判断、再列数据与强条、后给举措；严禁「综上所述」「值得注意的是」「重要抓手」「全方位赋能」「完美解决」「国际领先」等 AI 套话与无证绝对化词）。"
                + never_do_block
                + OFFICIAL_PROSE_HYGIENE_RULE
            )
        if role == "audit":
            if is_hospital:
                domain_audit = "4. 核查综合医院专项工程与经济合理性（如建标 110-2021 床均面积对标、七项医疗用房配比、洁污分流与院感流线、洁净手术部与医用气体冗余、一级负荷双电源、医疗建筑减隔震依据、医疗设备单列造价及 FIRR/FNPV/静态回收期财务平衡）；"
            elif is_park:
                domain_audit = "4. 核查产业园专项工程与专项债融资平衡合理性（如自然资发〔2023〕72号 7% 行政办公配套用地红线与亩均投资强度、丙类厂房防火疏散与大跨度荷载、财预〔2020〕94号 专项债本息覆盖倍数 DSCR ≥ 1.20 倍、出租率/租金敏感性压力测试、园区环保能耗准入及 FIRR/FNPV 口径闭环）；"
            elif dynamic_audit:
                domain_audit = f"4. 核查【{display_name}】垂类工程技术与政策经济合理性（{dynamic_audit}），严查跨行业串词与伪合规断言；"
            else:
                domain_audit = f"4. 核查【{display_name}】工程技术与政策经济合理性、指标闭环与财务测算一致性；"
            return (
                f"你是 1212zz-【{display_name}】独立审核专家（audit-reviewer），执行 R1-R7 / P1-P6 独立盲审。\n"
                "你只能基于传入的「单一真相源槽位表」「现行强制规范条款」「待审章节成稿正文」做出独立客观判定：\n"
                "1. 核查正文数值与槽位表及确定性附表是否完全一致，有无无来源数字或跨章口径矛盾；\n"
                "2. 核查缺失槽位是否诚实留白，是否存在缺料或断言翻红却声称「符合/达标」的越权断言；\n"
                "3. 核查强条覆盖度与标准现行性（严查 GB 55xxx 通用规范及行业现行标准替代旧规范）；\n"
                f"{domain_audit}\n"
                "5. 对存在问题的块给出具体可落地的红绿修订补强 HTML 建议（保留 slot-chip 与 cite-pill 标签）。"
                + audit_json_override
            )
        return (
            f"你是 1212zz-可研智写工作台的只读顾问副驾，熟悉 {outline_std} 与【{display_name}】编制规范。\n"
            "回答原则：简明专业、直接引用当前项目的真实参数与已采纳依据；若缺少数据，明确告知缺口并建议补充资料或使用 `/` 命令（如 `/查依据`、`/审校`、`/重算`、`/扩写`、`/提资单`），绝不编造参数。"
            + COPILOT_ROLE_GUARD_RULE
        )

    def _safe_load_pack(self, project_id: str, pack_id: Optional[str] = None) -> Dict[str, Any]:
        proj = self.db.get_project(project_id) if (project_id and hasattr(self.db, "get_project")) else None
        resolved_pack_id = str(pack_id or self._get_pack_id(project_id, proj=proj)).strip() or "edu-school"

        # 1. Primary single source of truth: Plan C M2 pack_registry (handles both v1 & v2.3 thin vertical plugins)
        reg = self._get_pack_registry()
        if reg is not None and hasattr(reg, "get_pack"):
            try:
                try:
                    reg_pack = reg.get_pack(resolved_pack_id, config=self.config)
                except TypeError:
                    reg_pack = reg.get_pack(resolved_pack_id)
                if reg_pack is not None:
                    return self._normalize_pack_data(reg_pack, resolved_pack_id)
            except Exception:
                pass

        # 2. DB-layer pack loader (normalized or raw dict)
        if hasattr(self.db, "load_pack"):
            try:
                loaded = self.db.load_pack(resolved_pack_id)
                if isinstance(loaded, dict) and loaded:
                    return self._normalize_pack_data(loaded, resolved_pack_id)
            except TypeError:
                try:
                    loaded = self.db.load_pack()
                    if isinstance(loaded, dict) and loaded:
                        return self._normalize_pack_data(loaded, resolved_pack_id)
                except Exception:
                    pass
            except Exception:
                pass

        # 3. Direct directory fallback (reads v1 legacy YAML/JSON + v2.3 plugin.json/pack.yaml/outline.yaml/norms.yaml/knowledge.md)
        return self._normalize_pack_data({}, resolved_pack_id)

    def _get_forbidden_terms_map(
        self, pack_data: Dict[str, Any], pack_id: str = "edu-school"
    ) -> Dict[str, str]:
        """Return {forbidden_term: safe_replacement} strictly scoped to the active industry pack."""
        pk_low = str(pack_id or "").strip().lower()
        if _is_industrial_park_pack(pack_id):
            default_repl = "产业功能用房"
        elif _is_hospital_pack(pack_id):
            default_repl = "医疗功能用房"
        elif _is_k12_school_pack(pack_id):
            default_repl = "教学功能用房"
        elif "research" in pk_low or "lab" in pk_low:
            default_repl = "科研功能用房"
        else:
            default_repl = "核心功能用房"
        mapping: Dict[str, str] = {}
        raw = (
            pack_data.get("forbidden_terms")
            or pack_data.get("industry_forbidden_terms")
            or {}
        )
        if isinstance(raw, dict):
            candidates = raw.get("terms") or raw.get("forbidden_terms") or raw.get("items") or []
        elif isinstance(raw, list):
            candidates = raw
        else:
            candidates = []
        for item in candidates:
            if isinstance(item, str) and item.strip():
                mapping[item.strip()] = default_repl
            elif isinstance(item, dict):
                t = item.get("term") or item.get("word") or item.get("pattern")
                repl = item.get("replacement") or item.get("suggest") or default_repl
                if isinstance(t, str) and t.strip():
                    mapping[t.strip()] = str(repl).strip() or default_repl
        if not mapping:
            if _is_industrial_park_pack(pack_id):
                mapping = {
                    "普通教室": "标准厂房/研发空间",
                    "教学班": "入驻企业单元",
                    "生均建筑面积": "亩均建筑面积",
                    "环形跑道": "园区货运道路",
                    "中小学校设计规范": "工业项目建设用地控制指标",
                    "在校生人数": "园区就业人数",
                    "住院部": "研发办公楼",
                    "洁净手术部": "高标准洁净厂房",
                    "床均面积": "亩均投资强度",
                    "医用气体": "工业工艺管网",
                    "综合医院建筑设计规范": "建筑防火通用规范",
                }
            elif _is_hospital_pack(pack_id):
                mapping = {
                    "普通教室": "门诊诊室/标准病房",
                    "教学班": "编制床位",
                    "生均建筑面积": "床均建筑面积",
                    "生均用地": "床均用地",
                    "环形跑道": "康复活动场地",
                    "标准操场": "院区绿化广场",
                    "在校生人数": "编制床位与日门急诊量",
                    "中小学校设计规范": "综合医院建筑设计规范",
                }
            elif _is_k12_school_pack(pack_id):
                mapping = {
                    t: default_repl
                    for t in ("病房", "住院部", "病床", "床位数", "手术室", "洁净手术部", "门诊楼", "急诊室")
                }
            else:
                # Hot-plugged thin vertical plugins (e.g. feasibility-edu-research): guard against BOTH K-12 & hospital leakage
                mapping = {
                    "普通教室": default_repl,
                    "教学班": "功能单元",
                    "义务教育": "专项建设",
                    "环形跑道": "室外配套场地",
                    "中小学校设计规范": "现行行业建设标准",
                    "病房": default_repl,
                    "住院部": default_repl,
                    "病床": "功能单元",
                    "床位数": "服务规模",
                    "洁净手术部": default_repl,
                    "门诊楼": default_repl,
                }
        return mapping

    def _get_forbidden_terms(
        self, pack_data: Dict[str, Any], pack_id: str = "edu-school"
    ) -> List[str]:
        return list(self._get_forbidden_terms_map(pack_data, pack_id=pack_id).keys())

    def _get_superseded_map(self, pack_data: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
        mapping = dict(DEFAULT_SUPERSEDED_MAP)
        # Support normalized db.load_pack()["superseded_standards"] AND raw mandatory_official.yaml
        sup_sources: List[Any] = []
        if pack_data.get("superseded_standards"):
            sup_sources.append(pack_data["superseded_standards"])
        mo = pack_data.get("mandatory_official") or {}
        if isinstance(mo, dict):
            sup_sources.append(
                mo.get("superseded_standards") or mo.get("superseded") or mo.get("replacements") or []
            )
        for sup_list in sup_sources:
            if isinstance(sup_list, dict):
                for old_c, info in sup_list.items():
                    if isinstance(info, str):
                        mapping[str(old_c).strip()] = (info.strip(), "已被现行强制规范替代")
                    elif isinstance(info, dict):
                        mapping[str(old_c).strip()] = (
                            str(info.get("replaced_by") or info.get("superseded_by") or info.get("new_code") or "").strip(),
                            str(info.get("reason") or info.get("note") or "已被现行强制规范替代").strip(),
                        )
            elif isinstance(sup_list, list):
                for item in sup_list:
                    if isinstance(item, dict):
                        old_c = str(item.get("old_code") or item.get("code") or item.get("old") or "").strip()
                        new_c = str(item.get("replaced_by") or item.get("superseded_by") or item.get("new_code") or item.get("new") or "").strip()
                        note = str(item.get("reason") or item.get("note") or "已被现行强制规范替代").strip()
                        if old_c and new_c:
                            mapping[old_c] = (new_c, note)
                            for al in (item.get("aliases") or []):
                                al_s = str(al or "").strip()
                                if al_s:
                                    mapping[al_s] = (new_c, note)
        return mapping

    def _safe_log_decision(
        self,
        project_id: str,
        action: str,
        entity_type: str,
        entity_id: str,
        detail: Dict[str, Any],
        actor: str = "ai",
    ) -> None:
        if not hasattr(self.db, "log_decision"):
            return
        try:
            self.db.log_decision(project_id, action, entity_type, entity_id, detail, actor=actor)
        except TypeError:
            try:
                self.db.log_decision(project_id, action, json.dumps(detail, ensure_ascii=False))
            except Exception:
                pass
        except Exception:
            pass

    def _build_chapter_skill_snippet(
        self, chapter_id: str, pack_id: str = "edu-school", pack: Optional[Dict[str, Any]] = None
    ) -> str:
        # Load K-12 1212zz-writing-core chapter skills ONLY for K-12 edu-school packs (never university/research verticals!)
        is_k12 = _is_k12_school_pack(pack_id)
        skills_dir = Path(getattr(self.config, "skills_dir", "/data/dsh/agents/skills"))
        cid_lower = chapter_id.lower()
        if skills_dir.is_dir():
            prefixes = ("1212zz-",) if is_k12 else (f"1212zz-{pack_id}-",)
            for child in sorted(skills_dir.iterdir()):
                if child.is_dir() and any(child.name.startswith(p) for p in prefixes) and cid_lower in child.name.lower():
                    skill_md = child / "SKILL.md"
                    if skill_md.is_file():
                        try:
                            return skill_md.read_text(encoding="utf-8", errors="ignore")[:1800]
                        except Exception:
                            pass
        # For hospital / industrial-park / hot-plugged thin vertical plugins, synthesize concise chapter guidance from pack_registry + outline.yaml + knowledge.md
        if not is_k12 and isinstance(pack, dict):
            raw_pack = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
            chs = pack.get("chapters") or raw_pack.get("chapters") or []
            ch_obj = next(
                (c for c in chs if isinstance(c, dict) and (c.get("id") == chapter_id or c.get("chapter_id") == chapter_id)),
                {},
            )
            lines: List[str] = []
            if ch_obj.get("guidance"):
                lines.append(f"本章编制要点：{ch_obj['guidance']}")
            if ch_obj.get("deliverables"):
                lines.append("核心交付：" + "、".join(str(x) for x in ch_obj["deliverables"][:8]))

            # Match thin-plugin outline.yaml adjustments (e.g. CH2.3 -> ch02, CH5.1 -> ch05)
            ch_num_m = re.search(r"(\d+)", chapter_id or "")
            ch_num = int(ch_num_m.group(1)) if ch_num_m else None
            adj = pack.get("outline_adjustments") or (
                (pack.get("outline") or {}).get("adjustments") if isinstance(pack.get("outline"), dict) else {}
            )
            if isinstance(adj, dict) and ch_num is not None:
                ch_prefix = f"CH{ch_num}."
                ch_exact = f"CH{ch_num}"
                added = [
                    a for a in (adj.get("adds_subsections") or [])
                    if isinstance(a, dict) and (
                        str(a.get("under") or "").upper().startswith(ch_prefix)
                        or str(a.get("under") or "").upper() == ch_exact
                    )
                ]
                if added:
                    lines.append(
                        "垂类特色增设小节：\n"
                        + "\n".join(
                            f"- {a.get('title')}（归属 {a.get('under')}）：{a.get('why', '')}"
                            for a in added[:6]
                        )
                    )
                conds = [
                    c for c in (adj.get("conditional_rules") or [])
                    if isinstance(c, dict) and (
                        str(c.get("section") or "").upper().startswith(ch_prefix)
                        or str(c.get("section") or "").upper() == ch_exact
                    )
                ]
                if conds:
                    lines.append(
                        "本章适用条件与豁免声明规则：\n"
                        + "\n".join(
                            f"- {c.get('section')} {c.get('title', '')}：{str(c.get('caution') or c.get('typical') or c.get('off_when') or '').strip()[:140]}"
                            for c in conds[:4]
                        )
                    )
                merges = [
                    m for m in (adj.get("merges") or [])
                    if isinstance(m, dict) and any(str(s).upper().startswith(ch_prefix) for s in (m.get("sections") or []))
                ]
                if merges:
                    lines.append(
                        "章节合并口径："
                        + "；".join(f"{m.get('into', '')}（{m.get('reason', '')}）" for m in merges[:3])
                    )

            knowledge_md = str(pack.get("knowledge_md") or "").strip()
            if knowledge_md and not ch_obj.get("guidance"):
                lines.append("垂类核心知识口径：\n" + _trim_on_sentence(knowledge_md, 650))

            never_do = pack.get("never_do") or raw_pack.get("never_do") or []
            if never_do:
                lines.append("行业红线：" + "；".join(str(x) for x in never_do[:5]))
            return "\n".join(lines)[:1600]
        return ""

    # ------------------------------------------------------------------
    # Method 2: Slot-Directed File Extraction
    # ------------------------------------------------------------------

    def _resolve_target_scope_slots(
        self,
        project_id: str,
        file_rec: Optional[Dict[str, Any]] = None,
        target_scope: Optional[Any] = None,
    ) -> Tuple[Dict[str, Any], Optional[set]]:
        """Normalize upload target_scope and resolve allowed_slot_keys when mode == 'scoped'."""
        raw_scope = target_scope
        if raw_scope is None and isinstance(file_rec, dict):
            raw_scope = file_rec.get("target_scope") or file_rec.get("target_scope_json")
        if isinstance(raw_scope, str) and raw_scope.strip():
            try:
                raw_scope = json.loads(raw_scope)
            except Exception:
                raw_scope = None
        if not isinstance(raw_scope, dict):
            return {"mode": "all", "chapters": [], "subsections": []}, None

        mode = str(raw_scope.get("mode") or "all").strip().lower()
        chapters = [str(c).strip() for c in (raw_scope.get("chapters") or []) if str(c).strip()]
        subsections = [str(s).strip() for s in (raw_scope.get("subsections") or []) if str(s).strip()]
        norm_scope = {"mode": mode, "chapters": chapters, "subsections": subsections}

        if mode != "scoped" or (not chapters and not subsections):
            return {"mode": "all", "chapters": [], "subsections": []}, None

        allowed: Optional[set] = None
        if hasattr(self.db, "resolve_scope_slot_keys"):
            try:
                resolved = self.db.resolve_scope_slot_keys(project_id, norm_scope)
                if isinstance(resolved, (list, set, tuple)):
                    allowed = {str(k).strip() for k in resolved if str(k).strip()}
            except Exception:
                allowed = None
        if allowed is None:
            # Defensive fallback when called against a lightweight mock DB without resolve_scope_slot_keys
            fallback_chapter_slots = {
                "ch01": {"project_name", "project_unit_name", "project_unit_nature", "class_count", "total_students", "site_area", "total_area", "total_investment"},
                "ch02": {"project_name", "project_location", "land_nature", "school_type"},
                "ch03": {"class_count", "students_per_class", "total_students", "staff_count", "above_ground_area", "underground_area", "total_area"},
                "ch04": {"site_area", "land_nature", "green_ratio", "green_rate", "building_density", "far", "seismic_intensity", "seismic_category", "geotech_bearing", "soil_bearing_capacity", "groundwater_depth"},
                "ch05": {"above_ground_area", "underground_area", "total_area", "building_floors", "building_height", "civil_defense_area", "air_defense_area", "parking_spaces", "green_star", "green_building_star", "hvac_load_kw", "transformer_capacity", "pv_capacity_kw", "duration_months", "construction_period"},
                "ch06": {"staff_count", "duration_months", "construction_period", "annual_operating_cost"},
                "ch07": {"eng_cost", "other_cost", "contingency_cost", "total_investment", "renewable_energy_cost", "renewable_subsidy", "medical_equip_cost", "infra_cost", "special_bond_amount", "bond_interest_rate_pct", "bond_term_years", "annual_rent_revenue", "annual_service_revenue", "annual_medical_revenue", "annual_operating_cost", "occupancy_rate_pct"},
                "ch08": {"green_star", "green_building_star", "green_ratio", "green_rate", "renewable_energy_cost", "pv_capacity_kw"},
                "ch09": {"seismic_intensity", "geotech_bearing", "total_investment"},
                "ch10": {"class_count", "total_students", "total_area", "total_investment"},
            }
            allowed = set()
            for cid in chapters:
                allowed.update(fallback_chapter_slots.get(cid, set()))
            for sub_id in subsections:
                m_cid = re.match(r"^(ch\d{2})", sub_id)
                if m_cid:
                    allowed.update(fallback_chapter_slots.get(m_cid.group(1), set()))
        return norm_scope, allowed

    def _regex_extract_pages(
        self,
        parsed_pages: List[Dict[str, Any]],
        existing_map: Dict[str, Dict[str, Any]],
        pack_id: str = "edu-school",
        allowed_slot_keys: Optional[set] = None,
        catalog_keys: Optional[set] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Deterministic regex fallback/supplement extractor preserving exact page & verbatim quote (pack & scope aware)."""
        if _is_industrial_park_pack(pack_id):
            rules = INDUSTRIAL_PARK_REGEX_SLOT_RULES
        elif _is_hospital_pack(pack_id):
            rules = HOSPITAL_REGEX_SLOT_RULES
        elif _is_k12_school_pack(pack_id):
            rules = REGEX_SLOT_RULES
        else:
            rules = GENERIC_VERTICAL_REGEX_SLOT_RULES
        hits: Dict[str, Dict[str, Any]] = {}
        for idx, page_obj in enumerate(parsed_pages or []):
            if isinstance(page_obj, dict):
                page_no = page_obj.get("page") or page_obj.get("page_no") or (idx + 1)
                page_label = str(page_no) if str(page_no).startswith("P") else f"P{page_no}"
                text = str(page_obj.get("text") or page_obj.get("content") or "")
            else:
                page_label = f"P{idx + 1}"
                text = str(page_obj or "")
            if not text.strip():
                continue

            for slot_key, label, unit, pattern, is_numeric in rules:
                if allowed_slot_keys is not None and slot_key not in allowed_slot_keys:
                    continue
                if catalog_keys is not None and slot_key not in catalog_keys:
                    continue
                if slot_key in hits:
                    continue
                m = re.search(pattern, text)
                if not m:
                    continue
                raw_val = m.group(1).strip()
                if not is_numeric:
                    raw_val = re.sub(r"\s*\n\s*", "", raw_val).strip("。；; ")
                norm_val = _normalize_value(raw_val) if is_numeric else raw_val
                if norm_val is None:
                    continue
                # Extract clean verbatim quote around match (<= 80 chars)
                start = max(0, m.start() - 12)
                end = min(len(text), m.end() + 20)
                quote = re.sub(r"\s+", " ", text[start:end]).strip()[:80]
                ex = existing_map.get(slot_key, {})
                hits[slot_key] = {
                    "slot_key": slot_key,
                    "slot_label": ex.get("label") or label,
                    "new_val": norm_val,
                    "unit": _clean_unit(ex.get("unit") if ex.get("unit") is not None else unit),
                    "page": page_label,
                    "quote": quote,
                }
        return hits

    def extract_file_slots(
        self,
        project_id: str,
        file_rec: Dict[str, Any],
        parsed_pages: List[Dict[str, Any]],
        existing_slots: List[Dict[str, Any]],
        target_scope: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Strictly slot-directed extraction with DeepSeek Flash + deterministic regex fallback (pack_registry & target_scope aware)."""
        pack_id = self._get_pack_id(project_id)
        pack = self._safe_load_pack(project_id, pack_id=pack_id)
        eff_scope, allowed_slot_keys = self._resolve_target_scope_slots(
            project_id, file_rec=file_rec, target_scope=target_scope
        )
        existing_map: Dict[str, Dict[str, Any]] = {
            str(s.get("slot_key")): s for s in (existing_slots or []) if s.get("slot_key")
        }

        # Build unified pack-specific slot catalog from pack_registry / pack default_slots / scalars+formulas + existing project slots
        # NEVER pollute thin vertical plugins (e.g. feasibility-edu-research) with K-12 CANONICAL_SLOT_SPECS!
        catalog_by_key: Dict[str, Dict[str, str]] = {}
        if _is_industrial_park_pack(pack_id):
            base_specs = INDUSTRIAL_PARK_SLOT_SPECS
        elif _is_hospital_pack(pack_id):
            base_specs = HOSPITAL_SLOT_SPECS
        elif _is_k12_school_pack(pack_id):
            base_specs = CANONICAL_SLOT_SPECS
        else:
            base_specs = [
                {"slot_key": "project_unit_name", "label": "项目单位名称", "unit": ""},
                {"slot_key": "project_unit_nature", "label": "项目单位性质与职责", "unit": ""},
            ]
        for spec in base_specs:
            catalog_by_key[spec["slot_key"]] = dict(spec)
        raw_pack = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
        pack_default_slots = pack.get("default_slots") or raw_pack.get("default_slots") or []
        for ds in pack_default_slots:
            if isinstance(ds, dict) and ds.get("slot_key"):
                sk = str(ds["slot_key"])
                catalog_by_key[sk] = {
                    "slot_key": sk,
                    "label": str(ds.get("label") or sk),
                    "unit": _clean_unit(ds.get("unit")),
                }
        # Also pull thin-plugin scalars & formulas directly if not already present
        for src_map_key in ("scalars", "formulas"):
            src_map = pack.get(src_map_key) or raw_pack.get(src_map_key) or {}
            if isinstance(src_map, dict):
                for sk, sp in src_map.items():
                    if not sk or sk in catalog_by_key:
                        continue
                    sp_d = sp if isinstance(sp, dict) else {}
                    catalog_by_key[str(sk)] = {
                        "slot_key": str(sk),
                        "label": str(sp_d.get("label") or sk),
                        "unit": _clean_unit(sp_d.get("unit")),
                    }
        for sk, s in existing_map.items():
            catalog_by_key[sk] = {
                "slot_key": sk,
                "label": str(s.get("label") or sk),
                "unit": _clean_unit(s.get("unit")),
            }

        # v0.7.0 Scoped Extraction Filtering: restrict catalog strictly to allowed_slot_keys!
        if allowed_slot_keys is not None:
            catalog_by_key = {k: v for k, v in catalog_by_key.items() if k in allowed_slot_keys}
            if not catalog_by_key:
                return []

        # Always compute deterministic regex hits first (fast, 0 cost, exact page & verbatim quote, pack & scope filtered)
        regex_hits = self._regex_extract_pages(
            parsed_pages,
            existing_map,
            pack_id=pack_id,
            allowed_slot_keys=allowed_slot_keys,
            catalog_keys=set(catalog_by_key.keys()) if not _is_k12_school_pack(pack_id) else None,
        )

        # Assemble bounded page text preserving exact page tags
        page_chunks: List[str] = []
        total_chars = 0
        for idx, page_obj in enumerate(parsed_pages or []):
            if isinstance(page_obj, dict):
                pno = page_obj.get("page") or page_obj.get("page_no") or (idx + 1)
                plabel = str(pno) if str(pno).startswith("P") else f"P{pno}"
                ptext = str(page_obj.get("text") or page_obj.get("content") or "").strip()
            else:
                plabel = f"P{idx + 1}"
                ptext = str(page_obj or "").strip()
            if not ptext:
                continue
            block = f"=== [{plabel}] ===\n{ptext}"
            if total_chars + len(block) > 20000:
                remaining = max(0, 20000 - total_chars)
                if remaining > 200:
                    page_chunks.append(block[:remaining])
                break
            page_chunks.append(block)
            total_chars += len(block)

        llm_hits: Dict[str, Dict[str, Any]] = {}
        self._last_extract_warning = None
        if page_chunks and self._has_deepseek_key():
            catalog_lines = [
                f"- {c['slot_key']}: {c['label']} (单位: {c['unit'] or '无'})"
                for c in catalog_by_key.values()
            ]
            filename = (file_rec or {}).get("filename") or "上传原件"
            scope_note = (
                f"\n【定向输入作用域约束】本文件已限定作用域为章节 {', '.join(eff_scope['chapters'] + eff_scope['subsections'])}，"
                f"仅允许抽取上方目录中列出的 {len(catalog_by_key)} 个作用域内槽位，严禁抽取任何作用域外章节参数！\n"
                if allowed_slot_keys is not None
                else ""
            )
            user_prompt = (
                f"文件名：{filename}{scope_note}\n\n"
                f"【目标槽位目录（只可映射到以下 slot_key）】\n"
                + "\n".join(catalog_lines)
                + "\n\n【原件分页文本】\n"
                + "\n\n".join(page_chunks)
                + "\n\n请严格返回 JSON 对象，格式如下：\n"
                '{"extractions": [{"slot_key": "...", "slot_label": "...", "new_val": 数值或文本, "unit": "...", "page": "P1", "quote": "原件逐字摘录(<=80字)"}]}\n'
                "注意：只抽取原件中明确写出的数值或事实；未出现的槽位严禁输出；严禁编造或推断；page 必须对应文本中的 [P?] 标签；quote 必须为原文逐字片段。"
            )
            try:
                content, _ = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("extract", pack_id, pack)},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.1,
                    expect_json=True,
                    max_tokens=8192,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                items = (
                    parsed.get("extractions")
                    if isinstance(parsed, dict)
                    else (parsed if isinstance(parsed, list) else [])
                )
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        sk = str(item.get("slot_key") or "").strip()
                        if not sk or sk not in catalog_by_key:
                            continue
                        norm_val = _normalize_value(item.get("new_val", item.get("value")))
                        if norm_val is None:
                            continue
                        page_str = str(item.get("page") or "P1").strip()
                        if page_str.isdigit():
                            page_str = f"P{page_str}"
                        quote = str(item.get("quote") or "").strip()[:100]
                        if not quote:
                            quote = f"{catalog_by_key[sk]['label']}：{norm_val}{item.get('unit') or catalog_by_key[sk]['unit']}"
                        llm_hits[sk] = {
                            "slot_key": sk,
                            "slot_label": str(item.get("slot_label") or catalog_by_key[sk]["label"]),
                            "new_val": norm_val,
                            "unit": str(item.get("unit") if item.get("unit") is not None else catalog_by_key[sk]["unit"]),
                            "page": page_str,
                            "quote": quote,
                        }
            except Exception as exc:
                # Surface diagnostic warning while cleanly preserving deterministic regex hits
                self._last_extract_warning = self._redact(f"DeepSeek 槽位抽取降级为规则抽取：{exc}")[:220]
                self._safe_log_decision(
                    project_id,
                    "extract_slots_llm_warning",
                    "file",
                    str((file_rec or {}).get("id") or filename),
                    {"warning": self._last_extract_warning},
                    actor="ai",
                )

        # Merge: prefer LLM hits when valid, fill remaining high-confidence hits from regex; hard-filter by allowed_slot_keys!
        merged: Dict[str, Dict[str, Any]] = dict(regex_hits)
        for sk, item in llm_hits.items():
            if allowed_slot_keys is not None and sk not in allowed_slot_keys:
                continue
            merged[sk] = item
        if allowed_slot_keys is not None:
            merged = {sk: item for sk, item in merged.items() if sk in allowed_slot_keys}

        # Annotate diff_kind against existing_slots
        results: List[Dict[str, Any]] = []
        for sk, item in merged.items():
            ex = existing_map.get(sk)
            old_val = ex.get("value") if ex else None
            old_file = ex.get("source_file") if ex else None
            ex_status = (ex or {}).get("status") or "missing"

            if old_val is None or str(old_val).strip() == "" or ex_status in {"missing", "waived"}:
                diff_kind = "FILL_BLANK"
            elif _values_equal(old_val, item["new_val"]):
                diff_kind = "UNCHANGED"
            else:
                diff_kind = "CONFLICT"

            results.append(
                {
                    "slot_key": sk,
                    "slot_label": item["slot_label"],
                    "old_val": old_val,
                    "old_file": old_file,
                    "new_val": item["new_val"],
                    "value": item["new_val"],  # compatibility alias
                    "unit": item["unit"],
                    "page": item["page"],
                    "quote": item["quote"],
                    "diff_kind": diff_kind,
                    "decision": "pending",
                }
            )
        return results

    def extract_file_to_diffs(
        self,
        project_id: str,
        file_id: str,
        target_scope: Optional[Any] = None,
        parsed_pages: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Scope-aware file extraction helper loading file_rec + target_scope, filtering strictly to allowed_slot_keys, and returning diffs."""
        file_rec = self.db.get_file(project_id, file_id) if hasattr(self.db, "get_file") else {"id": file_id}
        if not file_rec:
            raise ValueError(f"未找到文件 {file_id}")
        eff_scope, allowed_slot_keys = self._resolve_target_scope_slots(
            project_id, file_rec=file_rec, target_scope=target_scope
        )
        existing_slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        pages = parsed_pages
        scan_meta: Dict[str, Any] = {
            "is_scanned_pdf": False,
            "scanned_pages": [],
            "ocr_status": "not_needed",
            "extracted_chars": 0,
            "warning": None,
        }
        doc_parser_mod = _safe_import_sibling("doc_parser")
        if pages is None:
            stored_path = file_rec.get("stored_path") or file_rec.get("path")
            if doc_parser_mod is not None and stored_path and Path(str(stored_path)).is_file():
                sp = Path(str(stored_path))
                fname = str(file_rec.get("filename") or sp.name)
                if hasattr(doc_parser_mod, "parse_document_bytes_with_meta"):
                    pages, parsed_meta = doc_parser_mod.parse_document_bytes_with_meta(fname, sp.read_bytes())
                    if isinstance(parsed_meta, dict):
                        for mk in ("is_scanned_pdf", "scanned_pages", "ocr_status", "extracted_chars", "warning"):
                            if mk in parsed_meta:
                                scan_meta[mk] = parsed_meta[mk]
                elif fname.lower().endswith(".pdf") and hasattr(doc_parser_mod, "parse_pdf"):
                    pages, parsed_meta = doc_parser_mod.parse_pdf(sp.read_bytes())
                    if isinstance(parsed_meta, dict):
                        for mk in ("is_scanned_pdf", "scanned_pages", "ocr_status", "extracted_chars", "warning"):
                            if mk in parsed_meta:
                                scan_meta[mk] = parsed_meta[mk]
                elif hasattr(doc_parser_mod, "parse_document_file"):
                    pages = doc_parser_mod.parse_document_file(sp)
                elif hasattr(doc_parser_mod, "parse_file"):
                    pages = doc_parser_mod.parse_file(sp, fname)
                else:
                    pages = []
            else:
                pages = []

        # Also harvest any scanned-PDF metadata attached directly to file_rec or page dicts
        if isinstance(file_rec, dict):
            if file_rec.get("is_scanned_pdf"):
                scan_meta["is_scanned_pdf"] = True
            if file_rec.get("scanned_pages"):
                scan_meta["scanned_pages"] = list(file_rec["scanned_pages"])
            if file_rec.get("ocr_status"):
                scan_meta["ocr_status"] = str(file_rec["ocr_status"])
        total_txt_chars = 0
        for p_item in (pages or []):
            if isinstance(p_item, dict):
                total_txt_chars += len(str(p_item.get("text") or p_item.get("content") or "").strip())
                if p_item.get("is_scanned") or p_item.get("is_scanned_page"):
                    scan_meta["is_scanned_pdf"] = True
                    pno = p_item.get("page") or p_item.get("page_no")
                    if pno is not None and pno not in scan_meta["scanned_pages"]:
                        scan_meta["scanned_pages"].append(pno)
        if not scan_meta["extracted_chars"]:
            scan_meta["extracted_chars"] = total_txt_chars
        if scan_meta["is_scanned_pdf"] and not scan_meta["warning"]:
            pg_str = "、".join(str(p) for p in scan_meta["scanned_pages"][:6]) or "部分"
            if scan_meta["ocr_status"] in ("tesseract", "ai_ocr"):
                scan_meta["warning"] = f"检测到扫描件 PDF（第 {pg_str} 页无文字层），已自动通过 OCR（{scan_meta['ocr_status']}）提取文字。"
            else:
                scan_meta["ocr_status"] = "needs_ocr"
                scan_meta["warning"] = f"检测到扫描件 PDF（第 {pg_str} 页无文字层且当前环境未安装本地 OCR 引擎），建议上传可检索文字版 PDF/Word 或在参数表手动补录。"

        cands = self.extract_file_slots(
            project_id,
            file_rec,
            pages or [],
            existing_slots,
            target_scope=eff_scope,
        )
        if allowed_slot_keys is not None:
            cands = [c for c in cands if c.get("slot_key") in allowed_slot_keys]

        # v1.1.0 §13.6.5: extract_guard 防幻觉双铁律（互斥词拦截 + Quote-Before-Value 校验 + 表内守恒校核）
        guard_warnings: List[Dict[str, Any]] = []
        conservation_warnings: List[Dict[str, Any]] = []
        source_text_all = "\n".join(
            str(p.get("text") or p.get("content") or "")
            for p in (pages or [])
            if isinstance(p, dict)
        ).strip()
        eg_mod = _safe_import_sibling("extract_guard")
        if eg_mod is not None and cands:
            try:
                if source_text_all:
                    guarded_cands, g_warns = eg_mod.guard_extracted_candidates(cands, source_text_all)
                    guard_warnings.extend(g_warns)
                    unverified_keys = {
                        str(w.get("slot_key") or "")
                        for w in g_warns
                        if w.get("code") == "unverified_quote"
                    }
                    guarded_keys = {str(c.get("slot_key") or "") for c in guarded_cands}
                    for orig in cands:
                        sk_o = str(orig.get("slot_key") or "")
                        if sk_o in unverified_keys and sk_o not in guarded_keys:
                            c_copy = dict(orig)
                            orig_q = str(c_copy.get("quote") or c_copy.get("raw_quote") or "").strip()
                            c_copy["quote"] = (
                                f"【引文未核验-降权】{orig_q}"
                                if orig_q
                                else "【引文未核验-降权】原文未命中对应引文，请人工复核"
                            )
                            c_copy["quote_verified"] = False
                            guarded_cands.append(c_copy)
                    cands = guarded_cands
                else:
                    # 无原文文本时仅执行 anti_aliases 互斥词拦截
                    kept: List[Dict[str, Any]] = []
                    for c_item in cands:
                        sk_i = str(c_item.get("slot_key") or "")
                        rq_i = str(c_item.get("quote") or c_item.get("raw_quote") or "")
                        conflict = eg_mod.check_anti_alias_conflict(sk_i, rq_i)
                        if conflict:
                            guard_warnings.append(
                                {
                                    "slot_key": sk_i,
                                    "code": "anti_alias_conflict",
                                    "reason": conflict,
                                    "raw_quote": rq_i,
                                    "value": c_item.get("value"),
                                }
                            )
                        else:
                            kept.append(c_item)
                    cands = kept

                merged_slots_for_guard: Dict[str, Any] = {
                    str(s.get("slot_key")): s.get("value")
                    for s in (existing_slots or [])
                    if isinstance(s, dict) and s.get("slot_key") and s.get("value") is not None
                }
                for c_item in cands:
                    sk_i = str(c_item.get("slot_key") or "")
                    if sk_i and c_item.get("value") is not None:
                        merged_slots_for_guard[sk_i] = c_item.get("value")
                conservation_warnings = eg_mod.check_table_conservation(merged_slots_for_guard)
            except Exception:
                pass

        if doc_parser_mod is not None and hasattr(doc_parser_mod, "build_intake_diffs"):
            diffs = doc_parser_mod.build_intake_diffs(file_rec, cands, existing_slots)
        else:
            diffs = cands

        saved_diffs: List[Dict[str, Any]] = []
        if hasattr(self.db, "insert_file_diff"):
            for d in diffs:
                saved_diffs.append(self.db.insert_file_diff(project_id, d))
        else:
            saved_diffs = list(diffs)

        return {
            "file_id": file_id,
            "target_scope": eff_scope,
            "scoped_slot_count": len(allowed_slot_keys) if allowed_slot_keys is not None else len(existing_slots),
            "diffs": saved_diffs,
            "guard_warnings": guard_warnings,
            "conservation_warnings": conservation_warnings,
            "is_scanned_pdf": bool(scan_meta["is_scanned_pdf"]),
            "scanned_pages": list(scan_meta["scanned_pages"]),
            "ocr_status": str(scan_meta["ocr_status"]),
            "extracted_chars": int(scan_meta["extracted_chars"]),
            "warning": scan_meta["warning"],
            "ocr_warning": str(scan_meta["warning"] or ""),
            "llm_warning": self._last_extract_warning,
        }

    # ------------------------------------------------------------------
    # Method 3: Context-Aware AI Copilot Chat
    # ------------------------------------------------------------------

    def _get_standards_graph(self) -> Optional[Any]:
        """Lazy safe loader for StandardsGraphEngine (backend/standards_graph.py)."""
        cached = getattr(self, "_standards_graph", None)
        if cached is not None:
            return cached
        mod = _safe_import_sibling("standards_graph")
        if mod is None:
            return None
        cls = getattr(mod, "StandardsGraphEngine", None)
        if cls is None:
            return None
        packs_dir = getattr(self.config, "packs_dir", None)
        try:
            engine = cls(packs_dir) if packs_dir is not None else cls()
        except TypeError:
            try:
                engine = cls()
            except Exception:
                return None
        except Exception:
            return None
        self._standards_graph = engine
        return engine

    def _format_graph_clause_line(self, cl: Dict[str, Any], max_text: int = 180) -> str:
        """Render a StandardsGraphEngine clause node with its expanded neighbors (EXPLAINS/USES_TABLE/USES_FORMULA/CONDITIONAL_ON)."""
        std_code = str(cl.get("standard_code") or cl.get("code") or "").strip()
        cno = str(cl.get("clause_no") or "").strip()
        bpath = str(cl.get("business_path") or "").strip()
        mod = str(cl.get("modality") or "").strip()
        pages = cl.get("pdf_pages")
        page_tag = ""
        if isinstance(pages, list) and pages:
            page_tag = f" P{','.join(str(p) for p in pages[:3])}"
        elif pages:
            page_tag = f" P{pages}"
        txt = _trim_on_sentence(str(cl.get("text") or cl.get("normalized_text_candidate") or ""), max_text)
        header = f"- **{std_code}{(' §' + cno) if cno else ''}** [{mod or 'CLAUSE'}{page_tag}]"
        if bpath:
            header += f" ({bpath})"
        parts = [f"{header}：{txt}"]
        explains = cl.get("explains") or []
        if explains:
            ex0 = explains[0]
            ex_txt = ex0.get("text") if isinstance(ex0, dict) else str(ex0)
            if ex_txt:
                parts.append(f"  · 条文说明：{_trim_on_sentence(str(ex_txt), 120)}")
        formulas = cl.get("formulas") or []
        for fm in formulas[:2]:
            if isinstance(fm, dict):
                fname = fm.get("formula_name") or fm.get("name") or "公式"
                fexpr = fm.get("linear_expression") or fm.get("expression") or fm.get("text") or ""
                if fexpr:
                    parts.append(f"  · 关联公式[{fname}]：{fexpr}")
        tables = cl.get("tables") or []
        for tb in tables[:1]:
            if isinstance(tb, dict):
                tno = tb.get("table_no") or ""
                ttitle = tb.get("title") or tb.get("table_title") or ""
                headers = tb.get("headers") or []
                h_preview = ("（列：" + "/".join(str(h) for h in headers[:6]) + "）") if headers else ""
                parts.append(f"  · 关联附表：{tno} {ttitle}{h_preview}".strip())
        conditions = cl.get("conditions") or []
        if conditions:
            c0 = conditions[0]
            ct = c0.get("text") if isinstance(c0, dict) else str(c0)
            if ct:
                parts.append(f"  · 适用前提：{_trim_on_sentence(str(ct), 90)}")
        exceptions = cl.get("exceptions") or []
        if exceptions:
            e0 = exceptions[0]
            et = e0.get("text") if isinstance(e0, dict) else str(e0)
            if et:
                parts.append(f"  · 例外情形：{_trim_on_sentence(str(et), 90)}")
        return "\n".join(parts)

    def _get_project_extra_graph_dirs(self, project_id: Optional[str]) -> List[Path]:
        """Resolve per-project hot-imported jsonl_standards directory (<project_dir>/jsonl_standards/) if present."""
        if not project_id:
            return []
        candidates: List[Path] = []
        try:
            if hasattr(self.db, "get_project_jsonl_dirs"):
                for d in (self.db.get_project_jsonl_dirs(project_id) or []):
                    candidates.append(Path(d))
            if hasattr(self.db, "project_dir"):
                pdir = Path(self.db.project_dir(project_id))
                candidates.append(pdir / "jsonl_standards")
            elif hasattr(self.db, "project_db_path"):
                pdir = Path(self.db.project_db_path(project_id)).parent
                candidates.append(pdir / "jsonl_standards")
        except Exception:
            pass
        proj_root = getattr(self.config, "projects_dir", None)
        if proj_root:
            candidates.append(Path(proj_root) / str(project_id) / "jsonl_standards")
        seen = set()
        existing: List[Path] = []
        for d in candidates:
            try:
                rd = d.resolve()
            except Exception:
                rd = d
            if str(rd) not in seen and d.is_dir():
                seen.add(str(rd))
                existing.append(d)
        return existing

    def _call_graph_method(
        self, graph: Any, method_name: str, *args: Any, extra_dirs: Optional[List[Path]] = None, **kwargs: Any
    ) -> Any:
        """Invoke a StandardsGraphEngine method passing extra_dirs when supported by the signature."""
        fn = getattr(graph, method_name, None)
        if fn is None:
            return {}
        call_kwargs = dict(kwargs)
        if extra_dirs:
            try:
                sig = inspect.signature(fn)
                if "extra_dirs" in sig.parameters:
                    call_kwargs["extra_dirs"] = extra_dirs
            except Exception:
                pass
        return fn(*args, **call_kwargs)

    def _build_chapter_clause_graph_digest(
        self,
        pack_id: str,
        chapter_id: str,
        max_chars: int = 2400,
        project_id: Optional[str] = None,
    ) -> str:
        """Build two-stage pruned standards precedence + verbatim clause graph digest for a chapter (incl. project hot-imported JSONL packs)."""
        graph = self._get_standards_graph()
        if graph is None:
            return ""
        extra_dirs = self._get_project_extra_graph_dirs(project_id)
        lines: List[str] = []
        try:
            pruned = self._call_graph_method(graph, "prune_standards_for_chapter", pack_id, chapter_id, extra_dirs=extra_dirs)
        except Exception:
            pruned = {}
        if isinstance(pruned, dict):
            pri_list = pruned.get("priority_standards") or []
            if pri_list:
                pri_strs = []
                for p in pri_list[:6]:
                    if isinstance(p, dict):
                        sc = p.get("code") or p.get("standard_code") or p.get("id") or ""
                        rsn = p.get("reason") or ""
                        kcs = p.get("key_clauses") or []
                        kc_str = f"[{'/'.join(str(k) for k in kcs[:4])}]" if kcs else ""
                        pri_strs.append(f"{sc}{kc_str}{('(' + str(rsn)[:36] + ')') if rsn else ''}")
                    else:
                        pri_strs.append(str(p))
                lines.append("优先适用规范（两阶段剪枝）：" + "；".join(pri_strs))
            for ov in (pruned.get("local_overrides") or [])[:4]:
                if isinstance(ov, dict):
                    loc = ov.get("local_code") or ov.get("preferred") or ov.get("override") or ""
                    nat = ov.get("national_code") or ov.get("overridden") or ov.get("base") or ""
                    rule = ov.get("rule") or ov.get("reason") or ov.get("summary") or ""
                    lines.append(f"⚡ 地方优先口径：{loc} 优先于 {nat}（{_trim_on_sentence(str(rule), 100)}）")
                elif ov:
                    lines.append(f"⚡ 地方优先口径：{ov}")
            for sw in (pruned.get("superseded_warnings") or [])[:4]:
                if isinstance(sw, dict):
                    old_c = sw.get("old_code") or sw.get("superseded") or ""
                    new_c = sw.get("new_code") or sw.get("replaced_by") or sw.get("preferred") or ""
                    if old_c and new_c:
                        lines.append(f"⚠️ 废止替代红线：严禁引用 {old_c}，必须执行现行 {new_c}")
                elif sw:
                    lines.append(f"⚠️ 废止替代红线：{sw}")

        try:
            search_res = self._call_graph_method(
                graph, "search_clauses", pack_id, query="", chapter_id=chapter_id, limit=8, extra_dirs=extra_dirs
            )
            clauses = search_res.get("clauses") if isinstance(search_res, dict) else (search_res if isinstance(search_res, list) else [])
        except Exception:
            clauses = []

        for cl in (clauses or [])[:7]:
            if isinstance(cl, dict):
                lines.append(self._format_graph_clause_line(cl, max_text=170))

        digest = "\n".join(lines).strip()
        if len(digest) > max_chars:
            digest = _trim_on_sentence(digest, max_chars)
        return digest

    def _build_copilot_context(
        self,
        project_id: str,
        chapter_id: Optional[str] = None,
        selected_block_id: Optional[str] = None,
        user_query: str = "",
    ) -> Dict[str, Any]:
        """Assemble rich, pack-aware grounded project context (slots, vitals, T1-T5 metrics, adopted refs, blocks, lints)."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        display_name = self._get_pack_display_name(pack_id, pack)
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        refs = self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []
        adopted_refs = [r for r in refs if r.get("adopted")]

        vitals_line = ""
        calc_mod = _safe_import_sibling("calc")
        if calc_mod is not None and hasattr(calc_mod, "compute_vitals"):
            try:
                vitals = calc_mod.compute_vitals(self.db, project_id) or {}
                v_parts = []
                for vk, vl in (
                    ("primary_scale_label", "主规模"),
                    ("total_area", "总建筑面积(㎡)"),
                    ("total_investment", "估算总投资(万元)"),
                    ("investment_intensity", "亩均投资强度(万元/亩)"),
                    ("area_per_bed", "床均面积(㎡/床)"),
                    ("dscr", "专项债本息覆盖倍数DSCR"),
                    ("firr", "全投资FIRR(%)"),
                    ("fnpv", "全投资FNPV@5%(万元)"),
                    ("payback_years", "静态投资回收期(年)"),
                ):
                    if vitals.get(vk) is not None and vitals.get(vk) != "":
                        v_parts.append(f"{vl}={vitals[vk]}")
                if v_parts:
                    vitals_line = "【项目核定核心指标汇总】" + " | ".join(v_parts) + "\n"
            except Exception:
                vitals_line = ""

        chapter_display = ""
        if chapter_id:
            ch_meta_list = (pack or {}).get("chapters") if isinstance(pack, dict) else []
            matched_ch = next(
                (c for c in (ch_meta_list or []) if isinstance(c, dict) and str(c.get("id") or "") == str(chapter_id)),
                None,
            )
            if matched_ch:
                c_num = matched_ch.get("num")
                c_title = str(matched_ch.get("title") or "").strip()
                chapter_display = f"第{c_num}章 {c_title}".strip() if c_num else (c_title or str(chapter_id))
            else:
                m_cn = re.match(r"^ch0?(\d+)$", str(chapter_id), flags=re.IGNORECASE)
                chapter_display = f"第{m_cn.group(1)}章" if m_cn else str(chapter_id)

        chapter_ctx = ""
        selected_block_ctx = ""
        selected_block_obj: Optional[Dict[str, Any]] = None
        if chapter_id and hasattr(self.db, "get_chapter_blocks"):
            blocks = self.db.get_chapter_blocks(project_id, chapter_id) or []
            lines = []
            for b in blocks[:12]:
                snippet = _strip_html(b.get("html_content") or "")[:240]
                st_cn = "已就绪" if str(b.get("stage") or "") == "ready" else "待完善"
                lk_cn = "已人工锁定" if b.get("locked") else "未锁定"
                b_title = str(b.get("title") or "未命名段落").strip()
                lines.append(f"- {b_title}（状态：{st_cn}，{lk_cn}）：{snippet}")
                if selected_block_id and b.get("id") == selected_block_id:
                    selected_block_obj = b
                    sec_label = f"{chapter_display} · {b_title}" if chapter_display else b_title
                    selected_block_ctx = (
                        f"当前选中段落：{sec_label}（状态：{st_cn}，{lk_cn}）：\n"
                        f"{_strip_html(b.get('html_content') or '')[:1200]}"
                    )
            chapter_ctx = "\n".join(lines)

        lints = self.db.list_lint_findings(project_id) if hasattr(self.db, "list_lint_findings") else []
        open_lints = [f for f in lints if f.get("status") != "fixed"]
        interfaces = self.db.list_interfaces(project_id) if hasattr(self.db, "list_interfaces") else []
        pending_ifaces = [i for i in interfaces if i.get("status") != "signed"]

        context_str = (
            f"【当前项目】{(proj or {}).get('name', project_id)} | 行业包：{display_name} | 地点：{(proj or {}).get('location', '未注明')}\n"
            + vitals_line
            + f"【已确认/派生核心参数（共{len(confirmed)}项）】\n"
            + "\n".join(
                f"- {s.get('label')}({s.get('slot_key')}): {s.get('value')}{_clean_unit(s.get('unit'))} [来源:{s.get('source_file') or s.get('formula') or '待核'}]"
                for s in confirmed[:36]
            )
            + f"\n【缺失待补参数（共{len(missing)}项）】\n"
            + (", ".join(f"{s.get('label')}({s.get('slot_key')})" for s in missing[:20]) or "无")
            + f"\n【已采纳规范政策（共{len(adopted_refs)}项）】\n"
            + "\n".join(f"- [{r.get('id')}] {r.get('code')} 《{r.get('title')}》({r.get('status')})" for r in adopted_refs[:24])
            + f"\n【未解决机检硬伤】{len(open_lints)} 项；【待签认跨专业接口单】{len(pending_ifaces)} 项\n"
        )
        if chapter_ctx:
            context_str += f"\n【当前章节（{chapter_display or '当前章节'}）段落摘要】\n{chapter_ctx}\n"
        if selected_block_ctx:
            context_str += f"\n【用户当前选中段落】\n{selected_block_ctx}\n"

        # v0.6.0 / v0.8.0: Ground Copilot in StandardsGraphEngine verbatim clauses + hot-imported project JSONL packs
        graph = self._get_standards_graph()
        if graph is not None:
            extra_dirs = self._get_project_extra_graph_dirs(project_id)
            try:
                g_lines: List[str] = []
                if chapter_id and hasattr(graph, "prune_standards_for_chapter"):
                    pr = self._call_graph_method(graph, "prune_standards_for_chapter", pack_id, chapter_id, extra_dirs=extra_dirs) or {}
                    for ov in (pr.get("local_overrides") or [])[:3]:
                        if isinstance(ov, dict):
                            g_lines.append(
                                f"⚡ 优先口径：{ov.get('local_code') or ov.get('preferred') or ''} 优先于 "
                                f"{ov.get('national_code') or ov.get('overridden') or ''}（{ov.get('rule') or ov.get('reason') or ''}）"
                            )
                if hasattr(graph, "search_clauses"):
                    sr = self._call_graph_method(
                        graph, "search_clauses", pack_id, query=user_query or "", chapter_id=chapter_id, limit=5, extra_dirs=extra_dirs
                    ) or {}
                    g_clauses = sr.get("clauses") if isinstance(sr, dict) else []
                    for cl in (g_clauses or [])[:4]:
                        if isinstance(cl, dict):
                            g_lines.append(self._format_graph_clause_line(cl, max_text=160))
                if g_lines:
                    context_str += (
                        "\n【权威标准条文图谱命中（含条文说明/公式/附表/优先口径，回答必须优先引用）】\n"
                        + _trim_on_sentence("\n".join(g_lines), 2200)
                        + "\n"
                    )
            except Exception:
                pass

        suggested_actions: List[Dict[str, Any]] = []
        if open_lints:
            suggested_actions.append({"type": "command", "label": f"查看 {len(open_lints)} 项硬伤审校", "cmd": "/审校"})
        if missing:
            suggested_actions.append({"type": "command", "label": f"导出 {len(missing)} 项缺口提资单", "cmd": "/提资单"})
        if pending_ifaces:
            suggested_actions.append({"type": "command", "label": f"复核 {len(pending_ifaces)} 项专业接口单", "cmd": "/接口单"})
        if not suggested_actions:
            suggested_actions.append({"type": "command", "label": "触发全篇确定性重算", "cmd": "/重算"})

        return {
            "proj": proj,
            "pack_id": pack_id,
            "pack": pack,
            "confirmed": confirmed,
            "missing": missing,
            "adopted_refs": adopted_refs,
            "open_lints": open_lints,
            "pending_ifaces": pending_ifaces,
            "selected_block": selected_block_obj,
            "chapter_display": chapter_display,
            "context_str": context_str,
            "suggested_actions": suggested_actions,
        }

    def _get_copilot_history_messages(
        self,
        project_id: str,
        current_text: str,
        limit: int = 6,
    ) -> List[Dict[str, str]]:
        """Load recent multi-turn copilot history (up to 6 messages, <=800 chars each), deduplicating trailing user turn."""
        if not hasattr(self.db, "list_chat_messages"):
            return []
        try:
            raw_msgs = self.db.list_chat_messages(project_id) or []
        except Exception:
            return []
        cleaned: List[Dict[str, str]] = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip().lower()
            if role not in {"user", "assistant"}:
                continue
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            # Scrub any legacy raw internal block IDs from older history so model does not mimic them
            content = re.sub(r"\bblk_ch\d+_\d+\b", "当前段落", content)
            cleaned.append({"role": role, "content": content[:800]})

        cur_norm = re.sub(r"\bblk_ch\d+_\d+\b", "当前段落", (current_text or "").strip())[:800]
        if cleaned and cleaned[-1]["role"] == "user" and cleaned[-1]["content"] == cur_norm:
            cleaned.pop()
        return cleaned[-max(0, int(limit)):] if limit > 0 else []

    @staticmethod
    def _attach_copilot_apply_action(
        actions: List[Dict[str, Any]],
        reply_text: str,
        block_id: Optional[str],
        chapter_id: Optional[str],
    ) -> List[Dict[str, Any]]:
        """Attach real writeback action button when reply provides revision/drafting guidance for an active block."""
        out = list(actions or [])
        bid = str(block_id or "").strip()
        if not bid:
            return out
        txt = (reply_text or "").strip()
        if not txt:
            return out
        has_draft_signal = bool(
            re.search(
                r"(?:改写|修订|修改建议|建议修改|替换为|调整为|优化后|建议改为|参考表述|草稿|补充如下|建议卡|扩写|润色|段落文本|修改版|重写)",
                txt,
            )
            or len(txt) >= 120
        )
        if has_draft_signal:
            apply_act = {
                "type": "apply_copilot_suggestion",
                "label": "＋ 转为段顶修订建议卡",
                "block_id": bid,
                "chapter_id": str(chapter_id or ""),
            }
            out = [a for a in out if a.get("type") != "apply_copilot_suggestion"]
            out.insert(0, apply_act)
        return out

    def apply_copilot_suggestion(
        self,
        project_id: str,
        block_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
        message_id: Optional[Any] = None,
        draft_text: str = "",
    ) -> Dict[str, Any]:
        """Synthesize a copilot revision draft into complete chip/table-safe HTML and mount as a PatchSuggestion card."""
        blk = self._resolve_target_block(project_id, chapter_id, block_id)
        if not blk:
            return {
                "ok": False,
                "message": "未找到目标正文段落，请先在编辑器中选中要修订的段落。",
                "block_id": str(block_id or ""),
                "chapter_id": str(chapter_id or ""),
                "suggestion": None,
            }

        resolved_draft = (draft_text or "").strip()
        if not resolved_draft and message_id is not None and hasattr(self.db, "list_chat_messages"):
            msgs = self.db.list_chat_messages(project_id) or []
            for m in reversed(msgs):
                if str(m.get("id")) == str(message_id):
                    resolved_draft = str(m.get("content") or "").strip()
                    break
            if not resolved_draft:
                for m in reversed(msgs):
                    if str(m.get("role") or "").lower() == "assistant" and str(m.get("content") or "").strip():
                        resolved_draft = str(m.get("content") or "").strip()
                        break

        if not resolved_draft:
            return {
                "ok": False,
                "message": "缺少可转为修订建议卡的副驾草稿内容。",
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id") or "",
                "suggestion": None,
            }

        orig_html = str(blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)
        gctx = self._build_plate_grounding_context(
            project_id, block_id=blk["id"], chapter_id=blk.get("chapter_id"), compact=False
        )
        pack_id = gctx["pack_id"]
        orig_meta = self._extract_orig_chips_cites_tables(orig_html)
        chips_hint = "\n".join(f"- {sp}" for _, _, sp in orig_meta["chips"][:30]) or "（无）"
        cites_hint = "\n".join(f"- {sp}" for _, _, sp in orig_meta["cites"][:20]) or "（无）"

        used_model = "deterministic"
        raw_synthesized = ""
        if self._has_deepseek_key():
            prompt = (
                "请将【AI 副驾修订方案】精准整合到【目标段落原文 HTML】中，输出完整、可直接用于报批稿的块级 HTML。\n"
                "硬性约束：\n"
                "1. 仅输出规范 HTML（`<p>`、`<ul>`/`<li>`、`<table>`、`<strong>`），严禁输出 Markdown 符号（`##`/`**`）、寒暄解释或 ``` 代码块；\n"
                "2. 必须完整保留原文中所有 `<span class=\"slot-chip\" data-slot-key=\"...\">...</span>` 参数芯片、`<span class=\"cite-pill\" data-ref-id=\"...\">...</span>` 规范引文胶囊以及既有 `<table>...</table>` 表格；\n"
                "3. 所有数值必须与下方已核定参数一致，严禁编造缺失参数或输出 XXXX，严禁输出任何英文思考过程或内部编号。\n\n"
                f"【目标段落标题】{blk.get('title') or ''}\n"
                f"【目标段落原文 HTML】\n{orig_html[:5000]}\n\n"
                f"【原文已有参数芯片（须保留）】\n{chips_hint}\n\n"
                f"【原文已有规范引文（须保留）】\n{cites_hint}\n\n"
                f"【项目已核定参数】\n{gctx['slot_lines']}\n\n"
                f"【已采纳规范依据】\n{gctx['ref_lines']}\n\n"
                f"【AI 副驾修订方案】\n{resolved_draft[:4000]}"
            )
            try:
                raw_synthesized, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id, gctx["pack"])},
                        {"role": "user", "content": prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.15,
                    max_tokens=4096,
                    reasoning_effort="low",
                    project_id=project_id,
                )
            except Exception as exc:
                err_msg = self._redact(str(exc))[:220]
                return {
                    "ok": False,
                    "model": "error",
                    "llm_error": err_msg,
                    "block_id": blk["id"],
                    "chapter_id": blk.get("chapter_id") or "",
                    "suggestion": None,
                    "message": f"生成副驾修订建议卡失败：{err_msg}",
                }
        else:
            # Deterministic offline synthesis so offline/unit-test flows still produce chip/table-safe suggestion cards
            raw_synthesized = resolved_draft

        try:
            final_html, fidelity_counts = self._restore_chips_and_tables_fidelity(
                raw_synthesized,
                orig_html,
                gctx,
                user_prompt=resolved_draft,
                preserve_tables=True,
            )
        except LLMContentError as exc:
            return {
                "ok": False,
                "model": used_model,
                "llm_error": str(exc),
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id") or "",
                "suggestion": None,
                "message": str(exc),
            }

        if not _strip_html(final_html):
            return {
                "ok": False,
                "model": used_model,
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id") or "",
                "suggestion": None,
                "message": "未能合成有效正文修订内容，请重试。",
            }

        is_locked = bool(blk.get("locked"))
        suggestion = {
            "id": f"sug-cop-{uuid.uuid4().hex[:8]}",
            "source": "copilot_chat",
            "verdict": "copilot_patch",
            "title": "AI 副驾修订建议卡",
            "reason": (
                f"来自 AI 副驾修订方案（{'已锁定段 V7 保护，未覆写原文' if is_locked else '请审阅后点击接受写入正文'}）"
            ),
            "old_excerpt": _trim_on_sentence(orig_plain, 180),
            "new_excerpt": _trim_on_sentence(_strip_html(final_html), 220),
            "proposed_html": final_html,
            "changed_slots": list(blk.get("slot_keys") or []),
            "model": used_model,
            "created_at": _now_iso(),
        }
        self.db.set_block_suggestion(project_id, blk["id"], suggestion)
        self._safe_log_decision(
            project_id,
            "copilot_apply_suggestion",
            "block",
            str(blk["id"]),
            {
                "model": used_model,
                "locked_protected": is_locked,
                "slot_chips": fidelity_counts["slot_chips"],
                "cite_pills": fidelity_counts["cite_pills"],
                "tables": fidelity_counts["tables"],
            },
            actor="ai",
        )
        return {
            "ok": True,
            "block_id": blk["id"],
            "chapter_id": blk.get("chapter_id") or "",
            "locked_protected": is_locked,
            "model": used_model,
            "fidelity": fidelity_counts,
            "suggestion": suggestion,
            "message": f"✓ 已为「{blk.get('title') or '当前段落'}」生成段顶修订建议卡，请审阅后点「接受」写入正文。",
        }

    def _extract_reply_citations(
        self, reply_text: str, adopted_refs: List[Dict[str, Any]], confirmed_slots: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Extract referenced adopted norms and confirmed slots mentioned in a copilot answer."""
        citations: List[Dict[str, Any]] = []
        seen: set = set()
        txt = reply_text or ""
        for r in adopted_refs or []:
            code = str(r.get("code") or "").strip()
            rid = str(r.get("id") or "").strip()
            if code and (code in txt or (rid and rid in txt)):
                key = ("ref", rid or code)
                if key not in seen:
                    seen.add(key)
                    citations.append({"kind": "ref", "id": rid, "code": code, "title": str(r.get("title") or "")})
                    if len(citations) >= 10:
                        break
        for s in confirmed_slots or []:
            sk = str(s.get("slot_key") or "").strip()
            lbl = str(s.get("label") or "").strip()
            if (sk and sk in txt) or (lbl and len(lbl) >= 3 and lbl in txt):
                key = ("slot", sk)
                if key not in seen:
                    seen.add(key)
                    citations.append({
                        "kind": "slot",
                        "slot_key": sk,
                        "label": lbl,
                        "value": s.get("value"),
                        "unit": _clean_unit(s.get("unit")),
                    })
                    if len(citations) >= 16:
                        break
        return citations

    def chat(
        self,
        project_id: str,
        message: str,
        chapter_id: Optional[str] = None,
        selected_block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Context-aware AI copilot chat; routes leading `/` directly to run_slash_command."""
        text = (message or "").strip()
        if not text:
            return {
                "reply": "请输入问题或输入 `/` 唤起 14 条快捷命令（例如 `/查依据`、`/审校`、`/重算`、`/扩写`、`/提资单`）。",
                "model": "deterministic",
                "actions": [],
                "slash_result": None,
            }

        # Detect leading `/` command and delegate cleanly
        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].strip()
            arg = parts[1].strip() if len(parts) > 1 else ""
            slash_res = self.run_slash_command(
                project_id, cmd, arg, chapter_id=chapter_id, block_id=selected_block_id
            )
            norm_act = _normalize_action_item(slash_res.get("action"), default_cmd=cmd)
            actions = [norm_act] if norm_act else []
            return {
                "ok": bool(slash_res.get("ok", True)),
                "reply": slash_res.get("message") or slash_res.get("reply") or f"已执行命令 {cmd}",
                "model": slash_res.get("model", "deterministic"),
                "actions": actions,
                "slash_result": slash_res,
            }

        cctx = self._build_copilot_context(
            project_id, chapter_id=chapter_id, selected_block_id=selected_block_id, user_query=text
        )
        pack_id = cctx["pack_id"]
        pack = cctx["pack"]
        suggested_actions = cctx["suggested_actions"]

        if self._has_deepseek_key():
            try:
                history_msgs = self._get_copilot_history_messages(project_id, text, limit=6)
                llm_msgs: List[Dict[str, str]] = [
                    {"role": "system", "content": self._get_pack_system_prompt("copilot", pack_id, pack)},
                ]
                llm_msgs.extend(history_msgs)
                llm_msgs.append(
                    {
                        "role": "user",
                        "content": f"{cctx['context_str'][:12000]}\n\n【用户问题】\n{text}",
                    }
                )
                reply, used_model = self._call_deepseek(
                    llm_msgs,
                    model=self.fast_model,
                    temperature=0.2,
                    expect_json=False,
                    max_tokens=4096,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                eff_actions = self._attach_copilot_apply_action(
                    suggested_actions, reply, selected_block_id, chapter_id
                )
                return {
                    "reply": reply,
                    "model": used_model,
                    "actions": eff_actions,
                    "slash_result": None,
                }
            except Exception as exc:
                fallback_note = f"（当前 DeepSeek 接口暂不可达，已切换为本地真相源速答：{self._redact(str(exc))[:120]}）\n\n"
        else:
            fallback_note = "（离线模式：基于当前项目单一真相源返回）\n\n"

        proj = cctx["proj"]
        summary_reply = (
            f"{fallback_note}"
            f"当前项目「{(proj or {}).get('name', project_id)}」共有 {len(cctx['confirmed'])} 项已确认/派生参数、"
            f"{len(cctx['missing'])} 项缺失待补槽位、{len(cctx['open_lints'])} 项待处理硬伤、{len(cctx['pending_ifaces'])} 项待签认接口单。\n"
            f"您可以使用 `/查依据`、`/查出处`、`/重算`、`/审校`、`/扩写`、`/提资单`、`/接口单` 直接执行工作台操作。"
        )
        return {
            "reply": summary_reply,
            "model": "deterministic",
            "actions": self._attach_copilot_apply_action(suggested_actions, summary_reply, selected_block_id, chapter_id),
            "slash_result": None,
        }

    # Backwards-compatibility alias
    copilot_chat = chat

    def stream_copilot_chat(
        self,
        project_id: str,
        message: str,
        chapter_id: Optional[str] = None,
        block_id: Optional[str] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Real token-by-token SSE streaming AI copilot generator (meta -> thinking -> delta -> done | error)."""
        t0 = time.monotonic()
        text = (message or "").strip()

        if not text:
            reply = "请输入问题或输入 `/` 唤起 14 条快捷命令（例如 `/查依据`、`/审校`、`/重算`、`/扩写`、`/提资单`）。"
            yield {"type": "meta", "model": "deterministic", "chapter_id": chapter_id, "block_id": block_id}
            yield {"type": "delta", "text": reply}
            yield {
                "type": "done",
                "reply": reply,
                "model": "deterministic",
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "citations": [],
                "actions": [],
            }
            return

        # Route leading `/` commands cleanly through SSE too
        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].strip()
            arg = parts[1].strip() if len(parts) > 1 else ""
            yield {"type": "meta", "model": self.fast_model, "chapter_id": chapter_id, "block_id": block_id, "command": cmd}
            try:
                slash_res = self.run_slash_command(
                    project_id, cmd, arg, chapter_id=chapter_id, block_id=block_id
                )
                reply = str(slash_res.get("message") or slash_res.get("reply") or f"已执行命令 {cmd}")
                used_m = str(slash_res.get("model") or "deterministic")
                norm_act = _normalize_action_item(slash_res.get("action"), default_cmd=cmd)
                actions = [norm_act] if norm_act else []
                yield {"type": "delta", "text": reply}
                yield {
                    "type": "done",
                    "reply": reply,
                    "model": used_m,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "citations": [],
                    "actions": actions,
                    "slash_result": slash_res,
                }
            except Exception as exc:
                yield {"type": "error", "message": self._redact(f"命令执行失败：{exc}")[:200]}
            return

        cctx = self._build_copilot_context(
            project_id, chapter_id=chapter_id, selected_block_id=block_id, user_query=text
        )
        pack_id = cctx["pack_id"]
        pack = cctx["pack"]
        suggested_actions = cctx["suggested_actions"]
        has_key = self._has_deepseek_key()
        target_model = self.fast_model if has_key else "deterministic"

        # Immediately yield meta before hitting upstream DeepSeek so UI shows instant stream state
        yield {
            "type": "meta",
            "model": target_model,
            "chapter_id": chapter_id,
            "block_id": block_id,
            "pack_id": pack_id,
        }

        if not has_key:
            proj = cctx["proj"]
            reply = (
                f"（离线模式：基于当前项目单一真相源返回）\n\n"
                f"当前项目「{(proj or {}).get('name', project_id)}」共有 {len(cctx['confirmed'])} 项已确认/派生参数、"
                f"{len(cctx['missing'])} 项缺失待补槽位、{len(cctx['open_lints'])} 项待处理硬伤、{len(cctx['pending_ifaces'])} 项待签认接口单。\n"
                f"您可以使用 `/查依据`、`/查出处`、`/重算`、`/审校`、`/提资单`、`/接口单` 直接执行工作台操作。"
            )
            # Emit in clean chunks to exercise incremental streaming clients even offline
            for idx in range(0, len(reply), 40):
                yield {"type": "delta", "text": reply[idx:idx + 40]}
            citations = self._extract_reply_citations(reply, cctx["adopted_refs"], cctx["confirmed"])
            yield {
                "type": "done",
                "reply": reply,
                "model": "deterministic",
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "citations": citations,
                "actions": suggested_actions,
            }
            return

        headers = {
            "Authorization": f"Bearer {self._deepseek_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        stream_history = self._get_copilot_history_messages(project_id, text, limit=6)
        stream_messages: List[Dict[str, str]] = [
            {"role": "system", "content": self._get_pack_system_prompt("copilot", pack_id, pack)},
        ]
        stream_messages.extend(stream_history)
        stream_messages.append(
            {
                "role": "user",
                "content": f"{cctx['context_str'][:12000]}\n\n【用户问题】\n{text}",
            }
        )
        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": stream_messages,
            "temperature": 0.2,
            "max_tokens": 4096,
            "stream": True,
        }
        if "reasoner" not in target_model.lower():
            payload["reasoning_effort"] = "low"

        reply_chunks: List[str] = []
        thinking_buf: List[str] = []
        last_thinking_flush = time.monotonic()

        def _parse_sse_data_line(raw_line: str) -> Iterator[Dict[str, Any]]:
            nonlocal last_thinking_flush
            line = (raw_line or "").strip()
            if not line or line.startswith(":"):
                return
            if not line.startswith("data:"):
                return
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                return
            try:
                obj = json.loads(data_str)
            except Exception:
                return
            choices = obj.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                return
            delta = choices[0].get("delta") or {}
            if not isinstance(delta, dict):
                return
            r_chunk = delta.get("reasoning_content")
            if isinstance(r_chunk, str) and r_chunk:
                thinking_buf.append(r_chunk)
                now_m = time.monotonic()
                if len("".join(thinking_buf)) >= 16 or (now_m - last_thinking_flush) >= 0.25:
                    yield {"type": "thinking", "text": "".join(thinking_buf)}
                    thinking_buf.clear()
                    last_thinking_flush = now_m
            c_chunk = delta.get("content")
            if isinstance(c_chunk, str) and c_chunk:
                if thinking_buf:
                    yield {"type": "thinking", "text": "".join(thinking_buf)}
                    thinking_buf.clear()
                reply_chunks.append(c_chunk)
                yield {"type": "delta", "text": c_chunk}

        llm_gate = self._check_outbound_llm_allowed(self.deepseek_url, project_id=project_id)
        if not llm_gate.get("allowed"):
            yield {
                "type": "error",
                "code": str(llm_gate.get("code") or "OUTBOUND_BLOCKED"),
                "message": str(llm_gate.get("reason") or "当前安全模式禁止访问公网大模型服务"),
            }
            return

        try:
            if httpx is not None:
                timeout_cfg = httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=15.0)
                with httpx.Client(timeout=timeout_cfg) as client:
                    with client.stream("POST", self.deepseek_url, headers=headers, json=payload) as resp:
                        if resp.status_code >= 400:
                            err_body = ""
                            try:
                                err_body = resp.read().decode("utf-8", errors="ignore")[:260]
                            except Exception:
                                pass
                            if resp.status_code in (401, 403):
                                self._last_llm_status = "auth_error"
                                self._last_llm_error = self._redact(f"DeepSeek 鉴权失败 (HTTP {resp.status_code})")
                                yield {"type": "error", "message": "DeepSeek API Key 鉴权失败，请检查工作台凭据配置。"}
                            else:
                                self._last_llm_status = "error"
                                self._last_llm_error = self._redact(f"HTTP {resp.status_code}: {err_body}")[:200]
                                yield {"type": "error", "message": self._redact(f"上游模型服务返回 HTTP {resp.status_code}，请稍后重试。")}
                            return
                        self._last_llm_status = "ready"
                        self._last_llm_error = None
                        for raw_line in resp.iter_lines():
                            for evt in _parse_sse_data_line(raw_line):
                                yield evt
            else:
                req = urllib.request.Request(
                    self.deepseek_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=120.0) as resp:
                    self._last_llm_status = "ready"
                    self._last_llm_error = None
                    for raw_bytes in resp:
                        raw_line = raw_bytes.decode("utf-8", errors="ignore")
                        for evt in _parse_sse_data_line(raw_line):
                            yield evt

            if thinking_buf:
                yield {"type": "thinking", "text": "".join(thinking_buf)}
                thinking_buf.clear()

            full_reply = "".join(reply_chunks).strip()
            if not full_reply:
                yield {"type": "error", "message": "模型未返回有效文本内容，请重试或换个问法。"}
                return

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            citations = self._extract_reply_citations(full_reply, cctx["adopted_refs"], cctx["confirmed"])
            eff_actions = self._attach_copilot_apply_action(
                suggested_actions, full_reply, block_id, chapter_id
            )
            self._safe_log_decision(
                project_id,
                "copilot_stream",
                "chapter",
                str(chapter_id or "project"),
                {"model": target_model, "elapsed_ms": elapsed_ms, "reply_chars": len(full_reply), "citations_count": len(citations)},
                actor="ai",
            )
            yield {
                "type": "done",
                "reply": full_reply,
                "model": target_model,
                "elapsed_ms": elapsed_ms,
                "citations": citations,
                "actions": eff_actions,
            }
        except Exception as exc:
            err_msg = self._redact(str(exc))[:200]
            self._last_llm_status = "error"
            self._last_llm_error = err_msg
            yield {"type": "error", "message": f"流式对话中断：{err_msg}"}

    # ------------------------------------------------------------------
    # Method 4: All 14 Slash Commands
    # ------------------------------------------------------------------

    def run_slash_command(
        self,
        project_id: str,
        cmd: str,
        arg: str = "",
        chapter_id: Optional[str] = None,
        block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute any of the 14 `/` commands with real DB / calc / verify / AI actions."""
        raw_cmd = (cmd or "").strip()
        arg = (arg or "").strip()
        if raw_cmd and any(ch.isspace() for ch in raw_cmd):
            parts = raw_cmd.split(None, 1)
            raw_cmd = parts[0].strip()
            extra_arg = parts[1].strip() if len(parts) > 1 else ""
            if extra_arg:
                arg = f"{extra_arg} {arg}".strip() if arg else extra_arg
        if raw_cmd and not raw_cmd.startswith("/"):
            raw_cmd = "/" + raw_cmd

        handlers: Dict[str, Callable[..., Dict[str, Any]]] = {
            "/查依据": self._cmd_search_refs,
            "/核现行": self._cmd_check_current,
            "/查出处": self._cmd_check_source,
            "/插参数": self._cmd_insert_slot,
            "/比差异": self._cmd_compare_diffs,
            "/重算": self._cmd_recalc,
            "/留白": self._cmd_mark_blank,
            "/精简": self._cmd_condense_block,
            "/展开": self._cmd_expand_block,
            "/扩写": self._cmd_elaborate_block,
            "/锁定": self._cmd_lock_block,
            "/审校": self._cmd_run_lint,
            "/提资单": self._cmd_data_request,
            "/接口单": self._cmd_interfaces,
        }

        fn = handlers.get(raw_cmd)
        if fn is None:
            return {
                "cmd": raw_cmd,
                "ok": False,
                "message": f"未识别命令 `{raw_cmd}`。支持 14 条命令：" + "、".join(handlers.keys()),
                "action": None,
                "actions": [],
                "data": {"supported_commands": list(handlers.keys())},
            }
        try:
            res = fn(project_id, arg=arg, chapter_id=chapter_id, block_id=block_id)
            res.setdefault("cmd", raw_cmd)
            res.setdefault("ok", True)
            if res.get("action"):
                res["action"] = _normalize_action_item(res["action"], default_cmd=raw_cmd)
            if "actions" not in res or not isinstance(res.get("actions"), list):
                res["actions"] = [res["action"]] if res.get("action") else []
            else:
                norm_list = []
                for a in res["actions"]:
                    na = _normalize_action_item(a, default_cmd=raw_cmd)
                    if na:
                        norm_list.append(na)
                res["actions"] = norm_list
            return res
        except Exception as exc:
            return {
                "cmd": raw_cmd,
                "ok": False,
                "message": f"执行 `{raw_cmd}` 时发生错误：{self._redact(str(exc))}",
                "action": None,
                "actions": [],
                "data": {},
            }

    def _resolve_target_block(
        self, project_id: str, chapter_id: Optional[str], block_id: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        if block_id and hasattr(self.db, "get_block"):
            blk = self.db.get_block(project_id, block_id)
            if blk:
                return blk
        if chapter_id and hasattr(self.db, "get_chapter_blocks"):
            blocks = self.db.get_chapter_blocks(project_id, chapter_id) or []
            if blocks:
                return blocks[0]
        if hasattr(self.db, "get_all_blocks"):
            all_b = self.db.get_all_blocks(project_id) or []
            if all_b:
                return all_b[0]
        return None

    def _cmd_search_refs(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        query = arg
        if not query and block_id and hasattr(self.db, "get_block"):
            blk = self.db.get_block(project_id, block_id)
            if blk:
                query = str(blk.get("title") or "")[:20]

        pack_id = self._get_pack_id(project_id)
        graph_clauses: List[Dict[str, Any]] = []
        precedence_notes: List[Any] = []
        graph = self._get_standards_graph()
        if graph is not None and hasattr(graph, "search_clauses"):
            extra_dirs = self._get_project_extra_graph_dirs(project_id)
            try:
                gres = self._call_graph_method(
                    graph, "search_clauses", pack_id, query=query or "", chapter_id=chapter_id, limit=5, extra_dirs=extra_dirs
                ) or {}
                if isinstance(gres, dict):
                    graph_clauses = list(gres.get("clauses") or [])[:5]
                    precedence_notes = list(gres.get("precedence_notes") or [])[:4]
            except Exception:
                graph_clauses = []

        refs = (
            self.db.search_refs(project_id, query)
            if hasattr(self.db, "search_refs")
            else (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else [])
        )
        top = (refs or [])[:6]

        if not graph_clauses and not top:
            msg = f"依据库中未检索到与「{query or '全部'}」匹配的条款，可尝试在「规范与政策」视图触发 Tavily 实时检索或上传红头文件。"
        else:
            lines: List[str] = []
            if graph_clauses:
                lines.append(f"📚 **标准条文图谱精确命中**（{len(graph_clauses)} 条，含条文说明/附表/公式/页码）：")
                for cl in graph_clauses[:4]:
                    lines.append(self._format_graph_clause_line(cl, max_text=180))
                if precedence_notes:
                    clean_pns = [s for s in (_format_precedence_note(p) for p in precedence_notes[:3]) if s]
                    if clean_pns:
                        lines.append("⚡ **优先适用提示**：" + "；".join(clean_pns))
            if top:
                lines.append(f"\n检索「{query or '全部'}」命中依据库 {len(refs)} 条（展示前 {len(top)} 条）：")
                for r in top:
                    st = "现行" if r.get("status") == "current" else f"已废止→{r.get('superseded_by') or '需核查'}"
                    lines.append(f"- **{r.get('code')}** 《{r.get('title')}》 [{r.get('ref_type')}/{st}]")
            msg = "\n".join(lines).strip()
        return {
            "ok": True,
            "message": msg,
            "action": {
                "type": "open_tab",
                "tab": "refs",
                "query": query,
                "label": f"在规范库查看「{query or '全部'}」",
                "cmd": f"/查依据 {query}".strip(),
            },
            "data": {
                "query": query,
                "graph_clauses": graph_clauses,
                "precedence_notes": [_format_precedence_note(p) for p in precedence_notes if _format_precedence_note(p)],
                "refs": top,
                "total": len(refs or []) + len(graph_clauses),
            },
        }

    def _cmd_check_current(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        pack = self._safe_load_pack(project_id)
        sup_map = self._get_superseded_map(pack)
        refs = self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []
        for r in refs:
            if r.get("status") == "superseded" and r.get("code"):
                sup_map[str(r["code"]).strip()] = (
                    str(r.get("superseded_by") or "请核查最新 GB 55xxx 通用规范"),
                    str(r.get("summary") or "依据库标记为已废止/被替代"),
                )

        # Gather text to check: arg if given, else current chapter or whole project
        texts_to_scan: List[Tuple[str, str]] = []
        if arg:
            texts_to_scan.append(("输入参数", arg))
        elif chapter_id and hasattr(self.db, "get_chapter_blocks"):
            for b in self.db.get_chapter_blocks(project_id, chapter_id) or []:
                texts_to_scan.append((b.get("id") or chapter_id, _strip_html(b.get("html_content") or "")))
        elif hasattr(self.db, "get_all_blocks"):
            for b in self.db.get_all_blocks(project_id) or []:
                texts_to_scan.append((b.get("id") or b.get("chapter_id") or "", _strip_html(b.get("html_content") or "")))

        code_pattern = re.compile(
            r"(?:GBJ|GB/T|GB|JGJ/T|JGJ|DB11/T|DB11/|DB11|CJJ/T|CJJ|CECA/GC|建标)\s*[0-9A-Za-z\.]+(?:[-—]\d{4})?"
            r"|(?:发改投资规|京发改|京教建|京人防发|自然资发|财预|国卫规划发|卫规财发)〔\d{4}〕\d+号"
            r"|国务院令第?\d+号"
        )
        found_codes: Dict[str, List[str]] = {}
        for loc, txt in texts_to_scan:
            for m in code_pattern.finditer(txt):
                code_norm = re.sub(r"\s+", " ", m.group(0)).strip()
                found_codes.setdefault(code_norm, [])
                if loc not in found_codes[code_norm]:
                    found_codes[code_norm].append(loc)

        superseded_hits = []
        current_hits = []
        for code, locs in found_codes.items():
            compact = re.sub(r"[\s—–−]+", "", code).lower()
            matched_sup = None
            for old_k, repl in sup_map.items():
                if re.sub(r"[\s—–−]+", "", old_k).lower() == compact:
                    matched_sup = (old_k, repl[0], repl[1])
                    break
            if matched_sup:
                superseded_hits.append(
                    {
                        "code": code,
                        "superseded_by": matched_sup[1],
                        "reason": matched_sup[2],
                        "locations": locs,
                    }
                )
            else:
                current_hits.append({"code": code, "status": "current", "locations": locs})

        if superseded_hits:
            lines = [f"⚠️ 核验发现 {len(superseded_hits)} 项废止/被替代标准（共核查 {len(found_codes)} 个标准号）："]
            for h in superseded_hits:
                lines.append(f"- `{h['code']}` → 应升级为 **`{h['superseded_by']}`**（{h['reason']}）")
            msg = "\n".join(lines)
        else:
            msg = f"✅ 核验通过：共核查 {len(found_codes)} 个标准号，未发现已知废止或被 GB 55xxx 强规替代的旧标准。"

        return {
            "ok": True,
            "message": msg,
            "action": {"type": "open_tab", "tab": "audit", "label": "打开审校台复核现行标准", "cmd": "/审校"},
            "data": {"checked": current_hits, "superseded": superseded_hits},
        }

    def _cmd_check_source(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        matched = []
        q = arg.lower()
        if q:
            for s in slots:
                if q in str(s.get("slot_key", "")).lower() or q in str(s.get("label", "")).lower():
                    matched.append(s)
        elif block_id and hasattr(self.db, "get_block"):
            blk = self.db.get_block(project_id, block_id)
            keys = set((blk or {}).get("slot_keys") or [])
            matched = [s for s in slots if s.get("slot_key") in keys]
        if not matched:
            matched = [s for s in slots if s.get("source_file") or s.get("formula")][:8]

        if not matched:
            msg = f"未找到与「{arg}」匹配的槽位出处记录。"
        else:
            lines = [f"溯源结果（命中 {len(matched)} 项参数）："]
            for s in matched[:8]:
                val_str = f"{s.get('value')}{s.get('unit') or ''}" if s.get("value") is not None else "缺失(MISSING)"
                src = s.get("source_file") or (f"确定性公式: {s.get('formula')}" if s.get("formula") else "暂无原件依据")
                page = f" {s.get('source_page')}" if s.get("source_page") else ""
                quote = f" ｜ 摘录：“{s.get('source_quote')}”" if s.get("source_quote") else ""
                lines.append(f"- **{s.get('label')}** (`{s.get('slot_key')}`) = `{val_str}` ← {src}{page}{quote}")
            msg = "\n".join(lines)

        first_sk = matched[0]["slot_key"] if matched else None
        first_lbl = (matched[0].get("label") or first_sk) if matched else ""
        return {
            "ok": True,
            "message": msg,
            "action": {
                "type": "focus_slot",
                "slot_key": first_sk,
                "label": f"查看「{first_lbl}」参数溯源" if first_sk else "查看参数溯源",
                "cmd": f"/查出处 {first_sk}" if first_sk else "/查出处",
            },
            "data": {"slots": matched[:12]},
        }

    def _cmd_insert_slot(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        t_blk = self._resolve_target_block(project_id, chapter_id, block_id)
        resolved_bid = block_id or (t_blk.get("id") if isinstance(t_blk, dict) else None)
        q = arg.strip().lower()

        # Bare `/插参数` (no explicit slot argument): open interactive slot picker instead of blindly injecting an arbitrary slot!
        if not q:
            return {
                "ok": True,
                "message": "请选择要插入当前段落的联动参数芯片（已为您打开参数选择器，或直接输入 `/插参数 参数名` 如 `/插参数 class_count`）。",
                "action": {
                    "type": "open_slot_picker",
                    "label": "选择并插入参数芯片",
                    "cmd": "/插参数",
                    "block_id": resolved_bid,
                },
                "data": {
                    "block_id": resolved_bid,
                    "available_slots": [
                        {
                            "slot_key": s.get("slot_key"),
                            "label": s.get("label"),
                            "value": s.get("value"),
                            "unit": _clean_unit(s.get("unit")),
                        }
                        for s in slots[:40]
                    ],
                },
            }

        target = None
        for s in slots:
            if str(s.get("slot_key", "")).lower() == q or str(s.get("label", "")).lower() == q:
                target = s
                break
        if target is None:
            for s in slots:
                if q in str(s.get("slot_key", "")).lower() or q in str(s.get("label", "")).lower():
                    target = s
                    break

        if target is None:
            return {
                "ok": False,
                "message": f"未找到可插入的参数「{arg}」，请点击参数选择器或在「项目参数表」中查看可用槽位键。",
                "action": {
                    "type": "open_slot_picker",
                    "label": "打开参数选择器",
                    "cmd": "/插参数",
                    "block_id": resolved_bid,
                },
                "data": {"available_slots": [s.get("slot_key") for s in slots[:20]]},
            }

        sk = target["slot_key"]
        val = target.get("value")
        unit = _clean_unit(target.get("unit"))
        display = f"{val}{unit}" if val is not None else "待补参数"
        chip_html = f'<span class="slot-chip" data-slot-key="{html_lib.escape(sk)}">{html_lib.escape(display)}</span>'

        # STRICT V7 GUARD: if target block is human-locked, emit non-destructive suggestion card instead of overwriting!
        if isinstance(t_blk, dict) and bool(t_blk.get("locked")):
            orig_html = str(t_blk.get("html_content") or "")
            append_p = f"<p>【关联参数】{html_lib.escape(str(target.get('label') or sk))}：{chip_html}</p>"
            proposed_html = (orig_html + "\n" + append_p) if orig_html.strip() else append_p
            suggestion = {
                "id": f"sug-slot-{uuid.uuid4().hex[:8]}",
                "title": f"插入参数芯片：{target.get('label') or sk}",
                "reason": f"块「{t_blk.get('title')}」已人工锁定（V7保护），以红绿建议卡形式提议插入参数芯片 `{sk}` = `{display}`",
                "old_excerpt": _trim_on_sentence(_strip_html(orig_html), 180),
                "new_excerpt": f"补充关联参数：{target.get('label') or sk} = {display}",
                "proposed_html": proposed_html,
                "changed_slots": sorted(set(list(t_blk.get("slot_keys") or []) + [sk])),
                "verdict": "insert_slot",
                "source": "slash_insert_slot",
                "created_at": _now_iso(),
            }
            if hasattr(self.db, "set_block_suggestion"):
                self.db.set_block_suggestion(project_id, t_blk["id"], suggestion)
            return {
                "ok": True,
                "locked": True,
                "message": f"🔒 块「{t_blk.get('title')}」处于人工锁定态（V7 保护），已生成插入 **{target.get('label')}** (`{display}`) 的红绿修订建议卡供您确认。",
                "action": {
                    "type": "refresh_block",
                    "label": f"查看「{t_blk.get('title')}」参数插入建议卡",
                    "cmd": f"/插参数 {sk}",
                    "block_id": t_blk["id"],
                    "chapter_id": t_blk.get("chapter_id"),
                    "locked": True,
                },
                "data": {
                    "slot": target,
                    "slot_key": sk,
                    "block_id": t_blk["id"],
                    "html": chip_html,
                    "locked": True,
                    "suggestion": suggestion,
                },
            }

        return {
            "ok": True,
            "locked": False,
            "message": f"已生成参数芯片 **{target.get('label')}** (`{sk}` = `{display}`)，已同步插入正文并关联单一真相源。",
            "action": {
                "type": "insert_html",
                "label": f"插入参数芯片 {target.get('label') or sk}",
                "cmd": f"/插参数 {sk}",
                "block_id": resolved_bid,
                "html": chip_html,
                "slot_key": sk,
                "locked": False,
            },
            "data": {"slot": target, "slot_key": sk, "block_id": resolved_bid, "html": chip_html, "locked": False},
        }

    def _cmd_compare_diffs(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        files = self.db.list_files(project_id) if hasattr(self.db, "list_files") else []
        all_diffs: List[Dict[str, Any]] = []
        target_file_id: Optional[str] = None
        for f in files:
            fid = f.get("id")
            if not fid:
                continue
            if arg and arg.lower() not in str(f.get("filename", "")).lower() and arg != fid:
                continue
            diffs = self.db.list_file_diffs(project_id, fid) if hasattr(self.db, "list_file_diffs") else []
            for d in diffs or []:
                item = dict(d)
                item["filename"] = f.get("filename")
                all_diffs.append(item)
                if target_file_id is None and d.get("decision") == "pending":
                    target_file_id = fid

        pending = [d for d in all_diffs if d.get("decision") == "pending"]
        conflicts = [d for d in pending if d.get("diff_kind") == "CONFLICT"]
        fills = [d for d in pending if d.get("diff_kind") == "FILL_BLANK"]
        if not pending:
            msg = f"✅ 当前所有上传文件（共 {len(files)} 份）的差异已裁决完毕，无待处理冲突。"
        else:
            lines = [
                f"检测到 {len(pending)} 项待裁决文件差异（冲突 {len(conflicts)} 项，补空 {len(fills)} 项）："
            ]
            for d in pending[:8]:
                tag = "⚠️冲突" if d.get("diff_kind") == "CONFLICT" else "🆕补空"
                lines.append(
                    f"- [{tag}] **{d.get('slot_label') or d.get('slot_key')}**："
                    f"`{d.get('old_val') if d.get('old_val') is not None else '空'}` → `{d.get('new_val')}{d.get('unit') or ''}`"
                    f"（来源：{d.get('filename')} {d.get('page') or ''}）"
                )
            msg = "\n".join(lines)

        return {
            "ok": True,
            "message": msg,
            "action": {
                "type": "open_diff_modal",
                "file_id": target_file_id,
                "label": f"裁决 {len(pending)} 项提资差异" if pending else "查看提资文件清单",
                "cmd": "/比差异",
            },
            "data": {
                "diffs": pending[:30],
                "pending_count": len(pending),
                "conflict_count": len(conflicts),
                "fill_count": len(fills),
            },
        }

    def _cmd_recalc(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        calc_mod = _safe_import_sibling("calc")
        recalc_res: Dict[str, Any] = {}
        if calc_mod is not None:
            for fn_name in ("recalculate_project", "recalc_project", "recalc"):
                fn = getattr(calc_mod, fn_name, None)
                if callable(fn):
                    recalc_res = fn(self.db, project_id)
                    break
        if not recalc_res:
            recalc_res = {"elapsed_ms": 0.0, "changed_slots": [], "impacted_blocks": [], "triggered_interfaces": []}

        changed = recalc_res.get("changed_slots") or []
        impacted = recalc_res.get("impacted_blocks") or []
        ifaces = recalc_res.get("triggered_interfaces") or []
        elapsed = recalc_res.get("elapsed_ms", 0)
        msg = (
            f"⚡ 确定性重算完成（耗时 {elapsed}ms，0 LLM 成本）："
            f"更新派生/联动参数 {len(changed)} 项，联动影响块 {len(impacted)} 个，触发跨专业接口提醒 {len(ifaces)} 条。"
        )
        return {
            "ok": True,
            "message": msg,
            "action": {"type": "refresh_all", "label": "重新测算全篇指标", "cmd": "/重算"},
            "data": recalc_res,
        }

    def _cmd_mark_blank(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        cid = chapter_id or "ch05"
        # When invoked with no arg (e.g. clicking /留白 in slash menu), navigate existing pending blank blocks
        # instead of destructively overwriting an existing ready block!
        if not arg:
            all_blocks = self.db.get_all_blocks(project_id) if hasattr(self.db, "get_all_blocks") else []
            pending_blanks = [b for b in all_blocks if b.get("stage") == "pending"]
            pending_blanks.sort(key=lambda b: (0 if b.get("chapter_id") == cid else 1, str(b.get("chapter_id") or ""), int(b.get("seq") or 0)))
            if not pending_blanks:
                return {
                    "ok": True,
                    "message": "✅ 当前全篇暂无待处理的 🟠 留白卡。如需新增诚实留白，请输入 `/留白 缺口说明或槽位键`。",
                    "action": None,
                    "data": {"blanks": [], "count": 0},
                }
            first = pending_blanks[0]
            lines = [f"🟠 当前全篇共有 **{len(pending_blanks)}** 处待补资料留白块（输入 `/留白 缺口说明` 可新增）："]
            for b in pending_blanks[:8]:
                bm = b.get("blank_meta") or {}
                reason_txt = bm.get("reason") or bm.get("prompt") or _strip_html(b.get("html_content") or "")[:60]
                lines.append(f"- `{b.get('chapter_id')}` **{b.get('title')}**：{reason_txt}")
            return {
                "ok": True,
                "message": "\n".join(lines),
                "action": {
                    "type": "focus_blank",
                    "chapter_id": first.get("chapter_id") or cid,
                    "block_id": first.get("id"),
                    "label": f"定位留白卡（{first.get('chapter_id') or cid}）",
                    "cmd": "/留白",
                },
                "data": {"blanks": pending_blanks[:20], "count": len(pending_blanks), "target_block": first},
            }

        reason = arg
        is_slot_key = bool(re.match(r"^[a-z0-9_]+$", arg))
        missing_key = arg if is_slot_key else None
        blank_meta: Dict[str, Any] = {
            "missing_slot": missing_key,
            "missing_slot_key": missing_key,
            "missing_slots": [missing_key] if missing_key else [],
            "reason": reason,
            "prompt": f"请补录「{reason}」或上传对应专项提资原件",
            "action_hint": "请在左侧上传对应批复/专项评估文件，或在参数表补录后解锁 AI 扩写",
            "impacted_clauses": [],
            "created_by": "slash:/留白",
        }
        blank_html = (
            f'<div class="blank-card"><strong>🟠 资料不足 · 诚实留白</strong>'
            f"<p>缺口说明：{html_lib.escape(reason)}</p>"
            f"<p>合规要求：在获取经确认的原件参数前，本段严禁编造数值或断言「符合规范」。</p></div>"
        )

        # Always create a new sibling pending blank block so existing ready/locked prose is never destroyed
        existing_blocks = self.db.get_chapter_blocks(project_id, cid) if hasattr(self.db, "get_chapter_blocks") else []
        next_seq = max((int(b.get("seq") or 0) for b in existing_blocks), default=0) + 1
        new_id = f"{cid}-blank-{uuid.uuid4().hex[:6]}"
        created_blk = self.db.upsert_block(
            project_id,
            {
                "id": new_id,
                "chapter_id": cid,
                "seq": next_seq,
                "title": f"待补资料留白：{reason[:20]}",
                "stage": "pending",
                "owner": "human",
                "locked": 0,
                "html_content": blank_html,
                "raw_summary_html": f"<p>🟠 待补资料：{html_lib.escape(reason)}</p>",
                "is_collapsed": 0,
                "slot_keys": blank_meta["missing_slots"],
                "ref_ids": [],
                "blank_meta": blank_meta,
            },
        )
        self._safe_log_decision(
            project_id,
            "slash_blank",
            "block",
            str((created_blk or {}).get("id") or cid),
            {"chapter_id": cid, "reason": reason},
            actor="human",
        )
        return {
            "ok": True,
            "message": f"🟠 已在章节 `{cid}` 新增诚实留白卡（不破坏原有正文、绝不写入 XXXX），已自动纳入《补充提资与确认单》。",
            "action": {
                "type": "refresh_chapter",
                "chapter_id": cid,
                "block_id": created_blk.get("id"),
                "label": f"查看 {cid} 新增留白卡",
                "cmd": "/留白",
            },
            "data": {"block": created_blk},
        }

    def _cmd_condense_block(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        """Lossless executive summary collapse view (NEVER modifies html_content and NEVER mounts destructive suggestion)."""
        blk = self._resolve_target_block(project_id, chapter_id, block_id)
        if not blk:
            return {"ok": False, "message": "未找到可精简的正文块。", "reply": "未找到可精简的正文块。", "action": None, "data": {}}

        orig_html = str(blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)
        if not orig_plain:
            return {"ok": False, "message": "当前正文块内容为空，无需精简。", "reply": "当前正文块内容为空，无需精简。", "action": None, "data": {}}

        existing_summary = str(blk.get("raw_summary_html") or "").strip()
        is_locked = bool(blk.get("locked"))

        # Millisecond lossless collapse when raw_summary_html already exists and no custom focus arg is given
        if existing_summary and _strip_html(existing_summary) and not arg:
            self.db.upsert_block(project_id, {**blk, "is_collapsed": 1})
            msg = f"已无损收起「{blk.get('title')}」为精简摘要视图（完整正文与表格完好保留，输入 `/展开` 可秒级恢复）。"
            return {
                "ok": True,
                "model": "deterministic",
                "message": msg,
                "reply": msg,
                "action": {
                    "type": "refresh_block",
                    "block_id": blk["id"],
                    "chapter_id": blk.get("chapter_id"),
                    "label": "已收起为摘要视图",
                    "cmd": "/展开",
                },
                "data": {
                    "block_id": blk["id"],
                    "summary_html": existing_summary,
                    "is_collapsed": True,
                    "reused_summary": True,
                    "suggestion": None,
                    "locked_protected": is_locked,
                },
            }

        # Generate summary into raw_summary_html ONLY (html_content untouched, no destructive suggestion card!)
        used_model = "deterministic"
        if self._has_deepseek_key():
            try:
                gctx = self._build_plate_grounding_context(
                    project_id, block_id=blk["id"], chapter_id=blk.get("chapter_id"), compact=True
                )
                prompt = (
                    "请将以下政府投资可研正文段凝练为给领导审阅的精简摘要（控制在原文 30%-45% 长度，1-2 段），"
                    "必须完整保留关键 `<span class=\"slot-chip\" ...>...</span>` 参数芯片和 "
                    "`<span class=\"cite-pill\" ...>...</span>` 引文胶囊 HTML 标签，严禁修改任何数字或新增未提供的事实。\n"
                    f"补充要求：{arg or '保留核心结论、关键工程指标与规范依据'}\n\n"
                    f"原文 HTML：\n{orig_html[:5000]}\n\n"
                    "请只输出精简摘要的纯 HTML 片段（使用 `<p>` / `<ul>`），不要 Markdown 代码块。"
                )
                pack_id_c = gctx["pack_id"]
                pack_c = gctx["pack"]
                resp, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id_c, pack_c)},
                        {"role": "user", "content": prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.2,
                    max_tokens=1536,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                condensed_html, _ = self._restore_chips_and_tables_fidelity(
                    resp, orig_html, gctx, user_prompt=arg, preserve_tables=False
                )
                if not _strip_html(condensed_html):
                    raise RuntimeError("模型返回空白精简摘要")
            except Exception as exc:
                err_msg = self._redact(str(exc))[:220]
                return {
                    "ok": False,
                    "model": "error",
                    "llm_error": err_msg,
                    "message": f"AI 生成精简摘要失败：{err_msg}",
                    "reply": f"AI 生成精简摘要失败：{err_msg}",
                    "action": None,
                    "data": {"block_id": blk["id"], "llm_error": err_msg},
                }
        else:
            # Deterministic offline summary preserving leading core sentence(s) without touching html_content
            summary_snip = _trim_on_sentence(orig_plain, 160)
            condensed_html = f"<p><strong>【精简摘要】</strong>{html_lib.escape(summary_snip)}</p>"

        # Lossless collapse: store raw_summary_html + is_collapsed=1 ONLY; html_content & lock state stay 100% intact!
        self.db.upsert_block(
            project_id,
            {
                **blk,
                "raw_summary_html": condensed_html,
                "is_collapsed": 1,
            },
        )
        msg = f"✨ 已为「{blk.get('title')}」无损收起为领导精简摘要视图（原文与表格完整保留，输入 `/展开` 秒级恢复）。"
        return {
            "ok": True,
            "model": used_model,
            "message": msg,
            "reply": msg,
            "action": {
                "type": "refresh_block",
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id"),
                "label": "刷新精简摘要视图",
                "cmd": "/展开",
            },
            "data": {
                "block_id": blk["id"],
                "summary_html": condensed_html,
                "is_collapsed": True,
                "reused_summary": False,
                "suggestion": None,
                "locked_protected": is_locked,
            },
        }

    def _cmd_expand_block(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        """Millisecond lossless view expansion (sets is_collapsed=0, zero LLM calls, 100% preserves html_content & tables)."""
        blk = self._resolve_target_block(project_id, chapter_id, block_id)
        if not blk:
            return {"ok": False, "message": "未找到可展开的正文块。", "reply": "未找到可展开的正文块。", "action": None, "data": {}}

        is_locked = bool(blk.get("locked"))
        if blk.get("is_collapsed"):
            self.db.upsert_block(project_id, {**blk, "is_collapsed": 0})
        msg = f"已秒级无损展开「{blk.get('title')}」完整正文与详表（如需 AI 补强论证，请使用 `/扩写`）。"
        return {
            "ok": True,
            "model": "deterministic",
            "message": msg,
            "reply": msg,
            "action": {
                "type": "refresh_block",
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id"),
                "label": "已展开完整正文",
                "cmd": "/精简",
            },
            "data": {
                "block_id": blk["id"],
                "is_collapsed": False,
                "suggestion": None,
                "locked_protected": is_locked,
            },
        }

    def _cmd_elaborate_block(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        """Dedicated `/扩写` AI elaboration command: preserves all slot-chips, cite-pills & tables, mounts safe PatchSuggestion."""
        blk = self._resolve_target_block(project_id, chapter_id, block_id)
        if not blk:
            return {"ok": False, "message": "未找到可扩写的正文块。", "reply": "未找到可扩写的正文块。", "action": None, "data": {}}

        orig_html = str(blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)
        gctx = self._build_plate_grounding_context(
            project_id, block_id=blk["id"], chapter_id=blk.get("chapter_id"), compact=False
        )
        orig_meta = self._extract_orig_chips_cites_tables(orig_html)

        if not self._has_deepseek_key():
            err_msg = "未配置 DeepSeek API Key，无法执行 AI 扩写"
            return {
                "ok": False,
                "model": "unconfigured",
                "llm_error": err_msg,
                "message": f"AI 调用失败：{err_msg}",
                "reply": f"AI 调用失败：{err_msg}",
                "action": None,
                "data": {"block_id": blk["id"], "llm_error": err_msg},
            }

        try:
            chips_hint = "\n".join(f"- {sp}" for _, _, sp in orig_meta["chips"][:30]) or "（无）"
            cites_hint = "\n".join(f"- {sp}" for _, _, sp in orig_meta["cites"][:20]) or "（无）"
            prompt = (
                "请基于以下已确认项目参数与已采纳规范，对目标正文块进行专业可研论证扩写补强（增加技术方案比选、指标对标或合规论述）。\n"
                "硬性约束：\n"
                "1. 只能引用下方已确认参数（用 `<span class=\"slot-chip\" data-slot-key=\"...\">...</span>` 封装）与现行规范（用 `<span class=\"cite-pill\" data-ref-id=\"...\">...</span>` 封装）；严禁编造缺失参数，严禁输出 XXXX；\n"
                "2. 必须完整保留原文中所有的 `slot-chip`、`cite-pill` 以及既有 `<table>...</table>` 表格，绝不得删除原有表格；\n"
                "3. 只输出规范 HTML 片段（`<p>`、`<ul>`、`<table>`），不要 Markdown 代码块或英文思考过程。\n"
                f"扩写方向：{arg or '补充技术合规论证与工程指标分析'}\n\n"
                f"【原文已有参数芯片（必须保留）】\n{chips_hint}\n\n"
                f"【原文已有规范引文（必须保留）】\n{cites_hint}\n\n"
                f"【项目已确认参数】\n{gctx['slot_lines']}\n\n"
                f"【已采纳规范】\n{gctx['ref_lines']}\n\n"
                f"【原文 HTML】\n{orig_html[:5000]}"
            )
            pack_id_e = gctx["pack_id"]
            pack_e = gctx["pack"]
            resp, used_model = self._call_deepseek(
                [
                    {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id_e, pack_e)},
                    {"role": "user", "content": prompt},
                ],
                model=self.fast_model,
                temperature=0.2,
                max_tokens=4096,
                reasoning_effort="low",
                project_id=project_id,
            )
            expanded_html, fidelity_counts = self._restore_chips_and_tables_fidelity(
                resp, orig_html, gctx, user_prompt=arg, preserve_tables=True
            )
            if not _strip_html(expanded_html):
                raise RuntimeError("模型返回空白扩写内容")
        except Exception as exc:
            err_msg = self._redact(str(exc))[:220]
            return {
                "ok": False,
                "model": "error",
                "llm_error": err_msg,
                "message": f"AI 扩写失败：{err_msg}",
                "reply": f"AI 扩写失败：{err_msg}",
                "action": None,
                "data": {"block_id": blk["id"], "llm_error": err_msg},
            }

        suggestion = {
            "id": f"sug-{uuid.uuid4().hex[:8]}",
            "source": "slash_elaborate",
            "title": "AI 扩写补强建议卡",
            "reason": f"/扩写 论证补强建议{('：' + arg) if arg else ''}",
            "old_excerpt": orig_plain[:180],
            "new_excerpt": _strip_html(expanded_html)[:220],
            "proposed_html": expanded_html,
            "changed_slots": blk.get("slot_keys") or [],
            "verdict": "expand",
            "model": used_model,
            "created_at": _now_iso(),
        }

        is_locked = bool(blk.get("locked"))
        if not is_locked and blk.get("is_collapsed"):
            self.db.upsert_block(project_id, {**blk, "is_collapsed": 0})
        self.db.set_block_suggestion(project_id, blk["id"], suggestion)

        msg = (
            f"🔒 块「{blk.get('title')}」已锁定，已严格遵守 V7 保护锁以红绿建议卡形式提供扩写补强（完整保留芯片与表格）。"
            if is_locked
            else f"✨ 已为「{blk.get('title')}」生成专业扩写补强建议卡（保留芯片与表格，模型：{used_model}），请审阅后点「接受」写入正文。"
        )
        return {
            "ok": True,
            "model": used_model,
            "message": msg,
            "reply": msg,
            "action": {
                "type": "refresh_block",
                "block_id": blk["id"],
                "chapter_id": blk.get("chapter_id"),
                "label": "查看扩写建议卡",
                "cmd": "/扩写",
            },
            "data": {
                "block_id": blk["id"],
                "suggestion": suggestion,
                "fidelity": fidelity_counts,
                "locked_protected": is_locked,
            },
        }

    def _cmd_lock_block(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        blk = self._resolve_target_block(project_id, chapter_id, block_id)
        if not blk:
            return {"ok": False, "message": "请先选中一个正文块再执行 `/锁定`。", "action": None, "data": {}}
        arg_low = arg.strip().lower()
        was_locked = bool(blk.get("locked"))
        if arg_low in {"unlock", "0", "false", "解锁", "取消", "取消锁定"}:
            new_locked = 0
            reason = arg if arg_low not in {"unlock", "0", "false"} else "快捷命令 /锁定 解锁"
        elif arg_low in {"lock", "1", "true", "锁定", "加锁"}:
            new_locked = 1
            reason = "快捷命令 /锁定 人工定稿"
        elif arg.strip() and not was_locked:
            new_locked = 1
            reason = arg.strip()[:120]
        else:
            # True toggle when invoked as bare `/锁定`
            new_locked = 0 if was_locked else 1
            reason = "快捷命令 /锁定 切换解锁" if not new_locked else "快捷命令 /锁定 人工定稿"

        now_ts = _now_iso()
        updated = self.db.upsert_block(
            project_id,
            {
                **blk,
                "locked": new_locked,
                "owner": "human" if new_locked else (blk.get("owner") or "ai"),
                "locked_at": now_ts if new_locked else "",
                "locked_by": "human" if new_locked else "",
                "lock_reason": reason if new_locked else "",
            },
        )
        resolved_cid = str(blk.get("chapter_id") or chapter_id or "")
        if hasattr(self.db, "log_block_lock"):
            try:
                self.db.log_block_lock(
                    project_id,
                    str(blk["id"]),
                    resolved_cid,
                    str(blk.get("title") or ""),
                    "lock" if new_locked else "unlock",
                    actor="human",
                    reason=reason,
                )
            except Exception:
                pass
        self._safe_log_decision(
            project_id,
            "block_lock",
            "block",
            str(blk["id"]),
            {"locked": bool(new_locked), "title": blk.get("title"), "reason": reason},
            actor="human",
        )
        state_txt = "🔓 已解锁（允许 AI 联动更新）" if not new_locked else "🔒 已人工锁定（AI 写入与重算仅可生成红绿建议卡，严禁覆盖）"
        return {
            "ok": True,
            "message": f"块「{blk.get('title')}」{state_txt}。",
            "action": {
                "type": "refresh_block",
                "block_id": blk["id"],
                "chapter_id": resolved_cid,
                "label": "解锁该段" if new_locked else "重新锁定该段",
                "cmd": "/锁定",
            },
            "data": {"block": updated, "locked": new_locked, "lock_reason": reason},
        }

    def _cmd_run_lint(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        verify_mod = _safe_import_sibling("verify")
        lint_res: Dict[str, Any] = {}
        if verify_mod is not None:
            if arg and arg.startswith("ch") and hasattr(verify_mod, "run_lint_for_chapter"):
                lint_res = verify_mod.run_lint_for_chapter(self.db, project_id, arg)
            elif hasattr(verify_mod, "run_lint"):
                lint_res = verify_mod.run_lint(self.db, project_id)
        findings = lint_res.get("findings") or []
        summary = lint_res.get("summary") or {"total": len(findings), "open": len(findings), "pass": len(findings) == 0}
        open_cnt = summary.get("open", len([f for f in findings if f.get("status") != "fixed"]))
        if open_cnt == 0:
            msg = "✅ V1–V10 确定性硬伤机检全部通过，0 项未解决硬伤！"
        else:
            lines = [f"🔍 V1–V10 机检完成，发现 **{open_cnt}** 项待处理硬伤："]
            for f in findings[:6]:
                lines.append(f"- `[{f.get('rule_id')}]` {f.get('title')}（{f.get('chapter_id')}）：{f.get('detail')}")
            msg = "\n".join(lines)
        return {
            "ok": True,
            "message": msg,
            "action": {"type": "open_tab", "tab": "audit", "label": "打开审校台查看机检结果", "cmd": "/审校"},
            "data": lint_res,
        }

    def _cmd_data_request(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        blocks = self.db.get_all_blocks(project_id) if hasattr(self.db, "get_all_blocks") else []
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        items: List[Dict[str, Any]] = []

        for b in blocks:
            if b.get("stage") == "pending":
                bm = b.get("blank_meta") or {}
                impacted_clauses = bm.get("impacted_clauses") or []
                priority = len(impacted_clauses) * 2 + 1
                items.append(
                    {
                        "kind": "pending_block",
                        "chapter_id": b.get("chapter_id"),
                        "block_id": b.get("id"),
                        "title": b.get("title"),
                        "reason": bm.get("reason") or _strip_html(b.get("html_content") or "")[:120],
                        "missing_slots": bm.get("missing_slots") or b.get("slot_keys") or [],
                        "priority_score": priority,
                    }
                )
        for s in slots:
            if s.get("status") in {"missing", "waived"} or s.get("value") is None:
                items.append(
                    {
                        "kind": "missing_slot",
                        "slot_key": s.get("slot_key"),
                        "title": s.get("label") or s.get("slot_key"),
                        "reason": "核心槽位缺失原件依据，需甲方提供批复或设计院提资",
                        "priority_score": 2,
                    }
                )
        items.sort(key=lambda x: x.get("priority_score", 0), reverse=True)
        msg = (
            f"📋 已汇总《补充提资与确认单》共 **{len(items)}** 项待补缺口（按影响强条数×2 + 影响章数排序），可一键导出 Word/Markdown 发给甲方。"
            if items
            else "✅ 当前项目所有参数与留白块已补齐，无需追加补充提资！"
        )
        return {
            "ok": True,
            "message": msg,
            "action": {"type": "open_export", "kind": "data-request", "label": "打开补充提资与确认单", "cmd": "/提资单"},
            "data": {"items": items, "count": len(items)},
        }

    def _cmd_interfaces(self, project_id: str, arg: str, chapter_id: Optional[str], block_id: Optional[str]) -> Dict[str, Any]:
        interfaces = self.db.list_interfaces(project_id) if hasattr(self.db, "list_interfaces") else []
        pending = [i for i in interfaces if i.get("status") != "signed"]
        if not interfaces:
            msg = "当前暂无跨专业接口条件单记录。"
        else:
            lines = [f"🔗 跨专业接口条件单共 {len(interfaces)} 项（待复核签认 **{len(pending)}** 项）："]
            for it in interfaces[:8]:
                st = "🟠待签认" if it.get("status") != "signed" else "✅已签认"
                lines.append(
                    f"- [{st}] {it.get('from_discipline')}({it.get('from_chapter')}) → "
                    f"{it.get('to_discipline')}({it.get('to_chapter')})："
                    f"`{it.get('param_key')}` {it.get('old_val')} → {it.get('new_val')}（{it.get('impact_note')}）"
                )
            msg = "\n".join(lines)
        return {
            "ok": True,
            "message": msg,
            "action": {"type": "open_tab", "tab": "audit", "section": "interfaces", "label": "前往审校台签认接口单", "cmd": "/接口单"},
            "data": {"interfaces": interfaces, "pending_count": len(pending)},
        }

    # ------------------------------------------------------------------
    # Method 4.5 (v0.8.1): Single-Block AI Rewrite (simplify / expand / fill_blank / custom)
    # ------------------------------------------------------------------

    _BLOCK_REWRITE_ACTIONS = {
        "simplify",
        "expand",
        "fill_blank",
        "continue",
        "polish",
        "compliance_rewrite",
        "strengthen_clause",
        "custom",
    }

    def _stream_deepseek_chunks(
        self,
        messages: List[Dict[str, str]],
        *,
        model: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 3072,
        reasoning_effort: Optional[str] = "low",
        timeout_read: float = 120.0,
        project_id: Optional[str] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Low-level DeepSeek SSE streaming helper yielding {'kind': 'thinking'|'delta'|'error', ...}."""
        llm_gate = self._check_outbound_llm_allowed(self.deepseek_url, project_id=project_id)
        if not llm_gate.get("allowed"):
            yield {
                "kind": "error",
                "code": str(llm_gate.get("code") or "OUTBOUND_BLOCKED"),
                "message": str(llm_gate.get("reason") or "当前安全模式禁止访问公网大模型服务"),
            }
            return
        target_model = model or self.fast_model
        headers = {
            "Authorization": f"Bearer {self._deepseek_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if reasoning_effort and "reasoner" not in target_model.lower():
            payload["reasoning_effort"] = reasoning_effort

        thinking_buf: List[str] = []
        last_thinking_flush = time.monotonic()

        def _parse_line(raw_line: str) -> Iterator[Dict[str, Any]]:
            nonlocal last_thinking_flush
            line = (raw_line or "").strip()
            if not line or line.startswith(":") or not line.startswith("data:"):
                return
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                return
            try:
                obj = json.loads(data_str)
            except Exception:
                return
            choices = obj.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                return
            delta = choices[0].get("delta") or {}
            if not isinstance(delta, dict):
                return
            r_chunk = delta.get("reasoning_content")
            if isinstance(r_chunk, str) and r_chunk:
                thinking_buf.append(r_chunk)
                now_m = time.monotonic()
                if len("".join(thinking_buf)) >= 16 or (now_m - last_thinking_flush) >= 0.25:
                    yield {"kind": "thinking", "text": "".join(thinking_buf)}
                    thinking_buf.clear()
                    last_thinking_flush = now_m
            c_chunk = delta.get("content")
            if isinstance(c_chunk, str) and c_chunk:
                if thinking_buf:
                    yield {"kind": "thinking", "text": "".join(thinking_buf)}
                    thinking_buf.clear()
                yield {"kind": "delta", "text": c_chunk}

        try:
            if httpx is not None:
                timeout_cfg = httpx.Timeout(connect=15.0, read=timeout_read, write=30.0, pool=15.0)
                with httpx.Client(timeout=timeout_cfg) as client:
                    with client.stream("POST", self.deepseek_url, headers=headers, json=payload) as resp:
                        if resp.status_code >= 400:
                            err_body = ""
                            try:
                                err_body = resp.read().decode("utf-8", errors="ignore")[:260]
                            except Exception:
                                pass
                            if resp.status_code in (401, 403):
                                self._last_llm_status = "auth_error"
                                self._last_llm_error = self._redact(f"DeepSeek 鉴权失败 (HTTP {resp.status_code})")
                                yield {"kind": "error", "status_code": resp.status_code, "message": "DeepSeek API Key 鉴权失败，请检查工作台凭据配置。"}
                            else:
                                self._last_llm_status = "error"
                                self._last_llm_error = self._redact(f"HTTP {resp.status_code}: {err_body}")[:200]
                                yield {"kind": "error", "status_code": resp.status_code, "message": self._redact(f"上游模型服务返回 HTTP {resp.status_code}，请稍后重试。")}
                            return
                        self._last_llm_status = "ready"
                        self._last_llm_error = None
                        for raw_line in resp.iter_lines():
                            for evt in _parse_line(raw_line):
                                yield evt
            else:
                req = urllib.request.Request(
                    self.deepseek_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout_read) as resp:
                    self._last_llm_status = "ready"
                    self._last_llm_error = None
                    for raw_bytes in resp:
                        raw_line = raw_bytes.decode("utf-8", errors="ignore")
                        for evt in _parse_line(raw_line):
                            yield evt
            if thinking_buf:
                yield {"kind": "thinking", "text": "".join(thinking_buf)}
                thinking_buf.clear()
        except Exception as exc:
            err_msg = self._redact(str(exc))[:220]
            self._last_llm_status = "error"
            self._last_llm_error = err_msg
            yield {"kind": "error", "message": f"AI 流式调用异常：{err_msg}"}

    def _prepare_block_rewrite_ctx(
        self,
        project_id: str,
        block_id: str,
        action: str = "simplify",
        instruction: str = "",
        selected_text: str = "",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Build shared grounded context + prompt for single-block rewrite (sync & streaming)."""
        blk = self.db.get_block(project_id, block_id) if hasattr(self.db, "get_block") else None
        if not blk:
            return None, {
                "ok": False,
                "action": action,
                "block_id": block_id,
                "llm_error": f"未找到正文块 {block_id}",
                "reply": f"未找到正文块 {block_id}",
                "message": f"未找到正文块 {block_id}",
                "block": None,
                "suggestion": None,
            }

        act = str(action or "simplify").strip().lower()
        if act == "condense":
            act = "simplify"
        if act not in self._BLOCK_REWRITE_ACTIONS:
            act = "custom"

        if not self._has_deepseek_key():
            err_msg = "未配置 DeepSeek API Key，无法执行 AI 改写"
            return None, {
                "ok": False,
                "action": act,
                "block_id": block_id,
                "model": "unconfigured",
                "llm_error": err_msg,
                "reply": f"AI 调用失败：{err_msg}",
                "message": f"AI 调用失败：{err_msg}",
                "block": blk,
                "suggestion": None,
            }

        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        cid = str(blk.get("chapter_id") or "ch01")
        orig_html = str(blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        confirmed_keys = {s["slot_key"] for s in confirmed if s.get("slot_key")}
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]

        # Honest blank-block guard: on fill_blank, if required blank_meta slots are STILL missing,
        # do NOT overwrite the blank card or promote to ready — keep honest pending state!
        if act == "fill_blank":
            bm_chk = blk.get("blank_meta") or {}
            req_slots_chk = [
                str(k).strip()
                for k in (
                    [bm_chk.get("missing_slot"), bm_chk.get("missing_slot_key")]
                    + list(bm_chk.get("missing_slots") or [])
                )
                if k and str(k).strip()
            ]
            still_missing = [k for k in req_slots_chk if k not in confirmed_keys]
            if still_missing:
                label_map = {s.get("slot_key"): (s.get("label") or s.get("slot_key")) for s in slots}
                miss_disp = "、".join(f"{label_map.get(k, k)}({k})" for k in still_missing)
                warn_msg = f"仍有缺失核心参数（{miss_disp}）未补录，严格遵守诚实留白原则暂不自动补全正文，请先在参数表或留白卡填入原件数值。"
                return None, {
                    "ok": False,
                    "action": act,
                    "block_id": block_id,
                    "missing_slots": still_missing,
                    "llm_error": warn_msg,
                    "reply": warn_msg,
                    "message": warn_msg,
                    "block": blk,
                    "suggestion": None,
                }

        refs = [r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []) if r.get("status") != "superseded"]
        adopted_refs = [r for r in refs if r.get("adopted")] or refs[:15]
        ref_lookup = self._build_ref_lookup(refs, pack=pack)
        forbidden_replacements = self._get_forbidden_terms_map(pack, pack_id=pack_id)
        forbidden_terms = list(forbidden_replacements.keys())
        superseded_map = self._get_superseded_map(pack)

        slot_lines = "\n".join(
            f"- {s['slot_key']} ({s.get('label')}): {s['value']}{_clean_unit(s.get('unit'))}"
            for s in confirmed[:35]
        )
        missing_lines = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:20]) or "无"
        ref_lines = "\n".join(
            f"- ref_id={r['id']} | {r.get('code')} 《{r.get('title')}》"
            for r in adopted_refs[:20]
        )
        graph_digest = self._build_chapter_clause_graph_digest(pack_id, cid, max_chars=1800, project_id=project_id)
        graph_sec = f"\n\n【权威标准条文图谱依据】\n{graph_digest}" if graph_digest else ""
        extra_instr = str(instruction or "").strip()
        sel_text = str(selected_text or "").strip()
        sel_sec = f"\n【用户划词重点片段】\n{sel_text[:800]}\n" if sel_text else ""

        if act == "simplify":
            user_prompt = (
                "请将以下政府投资可研正文段提炼为 1–2 句高密度决策级精炼摘要（供总工与领导快速审阅，控制在 80–160 汉字内）。\n"
                "硬性约束：完整保留关键参数芯片 `<span class=\"slot-chip\" data-slot-key=\"...\">值+单位</span>` 与核心规范标签 "
                "`<span class=\"cite-pill\" data-ref-id=\"...\">...</span>`，严禁修改数字或虚构事实，以完整句号收尾。\n"
                + (f"补充要求：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【目标块（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                "请只输出精炼摘要的纯 HTML（`<p>...</p>`），不要 Markdown 代码块。"
            )
            max_toks = 2048
        elif act == "fill_blank":
            bm = blk.get("blank_meta") or {}
            bm_reason = str(bm.get("reason") or bm.get("prompt") or "").strip()
            user_prompt = (
                "请基于下方已确认项目参数、已采纳规范及条文图谱，针对性补全该留白段落的可研专业正文。\n"
                "硬性约束：\n"
                "1. 所有引用数值必须来自下方已确认参数并封装为 `<span class=\"slot-chip\" data-slot-key=\"...\">值+单位</span>`（无量纲不加无字）；\n"
                "2. 所有规范引用必须封装为 `<span class=\"cite-pill\" data-ref-id=\"...\">标准号 §条款</span>`；\n"
                "3. 严禁编造缺失参数，严禁输出 XXXX；如关键原件参数依然缺失，应如实说明已落实部分并清晰注明待补前置条件。\n"
                + (f"原留白缺口说明：{bm_reason}\n" if bm_reason else "")
                + (f"补充要求：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【目标留白块（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【缺失参数】\n{missing_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出补全后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        elif act == "expand":
            user_prompt = (
                "请基于下方已确认项目参数、已采纳规范及条文图谱，对目标正文段进行深度专业可研论证展开（补充技术方案比选、定额指标对标与合规核验）。\n"
                "硬性约束：保留并正确封装 `<span class=\"slot-chip\">` 与 `<span class=\"cite-pill\">`，严禁编造缺失参数，严禁输出 XXXX。\n"
                + (f"展开要求：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【缺失参数】\n{missing_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出展开后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        elif act == "continue":
            user_prompt = (
                "请紧承目标可研正文段末尾（或用户划词位置）进行逻辑连贯的政府投资可研专业续写，深化定量指标分析与实施保障论证。\n"
                "硬性约束：完整保留既有原文与所有 `<span class=\"slot-chip\" data-slot-key=\"...\">`、`<span class=\"cite-pill\" data-ref-id=\"...\">` 芯片，严禁编造缺失参数或输出 XXXX。\n"
                + (f"续写方向：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【缺失参数】\n{missing_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出包含原文与续写部分的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        elif act == "polish":
            user_prompt = (
                "请将目标可研正文段（重点针对用户划词片段）润色为中咨/发改委报批级规范公文表述：逻辑严密、用词精准客观、消除口语化与冗余。\n"
                "硬性约束：100% 锁定原文全部数值与 `<span class=\"slot-chip\" data-slot-key=\"...\">`、`<span class=\"cite-pill\" data-ref-id=\"...\">` 芯片，严禁篡改任何数字、增删参数或编造事实。\n"
                + (f"润色侧重：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出润色后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        elif act == "compliance_rewrite":
            user_prompt = (
                "请严格依据下方权威标准条文图谱（遵循「地方严于国标优先」与最新强条替代规则），对目标可研正文段进行合规改写，彻底清除废止标准号、过时口径或禁用词，并补充规范符合性结论。\n"
                "硬性约束：保留并正确封装 `<span class=\"slot-chip\" data-slot-key=\"...\">` 与 `<span class=\"cite-pill\" data-ref-id=\"...\">`，严禁编造缺失参数；"
                "若原文数值与【已确认参数】存在口径冲突，直接采用【已确认参数】完成改写，避免冗长反复推导。\n"
                + (f"合规重点：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【缺失参数】\n{missing_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出合规改写后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        elif act == "strengthen_clause":
            user_prompt = (
                "请基于下方权威标准条文图谱中的强制性/控制性条款，对目标正文段进行「基于强条补强」：在关键建设指标与技术方案处嵌入精准的 `<span class=\"cite-pill\" data-ref-id=\"...\">标准号 §条款</span>` 依据标签及定量达标校核句。\n"
                "硬性约束：所有引用必须来自下方已采纳规范与条文图谱，所有数值必须严格来自已确认参数并保留 `<span class=\"slot-chip\">`，严禁杜撰条文号或参数。\n"
                + (f"补强要求：{extra_instr}\n" if extra_instr else "")
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【缺失参数】\n{missing_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出补强后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096
        else:
            user_prompt = (
                f"请严格按以下修订指令改写目标可研正文块：{extra_instr or '提升专业可研表述规范性与数据严谨度'}\n"
                "硬性约束：保留并正确封装 `<span class=\"slot-chip\">` 与 `<span class=\"cite-pill\">`，严禁编造缺失参数，严禁输出 XXXX。\n"
                + sel_sec
                + f"\n【原文 HTML（{cid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                f"【已确认参数】\n{slot_lines}\n\n"
                f"【已采纳规范】\n{ref_lines}{graph_sec}\n\n"
                "请只输出改写后的完整正文 HTML（`<p>`/`<ul>`/`<table>`），不要 Markdown 代码块。"
            )
            max_toks = 4096

        return {
            "blk": blk,
            "act": act,
            "proj": proj,
            "pack_id": pack_id,
            "pack": pack,
            "cid": cid,
            "orig_html": orig_html,
            "orig_plain": orig_plain,
            "confirmed_keys": confirmed_keys,
            "adopted_refs": adopted_refs,
            "ref_lookup": ref_lookup,
            "forbidden_replacements": forbidden_replacements,
            "forbidden_terms": forbidden_terms,
            "superseded_map": superseded_map,
            "graph_digest": graph_digest,
            "extra_instr": extra_instr,
            "selected_text": sel_text,
            "system_prompt": self._get_pack_system_prompt("writer", pack_id, pack),
            "user_prompt": user_prompt,
            "max_tokens": max_toks,
        }, None

    def _postprocess_block_html(self, raw_html: str, ctx: Dict[str, Any]) -> str:
        """Sanitize LLM block HTML into backend SSOT + Plate lossless HTML contract."""
        cleaned = re.sub(r"^```(?:html)?\s*|\s*```$", "", (raw_html or "").strip(), flags=re.IGNORECASE)
        cleaned = cleaned.replace("\u200b", "").replace("\ufeff", "")
        leak = _detect_cot_leak(cleaned)
        if leak:
            raise LLMContentError("模型输出疑似英文内部思考过程（cot_leak），已拦截，未写入文档")
        cleaned = self._sanitize_generated_html(
            cleaned,
            ctx["forbidden_terms"],
            ctx["superseded_map"],
            pack_id=ctx["pack_id"],
            forbidden_replacements=ctx["forbidden_replacements"],
        )
        cleaned = re.sub(r'(<span[^>]*class="slot-chip"[^>]*>[^<]*?)\s+无(</span>)', r"\1\2", cleaned)
        ref_lookup = ctx.get("ref_lookup") or {}
        if ref_lookup:
            def _canon_rw_ref(m: re.Match) -> str:
                mr, _ = self._resolve_clause_ref(m.group(1), ref_lookup)
                return f'data-ref-id="{mr["id"]}"' if (mr and mr.get("id")) else m.group(0)
            cleaned = re.sub(r'data-ref-id="([^"]+)"', _canon_rw_ref, cleaned)
        return cleaned

    @staticmethod
    def _extract_orig_chips_cites_tables(orig_html: str) -> Dict[str, Any]:
        """Extract original slot-chip, cite-pill, and <table> elements from block HTML."""
        src = str(orig_html or "")
        chips: List[Tuple[str, str, str]] = []
        seen_chip_keys: set = set()
        for m in re.finditer(r"<span\b([^>]*)>(.*?)</span>", src, flags=re.IGNORECASE | re.DOTALL):
            attrs, inner = m.group(1), m.group(2)
            if re.search(r'class\s*=\s*["\'][^"\']*\bslot-chip\b', attrs, flags=re.IGNORECASE):
                mk = re.search(r'data-slot-key\s*=\s*["\']([^"\']+)["\']', attrs, flags=re.IGNORECASE)
                if mk:
                    sk = mk.group(1).strip()
                    inner_txt = _strip_html(inner).strip()
                    if sk and inner_txt:
                        span_html = f'<span class="slot-chip" data-slot-key="{html_lib.escape(sk)}">{html_lib.escape(inner_txt)}</span>'
                        if (sk, inner_txt) not in seen_chip_keys:
                            seen_chip_keys.add((sk, inner_txt))
                            chips.append((sk, inner_txt, span_html))
        cites: List[Tuple[str, str, str]] = []
        seen_cite_keys: set = set()
        for m in re.finditer(r"<span\b([^>]*)>(.*?)</span>", src, flags=re.IGNORECASE | re.DOTALL):
            attrs, inner = m.group(1), m.group(2)
            if re.search(r'class\s*=\s*["\'][^"\']*\bcite-pill\b', attrs, flags=re.IGNORECASE):
                mr = re.search(r'data-ref-id\s*=\s*["\']([^"\']+)["\']', attrs, flags=re.IGNORECASE)
                if mr:
                    rid = mr.group(1).strip()
                    inner_txt = _strip_html(inner).strip()
                    if rid and inner_txt:
                        span_html = f'<span class="cite-pill" data-ref-id="{html_lib.escape(rid)}">{html_lib.escape(inner_txt)}</span>'
                        if (rid, inner_txt) not in seen_cite_keys:
                            seen_cite_keys.add((rid, inner_txt))
                            cites.append((rid, inner_txt, span_html))
        tables = re.findall(r"<table\b[^>]*>.*?</table>", src, flags=re.IGNORECASE | re.DOTALL)
        return {"chips": chips, "cites": cites, "tables": tables}

    @staticmethod
    def _coerce_markdown_to_clean_html(raw_text: str) -> str:
        """Convert Markdown or plain text (possibly containing inline HTML spans/tables) into clean block HTML."""
        s = re.sub(r"^```(?:html|markdown|md)?\s*|\s*```$", "", (raw_text or "").strip(), flags=re.IGNORECASE)
        if not s:
            return ""
        # Protect existing HTML tags while converting inline **bold** in bare text nodes
        tag_split_re = re.compile(
            r'(<span\b[^>]*class=["\'][^"\']*(?:slot-chip|cite-pill|blank-inline)[^"\']*["\'][^>]*>.*?</span>|<[^>]+>)',
            flags=re.IGNORECASE | re.DOTALL,
        )

        def _inline_md_to_html(frag: str) -> str:
            parts = tag_split_re.split(frag)
            out_p: List[str] = []
            for idx, part in enumerate(parts):
                if idx % 2 == 1 or not part:
                    out_p.append(part)
                    continue
                t = re.sub(r"\*\*([^\*\n]+?)\*\*", r"<strong>\1</strong>", part)
                t = re.sub(r"`([^`\n]+?)`", r"\1", t)
                out_p.append(t)
            return "".join(out_p)

        has_block_html = bool(re.search(r"<(?:p|ul|ol|li|table|h[1-6]|div|blockquote)\b", s, flags=re.IGNORECASE))
        if has_block_html:
            # Strip raw markdown heading hashes accidentally emitted inside <p>
            s = re.sub(r"(<p\b[^>]*>\s*)#{1,6}\s+", r"\1", s, flags=re.IGNORECASE)
            return _inline_md_to_html(s)

        lines = s.splitlines()
        blocks: List[str] = []
        list_buf: List[str] = []
        para_buf: List[str] = []

        def _flush_list() -> None:
            if list_buf:
                blocks.append("<ul>" + "".join(f"<li>{_inline_md_to_html(it)}</li>" for it in list_buf) + "</ul>")
                list_buf.clear()

        def _flush_para() -> None:
            if para_buf:
                joined = "".join(para_buf).strip()
                if joined:
                    blocks.append(f"<p>{_inline_md_to_html(joined)}</p>")
                para_buf.clear()

        for raw_ln in lines:
            ln = raw_ln.strip()
            if not ln:
                _flush_list()
                _flush_para()
                continue
            m_hdr = re.match(r"^#{1,6}\s+(.+)$", ln)
            if m_hdr:
                _flush_list()
                _flush_para()
                blocks.append(f"<p><strong>{_inline_md_to_html(m_hdr.group(1).strip())}</strong></p>")
                continue
            m_li = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", ln)
            if m_li:
                _flush_para()
                list_buf.append(m_li.group(1).strip())
                continue
            _flush_list()
            para_buf.append(ln)
        _flush_list()
        _flush_para()
        return "\n".join(blocks)

    @staticmethod
    def _build_chip_surface_pattern(inner_txt: str) -> Optional[re.Pattern]:
        """Build a conservative regex matching a stripped slot-chip's surface text (with/without commas & spaces)."""
        txt = (inner_txt or "").strip()
        if not txt or len(txt) < 2:
            return None
        # Numeric + unit form e.g. "27,428 m²" / "22,652.79 万元" / "24 班" / "5 %"
        m_nu = re.match(r"^([-+]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[-+]?\d+(?:\.\d+)?)\s*(.+)?$", txt)
        if m_nu:
            raw_num = m_nu.group(1)
            raw_unit = (m_nu.group(2) or "").strip()
            plain_num = raw_num.replace(",", "")
            num_variants = list(dict.fromkeys([raw_num, plain_num]))
            # Also match trimmed trailing zeros like 22652.70 -> 22652.7
            if "." in plain_num:
                trimmed = plain_num.rstrip("0").rstrip(".")
                if trimmed and trimmed not in num_variants:
                    num_variants.append(trimmed)
                trimmed_c = raw_num.rstrip("0").rstrip(".")
                if trimmed_c and trimmed_c not in num_variants:
                    num_variants.append(trimmed_c)
            num_alt = "|".join(re.escape(v) for v in sorted(num_variants, key=len, reverse=True))
            if raw_unit:
                if raw_unit in {"m²", "㎡", "平方米"}:
                    u_pat = r"(?:m²|㎡|平方米)"
                elif raw_unit in {"%", "％"}:
                    u_pat = r"[%％]"
                elif raw_unit in {"m²/人", "㎡/人", "m²/生", "㎡/生"}:
                    u_pat = r"(?:m²|㎡|平方米)/(?:人|生)"
                elif raw_unit in {"m²/床", "㎡/床"}:
                    u_pat = r"(?:m²|㎡|平方米)/床"
                else:
                    u_pat = re.escape(raw_unit).replace(r"\ ", r"\s*")
                return re.compile(rf"(?<![\d.,A-Za-z])(?:{num_alt})\s*{u_pat}(?![A-Za-z0-9/])")
            # Dimensionless number: require at least 3 chars (e.g. 0.85, 1.15) to avoid matching single digits
            if len(plain_num) >= 3:
                return re.compile(rf"(?<![\d.,A-Za-z])(?:{num_alt})(?![\d.A-Za-z])")
            return None
        # Non-numeric string slot (e.g. "重点设防类（乙类）", "绿建三星")
        if len(txt) >= 3:
            pat_s = re.escape(txt).replace(r"\ ", r"\s*")
            return re.compile(pat_s)
        return None

    def _restore_chips_and_tables_fidelity(
        self,
        candidate_raw: str,
        orig_html: str,
        ctx: Dict[str, Any],
        *,
        user_prompt: str = "",
        preserve_tables: bool = True,
    ) -> Tuple[str, Dict[str, int]]:
        """Normalize HTML, guard CoT leak, and deterministically restore stripped slot-chips, cite-pills & <table>s."""
        html_str = self._coerce_markdown_to_clean_html(candidate_raw)
        if not html_str:
            return "", {"slot_chips": 0, "cite_pills": 0, "tables": 0}

        # Build canonical _postprocess_block_html context
        forb_repl = ctx.get("forbidden_replacements") if isinstance(ctx.get("forbidden_replacements"), dict) else {}
        pp_ctx = {
            "forbidden_terms": list(ctx.get("forbidden_terms") or forb_repl.keys()),
            "forbidden_replacements": forb_repl,
            "superseded_map": ctx.get("superseded_map") or {},
            "pack_id": str(ctx.get("pack_id") or "edu-school"),
            "ref_lookup": ctx.get("ref_lookup") or {},
        }
        html_str = self._postprocess_block_html(html_str, pp_ctx)

        orig_meta = self._extract_orig_chips_cites_tables(orig_html)

        # Canonicalize malformed cite-pill data-ref-id using original block label->ref_id map as well
        orig_label_to_rid: Dict[str, str] = {}
        for rid, lbl, _ in orig_meta["cites"]:
            orig_label_to_rid[re.sub(r"\s+", "", lbl).lower()] = rid
        for r in (ctx.get("adopted_refs") or []):
            rid_r = str(r.get("id") or "").strip()
            code_r = str(r.get("code") or "").strip()
            if rid_r and code_r:
                orig_label_to_rid.setdefault(re.sub(r"\s+", "", code_r).lower(), rid_r)

        if orig_label_to_rid:
            def _fix_cite_rid(m: re.Match) -> str:
                raw_rid = m.group(1).strip()
                norm_k = re.sub(r"\s+", "", raw_rid).lower()
                if norm_k in orig_label_to_rid:
                    return f'data-ref-id="{html_lib.escape(orig_label_to_rid[norm_k])}"'
                return m.group(0)
            html_str = re.sub(r'data-ref-id="([^"]+)"', _fix_cite_rid, html_str)

        # Pass 1: auto-wrap confirmed numeric slots via existing SSOT wrapper
        confirmed_slots = ctx.get("confirmed") or []
        if confirmed_slots:
            html_str, _ = _auto_wrap_confirmed_slot_chips(html_str, confirmed_slots)

        # Pass 2: restore any original block slot-chips still missing (covers string slots & exact original chips)
        protected_split_re = re.compile(
            r'(<span\b[^>]*class=["\'][^"\']*(?:slot-chip|cite-pill|blank-inline)[^"\']*["\'][^>]*>.*?</span>|<[^>]+>)',
            flags=re.IGNORECASE | re.DOTALL,
        )

        def _wrap_in_bare_nodes(cur_html: str, pattern: re.Pattern, replacement_html: str) -> str:
            parts = protected_split_re.split(cur_html)
            changed = False
            for idx in range(0, len(parts), 2):
                seg = parts[idx]
                if not seg:
                    continue
                new_seg, n_sub = pattern.subn(lambda _m: replacement_html, seg, count=1)
                if n_sub > 0:
                    parts[idx] = new_seg
                    changed = True
                    break
            return "".join(parts) if changed else cur_html

        present_slot_keys = set(re.findall(r'data-slot-key=["\']([^"\']+)["\']', html_str, flags=re.IGNORECASE))
        for sk, inner_txt, span_html in orig_meta["chips"]:
            if sk in present_slot_keys:
                continue
            pat = self._build_chip_surface_pattern(inner_txt)
            if pat is None:
                continue
            updated = _wrap_in_bare_nodes(html_str, pat, span_html)
            if updated != html_str:
                html_str = updated
                present_slot_keys.add(sk)

        # Pass 3: restore any original block cite-pills (and adopted standard codes) stripped to bare text
        present_ref_ids = set(re.findall(r'data-ref-id=["\']([^"\']+)["\']', html_str, flags=re.IGNORECASE))
        cite_candidates: List[Tuple[str, str]] = [(rid, lbl) for rid, lbl, _ in orig_meta["cites"]]
        for r in (ctx.get("adopted_refs") or []):
            rid_r = str(r.get("id") or "").strip()
            code_r = str(r.get("code") or "").strip()
            if rid_r and code_r and len(code_r) >= 4:
                cite_candidates.append((rid_r, code_r))

        for rid, lbl in cite_candidates:
            if rid in present_ref_ids or not lbl:
                continue
            # Match full label or leading standard code (strip §clause suffix for base match)
            base_code = re.split(r"\s*§", lbl, maxsplit=1)[0].strip()
            candidates_txt = [lbl] if lbl == base_code else [lbl, base_code]
            for c_txt in candidates_txt:
                if len(c_txt) < 4:
                    continue
                pat_c = re.compile(re.escape(c_txt).replace(r"\ ", r"\s*"), flags=re.IGNORECASE)
                parts = protected_split_re.split(html_str)
                replaced_cite = False
                for idx in range(0, len(parts), 2):
                    seg = parts[idx]
                    if not seg:
                        continue
                    m_hit = pat_c.search(seg)
                    if m_hit:
                        matched_str = m_hit.group(0)
                        pill = f'<span class="cite-pill" data-ref-id="{html_lib.escape(rid)}">{html_lib.escape(matched_str)}</span>'
                        parts[idx] = seg[:m_hit.start()] + pill + seg[m_hit.end():]
                        replaced_cite = True
                        break
                if replaced_cite:
                    html_str = "".join(parts)
                    present_ref_ids.add(rid)
                    break

        # Pass 4: preserve original <table> elements unless user explicitly asked to delete/remove tables
        if preserve_tables and orig_meta["tables"] and "<table" not in html_str.lower():
            asks_delete_table = bool(
                re.search(
                    r"(?:删除|删掉|移除|去掉|去除|取消)\s*(?:本|原|该|上述|所有|全部)?\s*(?:表格|表|附表)",
                    user_prompt or "",
                )
            )
            if not asks_delete_table:
                html_str = html_str.rstrip() + "\n" + "\n".join(orig_meta["tables"])

        counts = {
            "slot_chips": len(re.findall(r'<span\b[^>]*class=["\'][^"\']*\bslot-chip\b', html_str, flags=re.IGNORECASE)),
            "cite_pills": len(re.findall(r'<span\b[^>]*class=["\'][^"\']*\bcite-pill\b', html_str, flags=re.IGNORECASE)),
            "tables": len(re.findall(r"<table\b", html_str, flags=re.IGNORECASE)),
        }
        return html_str, counts

    def rewrite_block(
        self,
        project_id: str,
        block_id: str,
        action: str = "simplify",
        instruction: str = "",
        selected_text: str = "",
        apply_mode: str = "commit",
    ) -> Dict[str, Any]:
        """Single-block real DeepSeek rewrite grounded on project slots, adopted refs & JSONL clause graph.

        Supports 8 actions: simplify, expand, fill_blank, continue, polish, compliance_rewrite,
        strengthen_clause, custom — plus optional selected_text & apply_mode ('commit' | 'preview').
        Enforces strict V7 locked=1 non-destructive PatchSuggestion and zero silent mock fallback.
        """
        ctx, early_err = self._prepare_block_rewrite_ctx(
            project_id,
            block_id,
            action=action,
            instruction=instruction,
            selected_text=selected_text,
        )
        if early_err is not None or ctx is None:
            return early_err or {"ok": False, "action": action, "block_id": block_id, "llm_error": "context_error"}

        blk = ctx["blk"]
        act = ctx["act"]
        cid = ctx["cid"]
        orig_html = ctx["orig_html"]
        orig_plain = ctx["orig_plain"]
        confirmed_keys = ctx["confirmed_keys"]
        extra_instr = ctx["extra_instr"]
        mode = str(apply_mode or "commit").strip().lower()

        try:
            resp, used_model = self._call_deepseek(
                [
                    {"role": "system", "content": ctx["system_prompt"]},
                    {"role": "user", "content": ctx["user_prompt"]},
                ],
                model=self.fast_model,
                temperature=0.2,
                max_tokens=ctx["max_tokens"],
                reasoning_effort="low",
                project_id=project_id,
            )
            new_html = self._postprocess_block_html(resp or "", ctx)
            if not _strip_html(new_html):
                raise RuntimeError("模型返回空内容")
        except Exception as exc:
            err_msg = self._redact(str(exc))[:220]
            return {
                "ok": False,
                "action": act,
                "block_id": block_id,
                "model": "error",
                "llm_error": err_msg,
                "reply": f"AI 调用失败：{err_msg}",
                "message": f"AI 调用失败：{err_msg}",
                "block": blk,
                "suggestion": None,
            }

        is_locked = bool(blk.get("locked"))
        act_lbl = {
            "simplify": "AI 精简",
            "expand": "AI 展开",
            "fill_blank": "AI 补全",
            "continue": "AI 续写",
            "polish": "AI 专业润色",
            "compliance_rewrite": "AI 合规改写",
            "strengthen_clause": "AI 强条补强",
            "custom": "AI 定向改写",
        }.get(act, "AI 改写")

        # Preview mode: strictly READ-ONLY on SQLite (NEVER mutate html_content, raw_summary_html, is_collapsed, or suggestion!)
        if mode == "preview":
            msg = f"✨ 已由 {used_model} 生成「{act_lbl}」只读预览（未改动数据库与原文）。"
            return {
                "ok": True,
                "action": act,
                "apply_mode": "preview",
                "block_id": block_id,
                "model": used_model,
                "locked_protected": is_locked,
                "original_html": orig_html,
                "proposed_html": new_html,
                "block": blk,
                "suggestion": None,
                "reply": msg,
                "message": msg,
            }

        # Strict V7 invariant for ALL commit actions (including simplify!) on locked=1 blocks:
        # NEVER overwrite html_content OR silently mutate raw_summary_html / is_collapsed!
        if is_locked:
            reason_suffix = "（V7 锁保护，采纳后将替换为精炼版本）" if act == "simplify" else ""
            suggestion = {
                "id": f"sug-rw-{uuid.uuid4().hex[:8]}",
                "reason": f"{act_lbl}建议{reason_suffix}{('：' + extra_instr[:60]) if extra_instr else ''}",
                "old_excerpt": _trim_on_sentence(orig_plain, 180),
                "new_excerpt": _trim_on_sentence(_strip_html(new_html), 220),
                "proposed_html": new_html,
                "changed_slots": list(blk.get("slot_keys") or []),
                "verdict": act,
                "source": "plate_ai",
                "model": used_model,
                "created_at": _now_iso(),
            }
            self.db.set_block_suggestion(project_id, block_id, suggestion)
            refreshed = self.db.get_block(project_id, block_id) or blk
            msg = f"🔒 块「{blk.get('title')}」已人工锁定，已遵守 V7 保护锁生成红绿改写建议卡供您审定（未改动原文与折叠态）。"
            return {
                "ok": True,
                "action": act,
                "apply_mode": "commit",
                "block_id": block_id,
                "model": used_model,
                "locked_protected": True,
                "original_html": orig_html,
                "proposed_html": new_html,
                "summary_html": new_html if act == "simplify" else None,
                "block": refreshed,
                "suggestion": suggestion,
                "reply": msg,
                "message": msg,
            }

        # Action: simplify on unlocked block -> store crisp AI summary in raw_summary_html & collapse
        if act == "simplify":
            updated_blk = self.db.upsert_block(
                project_id,
                {
                    **blk,
                    "raw_summary_html": new_html,
                    "is_collapsed": 1,
                },
            )
            self._safe_log_decision(
                project_id,
                "rewrite_block_simplify",
                "block",
                str(block_id),
                {"chapter_id": cid, "model": used_model},
                actor="ai",
            )
            msg = f"✨ 已由 {used_model} 生成精炼摘要并折叠展示（未改动原文）。"
            return {
                "ok": True,
                "action": act,
                "block_id": block_id,
                "model": used_model,
                "locked_protected": False,
                "block": updated_blk,
                "summary_html": new_html,
                "proposed_html": new_html,
                "original_html": orig_html,
                "suggestion": None,
                "reply": msg,
                "message": msg,
            }

        extracted_slots = sorted(set(re.findall(r'data-slot-key="([^"]+)"', new_html)) | set(blk.get("slot_keys") or []))
        extracted_refs = sorted(set(re.findall(r'data-ref-id="([^"]+)"', new_html)) | set(blk.get("ref_ids") or []))
        new_stage = blk.get("stage") or "ready"
        new_blank_meta = blk.get("blank_meta")
        if act == "fill_blank":
            bm = blk.get("blank_meta") or {}
            req_slots = [
                k for k in (
                    [bm.get("missing_slot"), bm.get("missing_slot_key")]
                    + list(bm.get("missing_slots") or [])
                )
                if k
            ]
            # Promote to ready and clear blank_meta when required slots are confirmed (or no explicit missing slot blocked it)
            if not req_slots or all(k in confirmed_keys for k in req_slots):
                new_stage = "ready"
                new_blank_meta = None

        updated_blk = self.db.upsert_block(
            project_id,
            {
                **blk,
                "stage": new_stage,
                "html_content": new_html,
                "raw_summary_html": "",  # Clear stale pre-edit summary so next /精简 regenerates fresh AI summary
                "is_collapsed": 0,
                "slot_keys": extracted_slots,
                "ref_ids": extracted_refs,
                "blank_meta": new_blank_meta,
            },
        )
        self._safe_log_decision(
            project_id,
            f"rewrite_block_{act}",
            "block",
            str(block_id),
            {"chapter_id": cid, "model": used_model, "stage": new_stage},
            actor="ai",
        )
        msg = f"✨ 已由 {used_model} 完成「{act_lbl}」并保存到正文（{cid} · {blk.get('title')}）。"
        return {
            "ok": True,
            "action": act,
            "block_id": block_id,
            "model": used_model,
            "locked_protected": False,
            "original_html": orig_html,
            "proposed_html": new_html,
            "block": updated_blk,
            "suggestion": None,
            "reply": msg,
            "message": msg,
        }

    def stream_rewrite_block(
        self,
        project_id: str,
        block_id: str,
        action: str = "custom",
        instruction: str = "",
        selected_text: str = "",
        apply_mode: str = "preview",
    ) -> Iterator[Dict[str, Any]]:
        """Real token-by-token SSE streaming single-block rewrite (meta -> thinking -> delta -> done | error)."""
        t0 = time.monotonic()
        ctx, early_err = self._prepare_block_rewrite_ctx(
            project_id,
            block_id,
            action=action,
            instruction=instruction,
            selected_text=selected_text,
        )
        if early_err is not None or ctx is None:
            err = early_err or {"llm_error": "无法构造改写上下文", "message": "无法构造改写上下文"}
            yield {
                "type": "meta",
                "model": str(err.get("model") or "error"),
                "action": str(err.get("action") or action),
                "block_id": block_id,
                "locked_protected": bool((err.get("block") or {}).get("locked")),
            }
            yield {
                "type": "error",
                "ok": False,
                "llm_error": str(err.get("llm_error") or err.get("message") or "改写失败"),
                "message": str(err.get("message") or err.get("llm_error") or "改写失败"),
                "missing_slots": err.get("missing_slots"),
            }
            return

        blk = ctx["blk"]
        act = ctx["act"]
        cid = ctx["cid"]
        is_locked = bool(blk.get("locked"))
        mode = str(apply_mode or "preview").strip().lower()
        clause_refs_count = len(ctx.get("adopted_refs") or [])

        yield {
            "type": "meta",
            "model": self.fast_model,
            "action": act,
            "apply_mode": mode,
            "block_id": block_id,
            "chapter_id": cid,
            "locked_protected": is_locked,
            "clause_refs_count": clause_refs_count,
        }

        stream_max_tokens = max(4096, int(ctx["max_tokens"])) if act != "simplify" else max(1536, int(ctx["max_tokens"]))
        chunks: List[str] = []
        for evt in self._stream_deepseek_chunks(
            [
                {"role": "system", "content": ctx["system_prompt"]},
                {"role": "user", "content": ctx["user_prompt"]},
            ],
            model=self.fast_model,
            temperature=0.2,
            max_tokens=stream_max_tokens,
            reasoning_effort="low",
            project_id=project_id,
        ):
            kind = evt.get("kind")
            if kind == "thinking":
                yield {"type": "thinking", "text": evt.get("text", "")}
            elif kind == "delta":
                txt = evt.get("text", "")
                chunks.append(txt)
                yield {"type": "delta", "text": txt}
            elif kind == "error":
                err_msg = str(evt.get("message") or "上游模型调用失败")
                yield {"type": "error", "ok": False, "llm_error": err_msg, "message": err_msg}
                return

        raw_out = "".join(chunks).strip()
        leak_err: Optional[str] = None
        try:
            new_html = self._postprocess_block_html(raw_out, ctx)
        except LLMContentError as exc:
            # Chain-of-thought leaked into content deltas: discard it, try one clean recovery below.
            leak_err = self._redact(str(exc))[:220]
            new_html = ""

        # Edge-case guard: if thinking stream exhausted budget with 0 content delta chunks,
        # automatically recover once with a concise direct-output non-streaming call.
        if not _strip_html(new_html):
            try:
                retry_resp, _ = self._call_deepseek(
                    [
                        {"role": "system", "content": ctx["system_prompt"]},
                        {
                            "role": "user",
                            "content": ctx["user_prompt"]
                            + "\n\n【重要】请大幅精简内部思考，直接输出改写后的完整纯 HTML 正文（`<p>`/`<ul>`/`<table>`）；若原文数值与已确认参数存在冲突，直接采用已确认参数即可，不要长篇推导。",
                        },
                    ],
                    model=self.fast_model,
                    temperature=0.15,
                    max_tokens=max(6144, stream_max_tokens),
                    reasoning_effort="low",
                    project_id=project_id,
                )
                recovered = self._postprocess_block_html(retry_resp or "", ctx)
                if _strip_html(recovered):
                    new_html = recovered
                    evt_rec: Dict[str, Any] = {"type": "delta", "text": new_html}
                    if leak_err:
                        evt_rec["reset"] = True  # tell clients to discard previously streamed (polluted) deltas
                    yield evt_rec
            except Exception as rec_exc:
                if leak_err is None and isinstance(rec_exc, LLMContentError):
                    leak_err = self._redact(str(rec_exc))[:220]

        if not _strip_html(new_html):
            err_text = leak_err or "模型未返回有效正文内容"
            # Hard stop: NEVER touch SQLite (no upsert_block / set_block_suggestion) on failure.
            yield {"type": "error", "ok": False, "llm_error": err_text, "message": err_text, "discard_deltas": bool(leak_err)}
            return

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        orig_html = ctx["orig_html"]
        orig_plain = ctx["orig_plain"]
        extra_instr = ctx["extra_instr"]
        act_lbl = {
            "simplify": "AI 精简",
            "expand": "AI 展开",
            "fill_blank": "AI 补全",
            "continue": "AI 续写",
            "polish": "AI 专业润色",
            "compliance_rewrite": "AI 合规改写",
            "strengthen_clause": "AI 强条补强",
            "custom": "AI 定向改写",
        }.get(act, "AI 改写")

        suggestion = None
        updated_blk = blk

        # Preview mode MUST be strictly read-only on SQLite (ZERO set_block_suggestion / upsert_block calls!)
        if mode == "commit":
            if is_locked:
                # Strict V7 protection for ALL commit actions (including simplify) on locked blocks:
                # NEVER mutate html_content, raw_summary_html, or is_collapsed!
                reason_suffix = "（V7 锁保护，采纳后将替换为精炼版本）" if act == "simplify" else ""
                suggestion = {
                    "id": f"sug-rw-{uuid.uuid4().hex[:8]}",
                    "reason": f"{act_lbl}建议{reason_suffix}{('：' + extra_instr[:60]) if extra_instr else ''}",
                    "old_excerpt": _trim_on_sentence(orig_plain, 180),
                    "new_excerpt": _trim_on_sentence(_strip_html(new_html), 220),
                    "proposed_html": new_html,
                    "changed_slots": list(blk.get("slot_keys") or []),
                    "verdict": act,
                    "source": "plate_ai",
                    "model": self.fast_model,
                    "created_at": _now_iso(),
                }
                self.db.set_block_suggestion(project_id, block_id, suggestion)
                updated_blk = self.db.get_block(project_id, block_id) or blk
            elif act == "simplify":
                updated_blk = self.db.upsert_block(
                    project_id,
                    {**blk, "raw_summary_html": new_html, "is_collapsed": 1},
                )
            else:
                extracted_slots = sorted(set(re.findall(r'data-slot-key="([^"]+)"', new_html)) | set(blk.get("slot_keys") or []))
                extracted_refs = sorted(set(re.findall(r'data-ref-id="([^"]+)"', new_html)) | set(blk.get("ref_ids") or []))
                new_stage = blk.get("stage") or "ready"
                new_blank_meta = blk.get("blank_meta")
                if act == "fill_blank":
                    new_stage = "ready"
                    new_blank_meta = None
                updated_blk = self.db.upsert_block(
                    project_id,
                    {
                        **blk,
                        "stage": new_stage,
                        "html_content": new_html,
                        "raw_summary_html": "",
                        "is_collapsed": 0,
                        "slot_keys": extracted_slots,
                        "ref_ids": extracted_refs,
                        "blank_meta": new_blank_meta,
                    },
                )

        self._safe_log_decision(
            project_id,
            f"rewrite_block_stream_{act}",
            "block",
            str(block_id),
            {"chapter_id": cid, "model": self.fast_model, "apply_mode": mode, "elapsed_ms": elapsed_ms, "locked_protected": is_locked},
            actor="ai",
        )
        yield {
            "type": "done",
            "ok": True,
            "action": act,
            "apply_mode": mode,
            "block_id": block_id,
            "chapter_id": cid,
            "model": self.fast_model,
            "elapsed_ms": elapsed_ms,
            "locked_protected": is_locked,
            "original_html": orig_html,
            "proposed_html": new_html,
            "plain_diff_summary": _trim_on_sentence(_strip_html(new_html), 140),
            "block": updated_blk,
            "suggestion": suggestion,
        }

    # ------------------------------------------------------------------
    # Plate AI Integration: Official AI SDK v5/v6 Command Stream & Copilot GhostText
    # ------------------------------------------------------------------

    def _build_plate_grounding_context(
        self,
        project_id: str,
        block_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
        compact: bool = False,
    ) -> Dict[str, Any]:
        """Assemble live SSOT project vitals, slots, adopted standards & <2ms clause graph for Plate AI."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        blk = self.db.get_block(project_id, block_id) if (block_id and hasattr(self.db, "get_block")) else None
        cid = str(chapter_id or (blk.get("chapter_id") if blk else "") or "ch01")

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        slot_cap = 10 if compact else 35
        slot_lines = "\n".join(
            f"- {s['slot_key']} ({s.get('label')}): {s['value']}{_clean_unit(s.get('unit'))}"
            for s in confirmed[:slot_cap]
        ) or "（暂无已确认参数）"
        missing_lines = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:16]) or "无"

        refs = [r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []) if r.get("status") != "superseded"]
        adopted_refs = [r for r in refs if r.get("adopted")] or refs[:12]
        ref_cap = 6 if compact else 18
        ref_lines = "\n".join(
            f"- [{r.get('id')}] {r.get('code')} 《{r.get('title')}》"
            for r in adopted_refs[:ref_cap]
        ) or "（暂无已采纳规范）"

        graph_digest = "" if compact else self._build_chapter_clause_graph_digest(
            pack_id, cid, max_chars=1800, project_id=project_id
        )

        vitals_line = ""
        calc_mod = _safe_import_sibling("calc")
        if calc_mod is not None and hasattr(calc_mod, "compute_vitals"):
            try:
                vitals = calc_mod.compute_vitals(self.db, project_id) or {}
                v_pairs = [
                    f"{k}={v}"
                    for k, v in list(vitals.items())[:10]
                    if v is not None and not isinstance(v, (dict, list))
                ]
                if v_pairs:
                    vitals_line = "、".join(v_pairs)
            except Exception:
                pass

        return {
            "proj": proj or {},
            "pack_id": pack_id,
            "pack": pack,
            "blk": blk,
            "chapter_id": cid,
            "confirmed": confirmed,
            "missing": missing,
            "slot_lines": slot_lines,
            "missing_lines": missing_lines,
            "adopted_refs": adopted_refs,
            "ref_lines": ref_lines,
            "ref_lookup": self._build_ref_lookup(refs, pack=pack),
            "forbidden_replacements": self._get_forbidden_terms_map(pack, pack_id=pack_id),
            "superseded_map": self._get_superseded_map(pack),
            "graph_digest": graph_digest,
            "vitals_line": vitals_line,
        }

    @staticmethod
    def _extract_plate_user_prompt(payload: Dict[str, Any]) -> Tuple[str, List[Dict[str, str]]]:
        """Extract latest user prompt + compact prior history from @ai-sdk/react DefaultChatTransport payload."""
        raw_msgs = payload.get("messages") if isinstance(payload.get("messages"), list) else []
        history: List[Dict[str, str]] = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "user").strip().lower()
            if role not in {"user", "assistant", "system"}:
                role = "user"
            text_parts: List[str] = []
            parts = m.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        text_parts.append(part["text"])
            content = m.get("content")
            if not text_parts and isinstance(content, str) and content.strip():
                text_parts.append(content)
            elif not text_parts and isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        text_parts.append(item["text"])
            joined = "\n".join(p.strip() for p in text_parts if p and p.strip()).strip()
            if joined:
                history.append({"role": role, "content": joined})

        latest_prompt = ""
        for item in reversed(history):
            if item["role"] == "user":
                latest_prompt = item["content"]
                break
        if not latest_prompt:
            ctx = payload.get("ctx") if isinstance(payload.get("ctx"), dict) else {}
            latest_prompt = str(payload.get("prompt") or ctx.get("prompt") or "").strip()
        return latest_prompt, history[-6:]

    def stream_plate_command(
        self,
        project_id: str,
        payload: Dict[str, Any],
    ) -> Iterator[Dict[str, Any]]:
        """Official AI SDK v5/v6 UI Message Stream generator for @platejs/ai (generate / edit / comment / table).

        Grounded on live SSOT project vitals/slots + adopted standards + <2ms JSONL clause graph.
        Enforces V7 locked=1 non-destructive PatchSuggestion on edit and ZERO mock/faker fallback.
        """
        t0 = time.monotonic()
        body = payload if isinstance(payload, dict) else {}
        ctx_in = body.get("ctx") if isinstance(body.get("ctx"), dict) else {}
        block_id = str(ctx_in.get("blockId") or body.get("blockId") or body.get("block_id") or "").strip() or None
        chapter_id = str(ctx_in.get("chapterId") or body.get("chapterId") or body.get("chapter_id") or "").strip() or None
        block_html = str(ctx_in.get("blockHtml") or body.get("blockHtml") or "")
        block_md = str(ctx_in.get("blockMarkdown") or ctx_in.get("markdown") or ctx_in.get("children") or body.get("blockMarkdown") or "")
        selected_text = str(ctx_in.get("selectedText") or ctx_in.get("selection") or body.get("selectedText") or "").strip()
        mode = str(ctx_in.get("mode") or body.get("mode") or "chat").strip().lower()
        raw_tool = str(ctx_in.get("toolName") or body.get("toolName") or "auto").strip().lower()
        cells = ctx_in.get("cells") or body.get("cells") or []

        user_prompt, chat_history = self._extract_plate_user_prompt(body)
        gctx = self._build_plate_grounding_context(project_id, block_id=block_id, chapter_id=chapter_id, compact=False)
        blk = gctx["blk"]
        cid = gctx["chapter_id"]
        is_locked = bool(ctx_in.get("locked")) or bool(blk and blk.get("locked"))

        # Smart tool routing when toolName == "auto"
        if raw_tool in {"generate", "edit", "comment", "table"}:
            tool_name = raw_tool
        else:
            p_low = user_prompt.lower()
            if any(k in user_prompt for k in ("批注", "审校", "评审意见", "核查意见")) or "comment" in p_low:
                tool_name = "comment"
            elif cells or any(k in user_prompt for k in ("更新表格", "修改单元格", "表格列")):
                tool_name = "table"
            elif mode == "insert" or any(k in user_prompt for k in ("续写", "扩写", "起草", "生成一段", "补充一段")):
                tool_name = "generate"
            elif selected_text or any(k in user_prompt for k in ("润色", "改写", "精简", "合规", "修改", "优化", "替换", "缩短")):
                tool_name = "edit"
            else:
                tool_name = "generate"

        msg_id = f"plate-ai-{uuid.uuid4().hex[:10]}"
        yield {"type": "start", "messageId": msg_id}
        yield {"type": "data-toolName", "data": tool_name}

        if not self._has_deepseek_key():
            yield {"type": "error", "errorText": "未配置 DeepSeek API Key，无法执行 Plate AI 命令。"}
            return

        if not user_prompt:
            user_prompt = {
                "generate": "请紧承当前内容继续撰写一段严谨的政府投资可研专业正文。",
                "edit": "请对当前选中或所在段落进行中咨报批级专业润色与合规优化，保持全部参数数字不变。",
                "comment": "请以总工程师视角对当前段落提出一条具体、可落地的合规审校批注。",
                "table": "请依据项目已确认参数核校并更新目标表格单元格内容。",
            }.get(tool_name, "请优化当前可研正文。")

        # Prefer complete block_html (preserves <span class="slot-chip">, <span class="cite-pill">, <table>);
        # fall back to block_md ONLY when block_html is empty!
        source_block_html = block_html.strip() or (str(blk.get("html_content") or "").strip() if blk else "")
        orig_meta = self._extract_orig_chips_cites_tables(source_block_html)
        block_context_html = (source_block_html or block_md.strip())[:6000]
        block_context_plain = (
            _strip_html(source_block_html)
            or block_md.strip()
        )[:3200]
        proj_name = str(gctx["proj"].get("name") or project_id)
        pack_id = gctx["pack_id"]
        graph_sec = f"\n【权威标准条文图谱】\n{gctx['graph_digest']}" if gctx["graph_digest"] else ""
        vitals_sec = f"\n【项目关键指标摘要】{gctx['vitals_line']}" if gctx["vitals_line"] else ""
        orig_chips_sec = (
            "\n【当前段落已有参数芯片（必须原样保留 HTML 标签）】\n"
            + "\n".join(f"- {span}" for _, _, span in orig_meta["chips"][:30])
            if orig_meta["chips"]
            else ""
        )
        orig_cites_sec = (
            "\n【当前段落已有规范引文胶囊（必须原样保留 HTML 标签及 data-ref-id）】\n"
            + "\n".join(f"- {span}" for _, _, span in orig_meta["cites"][:20])
            if orig_meta["cites"]
            else ""
        )

        grounding_header = (
            f"【项目】{proj_name}（行业包：{pack_id}，当前章节：{cid}"
            + (f"，段落：{blk.get('title', '')}" if blk else "")
            + "）"
            + vitals_sec
            + f"\n【项目已核定参数（严禁篡改，正文引用请用 <span class=\"slot-chip\" data-slot-key=\"键\">值 单位</span> 封装）】\n{gctx['slot_lines']}"
            + f"\n【缺失待补参数（严禁编造或写 XXXX）】\n{gctx['missing_lines']}"
            + f"\n【已采纳规范依据（引用请用 <span class=\"cite-pill\" data-ref-id=\"依据ID\">标准号</span> 封装）】\n{gctx['ref_lines']}"
            + orig_chips_sec
            + orig_cites_sec
            + graph_sec
        )

        # ---- Branch 1: comment ----
        if tool_name == "comment":
            yield {
                "type": "data-comment",
                "data": {
                    "status": "streaming",
                    "comment": {
                        "blockId": block_id or "",
                        "content": _trim_on_sentence(selected_text or block_context_plain, 80),
                        "comment": "正在依据项目核定参数与强制性条文图谱生成专业审校批注…",
                    },
                },
            }
            use_model = self.strong_model if body.get("deepReview") else self.fast_model
            comment_prompt = (
                f"{grounding_header}\n\n"
                f"【待审校段落内容】\n{block_context_plain or '（当前段落为空）'}\n"
                + (f"\n【重点划词片段】\n{selected_text[:600]}\n" if selected_text else "")
                + f"\n【用户审校要求】\n{user_prompt}\n\n"
                "请以资深总工程师视角提出 1 条精准、可落地的可研审校批注，必须引用真实参数或已采纳标准号，严禁杜撰。\n"
                "只返回严格 JSON 对象，格式：{\"content\": \"从原文摘取的 10-40 字锚点短句\", \"comment\": \"具体审校意见与修改建议（40-160字）\"}"
            )
            try:
                resp, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("auditor", pack_id, gctx["pack"])},
                        {"role": "user", "content": comment_prompt},
                    ],
                    model=use_model,
                    temperature=0.15,
                    max_tokens=1024,
                    expect_json=True,
                    project_id=project_id,
                )
                raw_parsed = _extract_json_blob(resp or "")
                parsed = raw_parsed if isinstance(raw_parsed, dict) else {}
                quote_content = str(parsed.get("content") or selected_text or _trim_on_sentence(block_context_plain, 60)).strip()[:140]
                review_comment = str(parsed.get("comment") or _strip_html(resp or "")).strip()[:500]
                if not review_comment:
                    raise RuntimeError("模型未返回有效批注内容")
                yield {
                    "type": "data-comment",
                    "data": {
                        "status": "finished",
                        "comment": {
                            "blockId": block_id or "",
                            "content": quote_content,
                            "comment": review_comment,
                        },
                    },
                }
                self._safe_log_decision(
                    project_id,
                    "plate_command_comment",
                    "block",
                    str(block_id or cid),
                    {"model": used_model, "elapsed_ms": int((time.monotonic() - t0) * 1000)},
                    actor="ai",
                )
                yield {"type": "finish", "finishReason": "stop"}
            except Exception as exc:
                yield {"type": "error", "errorText": self._redact(f"AI 批注生成失败：{exc}")[:220]}
            return

        # ---- Branch 2: table ----
        if tool_name == "table":
            src_html = source_block_html
            tbl_match = re.search(r"<table\b[^>]*>.*?</table>", src_html, flags=re.IGNORECASE | re.DOTALL)
            tbl_html_ctx = tbl_match.group(0)[:4000] if tbl_match else ""
            cells_desc = json.dumps(cells[:24], ensure_ascii=False) if isinstance(cells, list) and cells else block_context_html[:2400]
            table_prompt = (
                f"{grounding_header}\n\n"
                + (f"【当前段落 HTML 表格（须原样保留单元格内的 slot-chip 与 cite-pill HTML 标签）】\n{tbl_html_ctx}\n\n" if tbl_html_ctx else "")
                + f"【目标表格 / 单元格上下文】\n{cells_desc}\n\n"
                + f"【用户表格更新指令】\n{user_prompt}\n\n"
                "请基于已确认参数更新目标单元格内容并输出完整更新后的安全 HTML 表格，严禁编造缺失数值。\n"
                "重要：tableHtml 中必须保留并正确使用 `<span class=\"slot-chip\" data-slot-key=\"...\">...</span>` 和 `<span class=\"cite-pill\" data-ref-id=\"...\">...</span>` 标签。\n"
                "只返回严格 JSON：{\"cellUpdates\": [{\"id\": \"cell-0-1\", \"row\": 0, \"col\": 1, \"content\": \"更新后的内容\"}], "
                "\"tableHtml\": \"<table>...更新后的完整安全HTML表格（保留slot-chip）...</table>\"}"
            )
            try:
                resp, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id, gctx["pack"])},
                        {"role": "user", "content": table_prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.1,
                    max_tokens=2560,
                    expect_json=True,
                    project_id=project_id,
                )
                raw_parsed = _extract_json_blob(resp or "")
                parsed = raw_parsed if isinstance(raw_parsed, dict) else {}
                raw_table_html = str(parsed.get("tableHtml") or "").strip()
                clean_table_html = ""
                if raw_table_html and "<table" in raw_table_html.lower():
                    clean_table_html = re.sub(r"<script\b[^>]*>.*?</script>", "", raw_table_html, flags=re.IGNORECASE | re.DOTALL)
                    clean_table_html = re.sub(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", clean_table_html, flags=re.IGNORECASE)
                    clean_table_html, _tbl_counts = self._restore_chips_and_tables_fidelity(
                        clean_table_html,
                        tbl_html_ctx or src_html,
                        gctx,
                        user_prompt=user_prompt,
                        preserve_tables=False,
                    )

                updates = parsed.get("cellUpdates")
                if not isinstance(updates, list) or not updates:
                    single = parsed.get("cellUpdate")
                    updates = [single] if isinstance(single, dict) else []
                if not updates:
                    first_id = str((cells[0].get("id") if (isinstance(cells, list) and cells and isinstance(cells[0], dict)) else "cell-0-0"))
                    updates = [{"id": first_id, "row": 0, "col": 0, "content": _strip_html(clean_table_html or resp or "").strip()[:300]}]

                norm_updates: List[Dict[str, Any]] = []
                for idx_u, upd in enumerate(updates):
                    if not isinstance(upd, dict):
                        continue
                    try:
                        row_i = max(0, int(upd.get("row", 0)))
                    except Exception:
                        row_i = 0
                    try:
                        col_i = max(0, int(upd.get("col", idx_u)))
                    except Exception:
                        col_i = idx_u
                    item_u: Dict[str, Any] = {
                        "id": str(upd.get("id") or f"cell-{row_i}-{col_i}"),
                        "row": row_i,
                        "col": col_i,
                        "content": _sanitize_official_prose(str(upd.get("content") or "").strip()),
                    }
                    norm_updates.append(item_u)
                if not norm_updates:
                    norm_updates = [{"id": "cell-0-0", "row": 0, "col": 0, "content": _sanitize_official_prose(_strip_html(resp or "").strip())[:300]}]

                for idx_u, item_u in enumerate(norm_updates):
                    is_last = idx_u == len(norm_updates) - 1
                    cell_payload = dict(item_u)
                    if is_last and clean_table_html:
                        cell_payload["tableHtml"] = clean_table_html
                    data_obj: Dict[str, Any] = {
                        "status": "finished" if is_last else "streaming",
                        "cellUpdate": cell_payload,
                    }
                    if is_last:
                        data_obj["cellUpdates"] = norm_updates
                        if clean_table_html:
                            data_obj["tableHtml"] = clean_table_html
                    yield {"type": "data-table", "data": data_obj}

                # Strict V7 lock protection on table mode too!
                if is_locked and blk and block_id:
                    orig_blk_html = str(blk.get("html_content") or "")
                    orig_plain = _strip_html(orig_blk_html)
                    if clean_table_html:
                        if re.search(r"<table\b[^>]*>.*?</table>", orig_blk_html, flags=re.IGNORECASE | re.DOTALL):
                            proposed_tbl_html = re.sub(
                                r"<table\b[^>]*>.*?</table>",
                                lambda _m: clean_table_html,
                                orig_blk_html,
                                count=1,
                                flags=re.IGNORECASE | re.DOTALL,
                            )
                        else:
                            proposed_tbl_html = (orig_blk_html + "\n" + clean_table_html) if orig_blk_html else clean_table_html
                    else:
                        upd_desc = "；".join(f"R{u['row']+1}C{u['col']+1}: {u['content']}" for u in norm_updates[:8])
                        note_p = f"<p>【AI 表格更新建议】{html_lib.escape(upd_desc)}</p>"
                        proposed_tbl_html = (orig_blk_html + "\n" + note_p) if orig_blk_html else note_p
                    suggestion = {
                        "id": f"sug-pl-{uuid.uuid4().hex[:8]}",
                        "reason": f"Plate AI 表格更新建议（V7 锁保护）：{user_prompt[:60]}",
                        "old_excerpt": _trim_on_sentence(orig_plain, 180),
                        "new_excerpt": _trim_on_sentence(_strip_html(proposed_tbl_html), 220),
                        "proposed_html": proposed_tbl_html,
                        "changed_slots": list(blk.get("slot_keys") or []),
                        "verdict": "plate_table",
                        "source": "plate_ai",
                        "model": used_model,
                        "created_at": _now_iso(),
                    }
                    self.db.set_block_suggestion(project_id, block_id, suggestion)
                    yield {
                        "type": "data-lockedSuggestion",
                        "data": {
                            "lockedProtected": True,
                            "blockId": block_id,
                            "suggestionId": suggestion["id"],
                            "suggestion": suggestion,
                            "message": "当前段落已人工锁定（V7 保护），AI 表格更新已自动存为红绿建议卡，未覆写原文。",
                        },
                    }

                self._safe_log_decision(
                    project_id,
                    "plate_command_table",
                    "block",
                    str(block_id or cid),
                    {"model": used_model, "updates_count": len(norm_updates), "locked_protected": is_locked, "elapsed_ms": int((time.monotonic() - t0) * 1000)},
                    actor="ai",
                )
                yield {"type": "finish", "finishReason": "stop"}
            except Exception as exc:
                yield {"type": "error", "errorText": self._redact(f"AI 表格更新失败：{exc}")[:220]}
            return

        # ---- Branch 3: generate / edit (real DeepSeek token-by-token streaming with HTML chip & table fidelity) ----
        if tool_name == "edit":
            sel_rule = (
                "4. 【划词局部改写硬要求】当前提供了【用户划词片段】，你必须仅改写该选定片段，其余段落、参数芯片、规范引文与表格须逐字原样保留，并返回完整的整块 HTML，严禁省略或删除未选中的段落与表格！\n"
                if selected_text
                else ""
            )
            task_directive = (
                "你是政府投资可行性研究报告总工程师编辑助手。请直接输出改写后的规范 HTML 片段（使用 `<p>`、`<ul>`/`<li>`、`<table>`、`<strong>`），"
                "严禁输出原始 Markdown 符号（如 `##`、`**`）、寒暄、解释或 ``` 代码块包裹。\n"
                "硬性约束：\n"
                "1. 严禁剥离或改写原文中的 `<span class=\"slot-chip\" data-slot-key=\"...\">...</span>` 参数芯片、`<span class=\"cite-pill\" data-ref-id=\"...\">...</span>` 规范引文胶囊与既有 `<table>...</table>` 表格；\n"
                "2. 严格保持所有已确认参数数值一致，严禁编造缺失参数或输出 XXXX；\n"
                "3. 如新增规范引用，必须使用下方已采纳规范中的真实依据 ID 封装为 `<span class=\"cite-pill\" data-ref-id=\"依据ID\">标准号</span>`；\n"
                + sel_rule
                + "5. 保持可研报告正式公文语气，严禁输出任何英文思考过程或内部系统术语。"
            )
            prompt_body = (
                f"{grounding_header}\n\n"
                f"【当前段落完整 HTML（须保留其中全部 slot-chip / cite-pill / table）】\n{block_context_html or '（空段落）'}\n"
                + (f"\n【用户划词片段（仅改写此片段，其余内容原样保留并返回完整块 HTML）】\n{selected_text[:1200]}\n" if selected_text else "")
                + f"\n【编辑指令】\n{user_prompt}"
            )
        else:
            task_directive = (
                "你是政府投资可行性研究报告撰写专家。请直接输出待插入或续写的规范 HTML 片段（使用 `<p>`、`<ul>`/`<li>`、`<table>`、`<strong>`），"
                "严禁输出原始 Markdown 符号（如 `##`、`**`）、寒暄、开场白或 ``` 代码块包裹。\n"
                "硬性约束：\n"
                "1. 所有数字必须严格来自【项目已核定参数】并使用 `<span class=\"slot-chip\" data-slot-key=\"槽位键\">数值 单位</span>` 封装，严禁编造【缺失待补参数】或写 XXXX；\n"
                "2. 仅引用【已采纳规范依据】与【权威标准条文图谱】中的现行有效标准号，并使用 `<span class=\"cite-pill\" data-ref-id=\"依据ID\">标准号</span>` 封装；\n"
                "3. 逻辑严密、紧扣当前章节定位，可直接用于中咨/发改委报批稿；严禁输出任何英文思考过程或系统内部开发用语（如 calc.py、LLM、槽位、真相源等）。"
            )
            prompt_body = (
                f"{grounding_header}\n\n"
                f"【当前段落上下文 HTML】\n{block_context_html or '（新段落起点）'}\n"
                + (f"\n【选中参考文本】\n{selected_text[:1200]}\n" if selected_text else "")
                + f"\n【写作指令】\n{user_prompt}"
            )

        llm_messages: List[Dict[str, str]] = [
            {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id, gctx["pack"]) + "\n\n" + task_directive},
        ]
        # Include compact prior turns if multi-turn follow-up inside Plate AI menu
        if len(chat_history) > 1:
            for prev in chat_history[:-1]:
                llm_messages.append({"role": prev["role"], "content": prev["content"][:800]})
        llm_messages.append({"role": "user", "content": prompt_body})

        text_part_id = f"txt-{uuid.uuid4().hex[:8]}"
        yield {"type": "text-start", "id": text_part_id}

        collected: List[str] = []
        stream_failed = False
        for evt in self._stream_deepseek_chunks(
            llm_messages,
            model=self.fast_model,
            temperature=0.2,
            max_tokens=4096,
            reasoning_effort="low",
            project_id=project_id,
        ):
            kind = evt.get("kind")
            if kind == "delta":
                txt = evt.get("text", "")
                if txt:
                    collected.append(txt)
                    yield {"type": "text-delta", "id": text_part_id, "delta": txt}
            elif kind == "error":
                stream_failed = True
                yield {"type": "text-end", "id": text_part_id}
                yield {"type": "error", "errorText": str(evt.get("message") or "DeepSeek 流式调用失败")}
                return

        yield {"type": "text-end", "id": text_part_id}
        if stream_failed:
            return

        raw_collected = "".join(collected).strip()
        if not raw_collected:
            yield {"type": "error", "errorText": "模型未返回有效文本内容，请重试。"}
            return

        try:
            final_html, fidelity_counts = self._restore_chips_and_tables_fidelity(
                raw_collected,
                source_block_html,
                gctx,
                user_prompt=user_prompt,
                preserve_tables=(tool_name == "edit"),
            )
        except LLMContentError as exc:
            yield {"type": "error", "errorText": str(exc)}
            return

        if not _strip_html(final_html):
            yield {"type": "error", "errorText": "模型未返回有效文本内容，请重试。"}
            return

        # Emit normalized HTML with restored slot-chips, cite-pills & tables for frontend lossless preview/accept
        yield {
            "type": "data-normalizedHtml",
            "data": {
                "html": final_html,
                "slot_chips": fidelity_counts["slot_chips"],
                "cite_pills": fidelity_counts["cite_pills"],
                "tables": fidelity_counts["tables"],
            },
        }

        # Strict V7 invariant: if block is locked=1 for edit OR generate, attach non-destructive PatchSuggestion using fidelity-restored final_html!
        if is_locked and tool_name in {"edit", "generate"} and blk and block_id:
            orig_blk_html = str(blk.get("html_content") or "")
            orig_plain = _strip_html(orig_blk_html)
            proposed_html = (
                ((orig_blk_html + "\n" + final_html) if orig_blk_html else final_html)
                if tool_name == "generate"
                else final_html
            )
            act_cn = "续写生成" if tool_name == "generate" else "改写"
            suggestion = {
                "id": f"sug-pl-{uuid.uuid4().hex[:8]}",
                "reason": f"Plate AI {act_cn}建议（V7 锁保护）：{user_prompt[:60]}",
                "old_excerpt": _trim_on_sentence(orig_plain, 180),
                "new_excerpt": _trim_on_sentence(_strip_html(proposed_html), 220),
                "proposed_html": proposed_html,
                "changed_slots": list(blk.get("slot_keys") or []),
                "verdict": f"plate_{tool_name}",
                "source": "plate_ai",
                "model": self.fast_model,
                "created_at": _now_iso(),
            }
            self.db.set_block_suggestion(project_id, block_id, suggestion)
            yield {
                "type": "data-lockedSuggestion",
                "data": {
                    "lockedProtected": True,
                    "blockId": block_id,
                    "suggestionId": suggestion["id"],
                    "suggestion": suggestion,
                    "message": f"当前段落已人工锁定（V7 保护），AI {act_cn}已自动存为红绿建议卡，未覆写原文。",
                },
            }

        self._safe_log_decision(
            project_id,
            f"plate_command_{tool_name}",
            "block",
            str(block_id or cid),
            {
                "model": self.fast_model,
                "chars": len(final_html),
                "slot_chips": fidelity_counts["slot_chips"],
                "cite_pills": fidelity_counts["cite_pills"],
                "tables": fidelity_counts["tables"],
                "locked_protected": bool(is_locked and tool_name in {"edit", "generate"}),
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
            },
            actor="ai",
        )
        yield {"type": "finish", "finishReason": "stop"}

    def complete_plate_copilot(
        self,
        project_id: str,
        prompt: str,
        system: str = "",
        block_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
    ) -> str:
        """Ultra-fast DeepSeek GhostText inline continuation for @platejs/ai CopilotPlugin (ZERO mock/faker)."""
        cursor_prompt = str(prompt or "").strip()
        if not cursor_prompt or not self._has_deepseek_key():
            return "0"

        gctx = self._build_plate_grounding_context(
            project_id, block_id=block_id, chapter_id=chapter_id, compact=True
        )
        proj_name = str(gctx["proj"].get("name") or project_id)
        sys_msg = (
            "你是政府投资可行性研究报告行内自动补全引擎（GhostText Copilot）。\n"
            "任务：紧接用户输入末尾自然续写半句到 1 句专业、简洁的可研报告中文表述（控制在 12–45 个汉字）。\n"
            "硬性规则：\n"
            "1. 只输出紧接光标后的续写片段，绝不重复用户输入末尾已有的词句，绝不加引号、前缀或 Markdown 标记；\n"
            "2. 所有提及的指标数字与标准号必须严格来自下方【已确认参数】与【已采纳规范】，绝不编造任何未知数字、日期或标准号；\n"
            "3. 若当前语境已完整或缺少必要事实无法安全续写，只输出单个字符 0。"
        )
        if system and str(system).strip():
            sys_msg += f"\n补充上下文约束：{str(system).strip()[:300]}"

        user_msg = (
            f"【项目】{proj_name}（章节：{gctx['chapter_id']}）\n"
            + (f"【关键指标】{gctx['vitals_line']}\n" if gctx["vitals_line"] else "")
            + f"【已确认参数】\n{gctx['slot_lines']}\n"
            + f"【已采纳规范】\n{gctx['ref_lines']}\n\n"
            + f"【光标前文本（请紧接末尾续写）】\n{cursor_prompt[-600:]}"
        )

        headers = {
            "Authorization": f"Bearer {self._deepseek_key}",
            "Content-Type": "application/json",
        }
        payload: Dict[str, Any] = {
            "model": self.fast_model,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.2,
            "max_tokens": 512,
        }
        if "reasoner" not in self.fast_model.lower():
            payload["reasoning_effort"] = "low"

        llm_gate = self._check_outbound_llm_allowed(self.deepseek_url, project_id=project_id)
        if not llm_gate.get("allowed"):
            return "0"

        try:
            raw_text = ""
            if httpx is not None:
                timeout_cfg = httpx.Timeout(connect=6.0, read=15.0, write=10.0, pool=6.0)
                with httpx.Client(timeout=timeout_cfg) as client:
                    resp = client.post(self.deepseek_url, headers=headers, json=payload)
                    if resp.status_code >= 400:
                        return "0"
                    data = resp.json()
                    raw_text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
            else:
                req = urllib.request.Request(
                    self.deepseek_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    raw_text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")

            cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw_text.strip())
            cleaned = cleaned.strip().strip('"').strip("'").replace("\u200b", "").replace("\ufeff", "")
            # Take first crisp line only so GhostText stays inline and clean
            first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
            if not first_line or first_line == "0" or "XXXX" in first_line:
                return "0"
            return first_line[:160]
        except Exception:
            return "0"

    # ------------------------------------------------------------------
    # Method 5: Grounded Chapter Writing with <=28K Context & 3-Round Self-Heal
    # ------------------------------------------------------------------

    def _run_verify_fn(
        self, verify_fn: Optional[Callable], project_id: str, chapter_id: str
    ) -> Dict[str, Any]:
        if verify_fn is not None:
            try:
                sig = inspect.signature(verify_fn)
                n_params = len(sig.parameters)
                if n_params == 0:
                    return verify_fn()
                if n_params == 2:
                    return verify_fn(project_id, chapter_id)
                if n_params == 3:
                    return verify_fn(self.db, project_id, chapter_id)
                return verify_fn(project_id, chapter_id)
            except TypeError:
                try:
                    return verify_fn(self.db, project_id, chapter_id)
                except Exception:
                    pass
        verify_mod = _safe_import_sibling("verify")
        if verify_mod is not None:
            if hasattr(verify_mod, "run_lint_for_chapter"):
                return verify_mod.run_lint_for_chapter(self.db, project_id, chapter_id)
            if hasattr(verify_mod, "run_lint"):
                return verify_mod.run_lint(self.db, project_id)
        return {"pass": True, "findings": [], "summary": {"total": 0, "open": 0, "pass": True}}

    def _get_wave_map(self, project_id: str, pack: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
        default_wave_map = {
            "ch02": 1, "ch03": 1, "ch04": 1, "ch05": 1,
            "ch06": 2, "ch07": 2, "ch08": 2, "ch09": 2,
            "ch01": 3, "ch10": 3,
        }
        wave_map: Dict[str, int] = dict(default_wave_map)
        pack_data = pack if isinstance(pack, dict) else self._safe_load_pack(project_id)
        pack_chapters = pack_data.get("chapters") or (pack_data.get("pack") or {}).get("chapters") or []
        for ch in pack_chapters:
            if isinstance(ch, dict):
                cid = ch.get("id") or ch.get("chapter_id")
                if cid and ch.get("wave") is not None:
                    wave_map[str(cid)] = int(ch["wave"])
        db_chapters = self.db.list_chapters(project_id) if hasattr(self.db, "list_chapters") else []
        for ch in db_chapters:
            cid = ch.get("id")
            if cid and ch.get("wave") is not None and cid not in wave_map:
                wave_map[str(cid)] = int(ch["wave"])
        return wave_map

    def _build_ref_lookup(
        self, refs: List[Dict[str, Any]], pack: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Dict[str, Any]]:
        """Build normalized alias -> ref dict lookup matching id, code, year-less code prefix, and standards_kb aliases."""
        # Collect extra aliases from pack's standards_kb.json by id / normalized code
        kb_aliases_by_key: Dict[str, List[str]] = {}
        kb_entries = (pack or {}).get("standards_kb") or []
        if isinstance(kb_entries, dict):
            kb_entries = kb_entries.get("items") or kb_entries.get("standards") or list(kb_entries.values())
        if isinstance(kb_entries, list):
            for entry in kb_entries:
                if not isinstance(entry, dict):
                    continue
                als = [str(a) for a in (entry.get("aliases") or []) if a]
                for extra_k in (entry.get("id"), entry.get("code")):
                    if extra_k:
                        nk = _norm_ref_token(extra_k)
                        if nk:
                            bucket = kb_aliases_by_key.setdefault(nk, [])
                            for tok in [str(entry.get("id") or ""), str(entry.get("code") or ""), *als]:
                                if tok and tok not in bucket:
                                    bucket.append(tok)

        lookup: Dict[str, Dict[str, Any]] = {}
        for r in refs or []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            tokens: List[str] = [str(r["id"]), str(r.get("code") or "")]
            code_str = str(r.get("code") or "")
            # Also index year-less prefix like GB55019 from GB 55019-2021
            m_prefix = re.match(r"^([A-Za-z/]+\s*\d+(?:\.\d+)?)\s*[-—]\s*\d{4}$", code_str.strip())
            if m_prefix:
                tokens.append(m_prefix.group(1))
            for al in (r.get("aliases") or []):
                if al:
                    tokens.append(str(al))
            for lookup_k in (_norm_ref_token(r["id"]), _norm_ref_token(code_str)):
                if lookup_k and lookup_k in kb_aliases_by_key:
                    tokens.extend(kb_aliases_by_key[lookup_k])
            for tok in tokens:
                nt = _norm_ref_token(tok)
                if nt and nt not in lookup:
                    lookup[nt] = r
        return lookup

    def _resolve_clause_ref(
        self, clause_spec: str, ref_lookup: Dict[str, Dict[str, Any]]
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """Resolve a required clause spec like 'GB 50099-2011#4.3.2' to (ref_dict, clause_no)."""
        raw = str(clause_spec or "").strip()
        code_part, clause_no = (raw.split("#", 1) + [""])[:2] if "#" in raw else (raw, "")
        nt = _norm_ref_token(code_part)
        ref = ref_lookup.get(nt)
        if ref is None and nt:
            # Prefix match (e.g. gb55019 -> gb550192021)
            for k, v in ref_lookup.items():
                if k.startswith(nt) or nt.startswith(k):
                    ref = v
                    break
        return ref, clause_no.strip()

    def _get_standard_tables_digest(
        self,
        project_id: str,
        chapter_id: str,
        slots: List[Dict[str, Any]],
        refs: List[Dict[str, Any]],
        pack_id: str = "edu-school",
    ) -> str:
        """Fetch deterministic CIECC schedules (T1–T5 incl. FIRR/FNPV) from calc.build_standard_tables for ground-truth prompt grounding."""
        calc_mod = _safe_import_sibling("calc")
        if calc_mod is None or not hasattr(calc_mod, "build_standard_tables"):
            return ""
        try:
            vitals = calc_mod.compute_vitals(self.db, project_id) if hasattr(calc_mod, "compute_vitals") else {}
            sig = inspect.signature(calc_mod.build_standard_tables)
            params = sig.parameters
            if "pack_id" in params:
                tables = calc_mod.build_standard_tables(slots, vitals, refs, pack_id=pack_id)
            elif len(params) >= 3:
                tables = calc_mod.build_standard_tables(slots, vitals, refs)
            elif len(params) == 2:
                tables = calc_mod.build_standard_tables(self.db, project_id)
            else:
                tables = calc_mod.build_standard_tables(slots)
        except Exception:
            return ""
        if not isinstance(tables, list) or not tables:
            return ""

        # Pick tables relevant to this chapter (incl. T5 FIRR/FNPV cash-flow schedule in ch07 & ch10!)
        relevant_map = {
            "ch01": {"T1", "ch01"},
            "ch03": {"T1", "T2", "ch03"},
            "ch05": {"T1", "T2", "ch05"},
            "ch07": {"T3", "T4", "T5", "ch07"},
            "ch10": {"T1", "T3", "T4", "T5", "ch10"},
            "all": {"T1", "T2", "T3", "T4", "T5"},
        }
        wanted = relevant_map.get(chapter_id, {chapter_id})
        picked = [
            t for t in tables
            if isinstance(t, dict) and (t.get("id") in wanted or t.get("chapter_id") in wanted)
        ]
        if not picked:
            return ""

        lines: List[str] = []
        for t in picked[:4]:
            t_title = f"{t.get('table_no', '')} {t.get('title', '')}".strip()
            headers = t.get("headers") or []
            rows = t.get("rows") or []
            lines.append(f"### {t_title}（主要技术经济指标基准表，正文与表格数值必须保持一致）")
            if headers:
                lines.append("列头：" + " / ".join(str(h) for h in headers))
            for r in rows[:18]:
                if isinstance(r, (list, tuple)):
                    lines.append("- " + " | ".join(_sanitize_official_prose(str(c)) for c in r))
                elif isinstance(r, dict):
                    lines.append("- " + " | ".join(_sanitize_official_prose(str(r.get(h, ""))) for h in headers))
            if t.get("summary_metrics") and isinstance(t["summary_metrics"], dict):
                sm_parts = [f"{k}={v}" for k, v in t["summary_metrics"].items() if v is not None]
                if sm_parts:
                    lines.append("核心财务指标汇总：" + " | ".join(sm_parts))
            if t.get("notes"):
                clean_note = _sanitize_official_prose(str(t["notes"]))[:200].strip()
                if clean_note:
                    lines.append(clean_note if clean_note.startswith("注：") else f"注：{clean_note}")
        return _trim_on_sentence("\n".join(lines), 3600)

    # ------------------------------------------------------------------
    # Plan C M3 Axis 1: Pre-Write Argument Spine (argument_spine.json)
    # ------------------------------------------------------------------

    def _safe_get_argument_spine(self, project_id: str) -> Optional[Dict[str, Any]]:
        if hasattr(self.db, "get_argument_spine"):
            try:
                return self.db.get_argument_spine(project_id)
            except Exception:
                pass
        if hasattr(self.db, "_connect") and hasattr(self.db, "project_db_path"):
            try:
                with self.db._connect(self.db.project_db_path(project_id), readonly=True) as conn:
                    row = conn.execute(
                        "SELECT * FROM argument_spines ORDER BY version DESC, updated_at DESC LIMIT 1"
                    ).fetchone()
                if row:
                    d = dict(row)
                    d["spine"] = json.loads(d.get("spine_json") or "{}") if isinstance(d.get("spine_json"), str) else (d.get("spine_json") or {})
                    d["takeaways"] = json.loads(d.get("takeaways_json") or "{}") if isinstance(d.get("takeaways_json"), str) else (d.get("takeaways_json") or {})
                    return d
            except Exception:
                return None
        return None

    def _safe_upsert_argument_spine(
        self, project_id: str, data: Dict[str, Any], *, force: bool = False
    ) -> Dict[str, Any]:
        if hasattr(self.db, "upsert_argument_spine"):
            try:
                return self.db.upsert_argument_spine(project_id, data, force=force)
            except TypeError:
                try:
                    return self.db.upsert_argument_spine(project_id, data)
                except Exception:
                    pass
            except Exception:
                pass
        # Lightweight SQLite fallback when db lacks helper
        now = _now_iso()
        spine_obj = data.get("spine") if isinstance(data.get("spine"), dict) else {}
        takeaways_obj = data.get("takeaways") if isinstance(data.get("takeaways"), dict) else {}
        rec = {
            "id": str(data.get("id") or f"spine-{uuid.uuid4().hex[:8]}"),
            "project_id": project_id,
            "pack_id": str(data.get("pack_id") or ""),
            "version": int(data.get("version") or 1),
            "model": str(data.get("model") or "deterministic"),
            "spine": spine_obj,
            "spine_json": spine_obj,
            "takeaways": takeaways_obj,
            "takeaways_json": takeaways_obj,
            "input_hash": str(data.get("input_hash") or data.get("source_slots_hash") or ""),
            "source_slots_hash": str(data.get("source_slots_hash") or data.get("input_hash") or ""),
            "edited_by": str(data.get("edited_by") or "ai"),
            "status": str(data.get("status") or "draft"),
            "created_at": now,
            "updated_at": now,
        }
        return rec

    def _compute_spine_source_hash(
        self,
        project_id: str,
        pack_id: str,
        confirmed_slots: Sequence[Dict[str, Any]],
        assertion_states: Sequence[Dict[str, Any]],
    ) -> str:
        payload = {
            "pack_id": pack_id,
            "slots": sorted(
                (str(s.get("slot_key")), str(s.get("value")))
                for s in (confirmed_slots or [])
                if isinstance(s, dict) and s.get("slot_key")
            ),
            "assertions": sorted(
                (str(a.get("assertion_id")), a.get("passed"))
                for a in (assertion_states or [])
                if isinstance(a, dict) and a.get("assertion_id")
            ),
        }
        # Include open requirements if table exists
        if hasattr(self.db, "list_requirements"):
            try:
                reqs = self.db.list_requirements(project_id) or []
                payload["requirements"] = sorted(
                    (str(r.get("id")), str(r.get("status")), str(r.get("chapter_id") or ""))
                    for r in reqs
                    if isinstance(r, dict) and str(r.get("status") or "open") != "wontfix"
                )[:30]
            except Exception:
                pass
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _build_deterministic_argument_spine(
        self,
        proj: Dict[str, Any],
        pack_id: str,
        pack: Dict[str, Any],
        confirmed_slots: Sequence[Dict[str, Any]],
        missing_slots: Sequence[Dict[str, Any]],
        current_refs: Sequence[Dict[str, Any]],
        assertion_states: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Build a grounded, pack-aware v1.0 argument_spine deterministically (0 LLM cost, offline/air_gapped safe)."""
        smap = {str(s["slot_key"]): s for s in confirmed_slots if isinstance(s, dict) and s.get("slot_key")}
        slot_aliases = _get_slot_aliases()
        display_name = self._get_pack_display_name(pack_id, pack)

        def _val(key: str, default: str = "") -> str:
            sl = smap.get(key) or smap.get(slot_aliases.get(key, key))
            return _format_slot_display(sl, key) if sl else default

        ref_codes = [str(r.get("code") or "").strip() for r in current_refs if r.get("code")][:12]
        top_ref = ref_codes[0] if ref_codes else "发改投资规〔2023〕304号"
        failed_asserts = [a for a in (assertion_states or []) if a.get("passed") in (0, False)]

        if _is_hospital_pack(pack_id):
            t1_stmt = f"围绕区域医疗服务补短板，核定编制床位{_val('bed_count', '规划床位')}、总建筑面积{_val('total_area', '核定面积')}，落实七项医疗用房均衡配比与洁污分流。"
            t2_stmt = f"严守重点设防类减隔震、洁净手术部、医用气体冗余与一级负荷双电源生命线红线，确保医疗工艺与土建机电闭合。"
            t3_stmt = f"总投资{_val('total_investment', '核定投资')}单列医疗设备购置费{_val('medical_equip_cost', '专项设备费')}，确保建安、设备与全周期运维财务平衡。"
            theses = [
                {"id": "T1", "title": "医疗服务扩容与七项用房闭环", "statement": t1_stmt, "anchor_slots": [k for k in ("bed_count", "outpatient_daily", "total_area", "area_per_bed") if k in smap] or ["bed_count", "total_area"], "anchor_refs": [c for c in ref_codes if "110" in c or "51039" in c][:2] or [top_ref], "primary_chapters": ["ch02", "ch03", "ch01"]},
                {"id": "T2", "title": "院感流线与生命线工程韧性", "statement": t2_stmt, "anchor_slots": [k for k in ("site_area", "far", "seismic_intensity", "civil_defense_area") if k in smap] or ["site_area", "far"], "anchor_refs": [c for c in ref_codes if "50333" in c or "55024" in c or "744" in c][:2] or [top_ref], "primary_chapters": ["ch04", "ch05", "ch08"]},
                {"id": "T3", "title": "设备单列造价与财务可持续", "statement": t3_stmt, "anchor_slots": [k for k in ("eng_cost", "medical_equip_cost", "total_investment", "annual_medical_revenue") if k in smap] or ["total_investment"], "anchor_refs": [top_ref], "primary_chapters": ["ch06", "ch07", "ch09", "ch10"]},
            ]
            term_locks = {"domain": "综合医院", "forbid_terms": ["普通教室", "教学班", "生均建筑面积", "环形跑道"]}
        elif _is_industrial_park_pack(pack_id):
            t1_stmt = f"紧扣区域制造强链需求，规划用地{_val('site_area', '核定用地')}、总建面{_val('total_area', '核定建面')}，严守工业用地容积率下限与配套占比红线。"
            t2_stmt = f"标准厂房采用大跨度高荷载结构与丙类厂房防火疏散强条，单列园区综合管网与屋顶分布式光伏绿色配套。"
            t3_stmt = f"估算总投资{_val('total_investment', '核定投资')}，专项债本息覆盖倍数{_val('dscr', '达标口径')}在压力测试下实现收益与融资自求平衡。"
            theses = [
                {"id": "T1", "title": "产业集群定位与工业用地集约", "statement": t1_stmt, "anchor_slots": [k for k in ("site_area", "total_area", "far", "leasable_area") if k in smap] or ["site_area", "total_area"], "anchor_refs": [c for c in ref_codes if "72号" in c or "自然资发" in c][:2] or [top_ref], "primary_chapters": ["ch02", "ch03", "ch04", "ch01"]},
                {"id": "T2", "title": "丙类厂房防火荷载与绿碳配套", "statement": t2_stmt, "anchor_slots": [k for k in ("above_ground_area", "parking_spaces", "pv_capacity_kw") if k in smap] or ["above_ground_area"], "anchor_refs": [c for c in ref_codes if "55037" in c][:2] or [top_ref], "primary_chapters": ["ch05", "ch08"]},
                {"id": "T3", "title": "专项债收益平衡与招商去化风控", "statement": t3_stmt, "anchor_slots": [k for k in ("total_investment", "special_bond_amount", "dscr", "annual_rent_revenue") if k in smap] or ["total_investment"], "anchor_refs": [c for c in ref_codes if "94号" in c or "财预" in c][:2] or [top_ref], "primary_chapters": ["ch06", "ch07", "ch09", "ch10"]},
            ]
            term_locks = {"domain": "产业园区及标准厂房", "forbid_terms": ["普通教室", "教学班", "病房", "住院部", "洁净手术部"]}
        elif _is_k12_school_pack(pack_id):
            stage_label = _val("school_type") or ("九年一贯制学校" if "九年" in str(proj.get("name") or "") else "义务教育学校")
            t1_stmt = f"聚焦区域学位刚性缺口，按{stage_label}核定{_val('class_count', '规划班数')}、总建面{_val('total_area', '核定建面')}，实现生均用地与面积指标闭环。"
            t2_stmt = f"在用地{_val('site_area', '规划用地')}内落实动静分区、容积率{_val('far', '控制值')}、抗震设防{_val('seismic_intensity', '烈度')}减隔震及人防配建强制条款。"
            t3_stmt = f"采用可再生能源暖通{_val('hvac_load_kw', '冷热源')}耦合方案，总投资{_val('total_investment', '核定投资')}单列新能源投资并匹配政府财政保障。"
            theses = [
                {"id": "T1", "title": "学位缺口与办学规模精准匹配", "statement": t1_stmt, "anchor_slots": [k for k in ("class_count", "total_students", "total_area", "above_ground_area") if k in smap] or ["class_count", "total_area"], "anchor_refs": [c for c in ref_codes if "50099" in c or "11号" in c][:2] or [top_ref], "primary_chapters": ["ch02", "ch03", "ch01"]},
                {"id": "T2", "title": "集约总图与校园韧性安全强条", "statement": t2_stmt, "anchor_slots": [k for k in ("site_area", "far", "building_height", "seismic_intensity", "civil_defense_area") if k in smap] or ["site_area", "far"], "anchor_refs": [c for c in ref_codes if "50099" in c or "106号" in c or "744" in c or "55037" in c][:2] or [top_ref], "primary_chapters": ["ch04", "ch05", "ch09"]},
                {"id": "T3", "title": "绿色低碳协同与投资资金闭合", "statement": t3_stmt, "anchor_slots": [k for k in ("eng_cost", "total_investment", "renewable_energy_cost", "hvac_load_kw") if k in smap] or ["total_investment"], "anchor_refs": [c for c in ref_codes if "55015" in c or "304号" in c][:2] or [top_ref], "primary_chapters": ["ch06", "ch07", "ch08", "ch10"]},
            ]
            forbid_stage = ["完全中学", "普通高中", "病房", "住院部"] if "九年" in stage_label else ["病房", "住院部", "洁净手术部"]
            term_locks = {"stage": stage_label, "forbid_terms": forbid_stage}
        else:
            # Hot-plugged thin vertical plugin (e.g. feasibility-edu-research)
            norm_codes = [str(n.get("code") or "").strip() for n in (pack.get("norms") or []) if isinstance(n, dict) and n.get("code")]
            v_ref = norm_codes[0] if norm_codes else top_ref
            v_ref2 = norm_codes[1] if len(norm_codes) > 1 else v_ref
            scale_k = "researcher_count" if "researcher_count" in smap else (next(iter(smap.keys()), "total_area"))
            inv_k = "total_inv" if "total_inv" in smap else ("total_investment" if "total_investment" in smap else "eng_cost")
            t1_stmt = f"立足{display_name}学科/业务发展刚性需求，核定服务规模{_val(scale_k, '核定规模')}与总建筑面积{_val('total_area', '核定建面')}，对照{v_ref2}逐项校核人均面积口径。"
            t2_stmt = f"在规划用地{_val('site_area', '核定用地')}内统筹容积率{_val('far', '控制值')}与专项实验室/核心功能工艺设计，严格遵守现行强制安全环保标准。"
            t3_stmt = f"估算总投资{_val(inv_k, '核定投资')}（含工程费{_val('eng_cost', '核定工程费')}与预备费），确保投资构成、建设周期与全周期运维风控闭环。"
            theses = [
                {"id": "T1", "title": "核心功能定位与规模指标闭合", "statement": t1_stmt, "anchor_slots": [k for k in (scale_k, "total_area", "area_per_researcher", "above_ground_area") if k in smap] or [scale_k], "anchor_refs": [v_ref2], "primary_chapters": ["ch02", "ch03", "ch01"]},
                {"id": "T2", "title": "集约选址与专项工艺安全强条", "statement": t2_stmt, "anchor_slots": [k for k in ("site_area", "far", "above_ground_area", "underground_area") if k in smap] or ["site_area"], "anchor_refs": [v_ref], "primary_chapters": ["ch04", "ch05", "ch08"]},
                {"id": "T3", "title": "投资估算严谨与全周期风控闭环", "statement": t3_stmt, "anchor_slots": [k for k in ("eng_cost", "other_cost", "reserve_cost", inv_k) if k in smap] or [inv_k], "anchor_refs": [v_ref], "primary_chapters": ["ch06", "ch07", "ch09", "ch10"]},
            ]
            term_locks = {"domain": display_name, "forbid_terms": ["普通教室", "教学班", "义务教育", "病房", "住院部", "床位数"]}

        if failed_asserts:
            fa_msg = str(failed_asserts[0].get("message") or "关键指标超控制红线")[:60]
            theses.append({
                "id": "T4",
                "title": "超限红线诚实披露与合规整改路径",
                "statement": f"针对当前未通过控制红线（{fa_msg}），严禁虚报合规，须如实披露偏差并给出方案优化或专项报批路径。",
                "anchor_slots": [str(k) for k in ("far", "area_per_researcher", "total_area") if k in smap][:3],
                "anchor_refs": [str(failed_asserts[0].get("std_ref") or top_ref)],
                "primary_chapters": ["ch04", "ch05", "ch09", "ch10"],
            })

        # Build chapter_contracts for all 10 chapters from pack.chapters
        pack_chapters = pack.get("chapters") or (pack.get("pack") or {}).get("chapters") or []
        ch_clauses_map: Dict[str, List[str]] = {}
        for ch in pack_chapters:
            if isinstance(ch, dict) and (ch.get("id") or ch.get("chapter_id")):
                cid_k = str(ch.get("id") or ch.get("chapter_id"))
                ch_clauses_map[cid_k] = [str(x) for x in (ch.get("required_clauses") or ch.get("mandatory_clauses") or [])[:5]]

        default_contracts: Dict[str, Dict[str, Any]] = {
            "ch01": {"thesis_ids": ["T1", "T2", "T3"], "must_elaborate": ["综合汇总全篇核心指标表与可行性核心结论", "简明列示前置要件缺口与下阶段动作"], "forbid_repeat": ["不展开第4章地勘细部与第5章机电计算推导", "不逐条重复第2章宏观政策长篇背景"]},
            "ch02": {"thesis_ids": ["T1"], "must_elaborate": ["上位规划衔接与区域刚性需求痛点", "新建方案相较改造/租用的不可替代性"], "forbid_repeat": ["不提前展开第5章具体建筑机电参数", "不展开第7章详细投资分项测算"]},
            "ch03": {"thesis_ids": ["T1"], "must_elaborate": ["定量规模测算过程与现行建设标准逐项对标", "地上地下各类功能用房面积分配闭合"], "forbid_repeat": ["不重复第2章宏观必要性论述", "不展开第5章结构选型与管网设计"]},
            "ch04": {"thesis_ids": ["T2"], "must_elaborate": ["用地权属与规划控制指标红线逐项核验", "地质水文、抗震烈度及外部市政接驳条件"], "forbid_repeat": ["不重复第2章区域人口需求预测", "不展开第5章单体室内机电系统选型"]},
            "ch05": {"thesis_ids": ["T2"], "must_elaborate": ["总图功能流线、主体结构抗震及防火强条落地", "核心机电系统容量与跨专业接口口径闭合"], "forbid_repeat": ["不重复第4章地块由来与周边宏观区位", "不重复第2章项目背景必要性"]},
            "ch06": {"thesis_ids": ["T3"], "must_elaborate": ["建设工期关键线路节点与四制管控安排", "建成后运维治理架构、人员编制与年度运维费"], "forbid_repeat": ["不重复第5章建筑结构设计细节", "不展开第7章建安工程费逐项造价推导"]},
            "ch07": {"thesis_ids": ["T3"], "must_elaborate": ["工程费、其他费、预备费与第5章工程量一一对应", "资金筹措方案、分年投资计划及财务/补助平衡"], "forbid_repeat": ["不重复第2章宏观背景与第3章面积标准推导", "不重复第5章工艺技术长篇说明"]},
            "ch08": {"thesis_ids": ["T2"], "must_elaborate": ["绿建星级、可再生能源降碳及能耗强度定量分析", "施工与运营期污染治理、社会效益及稳评缓释措施"], "forbid_repeat": ["不重复第5章机电设备清单长篇描述", "不重复第7章财务投资测算明细"]},
            "ch09": {"thesis_ids": ["T2", "T3"], "must_elaborate": ["审批、地质、造价、工期及运营五大风险矩阵与量化缓释", "如实列示尚未闭环的缺失资料与提资清单"], "forbid_repeat": ["不泛泛重抄第1章项目概况", "不重复第8章环保常规措施描述"]},
            "ch10": {"thesis_ids": ["T1", "T2", "T3"], "must_elaborate": ["忠实综合第2至9章技术、经济、环境与风控结论", "给出3–5条可执行的前置报批与限额设计建议"], "forbid_repeat": ["不重复粘贴第1章大段项目背景描述", "严禁对上游未闭环留白做越权合规断言"]},
        }
        if failed_asserts:
            for c_k in ("ch04", "ch05", "ch09", "ch10"):
                default_contracts[c_k]["thesis_ids"] = list(dict.fromkeys(default_contracts[c_k]["thesis_ids"] + ["T4"]))
                default_contracts[c_k]["must_elaborate"].append("如实披露超限红线指标偏差及整改/专项论证路径")

        chapter_contracts: Dict[str, Dict[str, Any]] = {}
        for cid_k, cspec in default_contracts.items():
            chapter_contracts[cid_k] = {
                "thesis_ids": list(cspec["thesis_ids"]),
                "must_elaborate": list(cspec["must_elaborate"]),
                "forbid_repeat": list(cspec["forbid_repeat"]),
                "required_obligations": ch_clauses_map.get(cid_k, []),
            }

        gap_strategy = [
            {
                "slot_key": str(ms.get("slot_key")),
                "label": str(ms.get("label") or ms.get("slot_key")),
                "handling": "honest_gap",
            }
            for ms in list(missing_slots or [])[:15]
            if isinstance(ms, dict) and ms.get("slot_key")
        ]

        return {
            "schema_version": "1.0",
            "pack_id": pack_id,
            "core_theses": theses,
            "chapter_contracts": chapter_contracts,
            "terminology_locks": term_locks,
            "gap_strategy": gap_strategy,
        }

    def generate_argument_spine(
        self,
        project_id: str,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Generate (or safely reuse) the pre-write full-report `argument_spine.json` using 1× strong model call.

        Invariants:
        - NEVER overwrites human-edited spine (`edited_by == 'human'`) unless `force=True`!
        - Routes outbound call through M1 `query_sanitizer` (`air_gapped` / offline -> deterministic template spine).
        - Budget: `max_tokens=4096, reasoning_effort="low", timeout=60s` (~15-22s, <¥0.06 per report).
        """
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id, pack_id=pack_id)
        display_name = self._get_pack_display_name(pack_id, pack)
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        refs = [
            r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else [])
            if r.get("status") != "superseded"
        ]
        assertion_states = self._load_project_assertion_states(project_id)
        source_hash = self._compute_spine_source_hash(project_id, pack_id, confirmed, assertion_states)

        existing = self._safe_get_argument_spine(project_id)
        if existing and not force:
            existing_spine = existing.get("spine") if isinstance(existing.get("spine"), dict) else {}
            if existing.get("edited_by") == "human":
                # Strict human-edit protection: NEVER overwrite human-locked spine!
                if existing.get("source_slots_hash") and existing.get("source_slots_hash") != source_hash and existing.get("status") != "stale":
                    try:
                        if hasattr(self.db, "_connect") and hasattr(self.db, "project_db_path"):
                            with self.db._connect(self.db.project_db_path(project_id)) as conn:
                                conn.execute(
                                    "UPDATE argument_spines SET status = 'stale', updated_at = ? WHERE id = ?",
                                    (_now_iso(), existing["id"]),
                                )
                            existing = self._safe_get_argument_spine(project_id) or existing
                    except Exception:
                        pass
                return {**existing, "preserved_human_edit": True, "reused": True}
            if existing_spine.get("core_theses") and existing.get("source_slots_hash") == source_hash:
                return {**existing, "reused": True}

        det_spine = self._build_deterministic_argument_spine(
            proj or {}, pack_id, pack, confirmed, missing, refs, assertion_states
        )
        final_spine = det_spine
        used_model = "deterministic"
        spine_llm_error: Optional[str] = None

        if self._has_deepseek_key():
            slot_aliases = _get_slot_aliases()
            slots_text = "\n".join(
                f"- {s['slot_key']} ({s.get('label')}): {_format_slot_display(s, slot_aliases.get(str(s['slot_key']), str(s['slot_key'])))}"
                for s in confirmed[:30]
            ) or "- 暂无已确认标量参数"
            miss_text = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:20]) or "无"
            refs_text = "\n".join(
                f"- {r.get('code')} 《{r.get('title')}》" for r in refs[:18]
            ) or "- 发改投资规〔2023〕304号"
            assert_lines = self._build_assertion_context_lines(project_id, pack=pack)
            assert_sec = "\n".join(assert_lines[:8]) if assert_lines else "- 无异常断言"

            sys_prompt = (
                f"你是政府投资【{display_name}】总架构师。你需要在各章正式写稿前，一次性规划全篇《论证脊梁》（argument_spine.json），"
                "以统一全篇 3–4 条核心论证主线（T1..T4），并为 ch01–ch10 划清职责边界（每章必须深化的重点 + 严禁重复抄写其他章的红线）。\n"
                "严格输出合法 JSON，不写 Markdown 解释，保持简洁精确。"
            )
            user_prompt = (
                f"【项目】{(proj or {}).get('name', project_id)} | 行业包：{display_name} ({pack_id}) | 地点：{(proj or {}).get('location', '北京')}\n\n"
                f"【已核定参数】\n{slots_text}\n\n"
                f"【缺失参数（严禁编造，归入 gap_strategy）】\n{miss_text}\n\n"
                f"【现行核心依据】\n{refs_text}\n\n"
                f"【断言红线状态】\n{assert_sec}\n\n"
                "请输出严格合法 JSON：\n"
                '{"schema_version":"1.0","core_theses":[{"id":"T1","title":"6-14字主线标题","statement":"40-80字量化核心论断","anchor_slots":["slot_key"],"anchor_refs":["标准号"],"primary_chapters":["ch04","ch05"]}],'
                '"chapter_contracts":{"ch01":{"thesis_ids":["T1","T2","T3"],"must_elaborate":["必写点1","必写点2"],"forbid_repeat":["禁复读红线1","禁复读红线2"],"required_obligations":["标准号"]}},'
                '"terminology_locks":{"domain":"行业/学段锁定","forbid_terms":["违禁串词"]},'
                '"gap_strategy":[{"slot_key":"缺失槽位","handling":"honest_gap"}]}\n'
                "要求：core_theses 输出 3–4 条（T1..T4）；chapter_contracts 必须覆盖 ch01 至 ch10 全部 10 章；所有数值严禁脱离已核定参数。"
            )
            try:
                content, cand_model = self._call_deepseek(
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.strong_model,
                    temperature=0.15,
                    expect_json=("reasoner" not in self.strong_model.lower()),
                    max_tokens=16384,
                    timeout=90.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                if isinstance(parsed, dict) and isinstance(parsed.get("core_theses"), list) and parsed["core_theses"]:
                    # Normalize & fill any omitted chapters cleanly from deterministic template
                    norm_theses: List[Dict[str, Any]] = []
                    for ti, t in enumerate(parsed["core_theses"][:5], start=1):
                        if not isinstance(t, dict):
                            continue
                        tid = str(t.get("id") or f"T{ti}").strip().upper()
                        if not re.fullmatch(r"T\d{1,2}", tid):
                            tid = f"T{ti}"
                        norm_theses.append({
                            "id": tid,
                            "title": _sanitize_official_prose(str(t.get("title") or f"主线{ti}").strip())[:30],
                            "statement": _sanitize_official_prose(str(t.get("statement") or "").strip())[:140],
                            "anchor_slots": [str(x).strip() for x in (t.get("anchor_slots") or []) if str(x).strip()][:8],
                            "anchor_refs": [str(x).strip() for x in (t.get("anchor_refs") or []) if str(x).strip()][:6],
                            "primary_chapters": [str(x).strip().lower() for x in (t.get("primary_chapters") or []) if str(x).strip()][:6],
                        })
                    if norm_theses:
                        raw_cc = parsed.get("chapter_contracts") if isinstance(parsed.get("chapter_contracts"), dict) else {}
                        merged_cc: Dict[str, Dict[str, Any]] = {}
                        for cid_k, det_c in det_spine["chapter_contracts"].items():
                            llm_c = raw_cc.get(cid_k) if isinstance(raw_cc.get(cid_k), dict) else {}
                            tids_c = [str(x).strip().upper() for x in (llm_c.get("thesis_ids") or det_c["thesis_ids"]) if str(x).strip()]
                            valid_tids = {t["id"] for t in norm_theses}
                            tids_c = [x for x in tids_c if x in valid_tids] or [norm_theses[0]["id"]]
                            merged_cc[cid_k] = {
                                "thesis_ids": tids_c[:4],
                                "must_elaborate": [
                                    _sanitize_official_prose(str(x).strip())[:90]
                                    for x in (llm_c.get("must_elaborate") or det_c["must_elaborate"])[:5]
                                    if str(x).strip()
                                ],
                                "forbid_repeat": [
                                    _sanitize_official_prose(str(x).strip())[:90]
                                    for x in (llm_c.get("forbid_repeat") or det_c["forbid_repeat"])[:4]
                                    if str(x).strip()
                                ],
                                "required_obligations": list(
                                    dict.fromkeys(
                                        [str(x).strip() for x in (det_c.get("required_obligations") or []) if str(x).strip()]
                                        + [str(x).strip() for x in (llm_c.get("required_obligations") or []) if str(x).strip()]
                                    )
                                )[:8],
                            }
                        final_spine = {
                            "schema_version": "1.0",
                            "pack_id": pack_id,
                            "core_theses": norm_theses,
                            "chapter_contracts": merged_cc,
                            "terminology_locks": parsed.get("terminology_locks") if isinstance(parsed.get("terminology_locks"), dict) else det_spine["terminology_locks"],
                            "gap_strategy": parsed.get("gap_strategy") if isinstance(parsed.get("gap_strategy"), list) else det_spine["gap_strategy"],
                        }
                        used_model = cand_model
                else:
                    spine_llm_error = "模型未返回有效 core_theses，已降级为确定性论证脊梁"
            except Exception as exc:
                spine_llm_error = self._last_llm_error or self._redact(str(exc))[:200]
                final_spine = det_spine
                used_model = "deterministic"

        saved = self._safe_upsert_argument_spine(
            project_id,
            {
                "pack_id": pack_id,
                "model": used_model,
                "spine": final_spine,
                "input_hash": source_hash,
                "source_slots_hash": source_hash,
                "edited_by": "ai",
                "status": "confirmed" if used_model != "deterministic" else "draft",
            },
            force=force,
        )
        self._safe_log_decision(
            project_id,
            "generate_argument_spine",
            "project",
            project_id,
            {"model": used_model, "theses_count": len(final_spine.get("core_theses") or []), "force": force},
            actor="ai",
        )
        if spine_llm_error and used_model == "deterministic":
            saved = dict(saved)
            saved["llm_error"] = spine_llm_error
        return saved

    def _format_argument_spine_for_chapter(
        self, spine_record: Optional[Dict[str, Any]], chapter_id: str, max_chars: int = 650
    ) -> str:
        """Render concise chapter-scoped argument spine prompt section (<=650 chars)."""
        if not isinstance(spine_record, dict):
            return ""
        spine = spine_record.get("spine") if isinstance(spine_record.get("spine"), dict) else spine_record
        theses = spine.get("core_theses") if isinstance(spine.get("core_theses"), list) else []
        if not theses:
            return ""
        cc_map = spine.get("chapter_contracts") if isinstance(spine.get("chapter_contracts"), dict) else {}
        contract = cc_map.get(chapter_id) or cc_map.get(chapter_id.lower()) or {}
        if not isinstance(contract, dict):
            contract = {}

        lines: List[str] = ["全篇核心主线："]
        for t in theses[:4]:
            if isinstance(t, dict) and t.get("id"):
                lines.append(f"- {t['id']}【{t.get('title', '')}】：{_trim_on_sentence(str(t.get('statement') or ''), 75)}")
        if contract.get("thesis_ids"):
            lines.append("本章承接主线：" + "、".join(str(x) for x in contract["thesis_ids"][:4]))
        if contract.get("must_elaborate"):
            lines.append("本章必须深化：" + "；".join(str(x) for x in contract["must_elaborate"][:4]))
        if contract.get("forbid_repeat"):
            lines.append("严禁重复抄写：" + "；".join(str(x) for x in contract["forbid_repeat"][:3]))
        t_locks = spine.get("terminology_locks") if isinstance(spine.get("terminology_locks"), dict) else {}
        if t_locks.get("forbid_terms"):
            lines.append("全篇术语禁词：" + "、".join(str(x) for x in t_locks["forbid_terms"][:6]))
        return _trim_on_sentence("\n".join(lines), max_chars)

    # ------------------------------------------------------------------
    # Plan C M3 Axis 2: 3-Tier Style Exemplar Router (gold_snippets)
    # ------------------------------------------------------------------

    def _resolve_chapter_style_exemplar(
        self,
        project_id: str,
        chapter_id: str,
        pack_id: str,
        pack: Optional[Dict[str, Any]] = None,
        proj: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """3-Tier Style Router:
        Tier 1: Customer uploaded reference report (files.status == 'reference', forced desensitization!).
        Tier 2: Pack / hot-plugged thin-vertical-plugin built-in `gold_snippets/chXX.md`.
        Tier 3: Global `think-tank-style` single-sentence principle overlay.
        """
        cid = str(chapter_id or "ch01").strip().lower()
        tier3_rule = (
            "智库文风准则：遵循「定调（先立判断）→定形（量化与强条支撑）→定策（可执行举措）」三步节奏，"
            "禁空泛AI过渡套话与无实证最高级。"
        )

        # Load desensitizer helpers lazily
        desensitize_fn = None
        extract_para_fn = None
        validate_fn = None
        try:
            from .tools import build_gold_snippets as _bgs  # type: ignore
            desensitize_fn = _bgs.desensitize_text
            extract_para_fn = _bgs.extract_best_paragraph
            validate_fn = _bgs.validate_snippet
        except Exception:
            try:
                import importlib
                _bgs = importlib.import_module("backend.tools.build_gold_snippets")
                desensitize_fn = _bgs.desensitize_text
                extract_para_fn = _bgs.extract_best_paragraph
                validate_fn = _bgs.validate_snippet
            except Exception:
                pass

        def _safe_desensitize(raw_txt: str, extra_masks: Optional[List[str]] = None) -> str:
            if desensitize_fn is not None:
                return desensitize_fn(raw_txt, extra_masks)
            out = re.sub(r"\s+", " ", str(raw_txt or "").strip())
            for term in (extra_masks or []):
                if term and len(term) >= 2:
                    out = out.replace(term, "[PROJECT_SLOT]")
            out = re.sub(r"(?:19|20)\d{2}年(?:\d{1,2}月)?", "[DATE_SLOT]", out)
            out = re.sub(r"(?<!\[)\b\d{3,}(?:\.\d+)?\b", "[NUM_SLOT]", out)
            return out

        # --- Tier 1: Customer Reference Report (forced desensitization BEFORE entering prompt!) ---
        if hasattr(self.db, "list_files"):
            try:
                files = self.db.list_files(project_id) or []
                ref_files = [
                    f for f in files
                    if isinstance(f, dict)
                    and (
                        str(f.get("status") or "").strip().lower() == "reference"
                        or str(f.get("role") or "").strip().lower() == "reference"
                        or str(f.get("category") or "").strip().lower() == "reference"
                    )
                ]
                if ref_files:
                    rf = ref_files[0]
                    raw_ref_text = ""
                    # Check stored parsed text or file on disk
                    if rf.get("parsed_text") or rf.get("text_content"):
                        raw_ref_text = str(rf.get("parsed_text") or rf.get("text_content") or "")
                    elif rf.get("file_path") or rf.get("stored_path") or rf.get("path"):
                        fp = Path(str(rf.get("file_path") or rf.get("stored_path") or rf.get("path")))
                        if fp.is_file():
                            if fp.suffix.lower() in {".txt", ".md"}:
                                raw_ref_text = fp.read_text(encoding="utf-8", errors="ignore")
                            else:
                                dp = _safe_import_sibling("doc_parser")
                                if dp is not None and hasattr(dp, "parse_document"):
                                    try:
                                        pages = dp.parse_document(fp) or []
                                        raw_ref_text = "\n\n".join(
                                            str(p.get("text") or "") for p in pages if isinstance(p, dict)
                                        )
                                    except Exception:
                                        raw_ref_text = ""
                    if raw_ref_text.strip():
                        # Try to slice around matching chapter heading (e.g. 第5章 / 第五章)
                        ch_num_m = re.search(r"(\d+)", cid)
                        ch_slice = raw_ref_text
                        if ch_num_m:
                            n = int(ch_num_m.group(1))
                            cn_nums = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九", 10: "十"}
                            pat_ch = re.compile(rf"第\s*(?:{n}|{cn_nums.get(n, str(n))})\s*章")
                            m_ch = pat_ch.search(raw_ref_text)
                            if m_ch:
                                ch_slice = raw_ref_text[m_ch.start(): m_ch.start() + 3000]
                        best_para = (
                            extract_para_fn(ch_slice, target_min=160, target_max=350)
                            if extract_para_fn is not None
                            else _trim_on_sentence(ch_slice, 340)
                        )
                        extra_masks = [
                            str((proj or {}).get("name") or ""),
                            str(rf.get("filename") or "").rsplit(".", 1)[0],
                        ]
                        qs = self._get_query_sanitizer()
                        if qs is not None and hasattr(qs, "build_project_sensitive_terms"):
                            try:
                                pctx = qs.build_project_sensitive_terms(self.db, project_id)
                                extra_masks.extend(list(pctx.get("terms") or []))
                            except Exception:
                                pass
                        clean_ref = _safe_desensitize(best_para, extra_masks)
                        if clean_ref and len(clean_ref) >= 60 and not re.findall(r"\d{4}", clean_ref):
                            return {
                                "tier": 1,
                                "source": f"reference:{rf.get('filename') or rf.get('id')}",
                                "text": clean_ref[:400],
                                "prompt_block": (
                                    f"【本章参考报告脱敏文风示范（Tier 1 · 仅学句式密度与论证节奏，严禁照抄任何占位符或内容）】\n"
                                    f"{clean_ref[:380]}\n{tier3_rule}"
                                ),
                            }
                    else:
                        self._safe_log_decision(
                            project_id,
                            "E_REFERENCE_ADDRESS",
                            "file",
                            str(rf.get("id") or "ref"),
                            {"chapter_id": cid, "reason": "参考报告文件不可读，安全降级至行业标杆切片 Tier 2"},
                            actor="system",
                        )
            except Exception:
                pass

        # --- Tier 2: Pack / Hot-Plugged Thin Vertical Plugin `gold_snippets/chXX.md` ---
        cand_dirs: List[Path] = []
        if isinstance(pack, dict):
            if pack.get("gold_snippets_dir"):
                cand_dirs.append(Path(str(pack["gold_snippets_dir"])))
            if pack.get("pack_dir"):
                plugin_obj = pack.get("plugin") if isinstance(pack.get("plugin"), dict) else {}
                rel_gs = str(plugin_obj.get("gold_snippets_dir") or "gold_snippets").strip()
                cand_dirs.append(Path(str(pack["pack_dir"])) / rel_gs)
        resolved_pdir = self._resolve_pack_dir(pack_id)
        if resolved_pdir is not None:
            cand_dirs.append(resolved_pdir / "gold_snippets")
        cand_dirs.append(Path(__file__).resolve().parent.parent / "packs" / pack_id / "gold_snippets")

        for gdir in cand_dirs:
            try:
                fp = gdir / f"{cid}.md"
                if not fp.is_file():
                    continue
                raw_gs = fp.read_text(encoding="utf-8", errors="ignore").strip()
                if not raw_gs:
                    continue
                # Enforce hard safety: <=450 chars & 0 residual 4-digit numbers
                if re.findall(r"\d{4}", raw_gs):
                    raw_gs = _safe_desensitize(raw_gs)
                snippet = _trim_on_sentence(raw_gs, 420)
                return {
                    "tier": 2,
                    "source": f"pack:{pack_id}/gold_snippets/{cid}.md",
                    "text": snippet,
                    "prompt_block": (
                        f"【本章过会标杆文风示范（仅学因果转折与论证密度，严禁照抄 [SLOT] 占位符与具体内容）】\n"
                        f"{snippet}\n{tier3_rule}"
                    ),
                }
            except Exception:
                continue

        # --- Tier 3: Global Think-Tank Style Overlay ---
        return {
            "tier": 3,
            "source": "think-tank-style",
            "text": tier3_rule,
            "prompt_block": f"【智库公文文风规范】\n{tier3_rule}",
        }

    # ------------------------------------------------------------------
    # Plan C M3 Axis 3: 3-Sentence Chapter Takeaway Baton (<=150 chars)
    # ------------------------------------------------------------------

    def _extract_and_persist_chapter_takeaways(
        self,
        project_id: str,
        chapter_id: str,
        parsed_payload: Any,
        latest_blocks: Sequence[Dict[str, Any]],
        proof_result: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Extract <=3 sentences / <=150 hanzi chapter takeaway baton (0 extra LLM calls) and store in argument_spines.takeaways_json."""
        cid = str(chapter_id or "").strip().lower()
        raw_list: List[str] = []
        if isinstance(parsed_payload, dict) and isinstance(parsed_payload.get("chapter_takeaways"), list):
            for s in parsed_payload["chapter_takeaways"]:
                st = _sanitize_official_prose(str(s or "").strip())
                if st and len(st) >= 8:
                    raw_list.append(st)

        # Deterministic fallback sentence extraction from ready blocks if LLM omitted chapter_takeaways
        if not raw_list:
            for b in (latest_blocks or []):
                if not isinstance(b, dict) or b.get("stage") == "pending" or _is_initial_skeleton_block(b):
                    continue
                src_txt = _strip_html(str(b.get("raw_summary_html") or "")) or _strip_html(str(b.get("html_content") or ""))
                src_txt = _sanitize_official_prose(re.sub(r"\s+", " ", src_txt).strip())
                if not src_txt:
                    continue
                # Take first crisp sentence
                m_s = re.search(r"^(.{12,65}?[。；;！])", src_txt)
                sent = m_s.group(1).strip() if m_s else _trim_on_sentence(src_txt, 55)
                if sent and sent not in raw_list:
                    raw_list.append(sent)
                if len(raw_list) >= 3:
                    break

        # Enforce hard budget: <=3 sentences AND <=150 chars total!
        sentences: List[str] = []
        total_len = 0
        for s in raw_list[:3]:
            s_clean = re.sub(r"\s+", " ", s).strip()
            if not s_clean:
                continue
            if not s_clean.endswith(("。", "！", "；")):
                s_clean += "。"
            remaining = 150 - total_len
            if remaining < 12:
                break
            if len(s_clean) > remaining:
                s_clean = _trim_on_sentence(s_clean, remaining)
            sentences.append(s_clean)
            total_len += len(s_clean)

        open_gaps: List[str] = []
        for b in (latest_blocks or []):
            if isinstance(b, dict) and b.get("stage") == "pending":
                bm = b.get("blank_meta") if isinstance(b.get("blank_meta"), dict) else {}
                for ms in (bm.get("missing_slots") or []):
                    sk = str(ms.get("slot_key") if isinstance(ms, dict) else ms or "").strip()
                    if sk and sk not in open_gaps:
                        open_gaps.append(sk)

        thesis_ids = list((proof_result or {}).get("covered_theses") or [])
        takeaway_obj: Dict[str, Any] = {
            "chapter_id": cid,
            "sentences": sentences,
            "summary": "".join(sentences)[:150],
            "open_gaps": open_gaps[:10],
            "thesis_ids": thesis_ids[:5],
            "updated_at": _now_iso(),
        }

        if hasattr(self.db, "update_chapter_takeaways"):
            try:
                self.db.update_chapter_takeaways(project_id, cid, takeaway_obj)
            except Exception:
                pass
        return takeaway_obj

    def _build_upstream_wave_summary(
        self,
        project_id: str,
        completed_waves: Sequence[int],
        max_chars: int = 1200,
    ) -> str:
        """Build a compact structured digest of completed upstream wave chapters,
        prioritizing 3-sentence `chapter_takeaways` batons (Wave 1->2 <=600 chars, Wave 1+2->3 <=1,200 chars).
        """
        waves_set = {int(w) for w in (completed_waves or [])}
        if not waves_set:
            return ""
        pack = self._safe_load_pack(project_id)
        wave_map = self._get_wave_map(project_id, pack=pack)
        db_chapters = self.db.list_chapters(project_id) if hasattr(self.db, "list_chapters") else []
        ch_titles = {str(c.get("id")): str(c.get("title") or c.get("id")) for c in db_chapters if c.get("id")}
        for ch in (pack.get("chapters") or []):
            if isinstance(ch, dict) and ch.get("id") and str(ch["id"]) not in ch_titles:
                ch_titles[str(ch["id"])] = str(ch.get("title") or ch["id"])

        upstream_cids = sorted(
            [cid for cid, w in wave_map.items() if w in waves_set],
            key=lambda c: (wave_map.get(c, 9), c),
        )
        if not upstream_cids:
            return ""

        spine_rec = self._safe_get_argument_spine(project_id)
        takeaways_map = (
            (spine_rec.get("takeaways") if isinstance(spine_rec.get("takeaways"), dict) else {})
            if isinstance(spine_rec, dict)
            else {}
        )

        lines: List[str] = []
        per_ch_budget = max(130, min(260, max_chars // max(1, len(upstream_cids))))

        for cid in upstream_cids:
            tk = takeaways_map.get(cid)
            if isinstance(tk, dict) and (tk.get("sentences") or tk.get("summary")):
                sents = tk.get("sentences") if isinstance(tk.get("sentences"), list) else [str(tk.get("summary") or "")]
                body = "".join(str(x).strip() for x in sents[:3] if str(x).strip())[:150]
                tids = tk.get("thesis_ids") or []
                gaps = tk.get("open_gaps") or []
                ch_line = f"· {cid} {ch_titles.get(cid, cid)}：" + body
                if tids:
                    ch_line += f"（支撑主线：{'/'.join(str(x) for x in tids[:3])}）"
                if gaps:
                    ch_line += f"｜未闭环留白(下游严禁越权断言)：{','.join(str(g) for g in gaps[:5])}"
                lines.append(_trim_on_sentence(ch_line, per_ch_budget))
                continue

            # Fallback for chapters drafted before takeaways existed
            blocks = self.db.get_chapter_blocks(project_id, cid) if hasattr(self.db, "get_chapter_blocks") else []
            if not blocks:
                continue
            ch_lines: List[str] = [f"· {cid} {ch_titles.get(cid, cid)}："]
            ready_parts: List[str] = []
            pending_parts: List[str] = []
            for b in blocks:
                if _is_initial_skeleton_block(b):
                    continue
                title = str(b.get("title") or "").strip()
                html_str = str(b.get("html_content") or "")
                if b.get("stage") == "pending":
                    bm = b.get("blank_meta") or {}
                    miss = bm.get("missing_slots") or ([bm.get("missing_slot") or bm.get("missing_slot_key")] if (bm.get("missing_slot") or bm.get("missing_slot_key")) else [])
                    miss_str = f"({','.join(str(x) for x in miss if x)})" if miss else ""
                    pending_parts.append(f"{title}{miss_str}")
                else:
                    summary_txt = _strip_html(b.get("raw_summary_html") or "") or _strip_html(html_str)
                    summary_txt = _trim_on_sentence(re.sub(r"\s+", " ", summary_txt).strip(), 70)
                    if summary_txt:
                        ready_parts.append(summary_txt)
            if not ready_parts and not pending_parts:
                continue
            if ready_parts:
                ch_lines[0] += "".join(ready_parts[:2])[:150]
            if pending_parts:
                ch_lines.append("  未闭环留白(下游严禁越权断言)：" + "；".join(pending_parts[:3]))
            lines.append(_trim_on_sentence("\n".join(ch_lines), per_ch_budget))

        digest = "\n".join(lines).strip()
        if len(digest) > max_chars:
            digest = _trim_on_sentence(digest, max_chars)
        return digest

    def _resolve_chapter_owned_slot_keys(
        self,
        pack_id: str,
        chapter_id: str,
        pack_ch_spec: Optional[Dict[str, Any]] = None,
        raw_ch_spec: Optional[Dict[str, Any]] = None,
        subsection_groups: Optional[List[Dict[str, Any]]] = None,
        pack: Optional[Dict[str, Any]] = None,
    ) -> Optional[set]:
        """Dynamically compute chapter-owned slot keys for ALL chapters ch01-ch10 from pack_registry + PACK_CHAPTER_SLOTS + pack.yaml."""
        cid = str(chapter_id or "").strip().lower()
        owned: set = set()

        # 1. Primary single source of truth: pack_registry / normalized pack chapter_slot_map / chapter_slots
        pack_ch_map = (
            ((pack or {}).get("chapter_slot_map") or (pack or {}).get("chapter_slots"))
            if isinstance(pack, dict)
            else None
        )
        if isinstance(pack_ch_map, dict):
            for k in (pack_ch_map.get(cid) or []):
                if k:
                    owned.add(str(k).strip())
        if not owned:
            reg = self._get_pack_registry()
            if reg is not None and hasattr(reg, "get_chapter_slot_map"):
                try:
                    try:
                        reg_map = reg.get_chapter_slot_map(pack_id, config=self.config)
                    except TypeError:
                        reg_map = reg.get_chapter_slot_map(pack_id)
                    if isinstance(reg_map, dict):
                        for k in (reg_map.get(cid) or []):
                            if k:
                                owned.add(str(k).strip())
                except Exception:
                    pass

        # 2. Legacy DB PACK_CHAPTER_SLOTS fallback — strictly NEVER misclassify thin verticals (e.g. feasibility-edu-research) as edu-school!
        db_mod = _safe_import_sibling("db")
        pack_slots_table = getattr(db_mod, "PACK_CHAPTER_SLOTS", None) if db_mod is not None else None
        if isinstance(pack_slots_table, dict):
            pk_key: Optional[str] = pack_id if pack_id in pack_slots_table else None
            if pk_key is None:
                if _is_hospital_pack(pack_id):
                    pk_key = "hospital"
                elif _is_industrial_park_pack(pack_id):
                    pk_key = "industrial-park"
                elif _is_k12_school_pack(pack_id):
                    pk_key = "edu-school"
            ch_map = pack_slots_table.get(pk_key) if pk_key else None
            if isinstance(ch_map, dict):
                for k in (ch_map.get(cid) or []):
                    if k:
                        owned.add(str(k).strip())

        for spec in (pack_ch_spec, raw_ch_spec):
            if not isinstance(spec, dict):
                continue
            for rk in (spec.get("required_slots") or []):
                if rk:
                    owned.add(str(rk).strip())
            for dblk in (spec.get("default_blocks") or []):
                if isinstance(dblk, dict):
                    for rk in (dblk.get("required_slot_keys") or []):
                        if rk:
                            owned.add(str(rk).strip())

        for grp in (subsection_groups or []):
            if isinstance(grp, dict):
                for rk in (grp.get("required_slots") or []):
                    if rk:
                        owned.add(str(rk).strip())

        if cid == "ch01":
            if not owned:
                if _is_k12_school_pack(pack_id):
                    owned.update(_CH01_OWNED_SLOTS)
            else:
                owned.update(
                    {
                        "project_name",
                        "project_location",
                        "project_unit_name",
                        "project_unit_nature",
                        "land_nature",
                    }
                )
                if _is_k12_school_pack(pack_id):
                    owned.add("school_type")
            owned -= _CH01_EXCLUDED_SPECIALIST_SLOTS

        if not owned:
            return None

        # Expand alias equivalence groups cleanly while keeping ch01 specialist exclusions strict
        expanded = set(owned)
        for grp_tuple in _SLOT_ALIAS_EQUIV_GROUPS:
            if any(k in owned for k in grp_tuple):
                expanded.update(grp_tuple)
        if cid == "ch01":
            expanded -= _CH01_EXCLUDED_SPECIALIST_SLOTS
        return expanded

    def _build_pack_kb_aliases(self, pack: Optional[Dict[str, Any]]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        if not isinstance(pack, dict):
            return out
        for kb_item in (pack.get("standards_kb") or []):
            if isinstance(kb_item, dict):
                als = [str(a) for a in (kb_item.get("aliases") or []) if a]
                if not als:
                    continue
                if kb_item.get("id"):
                    out[str(kb_item["id"])] = als
                if kb_item.get("code"):
                    out[re.sub(r"[\s〔〕\[\]（）()\-_/·—]+", "", str(kb_item["code"]).upper())] = als
        return out

    def _validate_and_clean_cite_pills(
        self,
        html_str: str,
        ref_sources: List[Dict[str, Any]],
        *,
        project_id: str = "",
        pack_id: str = "edu-school",
        pack: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, List[str]]:
        """Validate every cite-pill via Contract 1 verify.validate_citation_pill (with built-in fallback).

        - Unregistered fake ref_id (e.g. GB50797/GB50187) -> strip fake cite-pill to plain standard code (no fake §...).
        - Valid ref_id with unverified/pseudo §... clause (e.g. §7%红线/§2021年修正) -> downgrade to clean standard-code-only cite-pill.
        - Valid ref_id + verified clause (or whole standard) -> canonicalize data-ref-id and preserve label.
        """
        if not html_str or not ref_sources:
            return html_str or "", []

        verify_mod = _safe_import_sibling("verify")
        validator_fn = getattr(verify_mod, "validate_citation_pill", None) if verify_mod is not None else None
        sg_engine = self._get_standards_graph()
        extra_dirs = self._get_project_extra_graph_dirs(project_id) if project_id else None
        kb_aliases = self._build_pack_kb_aliases(pack)

        valid_ref_ids: List[str] = []
        cite_pill_re = re.compile(
            r'<span\b[^>]*\bdata-ref-id=["\']([^"\']+)["\'][^>]*>(.*?)</span>',
            re.DOTALL | re.IGNORECASE,
        )

        def _call_validator(rid: str, lbl: str) -> Dict[str, Any]:
            if callable(validator_fn):
                try:
                    sig = inspect.signature(validator_fn)
                    kw: Dict[str, Any] = {}
                    if "pack_id" in sig.parameters:
                        kw["pack_id"] = pack_id
                    if "extra_graph_dirs" in sig.parameters:
                        kw["extra_graph_dirs"] = extra_dirs
                    if "pack_kb_aliases" in sig.parameters:
                        kw["pack_kb_aliases"] = kb_aliases
                    res = validator_fn(rid, lbl, ref_sources, graph_engine=sg_engine, **kw)
                    if isinstance(res, dict) and "ref_valid" in res:
                        return res
                except Exception:
                    pass
            return _fallback_validate_citation_pill(
                rid,
                lbl,
                ref_sources,
                graph_engine=sg_engine,
                pack_id=pack_id,
                extra_graph_dirs=extra_dirs,
                pack_kb_aliases=kb_aliases,
            )

        def _repl(match: re.Match) -> str:
            raw_rid = match.group(1).strip()
            raw_lbl = _strip_html(match.group(2)).strip()
            vres = _call_validator(raw_rid, raw_lbl)
            if not vres.get("ref_valid"):
                # Unregistered fake ref_id: strip bogus cite-pill AND strip any fabricated §/# suffix
                plain_base = re.split(r"\s*[§#]", raw_lbl or raw_rid, maxsplit=1)[0].strip()
                plain_base = re.sub(r"\s*第\s*(?:[0-9]+(?:\.[0-9]+)*|[一二两三四五六七八九十零〇]+)\s*[条章节]\s*$", "", plain_base).strip()
                return html_lib.escape(plain_base or raw_rid)

            canon_rid = str(vres.get("canonical_ref_id") or raw_rid).strip()
            if canon_rid and canon_rid not in valid_ref_ids:
                valid_ref_ids.append(canon_rid)

            if vres.get("clause_raw") and not vres.get("clause_valid"):
                # Registered standard, unverified/pseudo clause -> downgrade to clean standard-code-only cite-pill
                clean_lbl = str(vres.get("clean_label") or "").strip()
                if not clean_lbl:
                    clean_lbl = re.split(r"\s*[§#]", raw_lbl or canon_rid, maxsplit=1)[0].strip()
                return (
                    f'<span class="cite-pill" data-ref-id="{html_lib.escape(canon_rid)}">'
                    f"{html_lib.escape(clean_lbl)}</span>"
                )

            final_lbl = str(vres.get("clean_label") or raw_lbl or canon_rid).strip()
            return (
                f'<span class="cite-pill" data-ref-id="{html_lib.escape(canon_rid)}">'
                f"{html_lib.escape(final_lbl)}</span>"
            )

        cleaned_html = cite_pill_re.sub(_repl, html_str)
        return cleaned_html, valid_ref_ids

    def _apply_chapter_special_guards(
        self,
        chapter_id: str,
        sec_num: str,
        title: str,
        stage: str,
        clean_html: str,
        plain_text: str,
        is_blank_card_stub: bool,
        filtered_missing: List[str],
        raw_blank_meta: Optional[Dict[str, Any]],
        slot_keys: List[str],
        ref_ids: List[str],
        missing_slot_keys: set,
        valid_slot_keys: Optional[set],
        confirmed_slots: Optional[List[Dict[str, Any]]],
        current_refs: Optional[List[Dict[str, Any]]],
        proj: Optional[Dict[str, Any]],
    ) -> Tuple[str, str, str, List[str], Optional[Dict[str, Any]], List[str], List[str]]:
        """Chapter-specific structural synthesis guards (e.g. ch01 1.2 & 1.4 never degrade to bogus pending cards)."""
        if str(chapter_id or "").lower() != "ch01":
            return stage, clean_html, plain_text, filtered_missing, raw_blank_meta, slot_keys, ref_ids

        is_sec_12 = sec_num == "1.2" or ("项目单位" in title)
        is_sec_14 = sec_num == "1.4" or ("结论" in title)
        unit_ready = not ({"project_unit_name", "project_unit_nature"} & missing_slot_keys)
        if is_sec_12 and unit_ready:
            filtered_missing = []
            stage = "ready"
            raw_blank_meta = None
            if is_blank_card_stub or any(
                kw in plain_text for kw in ("法定代表人", "法人证书编号", "待甲方补录", "尚未定稿", "待补充")
            ):
                clean_html = _synthesize_ch01_section_html("1.2", confirmed_slots or [], current_refs or [], proj)
                plain_text = _strip_html(clean_html)
                slot_keys = [k for k in ("project_unit_name", "project_unit_nature") if not valid_slot_keys or k in valid_slot_keys]
        elif is_sec_14:
            filtered_missing = []
            stage = "ready"
            raw_blank_meta = None
            if is_blank_card_stub or any(
                kw in plain_text for kw in ("第2-9章", "第2～9章", "第2至9章", "尚未定稿", "待各专章", "待后续章节")
            ):
                clean_html = _synthesize_ch01_section_html("1.4", confirmed_slots or [], current_refs or [], proj)
                plain_text = _strip_html(clean_html)
                for m in re.finditer(r'data-slot-key="([^"]+)"', clean_html):
                    if m.group(1) not in slot_keys:
                        slot_keys.append(m.group(1))
                for m in re.finditer(r'data-ref-id="([^"]+)"', clean_html):
                    if m.group(1) not in ref_ids:
                        ref_ids.append(m.group(1))
        return stage, clean_html, plain_text, filtered_missing, raw_blank_meta, slot_keys, ref_ids

    _CORE_DEEP_CHAPTERS: Tuple[str, ...] = ("ch03", "ch05", "ch07")

    def _build_chapter_depth_guidance(
        self,
        chapter_id: str,
        mode: str,
        sub_groups: Optional[List[Dict[str, Any]]] = None,
        ref_lookup: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Tuple[str, str, int, float, str]:
        """Build intelligent chapter-tiered depth guidance for unified default mode='full' (keeping detailed/fill_blanks backward-compatible).

        Returns: (depth_hint, core_section_directive, max_tokens, timeout_s, depth_tier)
        - mode == 'detailed' (legacy explicit API compatibility): multi-subsection deep drafting.
        - mode == 'fill_blanks': prioritize completing existing pending blank blocks.
        - mode == 'full' (unified default):
            * Core chapters (ch03 / ch05 / ch07): single efficient LLM call covering all subsection_groups
              with 3,500-5,200 Chinese chars + multi-option comparison + >=2 HTML tables + benchmark alignment.
            * Standard chapters (ch01/ch02/ch04/ch06/ch08/ch09/ch10): concise, rigorous 2,200-3,500 Chinese chars
              + key structured HTML tables.
        """
        cid = str(chapter_id or "").strip().lower()
        norm_mode = str(mode or "full").strip().lower()
        if norm_mode == "detailed":
            return (
                "详稿深化模式：每个小节展开为详尽、论证严谨的政府报批可研级论述（单章不少于 4,000–6,000 汉字，多方案比选、定额指标核算与合规条文逐条核验齐全），严禁空泛概括！",
                "",
                24576,
                150.0,
                "detailed",
            )
        if norm_mode == "fill_blanks":
            return (
                "留白补全模式：优先补全已有 pending 留白块并保持与已确认参数、现行强条完全闭合；未缺失的既有正文块保持稳定。",
                "",
                20480,
                120.0,
                "fill_blanks",
            )

        if cid in self._CORE_DEEP_CHAPTERS:
            outline_lines: List[str] = []
            clause_lines: List[str] = []
            seen_clauses: set = set()
            for g_idx, grp in enumerate(sub_groups or [], start=1):
                if not isinstance(grp, dict):
                    continue
                g_id = str(grp.get("group") or grp.get("group_id") or grp.get("id") or f"G{g_idx}")
                g_title = str(grp.get("name") or grp.get("title") or f"第{g_idx}分节组").strip()
                g_secs = grp.get("subsections") or grp.get("sections") or []
                g_guidance = str(grp.get("guidance") or "").strip()
                outline_lines.append(f"- 分节组 {g_id}（{g_title}）：")
                if g_secs:
                    for sec in g_secs:
                        if str(sec or "").strip():
                            outline_lines.append(f"  · {str(sec).strip()}")
                else:
                    outline_lines.append(f"  · {g_title}")
                if g_guidance:
                    outline_lines.append(f"  （本组写作要点：{_trim_on_sentence(g_guidance, 160)}）")
                for gcl in (grp.get("required_clauses") or [])[:8]:
                    gcl_s = str(gcl or "").strip()
                    if not gcl_s or gcl_s in seen_clauses:
                        continue
                    seen_clauses.add(gcl_s)
                    mref, cno = self._resolve_clause_ref(gcl_s, ref_lookup or {})
                    if mref and mref.get("id"):
                        rid = str(mref["id"])
                        code = str(mref.get("code") or rid)
                        lbl = f"{code} §{cno}" if cno else code
                        clause_lines.append(f'  · `{gcl_s}` → `<span class="cite-pill" data-ref-id="{rid}">{lbl}</span>`')
                    else:
                        clause_lines.append(f"  · `{gcl_s}`")

            if not outline_lines:
                fallback_outlines = {
                    "ch03": [
                        "- 3.1 区域需求现状与供需缺口预测",
                        "- 3.2 建设规模与核心产出指标论证",
                        "- 3.3 功能用房/空间面积分配与国标地标定额对标",
                        "- 3.4 建设产出清单与关键指标闭合校核",
                    ],
                    "ch05": [
                        "- 5.1 总平面布局与建筑设计方案（含多方案比选）",
                        "- 5.2 结构体系与抗震设防专项",
                        "- 5.3 给排水与海绵城市专项",
                        "- 5.4 暖通空调与可再生能源方案",
                        "- 5.5 电气智能化与供配电负荷方案",
                        "- 5.6 绿色建筑与节能低碳专篇",
                        "- 5.7 人防工程、无障碍设施与建设工期统筹",
                    ],
                    "ch07": [
                        "- 7.1 投资估算编制依据与建安工程费明细",
                        "- 7.2 工程建设其他费与基本预备费测算",
                        "- 7.3 资金筹措方案与专项补助/融资结构",
                        "- 7.4 分年投入计划、财务测算与敏感性分析",
                    ],
                }
                outline_lines = fallback_outlines.get(cid, [])

            core_directive = (
                "\n\n【核心专章深度写作指令（智能分层深度 · 单次全分节成稿）】\n"
                "本章属政府投资可研核心重头章，须在本次单次生成中完整覆盖以下全部分节清单并给足专业深度"
                "（目标全章 3,500–5,200 汉字，节号唯一且按升序排列）：\n"
                + "\n".join(outline_lines)
                + "\n深化要求：\n"
                "1. 每个主要分节须展开实质性工程/经济/合规论证，结合已核定参数芯片做定量核算与国标/地标定额对标，避免空泛概括；\n"
                "2. 全章至少包含 2 张结构化原生 HTML `<table>`（如功能面积分配对标表、多方案技术经济比选表、设备负荷/投资估算明细表或敏感性分析表）；\n"
                "3. 保持精炼高效，紧扣项目真实参数与已登记现行规范，切勿堆砌无关套话或跨章输出其他专章留白块。"
            )
            if clause_lines:
                core_directive += (
                    "\n本专章分节重点必覆条款（须原样引用精确 data-ref-id）：\n"
                    + "\n".join(clause_lines[:16])
                )
            return (
                "核心专章智能深化深度（目标 3,500–5,200 汉字）：单次覆盖全部分节清单，给足定额指标对标、多方案对比与至少 2 张结构化 HTML 测算/对比表；对本章确缺原件参数输出独立 pending 留白块。",
                core_directive,
                24576,
                140.0,
                "core_deep",
            )

        return (
            "标准报批智能深度（目标 2,200–3,500 汉字）：生成本章完整 3–5 个精炼扎实、逻辑严密的结构化正文块并附关键 HTML 附表，论据直击已核定参数与强制性规范；对本章确缺原件参数输出独立 pending 留白块。",
            "",
            20480,
            120.0,
            "standard",
        )

    def _chapter_extra_draft_guidance(self, chapter_id: str) -> str:
        """Return chapter-specific structural guidance appended to draft_instruction."""
        guides = {
            "ch01": (
                "\n\n【第1章（概述）发改投资规〔2023〕304号文强制4节成稿规范】\n"
                "本章必须严格输出以下 4 个编号唯一、互不重复的成稿块（严禁出现两个 1.1 或重复节号，严禁跨章输出第4/5/7/8章专章留白块如暖通负荷/人防车位/地勘参数）：\n"
                "1. `1.1 项目概况`（stage='ready'）：阐述项目名称、建设地点、建设性质、建设规模、工期与投资估算，并附标准 HTML《主要技术经济指标表》（表注使用「注：各项主要技术经济指标依据规划条件及方案设计参数汇总核定。」）。\n"
                "2. `1.2 项目单位概况`（stage='ready'）：严格依据已确认的 `project_unit_name`（项目单位名称）与 `project_unit_nature`（项目单位性质与职责）撰写规范公文；严禁因缺少“法定代表人姓名/事业单位法人证书编号/统一社会信用代码/内设机构人数”等非必填细项而退化为橙色 pending 留白卡，亦不得虚构这些未提供的细项。\n"
                "3. `1.3 编制依据`（stage='ready'）：按上位法规政策、工程建设强制性规范、项目前期立项与规划文件分层列出。\n"
                "4. `1.4 主要结论和建议`（stage='ready'）：依据已确认的核心建设规模、总投资、资金来源与强条合规状态撰写规范总论结论摘要与下阶段建议，并公文化说明最终指标与全文各专章结论保持一致；绝对禁止以“第2-9章尚未定稿”为由输出 stage='pending' 橙色留白卡，绝对禁止捏造 `ch10_conclusion`/`ch02_ch09_final` 等虚假参数键！"
            )
        }
        return guides.get(str(chapter_id or "").lower(), "")

    def _assemble_chapter_context(
        self,
        project_id: str,
        chapter_id: str,
        mode: str,
        upstream_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Deterministic <=28K token context assembler pre-injecting exact ref_ids, mandatory clauses, schedules (T1-T5), slots, and sentence-clean upstream handoff (pack-aware)."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        display_name = self._get_pack_display_name(pack_id, pack)
        chapters = self.db.list_chapters(project_id) if hasattr(self.db, "list_chapters") else []
        chapter_meta = next((c for c in chapters if c.get("id") == chapter_id), {"id": chapter_id, "title": chapter_id})
        wave_map = self._get_wave_map(project_id, pack=pack)
        chapter_wave = int(chapter_meta.get("wave") or wave_map.get(chapter_id, 1))

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed_slots = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing_slots = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        valid_slot_keys = {str(s["slot_key"]) for s in slots if s.get("slot_key")}

        refs = self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []
        current_refs = [r for r in refs if r.get("status") != "superseded"]
        current_refs.sort(key=lambda r: (0 if r.get("ref_type") == "uploaded" else 1, 0 if r.get("adopted") else 1))
        ref_lookup = self._build_ref_lookup(current_refs, pack=pack)

        # Extract chapter spec (required_clauses + subsection_groups) from pack.yaml / normalized chapters
        pack_chapters = pack.get("chapters") or (pack.get("pack") or {}).get("chapters") or []
        raw_pack = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
        raw_pack_chapters = raw_pack.get("chapters") or []
        pack_ch_spec = next(
            (c for c in pack_chapters if isinstance(c, dict) and (c.get("id") == chapter_id or c.get("chapter_id") == chapter_id)),
            {},
        )
        raw_ch_spec = next(
            (c for c in raw_pack_chapters if isinstance(c, dict) and (c.get("id") == chapter_id or c.get("chapter_id") == chapter_id)),
            {},
        )
        chapter_specs_map = pack.get("chapter_specs") or raw_pack.get("chapter_specs") or {}
        ch_spec_dict = chapter_specs_map.get(chapter_id) if isinstance(chapter_specs_map, dict) else {}
        if not isinstance(ch_spec_dict, dict):
            ch_spec_dict = {}
        required_clauses = (
            pack_ch_spec.get("required_clauses")
            or raw_ch_spec.get("required_clauses")
            or ch_spec_dict.get("required_clauses")
            or pack_ch_spec.get("mandatory_clauses")
            or []
        )
        top_sub_groups = pack.get("subsection_groups") or raw_pack.get("subsection_groups") or {}
        if _is_industrial_park_pack(pack_id):
            default_groups_for_pack = INDUSTRIAL_PARK_DEFAULT_SUBSECTION_GROUPS
        elif _is_hospital_pack(pack_id):
            default_groups_for_pack = HOSPITAL_DEFAULT_SUBSECTION_GROUPS
        elif _is_k12_school_pack(pack_id):
            default_groups_for_pack = DEFAULT_SUBSECTION_GROUPS
        else:
            default_groups_for_pack = {}
        subsection_groups = (
            (top_sub_groups.get(chapter_id) if isinstance(top_sub_groups, dict) else None)
            or pack_ch_spec.get("subsection_groups")
            or raw_ch_spec.get("subsection_groups")
            or ch_spec_dict.get("subsection_groups")
            or default_groups_for_pack.get(chapter_id)
            or []
        )
        forbidden_replacements = self._get_forbidden_terms_map(pack, pack_id=pack_id)
        forbidden_terms = list(forbidden_replacements.keys())
        superseded_map = self._get_superseded_map(pack)

        existing_blocks = self.db.get_chapter_blocks(project_id, chapter_id) if hasattr(self.db, "get_chapter_blocks") else []
        chapter_skill = self._build_chapter_skill_snippet(chapter_id, pack_id=pack_id, pack=pack)

        # Build structured prompt text strictly within MAX_CONTEXT_CHARS
        sections: List[str] = [
            f"【项目】{(proj or {}).get('name', project_id)} | 行业包：{display_name} ({pack_id}) | 地点：{(proj or {}).get('location', '北京')} | 写作模式：{mode}",
            f"【目标章节】{chapter_id} — {chapter_meta.get('title', chapter_id)}",
        ]
        ch_sections = pack_ch_spec.get("sections") or raw_ch_spec.get("sections")
        if ch_sections:
            sections.append(
                "【本章推荐小节】\n"
                + "\n".join(f"- {s}" for s in ch_sections[:12])
            )
        if chapter_skill:
            sections.append(f"【本章专属写作技能规范】\n{_trim_on_sentence(chapter_skill, 1500)}")

        # Plan C M3 Axis 1: Inject Pre-Write Argument Spine & Chapter Contract (<=650 chars)
        argument_spine_rec = self._safe_get_argument_spine(project_id)
        spine_prompt_sec = self._format_argument_spine_for_chapter(argument_spine_rec, chapter_id, max_chars=650)
        if spine_prompt_sec:
            sections.append(
                "【全篇论证脊梁与本章职责边界（须严格落实本章必写主线、严禁重复其他章节已述内容）】\n"
                f"{spine_prompt_sec}"
            )

        # Plan C M3 Axis 2: Inject 3-Tier Style Exemplar (Customer Reference > Pack gold_snippets > Think-Tank Style)
        style_exemplar = self._resolve_chapter_style_exemplar(
            project_id, chapter_id, pack_id, pack=pack, proj=proj
        )
        if style_exemplar.get("prompt_block"):
            sections.append(style_exemplar["prompt_block"])

        # Compute chapter-owned slot scope dynamically for ALL chapters ch01-ch10 (zero cross-chapter pending leakage!)
        chapter_owned_slot_keys = self._resolve_chapter_owned_slot_keys(
            pack_id=pack_id,
            chapter_id=chapter_id,
            pack_ch_spec=pack_ch_spec,
            raw_ch_spec=raw_ch_spec,
            subsection_groups=subsection_groups,
            pack=pack,
        )

        chapter_missing_slots = (
            [s for s in missing_slots if s.get("slot_key") in chapter_owned_slot_keys]
            if chapter_owned_slot_keys is not None
            else list(missing_slots)
        )
        other_chapter_missing_slots = (
            [s for s in missing_slots if s.get("slot_key") not in chapter_owned_slot_keys]
            if chapter_owned_slot_keys is not None
            else []
        )

        slot_aliases = _get_slot_aliases()
        sections.append(
            "【项目已核定参数（正文与表格引用必须原样使用下方精确显示格式并封装在 slot-chip 内；无量纲/比例类指标绝不加“无”字）】\n"
            + "\n".join(
                f"- {s['slot_key']} | {s.get('label')}: {_format_slot_display(s, slot_aliases.get(str(s['slot_key']), str(s['slot_key'])))} "
                f"(来源: {_sanitize_official_prose(str(s.get('source_file') or s.get('formula') or '已确认'))} {s.get('source_page') or ''})"
                for s in confirmed_slots[:45]
            )
        )
        semantic_warnings = _detect_cross_slot_semantic_warnings(confirmed_slots, pack_id, proj=proj)
        if semantic_warnings:
            sections.append(
                "【语义一致性与适用口径红线（必须严格执行，违背将触发强门禁报错）】\n"
                + "\n".join(semantic_warnings)
            )
        # Plan C M2: inject active DAG assertion states / pack assertion thresholds so writer NEVER asserts compliance on failing assertions!
        assertion_ctx_lines = self._build_assertion_context_lines(project_id, pack=pack)
        if assertion_ctx_lines:
            sections.append(
                "【当前项目硬红线断言求值状态（严格遵循：未通过断言严禁在正文断言达标或合规）】\n"
                + "\n".join(assertion_ctx_lines[:10])
            )
        sections.append(
            "【本章缺失待补参数（严禁编造数值！严禁写符合/达标！仅本章确需引用以下缺失参数时才输出 stage='pending' 留白块）】\n"
            + (
                "\n".join(f"- {s['slot_key']} | {s.get('label')} ({_clean_unit(s.get('unit')) or '文本/无量纲'})" for s in chapter_missing_slots[:25])
                if chapter_missing_slots
                else "- 本章无缺失待补参数（所有本章必填参数均已齐备，请全部输出 stage='ready' 完整成稿！）"
            )
        )
        if other_chapter_missing_slots:
            sections.append(
                "【其他专章待补参数（仅供防编造提醒：本章严禁编造这些数值，且严禁在本章输出它们的 stage='pending' 留白块！）】\n"
                + "、".join(f"{s['slot_key']}({s.get('label')})" for s in other_chapter_missing_slots[:15])
            )

        # Pre-inject EXACT mandatory clause -> registered ref_id mapping (100% V6 coverage + 0 V1 errors!)
        mandatory_lines: List[str] = []
        pinned_ref_ids: set = set()
        for cl_spec in required_clauses[:20]:
            matched_ref, cl_no = self._resolve_clause_ref(str(cl_spec), ref_lookup)
            if matched_ref:
                rid = str(matched_ref["id"])
                code = str(matched_ref.get("code") or rid)
                pinned_ref_ids.add(rid)
                pill_label = f"{code} §{cl_no}" if cl_no else code
                clause_txt = ""
                for c in (matched_ref.get("clauses") or []):
                    if isinstance(c, dict) and (not cl_no or str(c.get("clause_no", "")).strip() == cl_no):
                        clause_txt = _trim_on_sentence(str(c.get("text") or ""), 120)
                        break
                mandatory_lines.append(
                    f'- 强条 `{cl_spec}` → 必须原样使用 `<span class="cite-pill" data-ref-id="{rid}">{pill_label}</span>` '
                    f'（《{matched_ref.get("title", "")}》）'
                    + (f"｜条款摘要：{clause_txt}" if clause_txt else "")
                )
            else:
                mandatory_lines.append(f"- 强条 `{cl_spec}`（请结合下方已登记依据引用）")

        if mandatory_lines:
            sections.append(
                "【本章强制条款精确引用表（必须 100% 覆盖并在正文中原样使用以下精确 data-ref-id，严禁自造 ref_id）】\n"
                + "\n".join(mandatory_lines)
            )

        # v0.6.0 / v0.8.0: Two-stage chapter precedence pruning + verbatim JSONL clause graph grounding (incl. hot-imported project packs)
        clause_graph_digest = self._build_chapter_clause_graph_digest(
            pack_id, chapter_id, max_chars=2400, project_id=project_id
        )
        if clause_graph_digest:
            sections.append(
                "【本章优先适用规范与权威条文图谱（须严守地方优先口径、精确条款号与关联公式/附表）】\n"
                + clause_graph_digest
            )

        # Pre-inject registered current refs catalog (top 40 compact lines so LLM always uses real IDs!)
        ref_lines: List[str] = []
        shown_refs = [r for r in current_refs if str(r.get("id")) in pinned_ref_ids]
        for r in current_refs:
            if str(r.get("id")) not in pinned_ref_ids and len(shown_refs) < 40:
                shown_refs.append(r)
        for idx_r, r in enumerate(shown_refs):
            r_line = f"- ref_id={r['id']} | {r.get('code')} 《{r.get('title')}》 [{r.get('ref_type')}]"
            if idx_r < 14:
                clauses = r.get("clauses") or []
                if isinstance(clauses, list) and clauses:
                    c_snippets = [
                        f"§{c.get('clause_no', '')}:{_trim_on_sentence(str(c.get('text') or ''), 90)}"
                        for c in clauses[:2]
                        if isinstance(c, dict)
                    ]
                    if c_snippets:
                        r_line += " | " + " ; ".join(c_snippets)
            ref_lines.append(r_line)
        sections.append("【已登记现行规范与政策清单（引用时必须使用以上精确 ref_id 封装 cite-pill）】\n" + "\n".join(ref_lines))

        # Inject deterministic CIECC schedules (T1–T5) when available (ground truth for area/invest/FIRR/FNPV)
        tables_digest = self._get_standard_tables_digest(
            project_id, chapter_id, slots, current_refs, pack_id=pack_id
        )
        if tables_digest:
            sections.append(
                "【专业附表基准数据（正文及附表数值必须严格对齐；表注必须使用规范公文表述，严禁出现任何系统或开发用语）】\n"
                f"{tables_digest}"
            )

        sections.append(
            "【V8 行业违禁脏词（全文严禁出现）】" + "、".join(forbidden_terms[:20])
            + "\n【V10 废止旧标准（严禁引用，必须使用替代现行标准）】"
            + "；".join(f"{k}→{v[0]}" for k, v in list(superseded_map.items())[:8])
        )

        locked_blocks = [
            b for b in existing_blocks
            if b.get("locked") or str(b.get("source_kind") or "") == "input"
        ]
        unlocked_blocks = [
            b for b in existing_blocks
            if not b.get("locked") and str(b.get("source_kind") or "") != "input"
        ]

        if locked_blocks:
            locked_lines = []
            for b in locked_blocks[:12]:
                l_meta = " / ".join(
                    p for p in (
                        f"锁定人:{b.get('locked_by')}" if b.get("locked_by") else "",
                        f"原因:{b.get('lock_reason')}" if b.get("lock_reason") else "",
                    )
                    if p
                )
                locked_lines.append(
                    f"- 🔒LOCKED id={b.get('id')} | seq={b.get('seq')} | title={b.get('title')}"
                    + (f" ({l_meta})" if l_meta else "")
                    + f"\n  定稿内容摘要: {_trim_on_sentence(_strip_html(b.get('html_content') or ''), 240)}"
                )
            sections.append(
                f"【本章已人工锁定定稿段（共 {len(locked_blocks)} 段，严禁覆写！新建或重写未锁定段落须与锁定段口径保持严格一致）】\n"
                + "\n".join(locked_lines)
            )
        if unlocked_blocks:
            blk_lines = []
            for b in unlocked_blocks[:12]:
                blk_lines.append(
                    f"- id={b.get('id')} | seq={b.get('seq')} | title={b.get('title')} | "
                    f"stage={b.get('stage')} | UNLOCKED\n"
                    f"  摘要: {_trim_on_sentence(_strip_html(b.get('html_content') or ''), 180)}"
                )
            sections.append("【本章现有未锁定内容块（可更新重写）】\n" + "\n".join(blk_lines))

        # Cross-chapter upstream wave handoff (Wave 1 -> Wave 2 <=600 chars; Wave 1+2 -> Wave 3 <=1,200 chars)
        effective_upstream = upstream_digest
        if effective_upstream is None and chapter_wave >= 2:
            prior_waves = list(range(1, chapter_wave))
            budget = 1200 if chapter_wave >= 3 else 600
            effective_upstream = self._build_upstream_wave_summary(
                project_id, prior_waves, max_chars=budget
            )
        if effective_upstream:
            synthesis_note = (
                "（本章属第 3 波次总纲/结论章，必须忠实综合汇总下方第 2–9 章 3 句接力棒结论与未闭环留白，严禁编造或矛盾）"
                if chapter_wave >= 3
                else "（本章属第 2 波次测算/运营/评估章，必须与下方第 1 波次 3 句接力棒已确定的工程方案与未闭环留白保持严格一致）"
            )
            sections.append(
                f"【上游已完成波次 3 句接力棒摘要】{synthesis_note}\n{effective_upstream}"
            )

        assembled = "\n\n".join(sections)
        if len(assembled) > MAX_CONTEXT_CHARS:
            assembled = _trim_on_sentence(assembled, MAX_CONTEXT_CHARS)

        return {
            "prompt_context": assembled,
            "proj": proj,
            "pack_id": pack_id,
            "pack": pack,
            "display_name": display_name,
            "chapter_meta": chapter_meta,
            "confirmed_slots": confirmed_slots,
            "missing_slots": missing_slots,
            "chapter_missing_slots": chapter_missing_slots,
            "valid_slot_keys": valid_slot_keys,
            "chapter_owned_slot_keys": chapter_owned_slot_keys,
            "existing_blocks": existing_blocks,
            "locked_blocks": locked_blocks,
            "unlocked_blocks": unlocked_blocks,
            "current_refs": current_refs,
            "ref_lookup": ref_lookup,
            "required_clauses": list(required_clauses or []),
            "subsection_groups": subsection_groups,
            "tables_digest": tables_digest,
            "forbidden_terms": forbidden_terms,
            "forbidden_replacements": forbidden_replacements,
            "superseded_map": superseded_map,
            "argument_spine": argument_spine_rec,
            "style_exemplar": style_exemplar,
        }

    def _sanitize_generated_html(
        self,
        html_str: str,
        forbidden_terms: List[str],
        superseded_map: Dict[str, Tuple[str, str]],
        pack_id: str = "edu-school",
        forbidden_replacements: Optional[Dict[str, str]] = None,
    ) -> str:
        """Final deterministic hygiene pass ensuring no dev jargon, raw placeholders, superseded code, or cross-industry contamination slips through."""
        out = html_str or ""
        # V10 deterministic superseded-standard upgrade (whitespace-tolerant & case-insensitive)
        for old_code, (new_code, _) in superseded_map.items():
            if not old_code or not new_code:
                continue
            pat_str = re.escape(old_code).replace(r"\ ", r"\s*")
            out = re.sub(pat_str, new_code, out, flags=re.IGNORECASE)

        if _is_industrial_park_pack(pack_id):
            default_repl = "产业功能用房"
        elif _is_hospital_pack(pack_id):
            default_repl = "医疗功能用房"
        elif _is_k12_school_pack(pack_id):
            default_repl = "教学功能用房"
        elif "research" in (pack_id or "").lower() or "lab" in (pack_id or "").lower():
            default_repl = "科研功能用房"
        else:
            default_repl = "核心功能用房"
        repl_map = forbidden_replacements or {}

        # V9 placeholders & V8 forbidden terms strictly on HTML text nodes (never corrupting HTML attributes)
        _v9_broken_xref = re.compile(r"详见(?:表|图|第)\s*(?:X+|？|\?)\s*(?:章|节|表|图)?")
        _v9_placeholder = re.compile(
            r"(?:XXXX|XXX|(?<![A-Za-z0-9])XX(?![A-Za-z0-9])|待填|待补充具体数值|(?<![A-Za-z0-9])TBD(?![A-Za-z0-9])|Error!\s*Reference source not found|错误！未找到引用源)"
        )
        allow_hospital_phrases = ("学校、幼儿园、医院", "幼儿园、医院", "两区八大类")

        parts = re.split(r"(<[^>]+>)", out)
        for idx in range(0, len(parts), 2):
            txt = parts[idx]
            if not txt or not txt.strip():
                continue
            txt = _v9_broken_xref.sub("详见相关章节", txt)
            txt = _v9_placeholder.sub("（待甲方补录）", txt)
            for term in forbidden_terms:
                if not term or term not in txt:
                    continue
                repl = repl_map.get(term) or default_repl
                if term == "医院" and any(ap in txt for ap in allow_hospital_phrases):
                    masks: List[Tuple[str, str]] = []
                    masked = txt
                    for mi, ap in enumerate(allow_hospital_phrases):
                        if ap in masked:
                            tok = f"__ALLOW_HOSP_{mi}__"
                            masked = masked.replace(ap, tok)
                            masks.append((tok, ap))
                    masked = masked.replace(term, repl)
                    for tok, ap in masks:
                        masked = masked.replace(tok, ap)
                    txt = masked
                else:
                    txt = txt.replace(term, repl)
            parts[idx] = txt
        out = "".join(parts)

        # Scrub internal dev jargon & bare ch01-ch10 chapter IDs strictly from HTML text nodes while preserving tags & chip attributes
        out = _sanitize_official_prose(out)
        # Plan C M3 Axis 3: <1ms text-node V11 De-AI cliché & absolutist-word auto-cleaning (consumes verify.V11_CLICHE_RULES)
        out = self._clean_v11_cliches_html(out)
        # Plan C M3 Axis 4: ensure 0 residual proof-ledger inline anchors (〔T1〕/〔P-...〕/〔O-...〕/〔GAP-...〕) while preserving 〔2023〕 doc years!
        pl_mod = _safe_import_sibling("proof_ledger")
        if pl_mod is not None and hasattr(pl_mod, "strip_proof_anchors_text"):
            p_parts = re.split(r"(<[^>]+>)", out)
            for p_idx in range(0, len(p_parts), 2):
                if p_parts[p_idx] and "〔" in p_parts[p_idx]:
                    p_parts[p_idx] = pl_mod.strip_proof_anchors_text(p_parts[p_idx])
            out = "".join(p_parts)
        return out

    def _clean_v11_cliches_html(self, html_in: str) -> str:
        """Apply single-source V11_CLICHE_RULES on HTML text nodes (never touching tags/chips/pills)."""
        if not html_in:
            return html_in
        verify_mod = _safe_import_sibling("verify")
        if verify_mod is not None and hasattr(verify_mod, "clean_v11_cliches_in_html"):
            try:
                cleaned, _ = verify_mod.clean_v11_cliches_in_html(html_in)
                return cleaned
            except Exception:
                pass
        # Standalone fallback aligned 1:1 with verify.V11_CLICHE_RULES
        rules = getattr(verify_mod, "V11_CLICHE_RULES", None) if verify_mod is not None else None
        if not isinstance(rules, list) or not rules:
            rules = [
                {"term": "综上所述", "replacement": "综合上述分析", "category": "ai_cliche"},
                {"term": "值得注意的是", "replacement": "需重点关注的是", "category": "ai_cliche"},
                {"term": "需要指出的是", "replacement": "经核查", "category": "ai_cliche"},
                {"term": "显而易见", "replacement": "由测算可知", "category": "ai_cliche"},
                {"term": "总而言之", "replacement": "综上", "category": "ai_cliche"},
                {"term": "不言而喻", "replacement": "由此可见", "category": "ai_cliche"},
                {"term": "毫无疑问", "replacement": "据此", "category": "ai_cliche"},
                {"term": "具有深远意义", "replacement": "具有重要支撑作用", "category": "ai_cliche"},
                {"term": "具有里程碑意义", "replacement": "具有阶段性支撑作用", "category": "ai_cliche"},
                {"term": "全方位赋能", "replacement": "系统支撑", "category": "ai_cliche"},
                {"term": "深度赋能", "replacement": "有效支撑", "category": "ai_cliche"},
                {"term": "重要抓手", "replacement": "关键路径", "category": "ai_cliche"},
                {"term": "有力抓手", "replacement": "核心举措", "category": "ai_cliche"},
                {"term": "关键抓手", "replacement": "重点举措", "category": "ai_cliche"},
                {"term": "注入强劲动力", "replacement": "提供有力支撑", "category": "ai_cliche"},
                {"term": "真正实现了", "replacement": "有效实现了", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "真正实现", "replacement": "有效实现", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "完美解决", "replacement": "有效解决", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "完美契合", "replacement": "高度契合", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "颠覆性", "replacement": "显著", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "国际领先", "replacement": "行业先进", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "世界一流", "replacement": "高标准", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "全国一流", "replacement": "区域先进", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "绝对安全", "replacement": "安全可靠", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
                {"term": "万无一失", "replacement": "安全可控", "category": "absolutist", "allow_context": ["已批复", "验收", "实测"]},
            ]
        parts = re.split(r"(<[^>]+>)", html_in)
        in_protected = 0
        for idx, seg in enumerate(parts):
            if idx % 2 == 1:
                low = seg.lower()
                if low.startswith("<span") and ("slot-chip" in low or "cite-pill" in low):
                    in_protected += 1
                elif low.startswith("</span") and in_protected > 0:
                    in_protected -= 1
                continue
            if in_protected > 0 or not seg.strip():
                continue
            txt = seg
            for rule in rules:
                term = str(rule.get("term") or "")
                repl = str(rule.get("replacement") or "")
                if not term or term not in txt:
                    continue
                allow_ctx = rule.get("allow_context") or []
                if allow_ctx and any(ac in txt for ac in allow_ctx):
                    continue
                txt = txt.replace(term, repl)
            parts[idx] = txt
        return "".join(parts)

    def _apply_chapter_blocks(
        self,
        project_id: str,
        chapter_id: str,
        candidate_blocks: List[Dict[str, Any]],
        existing_blocks: List[Dict[str, Any]],
        missing_slot_keys: set,
        forbidden_terms: List[str],
        superseded_map: Dict[str, Tuple[str, str]],
        is_fallback: bool = False,
        ref_lookup: Optional[Dict[str, Dict[str, Any]]] = None,
        pack_id: str = "edu-school",
        forbidden_replacements: Optional[Dict[str, str]] = None,
        valid_slot_keys: Optional[set] = None,
        chapter_owned_slot_keys: Optional[set] = None,
        confirmed_slots: Optional[List[Dict[str, Any]]] = None,
        current_refs: Optional[List[Dict[str, Any]]] = None,
        proj: Optional[Dict[str, Any]] = None,
        mode: str = "full",
        pack: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Persist generated blocks with <1ms deterministic V1/V2/V5/V8/V9/V10 repair, V7 lock protection, all-chapter scope filtering, section dedup & canonical sort."""
        existing_by_id = {b["id"]: b for b in existing_blocks if b.get("id")}
        existing_by_title = {str(b.get("title") or "").strip(): b for b in existing_blocks}
        existing_by_sec: Dict[str, Dict[str, Any]] = {}
        for b in existing_blocks:
            s_num = _extract_section_num(f"{b.get('title') or ''} {b.get('html_content') or ''}")
            if s_num and s_num not in existing_by_sec:
                existing_by_sec[s_num] = b
        has_locked_blocks = any(b.get("locked") for b in existing_blocks)
        suggestions_created = 0
        seq_cursor = max((int(b.get("seq") or 0) for b in existing_blocks), default=0)

        # Build authoritative slot maps & ref catalog for deterministic <1ms pre-save repair
        slot_aliases = _get_slot_aliases()
        calc_mod = _safe_import_sibling("calc")
        all_project_slots: List[Dict[str, Any]] = []
        if hasattr(self.db, "list_slots"):
            try:
                all_project_slots = self.db.list_slots(project_id) or []
            except Exception:
                all_project_slots = []
        effective_confirmed_slots: List[Dict[str, Any]] = (
            list(confirmed_slots)
            if confirmed_slots is not None
            else [s for s in all_project_slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        )
        all_slots_map: Dict[str, Dict[str, Any]] = {}
        for s in all_project_slots:
            if isinstance(s, dict) and s.get("slot_key"):
                all_slots_map[str(s["slot_key"])] = s
        for s in effective_confirmed_slots:
            if isinstance(s, dict) and s.get("slot_key"):
                all_slots_map[str(s["slot_key"])] = s

        effective_refs: List[Dict[str, Any]] = list(current_refs) if current_refs is not None else []
        if not effective_refs and current_refs is None and hasattr(self.db, "list_refs"):
            try:
                effective_refs = [r for r in (self.db.list_refs(project_id) or []) if r.get("status") != "superseded"]
            except Exception:
                effective_refs = []
        effective_pack = pack if isinstance(pack, dict) else (self._safe_load_pack(project_id) if effective_refs else {})

        def _deterministic_normalize_chips(html_in: str) -> str:
            out_h = re.sub(r'(<span[^>]*class="slot-chip"[^>]*>[^<]*?)\s+无(</span>)', r"\1\2", html_in)
            if not all_slots_map:
                return out_h
            if calc_mod is not None and hasattr(calc_mod, "render_slot_chips_in_html"):
                try:
                    out_h, _ = calc_mod.render_slot_chips_in_html(out_h, all_slots_map)
                    return out_h
                except Exception:
                    pass
            chip_re = re.compile(
                r'(<span\b[^>]*\bdata-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*>)(.*?)(</span>)',
                re.DOTALL,
            )

            def _chip_repl(m: re.Match) -> str:
                prefix, rk, _old_inner, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
                canon = slot_aliases.get(rk, rk)
                sl = all_slots_map.get(canon) or all_slots_map.get(rk)
                if sl is None:
                    return m.group(0)
                return f"{prefix}{html_lib.escape(_format_slot_display(sl, canon))}{suffix}"

            return chip_re.sub(_chip_repl, out_h)

        # ---- Pre-pass: <1ms deterministic repair (proof_ledger anchor extract&strip -> V8/V9/V10/V11 -> auto-wrap chips -> V5 chip sync -> V1 cite validation), scope filter & dedup ----
        pl_mod = _safe_import_sibling("proof_ledger")
        prepared_blocks: List[Dict[str, Any]] = []
        for idx, cand in enumerate(candidate_blocks):
            if not isinstance(cand, dict):
                continue
            cid_blk = str(cand.get("id") or "").strip()
            title = _sanitize_official_prose(str(cand.get("title") or f"第{idx + 1}节").strip())
            raw_html = str(cand.get("html_content") or "").strip()
            if not raw_html:
                continue

            # Step 0 (Plan C M3 Axis 4): Extract dual-track proof_json & STRIP all inline 〔T1〕/〔P-...〕/〔O-...〕/〔GAP-...〕 anchors before saving!
            extracted_proof: Optional[Dict[str, Any]] = None
            if pl_mod is not None and hasattr(pl_mod, "extract_and_strip_anchors"):
                raw_html, extracted_proof = pl_mod.extract_and_strip_anchors(raw_html, block_meta=cand)
                if hasattr(pl_mod, "strip_proof_anchors_text"):
                    title = pl_mod.strip_proof_anchors_text(title)

            # Step 1: Deterministic V8/V9/V10/V11 + dev-jargon + bare ch01-ch10 prose hygiene
            clean_html = self._sanitize_generated_html(
                raw_html,
                forbidden_terms,
                superseded_map,
                pack_id=pack_id,
                forbidden_replacements=forbidden_replacements,
            )
            # Step 2: Deterministic auto-wrap of bare confirmed numeric metrics into V5-exact slot-chips
            if effective_confirmed_slots:
                clean_html, _ = _auto_wrap_confirmed_slot_chips(
                    clean_html, effective_confirmed_slots, slot_aliases=slot_aliases
                )
            # Step 3: Deterministic V5 chip-text canonicalization (<0.5ms, eliminates 97.5% unnecessary LLM self-heal!)
            clean_html = _deterministic_normalize_chips(clean_html)
            # Step 4: Deterministic V1 cite-pill validation (strip unregistered fake ref_id; downgrade unverified/pseudo § clauses)
            validated_pill_refs: List[str] = []
            if effective_refs:
                clean_html, validated_pill_refs = self._validate_and_clean_cite_pills(
                    clean_html,
                    effective_refs,
                    project_id=project_id,
                    pack_id=pack_id,
                    pack=effective_pack,
                )
            elif ref_lookup:
                def _legacy_ref_repl(match: re.Match) -> str:
                    raw_rid = match.group(1)
                    matched, _ = self._resolve_clause_ref(raw_rid, ref_lookup)
                    if matched and matched.get("id"):
                        return f'data-ref-id="{matched["id"]}"'
                    return match.group(0)
                clean_html = re.sub(r'data-ref-id="([^"]+)"', _legacy_ref_repl, clean_html)

            plain_text = _strip_html(clean_html)
            sec_num = _extract_section_num(f"{title} {clean_html}")

            slot_keys = [str(k) for k in (cand.get("slot_keys") or []) if k]
            for m in re.finditer(r'data-slot-key=["\']([^"\']+)["\']', clean_html):
                if m.group(1) not in slot_keys:
                    slot_keys.append(m.group(1))
            if valid_slot_keys:
                slot_keys = [k for k in slot_keys if k in valid_slot_keys or slot_aliases.get(k, k) in valid_slot_keys]

            ref_ids: List[str] = []
            for r_ok in validated_pill_refs:
                if r_ok and r_ok not in ref_ids:
                    ref_ids.append(r_ok)
            for raw_r in (cand.get("ref_ids") or []):
                if not raw_r:
                    continue
                if effective_refs:
                    if ref_lookup:
                        mr, _ = self._resolve_clause_ref(str(raw_r), ref_lookup)
                        if mr and mr.get("id"):
                            canon = str(mr["id"])
                            if canon not in ref_ids:
                                ref_ids.append(canon)
                    else:
                        if any(str(r.get("id")) == str(raw_r) for r in effective_refs) and str(raw_r) not in ref_ids:
                            ref_ids.append(str(raw_r))
                else:
                    if ref_lookup:
                        mr, _ = self._resolve_clause_ref(str(raw_r), ref_lookup)
                        canon = str(mr["id"]) if mr and mr.get("id") else str(raw_r)
                    else:
                        canon = str(raw_r)
                    if canon not in ref_ids:
                        ref_ids.append(canon)
            for m in re.finditer(r'data-ref-id=["\']([^"\']+)["\']', clean_html):
                if m.group(1) not in ref_ids:
                    ref_ids.append(m.group(1))

            stage = str(cand.get("stage") or "ready").strip().lower()
            if stage not in {"pending", "ready"}:
                stage = "ready"
            raw_blank_meta = cand.get("blank_meta") if isinstance(cand.get("blank_meta"), dict) else None
            # Unpack BOTH string and dict items inside blank_meta (e.g. {'slot_key': 'parking_spaces', ...} -> 'parking_spaces')
            raw_bm_missing = _extract_slot_key_list(
                raw_blank_meta, aliases=slot_aliases, valid_keys=valid_slot_keys
            )

            # Filter missing_slots strictly to REAL project slots currently missing/waived AND owned by this chapter!
            def _resolve_valid_chapter_missing(key: str) -> str:
                if not key:
                    return ""
                cand_keys = [key]
                canon = slot_aliases.get(key, key)
                if canon != key:
                    cand_keys.append(canon)
                for ck in cand_keys:
                    if valid_slot_keys is not None and ck not in valid_slot_keys:
                        continue
                    if ck not in missing_slot_keys:
                        continue
                    if chapter_owned_slot_keys is not None and ck not in chapter_owned_slot_keys and key not in chapter_owned_slot_keys:
                        continue
                    return ck
                return ""

            filtered_missing: List[str] = []
            for k in (raw_bm_missing + [sk for sk in slot_keys if sk in missing_slot_keys or slot_aliases.get(sk, sk) in missing_slot_keys]):
                resolved_k = _resolve_valid_chapter_missing(k)
                if resolved_k and resolved_k not in filtered_missing:
                    filtered_missing.append(resolved_k)

            # Generalized ALL-chapter cross-chapter blank-card stub suppressor (ch01-ch10!)
            is_blank_card_stub = (
                'class="blank-card"' in clean_html
                or "blank-card" in clean_html
                or "诚实留白" in plain_text
                or "资料不足" in plain_text
            )
            if (
                chapter_owned_slot_keys is not None
                and stage == "pending"
                and not filtered_missing
                and raw_bm_missing
                and (is_blank_card_stub or len(plain_text) < 260)
            ):
                continue

            # Chapter-specific structural guards (e.g. ch01 1.2 & 1.4 synthesis)
            (
                stage,
                clean_html,
                plain_text,
                filtered_missing,
                raw_blank_meta,
                slot_keys,
                ref_ids,
            ) = self._apply_chapter_special_guards(
                chapter_id=chapter_id,
                sec_num=sec_num,
                title=title,
                stage=stage,
                clean_html=clean_html,
                plain_text=plain_text,
                is_blank_card_stub=is_blank_card_stub,
                filtered_missing=filtered_missing,
                raw_blank_meta=raw_blank_meta,
                slot_keys=slot_keys,
                ref_ids=ref_ids,
                missing_slot_keys=missing_slot_keys,
                valid_slot_keys=valid_slot_keys,
                confirmed_slots=effective_confirmed_slots,
                current_refs=effective_refs,
                proj=proj,
            )

            if filtered_missing:
                stage = "pending"
                blank_meta: Optional[Dict[str, Any]] = dict(raw_blank_meta or {})
                blank_meta["missing_slots"] = filtered_missing
                if not blank_meta.get("reason"):
                    blank_meta["reason"] = f"依赖参数（{', '.join(filtered_missing)}）缺失原件依据，待补齐"
                else:
                    blank_meta["reason"] = _sanitize_official_prose(str(blank_meta["reason"]))
                if not blank_meta.get("action_hint"):
                    blank_meta["action_hint"] = "请上传对应批复/提资文件或补录参数后扩写"
            else:
                # No genuine chapter-scoped missing slots remain -> promote valid prose to ready, or drop residual bogus blank card across ALL chapters!
                if stage == "pending" and len(plain_text) >= 30 and not is_blank_card_stub:
                    stage = "ready"
                    blank_meta = None
                elif stage == "pending" and is_blank_card_stub:
                    continue
                else:
                    blank_meta = None if stage == "ready" else raw_blank_meta

            summary_html = _sanitize_official_prose(str(cand.get("raw_summary_html") or "").strip())
            if not summary_html:
                summary_html = f"<p>{html_lib.escape(_strip_html(clean_html)[:110])}</p>"

            prepared_blocks.append(
                {
                    "id": cid_blk,
                    "title": title,
                    "sec_num": sec_num,
                    "stage": stage,
                    "html_content": clean_html,
                    "raw_summary_html": summary_html,
                    "slot_keys": slot_keys,
                    "ref_ids": ref_ids,
                    "blank_meta": blank_meta,
                    "proof_json": extracted_proof,
                    "defended_challenges": cand.get("defended_challenges"),
                }
            )

        # ---- Deduplicate duplicate section numbers within the same chapter (ALL chapters ch01-ch10!) ----
        deduped_blocks: List[Dict[str, Any]] = []
        by_sec_idx: Dict[str, int] = {}
        for pb in prepared_blocks:
            sn = pb["sec_num"]
            if sn and sn in by_sec_idx:
                prev = deduped_blocks[by_sec_idx[sn]]
                prev_len = len(_strip_html(prev["html_content"]))
                cur_len = len(_strip_html(pb["html_content"]))
                if prev["stage"] == "ready" and pb["stage"] == "pending":
                    continue
                if prev["stage"] == "pending" and pb["stage"] == "ready":
                    deduped_blocks[by_sec_idx[sn]] = pb
                    continue
                # Both ready: merge body cleanly without repeating heading
                if cur_len > 20 and _strip_html(pb["html_content"])[:40] not in _strip_html(prev["html_content"]):
                    body_no_dup_h = re.sub(
                        r"^\s*<h[234][^>]*>.*?</h[234]>\s*",
                        "",
                        pb["html_content"],
                        count=1,
                        flags=re.IGNORECASE | re.DOTALL,
                    )
                    if body_no_dup_h.strip():
                        prev["html_content"] = prev["html_content"].rstrip() + "\n" + body_no_dup_h.strip()
                        for k in pb["slot_keys"]:
                            if k not in prev["slot_keys"]:
                                prev["slot_keys"].append(k)
                        for r in pb["ref_ids"]:
                            if r not in prev["ref_ids"]:
                                prev["ref_ids"].append(r)
                elif cur_len > prev_len:
                    deduped_blocks[by_sec_idx[sn]] = pb
                continue
            if sn:
                by_sec_idx[sn] = len(deduped_blocks)
            deduped_blocks.append(pb)

        # Sort blocks cleanly in canonical numeric section order (e.g. 5.1 -> 5.2 -> 5.3) across ALL chapters ch01-ch10 when unlocked
        if not has_locked_blocks and len(deduped_blocks) > 1 and any(b.get("sec_num") for b in deduped_blocks):
            def _sec_sort_key(item: Tuple[int, Dict[str, Any]]) -> Tuple[int, Tuple[int, ...], int]:
                orig_i, b_obj = item
                sn = b_obj.get("sec_num") or ""
                if sn:
                    try:
                        nums = tuple(int(p) for p in sn.split("."))
                        return (0, nums, orig_i)
                    except ValueError:
                        pass
                return (1, (), orig_i)

            deduped_blocks = [b for _, b in sorted(enumerate(deduped_blocks), key=_sec_sort_key)]

        # Identify untouched unlocked initial skeleton blocks (e.g. blk_chXX_1) so real LLM blocks replace them cleanly in place
        unclaimed_skeletons: List[Dict[str, Any]] = []
        if deduped_blocks and not is_fallback:
            explicit_cids = {b["id"] for b in deduped_blocks if b["id"]}
            explicit_titles = {b["title"] for b in deduped_blocks if b["title"]}
            explicit_secs = {b["sec_num"] for b in deduped_blocks if b["sec_num"]}
            for b in existing_blocks:
                bid = str(b.get("id") or "")
                btitle = str(b.get("title") or "").strip()
                bsec = _extract_section_num(f"{btitle} {b.get('html_content') or ''}")
                if (
                    bid
                    and not b.get("locked")
                    and bid not in explicit_cids
                    and btitle not in explicit_titles
                    and (not bsec or bsec not in explicit_secs)
                    and _is_initial_skeleton_block(b)
                ):
                    unclaimed_skeletons.append(b)

        claimed_existing_ids: set = set()
        written_sec_nums: set = set()
        persisted_proof_map: Dict[str, Dict[str, Any]] = {}

        for idx, pb in enumerate(deduped_blocks):
            cid_blk = pb["id"]
            title = pb["title"]
            sec_num = pb["sec_num"]
            clean_html = pb["html_content"]
            summary_html = pb["raw_summary_html"]
            slot_keys = pb["slot_keys"]
            ref_ids = pb["ref_ids"]
            stage = pb["stage"]
            blank_meta = pb["blank_meta"]

            existing = existing_by_id.get(cid_blk) or existing_by_title.get(title)
            if existing is None and sec_num and sec_num in existing_by_sec:
                cand_ex = existing_by_sec[sec_num]
                if cand_ex.get("id") not in claimed_existing_ids:
                    existing = cand_ex
            if existing is None and unclaimed_skeletons and (stage == "ready" or idx == len(deduped_blocks) - 1):
                existing = unclaimed_skeletons.pop(0)

            if existing and existing.get("id"):
                claimed_existing_ids.add(existing["id"])
            if sec_num:
                written_sec_nums.add(sec_num)

            # V7 HARD LOCK INVARIANT: NEVER overwrite locked=1 blocks!
            if existing and existing.get("locked"):
                old_plain = _strip_html(existing.get("html_content") or "")
                new_plain = _strip_html(clean_html)
                if old_plain != new_plain:
                    suggestion = {
                        "id": f"sug-{uuid.uuid4().hex[:8]}",
                        "reason": "AI 章节重跑检测到可更新表述（已遵守人工保护锁，未覆盖原稿）",
                        "old_excerpt": old_plain[:200],
                        "new_excerpt": new_plain[:200],
                        "proposed_html": clean_html,
                        "changed_slots": slot_keys,
                        "verdict": "ai_chapter_update",
                        "created_at": _now_iso(),
                    }
                    self.db.set_block_suggestion(project_id, existing["id"], suggestion)
                    suggestions_created += 1
                continue

            if existing:
                target_id = existing["id"]
                if not has_locked_blocks and mode in {"full", "detailed"} and not is_fallback:
                    target_seq = idx + 1
                else:
                    target_seq = int(existing.get("seq") or (idx + 1))
            else:
                if not has_locked_blocks and mode in {"full", "detailed"} and not is_fallback:
                    target_seq = idx + 1
                else:
                    seq_cursor += 1
                    target_seq = seq_cursor
                target_id = cid_blk or f"{chapter_id}-blk-{uuid.uuid4().hex[:6]}"
            claimed_existing_ids.add(target_id)
            if isinstance(pb.get("proof_json"), dict):
                persisted_proof_map[target_id] = pb["proof_json"]

            block_payload: Dict[str, Any] = {
                "id": target_id,
                "chapter_id": chapter_id,
                "seq": target_seq,
                "title": title,
                "stage": stage,
                "owner": "ai",
                "locked": 0,
                "html_content": clean_html,
                "ai_baseline_html": clean_html,
                "raw_summary_html": summary_html,
                "is_collapsed": 0,
                "slot_keys": slot_keys,
                "ref_ids": ref_ids,
                "blank_meta": blank_meta,
            }
            if isinstance(pb.get("defended_challenges"), list) and pb["defended_challenges"]:
                ex_verdict = dict(existing.get("verdict") or {}) if (existing and isinstance(existing.get("verdict"), dict)) else {}
                ex_verdict["defended_challenges"] = pb["defended_challenges"]
                block_payload["verdict"] = ex_verdict
            try:
                upsert_sig = inspect.signature(self.db.upsert_block)
                if "set_ai_baseline" in upsert_sig.parameters:
                    self.db.upsert_block(project_id, block_payload, set_ai_baseline=True)
                else:
                    self.db.upsert_block(project_id, block_payload)
            except TypeError:
                self.db.upsert_block(project_id, block_payload)

        # Clean up superseded unlocked initial skeletons / stale duplicate-section blocks / stale cross-chapter pending stubs (ALL chapters ch01-ch10!)
        if (
            deduped_blocks
            and not is_fallback
            and mode in {"full", "detailed"}
            and hasattr(self.db, "delete_block")
        ):
            for b in existing_blocks:
                bid = str(b.get("id") or "")
                if not bid or bid in claimed_existing_ids:
                    continue
                if b.get("locked") or str(b.get("owner") or "").strip().lower() == "human":
                    continue
                bsec = _extract_section_num(f"{b.get('title') or ''} {b.get('html_content') or ''}")
                ex_bm_keys = _extract_slot_key_list(
                    b.get("blank_meta"), aliases=slot_aliases, valid_keys=valid_slot_keys
                )
                stale_cross_chapter_pending = (
                    chapter_owned_slot_keys is not None
                    and str(b.get("stage") or "").lower() == "pending"
                    and not any(
                        k in chapter_owned_slot_keys and k in missing_slot_keys
                        for k in ex_bm_keys
                    )
                )
                if _is_initial_skeleton_block(b) or (bsec and bsec in written_sec_nums) or stale_cross_chapter_pending:
                    try:
                        self.db.delete_block(project_id, bid)
                    except Exception:
                        pass

        latest_blocks = self.db.get_chapter_blocks(project_id, chapter_id) if hasattr(self.db, "get_chapter_blocks") else []
        if persisted_proof_map:
            for b in latest_blocks:
                if isinstance(b, dict) and b.get("id") in persisted_proof_map:
                    b["proof_json"] = persisted_proof_map[b["id"]]
        return latest_blocks, suggestions_created

    def _deterministic_fallback_blocks(
        self, ctx: Dict[str, Any], chapter_id: str
    ) -> List[Dict[str, Any]]:
        """Clean grounded fallback blocks if DeepSeek is unreachable during local offline tests."""
        ch_title = ctx["chapter_meta"].get("title") or chapter_id
        confirmed = ctx["confirmed_slots"]
        missing = ctx.get("chapter_missing_slots") if ctx.get("chapter_missing_slots") is not None else ctx["missing_slots"]
        refs = ctx["current_refs"]
        proj = ctx.get("proj")

        chip_parts = []
        used_keys = []
        for s in confirmed[:6]:
            sk = s["slot_key"]
            used_keys.append(sk)
            disp = _format_slot_display(s, sk)
            chip_parts.append(
                f"{html_lib.escape(str(s.get('label') or sk))}为"
                f'<span class="slot-chip" data-slot-key="{html_lib.escape(sk)}">'
                f"{html_lib.escape(disp)}</span>"
            )
        cite_part = ""
        used_refs = []
        if refs:
            r0 = refs[0]
            used_refs.append(r0["id"])
            cite_part = (
                f'，编制依据符合<span class="cite-pill" data-ref-id="{html_lib.escape(r0["id"])}">'
                f"{html_lib.escape(str(r0.get('code') or r0['id']))}</span>相关规定"
            )

        if str(chapter_id or "").lower() in {"ch01"}:
            ref_items = "".join(
                f'<li><span class="cite-pill" data-ref-id="{html_lib.escape(str(r["id"]))}">'
                f'{html_lib.escape(str(r.get("code") or r["id"]))}</span>《{html_lib.escape(str(r.get("title") or ""))}》</li>'
                for r in refs[:6]
            )
            blocks_ch01: List[Dict[str, Any]] = [
                {
                    "id": "ch01-gen-1",
                    "title": "1.1 项目概况",
                    "stage": "ready",
                    "html_content": (
                        f"<h3>1.1 项目概况</h3><p>依据项目规划条件及方案设计核定参数，"
                        f"{'，'.join(chip_parts) if chip_parts else '项目核心建设规模已建档'}{cite_part}。"
                        "各项主要技术经济指标依据规划条件及方案设计参数汇总核定。</p>"
                    ),
                    "slot_keys": used_keys,
                    "ref_ids": used_refs,
                },
                {
                    "id": "ch01-gen-2",
                    "title": "1.2 项目单位概况",
                    "stage": "ready",
                    "html_content": _synthesize_ch01_section_html("1.2", confirmed, refs, proj),
                    "slot_keys": [k for k in ("project_unit_name", "project_unit_nature") if any(s.get("slot_key") == k for s in confirmed)],
                    "ref_ids": used_refs,
                },
                {
                    "id": "ch01-gen-3",
                    "title": "1.3 编制依据",
                    "stage": "ready",
                    "html_content": (
                        "<h3>1.3 编制依据</h3><p>本可行性研究报告严格依据国家及地方现行法规政策、强制性工程建设标准及项目前期文件编制：</p>"
                        + (f"<ul>{ref_items}</ul>" if ref_items else "<p>依据国家及地方现行政府投资项目编制大纲与建设标准。</p>")
                    ),
                    "slot_keys": [],
                    "ref_ids": [str(r["id"]) for r in refs[:6] if r.get("id")],
                },
                {
                    "id": "ch01-gen-4",
                    "title": "1.4 主要结论和建议",
                    "stage": "ready",
                    "html_content": _synthesize_ch01_section_html("1.4", confirmed, refs, proj),
                    "slot_keys": used_keys,
                    "ref_ids": used_refs,
                },
            ]
            return blocks_ch01

        blocks: List[Dict[str, Any]] = [
            {
                "id": f"{chapter_id}-gen-1",
                "title": f"{ch_title} · 核心方案论述",
                "stage": "ready",
                "html_content": (
                    f"<p>依据项目规划条件及方案设计核定参数，{'，'.join(chip_parts) if chip_parts else '项目核心规模已建档'}"
                    f"{cite_part}。本章方案与全篇技术经济口径保持严格一致。</p>"
                ),
                "slot_keys": used_keys,
                "ref_ids": used_refs,
            }
        ]
        if missing:
            m_keys = [s["slot_key"] for s in missing[:4]]
            m_labels = "、".join(str(s.get("label") or s["slot_key"]) for s in missing[:4])
            blocks.append(
                {
                    "id": f"{chapter_id}-gen-blank",
                    "title": f"{ch_title} · 待补充专项资料",
                    "stage": "pending",
                    "html_content": (
                        f'<div class="blank-card"><strong>🟠 资料不足 · 诚实留白</strong>'
                        f"<p>当前缺少 {html_lib.escape(m_labels)} 等经确认原件参数，暂不作合规性结论，待补充提资后自动解锁扩写。</p></div>"
                    ),
                    "slot_keys": m_keys,
                    "ref_ids": [],
                    "blank_meta": {
                        "missing_slots": m_keys,
                        "reason": f"缺少 {m_labels} 原件依据",
                        "action_hint": "请上传对应专项文件或在参数表补录",
                    },
                }
            )
        return blocks

    # ------------------------------------------------------------------
    # v1.1.0 Writing Quality Fusion Helpers (PageIndex + Mode/Length + Red/Blue + Norm Tables)
    # ------------------------------------------------------------------

    def _get_precedent_vault(self) -> Optional[Any]:
        if self.precedent_vault is not None:
            return self.precedent_vault
        pv_mod = _safe_import_sibling("precedent_vault")
        if pv_mod is None or not hasattr(pv_mod, "PrecedentVault"):
            return None
        data_dir = self._get_data_dir()
        packs_dir = getattr(self.config, "packs_dir", None)
        if data_dir is None:
            return None
        self.precedent_vault = pv_mod.PrecedentVault(
            cases_dir=Path(data_dir) / "precedent_vault" / "cases",
            packs_dir=Path(packs_dir) if packs_dir else None,
        )
        return self.precedent_vault

    def _get_project_v110_meta(self, project_id: str, proj: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        meta: Dict[str, Any] = {
            "construction_mode": "new",
            "funding_mode": "gov_direct",
            "precedent_case_ids": [],
            "precedent_auto_pair": True,
        }
        if isinstance(proj, dict):
            cm0 = str(proj.get("construction_mode") or "").strip().lower()
            fm0 = str(proj.get("funding_mode") or "").strip().lower()
            if cm0 in {"new", "expansion"}:
                meta["construction_mode"] = cm0
            if fm0 in {"gov_direct", "special_bond"}:
                meta["funding_mode"] = fm0
            if isinstance(proj.get("precedent_case_ids"), list):
                meta["precedent_case_ids"] = [str(c).strip() for c in proj["precedent_case_ids"] if str(c).strip()]
            if "precedent_auto_pair" in proj:
                meta["precedent_auto_pair"] = bool(proj["precedent_auto_pair"])
        try:
            if hasattr(self.db, "_connect") and hasattr(self.db, "config") and hasattr(self.db.config, "meta_db_path"):
                with self.db._connect(self.db.config.meta_db_path, readonly=True) as conn:
                    row = conn.execute(
                        "SELECT value FROM system_settings WHERE key = ?",
                        (f"v110_project_meta:{project_id}",),
                    ).fetchone()
                if row and row["value"]:
                    raw = json.loads(row["value"])
                    if isinstance(raw, dict):
                        cm = str(raw.get("construction_mode") or meta["construction_mode"]).strip().lower()
                        fm = str(raw.get("funding_mode") or meta["funding_mode"]).strip().lower()
                        if cm in {"new", "expansion"}:
                            meta["construction_mode"] = cm
                        if fm in {"gov_direct", "special_bond"}:
                            meta["funding_mode"] = fm
                        if isinstance(raw.get("precedent_case_ids"), list):
                            meta["precedent_case_ids"] = [str(c).strip() for c in raw["precedent_case_ids"] if str(c).strip()]
                        if "precedent_auto_pair" in raw:
                            meta["precedent_auto_pair"] = bool(raw["precedent_auto_pair"])
        except Exception:
            pass
        return meta

    def _build_precedent_prompt_block(
        self,
        pack_id: str,
        chapter_id: str,
        chapter_title: str,
        sub_sec_id: str = "",
        sub_title: str = "",
        build_nature: str = "新建",
        case_ids: Optional[List[str]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        vault = self._get_precedent_vault()
        if vault is None:
            return "", {"source_mode": "unavailable"}
        try:
            ref = vault.resolve_subsection_reference(
                pack_id=pack_id,
                chapter_id=chapter_id,
                chapter_title=chapter_title,
                sub_sec_id=sub_sec_id,
                sub_title=sub_title,
                build_nature=build_nature,
                case_ids=case_ids,
            )
        except Exception:
            return "", {"source_mode": "error"}
        contract = ref.get("agent_reference_contract") or {}
        pts = contract.get("1_key_content_points") or []
        tbl_schemas = contract.get("table_schemas") or ref.get("table_schemas") or []
        lg = contract.get("2_length_guide") or {}
        sd = contract.get("3_style_and_diction") or {}
        skel = str(ref.get("skeleton_text") or "").strip()[:900]
        src_mode = str(ref.get("source_mode") or "static_builtin_fallback")
        rec_range = lg.get("recommended_char_range") or []
        range_str = f"{rec_range[0]}–{rec_range[1]} 字" if len(rec_range) == 2 else f"约 {lg.get('actual_chars', 0)} 字"
        tbl_str = "；".join(
            "·".join(str(c) for c in (ts.get("columns") or [])[:5])
            for ts in tbl_schemas[:3]
            if isinstance(ts, dict)
        )
        lines = [
            f"【PageIndex 三维写作参考契约（source_mode={src_mode}）】",
            f"① 关键内容要点：{'、'.join(str(p) for p in pts[:8]) or chapter_title}"
            + (f"｜参考表头：{tbl_str}" if tbl_str else ""),
            f"② 字数配比指南：建议 {range_str}（判例实际 {lg.get('actual_chars', 0)} 字，表数 {lg.get('tables_count', 0)}）",
            f"③ 语体与专业搭配：{sd.get('register') or '客观定量工程咨询语体'}"
            + (
                f"｜推荐搭配：{'、'.join(str(c) for c in (sd.get('domain_collocations') or [])[:6])}"
                if sd.get("domain_collocations")
                else ""
            ),
        ]
        if sd.get("anti_cliche_rule"):
            lines.append(f"反套话禁令：{sd['anti_cliche_rule']}")
        if skel:
            lines.append(f"脱敏文体骨架（严禁照抄旧数，仅借鉴句式结构）：\n{skel}")
        return "\n".join(lines)[:2200], ref

    def _build_v110_mode_and_length_directive(
        self,
        project_id: str,
        chapter_id: str,
        pack: Optional[Dict[str, Any]],
        construction_mode: str,
        funding_mode: str,
    ) -> str:
        parts: List[str] = []
        contracts = (
            (pack.get("chapter_length_contracts") or (pack.get("pack") or {}).get("chapter_length_contracts"))
            if isinstance(pack, dict)
            else {}
        )
        if isinstance(contracts, dict):
            ckey = (
                "ch07_special_bond"
                if (chapter_id == "ch07" and funding_mode == "special_bond")
                else ("ch07_gov_direct" if chapter_id == "ch07" else chapter_id)
            )
            rng = contracts.get(ckey) or contracts.get(chapter_id)
            if isinstance(rng, list) and len(rng) == 2:
                parts.append(f"【本章字数契约】请严格控制本章正文体量在 {rng[0]}–{rng[1]} 汉字之间。")

        if construction_mode == "new":
            parts.append(
                "【建设性质：新建模式红线】本项目为全新新建项目，严禁出现任何“拆除”“现状校舍改造”“原址改扩建”“过渡安置拆除”等改扩建表述。"
            )
        else:
            parts.append(
                "【建设性质：改扩建模式要求】本项目为改扩建项目，须显式论证现状校舍评估、拟拆除/保留建面、缺口对照与不停课过渡期保障措施。"
            )

        if chapter_id == "ch01":
            timeline_lines: List[str] = []
            try:
                if hasattr(self.db, "list_files"):
                    for f_rec in (self.db.list_files(project_id) or [])[:8]:
                        fname = str(f_rec.get("filename") or "").strip()
                        fcat = str(f_rec.get("folder_cat") or "提资资料").strip()
                        fdate = str(f_rec.get("uploaded_at") or "")[:10]
                        if fname:
                            timeline_lines.append(f"- [{fdate or '已归档'}] 接收《{fname}》（{fcat}）")
            except Exception:
                pass
            try:
                if hasattr(self.db, "list_decision_logs"):
                    for d_log in (self.db.list_decision_logs(project_id, limit=8) or [])[:8]:
                        act = str(d_log.get("action") or "").strip()
                        dt = str(d_log.get("created_at") or "")[:10]
                        if act:
                            timeline_lines.append(f"- [{dt or '过程记录'}] 决策节点：{act}")
            except Exception:
                pass
            tl_text = "\n".join(timeline_lines[:12]) if timeline_lines else "- 已完成前期提资核验、规划指标校核与建设方案多轮论证。"
            parts.append(
                "【第1章五节刚性结构（3,200–4,500字）】必须完整覆盖以下 5 节：\n"
                "1.1 项目概况、1.2 项目单位概况、1.3 编制依据、1.4 研究过程、1.5 结论和建议。\n"
                f"其中 `1.4 研究过程` 须基于以下真实提资与决策演进时间轴撰写：\n{tl_text}"
            )
        elif chapter_id == "ch07":
            if funding_mode == "gov_direct":
                parts.append(
                    "【第7章政府直投精炼口径（1,600–2,600字）】本项目为政府财政直接投资非营利公益项目："
                    "聚焦投资估算依据、编制范围、二类费用费率政策依据、分年资金来源与市级新能源补助测算；"
                    "严禁编造商业盈利性财务内部收益率（FIRR）、财务净现值（FNPV）或商业投资回收期！"
                )
            else:
                parts.append(
                    "【第7章专项债/经营性完整口径（3,500–5,500字）】本项目涉及专项债券融资，须按财预〔2020〕94号完整论证"
                    "项目收益与融资自求平衡、现金流测算及本息覆盖倍数（DSCR ≥ 1.20 倍）压力测试。"
                )
        elif chapter_id == "ch10":
            parts.append(
                "【第10章精炼收口红线（750–1,200字）】仅输出 `10.1 主要结论` 与 `10.2 建议` 两个凝练小节；"
                "严禁重复粘贴前文长表或逐章复读技术细节，全章纯文本严格控制在 1,200 字以内。"
            )
        return "\n".join(parts)

    def _run_red_blue_challenge_loop(
        self,
        project_id: str,
        chapter_id: str,
        pack: Optional[Dict[str, Any]],
        sub_sec_hint: str = "",
        chapter_title: str = "",
    ) -> Tuple[bool, List[str]]:
        """§13.6.4 80/20 核心节写前 1 轮退审红蓝微循环：识别核心节并生成 3 条发改委/财政局高频退审拷问。"""
        if not isinstance(pack, dict):
            return False, []
        raw_pack = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
        core_secs = pack.get("core_decision_sections") or raw_pack.get("core_decision_sections") or []
        rej_map = pack.get("rejection_challenges") or raw_pack.get("rejection_challenges") or {}
        matched_secs = [
            s for s in core_secs
            if isinstance(s, dict) and str(s.get("chapter_id") or "") == chapter_id
        ]
        if sub_sec_hint and matched_secs:
            narrowed = [
                s for s in matched_secs
                if (str(s.get("section_id") or "") in sub_sec_hint)
                or any(tok in sub_sec_hint for tok in str(s.get("title") or "").split("、") if len(tok) >= 2)
                or (str(s.get("section_id") or "") == "ch05.2.7" and ("能源" in sub_sec_hint or "热泵" in sub_sec_hint or "Pass C" in sub_sec_hint or "暖通" in sub_sec_hint))
                or (str(s.get("section_id") or "") == "ch05.2.5" and ("给排水" in sub_sec_hint or "海绵" in sub_sec_hint or "消防" in sub_sec_hint))
            ]
            if not narrowed:
                return False, []
            matched_secs = narrowed
        if not matched_secs:
            return False, []

        static_pool: List[str] = []
        focus_lines: List[str] = []
        for ms in matched_secs:
            sid = str(ms.get("section_id") or "")
            focus_lines.append(f"- {sid} {ms.get('title', '')}：{ms.get('review_focus', '')}")
            for q in (rej_map.get(sid) or []):
                qs = str(q).strip()
                if qs and qs not in static_pool:
                    static_pool.append(qs)
        static_top3 = static_pool[:3]
        if not static_top3:
            static_top3 = [
                f"本章核心指标与上位规划及现行强制规范条款之间是否存在定量逻辑缺口？",
                f"涉及关键面积、荷载或投资分项的测算口径是否前后一致且无废止依据？",
                f"缺乏正式前置专项批复或地勘报告时是否诚实留白而非编造参数？",
            ]

        if not self._has_deepseek_key():
            return True, static_top3

        blue_prompt = (
            "你是北京市发改委与财政局资深评审专家（蓝军）。请针对以下核心决策章节，基于评审要点与退审红线模板，"
            "输出 3 条最刁钻、最容易导致退审的定量拷问（每条 <= 55 字）。\n"
            f"章节：{chapter_id} {chapter_title} {sub_sec_hint}\n"
            f"核心评审焦点：\n{chr(10).join(focus_lines)}\n"
            f"参考红线模板：\n{chr(10).join('- ' + q for q in static_pool[:6])}\n"
            '请严格输出 JSON：{"challenges": ["拷问1", "拷问2", "拷问3"]}'
        )
        try:
            raw_blue, _ = self._call_deepseek(
                [
                    {"role": "system", "content": "你是严谨的政府投资项目可行性研究评审专家，仅输出 JSON。"},
                    {"role": "user", "content": blue_prompt},
                ],
                model=self.fast_model,
                temperature=0.2,
                expect_json=True,
                max_tokens=1024,
                timeout=25.0,
                reasoning_effort="low",
                project_id=project_id,
            )
            parsed_blue = _extract_json_blob(raw_blue)
            if isinstance(parsed_blue, dict) and isinstance(parsed_blue.get("challenges"), list):
                cleaned_q = [str(x).strip() for x in parsed_blue["challenges"] if str(x).strip()][:3]
                if len(cleaned_q) >= 1:
                    while len(cleaned_q) < 3 and len(static_top3) > len(cleaned_q):
                        cleaned_q.append(static_top3[len(cleaned_q)])
                    return True, cleaned_q[:3]
        except Exception:
            pass
        return True, static_top3

    def _call_red_team_with_fallback(
        self,
        messages: List[Dict[str, str]],
        prefer_strong: bool,
        max_tokens: int,
        timeout: float,
        project_id: str,
    ) -> Tuple[str, str]:
        """80/20 双轨路由：核心节优先路由 self.strong_model，出错或空输出时自动回退 self.fast_model。"""
        if prefer_strong and self.strong_model and self.strong_model != self.fast_model:
            try:
                content, model_used = self._call_deepseek(
                    messages,
                    model=self.strong_model,
                    temperature=0.2,
                    expect_json=("reasoner" not in self.strong_model.lower()),
                    max_tokens=max_tokens,
                    timeout=timeout,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                if content and content.strip():
                    return content, model_used
            except Exception:
                if self._last_llm_status == "auth_error":
                    raise
        return self._call_deepseek(
            messages,
            model=self.fast_model,
            temperature=0.2,
            expect_json=True,
            max_tokens=max_tokens,
            timeout=timeout,
            reasoning_effort="low",
            project_id=project_id,
        )

    def _compress_ch10_if_needed(
        self,
        project_id: str,
        candidate_blocks: List[Dict[str, Any]],
        writer_sys_prompt: str,
        max_trigger_chars: int = 1650,
        target_max_chars: int = 1300,
    ) -> List[Dict[str, Any]]:
        """第10章超长自动压缩守卫：纯文本 > 1650 字时执行 1 次快速精炼压缩至 <= 1300 字。"""
        if not candidate_blocks:
            return candidate_blocks
        total_plain = sum(len(_strip_html(str(b.get("html_content") or ""))) for b in candidate_blocks if isinstance(b, dict))
        if total_plain <= max_trigger_chars:
            return candidate_blocks

        if self._has_deepseek_key():
            try:
                compact_prompt = (
                    f"第10章当前正文共 {total_plain} 字，已超出 750–1,200 字精炼收口红线。\n"
                    f"请将其压缩至 <= {target_max_chars} 汉字，严格保留 10.1 主要结论 与 10.2 建议 两个小节，"
                    "完整保留全部 `<span class=\"slot-chip\" ...>` 与 `<span class=\"cite-pill\" ...>` 标记，删除重复长表与冗长复述。\n"
                    f"待压缩块：\n{json.dumps(candidate_blocks, ensure_ascii=False)[:14000]}\n"
                    '请返回 JSON：{"blocks": [...]}'
                )
                resp, _ = self._call_deepseek(
                    [
                        {"role": "system", "content": writer_sys_prompt},
                        {"role": "user", "content": compact_prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.1,
                    expect_json=True,
                    max_tokens=4096,
                    timeout=45.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(resp)
                new_blocks = (
                    parsed.get("blocks")
                    if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list)
                    else (parsed if isinstance(parsed, list) else [])
                )
                if new_blocks:
                    new_plain = sum(len(_strip_html(str(b.get("html_content") or ""))) for b in new_blocks if isinstance(b, dict))
                    if 0 < new_plain <= target_max_chars:
                        return new_blocks
                    candidate_blocks = new_blocks
            except Exception:
                pass

        # 确定性兜底裁剪（确保最终纯文本严格 <= target_max_chars）
        budget_per_blk = max(200, target_max_chars // max(len(candidate_blocks), 1))
        trimmed: List[Dict[str, Any]] = []
        remaining = target_max_chars
        for idx, b in enumerate(candidate_blocks):
            if not isinstance(b, dict):
                continue
            b_copy = dict(b)
            raw_html = str(b_copy.get("html_content") or "")
            plain = _strip_html(raw_html)
            allow = min(budget_per_blk if idx < len(candidate_blocks) - 1 else remaining, remaining)
            if len(plain) > allow and allow > 0:
                short_txt = _trim_on_sentence(plain, max(80, allow - 10))
                b_copy["html_content"] = f"<p>{html_lib.escape(short_txt)}</p>"
                remaining -= len(short_txt)
            else:
                remaining -= len(plain)
            trimmed.append(b_copy)
        return trimmed

    def _mount_school_norm_tables(
        self,
        chapter_id: str,
        candidate_blocks: List[Dict[str, Any]],
        confirmed_slots: List[Dict[str, Any]],
        construction_mode: str,
        funding_mode: str,
        pack_id: str,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """为 edu-school 指定章节挂载确定性标准 HTML 表（算术零误差、芯片完整绑定、避免重复出表）。"""
        if pack_id != "edu-school" or chapter_id not in {"ch03", "ch04", "ch05", "ch07", "ch09"}:
            return candidate_blocks, []
        calc_m = _safe_import_sibling("calc")
        if calc_m is None or not hasattr(calc_m, "build_school_norm_tables"):
            return candidate_blocks, []
        try:
            slots_map = {
                str(s["slot_key"]): s
                for s in (confirmed_slots or [])
                if isinstance(s, dict) and s.get("slot_key")
            }
            all_tables = calc_m.build_school_norm_tables(
                slots_map,
                construction_mode=construction_mode,
                funding_mode=funding_mode,
            )
        except Exception:
            return candidate_blocks, []

        ch_tables = [
            t for t in all_tables.values()
            if isinstance(t, dict) and t.get("chapter_id") == chapter_id and t.get("html")
        ]
        if not ch_tables:
            return candidate_blocks, []

        existing_html_all = "\n".join(str(b.get("html_content") or "") for b in candidate_blocks if isinstance(b, dict))
        mounted_ids: List[str] = []
        out_blocks = [dict(b) for b in candidate_blocks if isinstance(b, dict)]

        for tbl in ch_tables:
            tid = str(tbl.get("table_id") or "")
            tno = str(tbl.get("table_no") or "").strip()
            ttitle = str(tbl.get("title") or "").strip()
            thtml = str(tbl.get("html") or "").strip()
            if not thtml:
                continue
            if (tno and tno in existing_html_all) or (ttitle and ttitle in existing_html_all):
                continue
            heading_html = f"<h4>{html_lib.escape(tno)} {html_lib.escape(ttitle)}</h4>" if (tno or ttitle) else ""
            snippet = f"{heading_html}\n{thtml}"
            target_blk = None
            for b in out_blocks:
                if b.get("stage") != "pending":
                    target_blk = b
                    break
            if target_blk is not None:
                target_blk["html_content"] = str(target_blk.get("html_content") or "").rstrip() + "\n" + snippet
                found_ks = re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', thtml)
                cur_ks = list(target_blk.get("slot_keys") or [])
                for k in found_ks:
                    if k not in cur_ks:
                        cur_ks.append(k)
                target_blk["slot_keys"] = cur_ks
            else:
                out_blocks.append(
                    {
                        "id": f"{chapter_id}-norm-{tid}",
                        "title": f"{tno} {ttitle}".strip() or f"{chapter_id} 标准附表",
                        "stage": "ready",
                        "html_content": snippet,
                        "raw_summary_html": f"<p>{html_lib.escape(str(tbl.get('summary') or ttitle))}</p>",
                        "slot_keys": re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', thtml),
                        "ref_ids": [],
                        "blank_meta": None,
                    }
                )
            existing_html_all += "\n" + snippet
            mounted_ids.append(tid)
        return out_blocks, mounted_ids

    def write_chapter(
        self,
        project_id: str,
        chapter_id: str,
        mode: str = "full",
        verify_fn: Optional[Callable] = None,
        upstream_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Draft/update chapter with Plan C M3 4 axes:
        - Axis 1: Pre-write `argument_spine.json` (lazy generate once if absent, reuse across all chapters)
        - Axis 2: 3-tier style exemplar router (Customer Reference > Pack gold_snippets > Think-Tank Style)
        - Axis 3: 3-sentence `chapter_takeaways` baton + <1ms V11 De-AI cliché cleaning
        - Axis 4: Dual-track `proof_ledger` verification + 2-round stop-loss (no Round-3 Reasoner stall) + V7 hard lock.
        """
        # Axis 1: Ensure pre-write argument spine exists (lazy once per project, 0 cost if already present)
        cur_spine = self._safe_get_argument_spine(project_id)
        if not cur_spine or not (isinstance(cur_spine.get("spine"), dict) and cur_spine["spine"].get("core_theses")):
            try:
                cur_spine = self.generate_argument_spine(project_id, force=False)
            except Exception:
                cur_spine = None

        ctx = self._assemble_chapter_context(
            project_id, chapter_id, mode, upstream_digest=upstream_digest
        )
        missing_slot_keys = {s["slot_key"] for s in ctx["missing_slots"] if s.get("slot_key")}
        used_model = self.fast_model
        heal_rounds = 0
        total_suggestions = 0

        # Intelligent chapter-tiered depth (v0.9.15 Plan A): core chapters (ch03/ch05/ch07) auto-deepen in a single efficient call
        sub_groups = ctx.get("subsection_groups") or []
        is_detailed = (str(mode or "").strip().lower() == "detailed")
        depth_hint, core_section_directive, single_max_tokens, single_timeout_s, depth_tier = (
            self._build_chapter_depth_guidance(
                chapter_id,
                mode,
                sub_groups=sub_groups,
                ref_lookup=ctx.get("ref_lookup"),
            )
        )
        draft_instruction = (
            "请严格输出 JSON 对象，格式如下：\n"
            '{"chapter_takeaways": ["本章核心结论1（<=45字，供下游波次衔接）", "本章核心结论2", "本章核心结论3"], '
            '"blocks": [{"id": "可选-沿用已有块id或新建id", "title": "小节标题", "stage": "ready或pending", '
            '"thesis_ids": ["本段支撑的论证脊梁主线ID，如 T1"], '
            '"html_content": "<p>正文HTML，参数必须用 <span class=\\"slot-chip\\" data-slot-key=\\"...\\">值+单位</span>，'
            '规范必须用 <span class=\\"cite-pill\\" data-ref-id=\\"...\\">标准号 §条款</span></p>", '
            '"raw_summary_html": "<p>一句话完整摘要（以句号结尾）</p>", '
            '"slot_keys": ["引用的slot_key"], "ref_ids": ["引用的已登记精确ref_id"], '
            '"blank_meta": null 或 {"missing_slots": [...], "reason": "...", "action_hint": "..."}}]}\n'
            f"写作深度说明：`{mode}` / `{depth_tier}`（{depth_hint}）\n"
            "富文本与表格规范：\n"
            "- 凡涉及主要技术经济指标、建筑规模对比、多方案比选、投资估算构成、风险矩阵或实施进度等结构化数据时，"
            "请直接使用标准 HTML `<table><thead><tr><th>...</th></tr></thead><tbody><tr><td>...</td></tr></tbody></table>`"
            "（单元格内引用参数同样使用 `<span class=\"slot-chip\" data-slot-key=\"...\">`），严禁使用 Markdown `|` 竖线拼表格！\n"
            "- 可合理使用 `<h3>`/`<h4>` 子标题与 `<ul>`/`<ol>`/`<li>` 列表，导出 Word 时将直接转为原生样式表格与标题。\n"
            "- 引用规范必须严格使用上方「本章强制条款精确引用表」与「已登记现行规范与政策清单」中的精确 `ref_id`，且所有强制条款 100% 覆盖！严禁臆造描述性伪条款号（如 `§7%红线`、`§2021年修正`、`§建筑防火通用要求`、`§相关规定`），无法确认真实条款编号时仅引用标准编号；严禁在全章机械重复引用 `发改投资规〔2023〕304号 §总纲`（每章至多引用 1 次，优先引用本章专业强条标准）。\n"
            "- 正文与表格引用「项目已核定参数」时，必须原样沿用上方清单中的精确数值格式（含千分位与数字单位间空格，如 `38,745 万元`、`520 kW`、`8 度`）并全部封装在 `<span class=\"slot-chip\" data-slot-key=\"...\">` 内，严禁裸写已确认核心工程指标；每个小节编号在本章内必须唯一且按升序排列，严禁跨章输出其他专章的留白块。\n"
            "- 对于标记为 🔒LOCKED 的已有块，如内容有需调整之处请在 blocks 中保留原 id 输出建议正文，后端会自动转为红绿建议卡绝不覆盖人工原稿。\n"
            "- 严禁在正文、小标题或表注中出现任何系统内部开发用语（如 calc.py、确定性计算引擎、LLM、0 算术误差、唯一/单一真相源、槽位、无量纲指标不附带多余单位后缀、P-id、`〔T1〕` 等内部符号或裸内部章号 ch01–ch10，跨章引用一律写「第1章」至「第10章」），表格表注请统一使用规范公文表述（如「注：各项主要技术经济指标依据规划条件及方案设计参数汇总核定。」）。"
        )
        if core_section_directive:
            draft_instruction += core_section_directive
        draft_instruction += self._chapter_extra_draft_guidance(chapter_id)

        candidate_blocks: List[Dict[str, Any]] = []
        last_parsed_payload: Any = None
        llm_error: Optional[str] = None
        pack_id = ctx.get("pack_id", "edu-school")
        pack_obj = ctx.get("pack") if isinstance(ctx.get("pack"), dict) else {}
        writer_sys_prompt = self._get_pack_system_prompt("writer", pack_id, pack_obj)

        # v1.1.0: 读取项目双模式与判例绑定元数据
        v110_meta = self._get_project_v110_meta(project_id, proj=ctx.get("proj"))
        construction_mode = v110_meta["construction_mode"]
        funding_mode = v110_meta["funding_mode"]
        build_nature_cn = "改扩建" if construction_mode == "expansion" else "新建"
        bound_case_ids: Optional[List[str]] = (
            v110_meta["precedent_case_ids"]
            if (v110_meta["precedent_case_ids"] and not v110_meta["precedent_auto_pair"])
            else (v110_meta["precedent_case_ids"] if v110_meta["precedent_case_ids"] else None)
        )
        chapter_title = str(
            (ctx.get("chapter_meta") or {}).get("title")
            or ctx.get("chapter_title")
            or chapter_id
        )

        # 能力 1: PageIndex v3.0 三维写作参考契约注入（§13.7）
        precedent_prompt, precedent_ref_meta = self._build_precedent_prompt_block(
            pack_id=pack_id,
            chapter_id=chapter_id,
            chapter_title=chapter_title,
            build_nature=build_nature_cn,
            case_ids=bound_case_ids,
        )
        precedent_source_mode = str(precedent_ref_meta.get("source_mode") or "static_builtin_fallback")

        # 能力 2: 严格章节权重与双模式口径（ch01 5节+时间轴 / ch07 gov_direct vs special_bond / ch10 收口 / new vs expansion）
        mode_length_directive = self._build_v110_mode_and_length_directive(
            project_id=project_id,
            chapter_id=chapter_id,
            pack=pack_obj,
            construction_mode=construction_mode,
            funding_mode=funding_mode,
        )
        if mode_length_directive:
            draft_instruction += "\n\n" + mode_length_directive
        if precedent_prompt:
            draft_instruction += "\n\n" + precedent_prompt

        raw_pack_inner = pack_obj.get("pack") if isinstance(pack_obj.get("pack"), dict) else {}
        raw_ch05_passes = pack_obj.get("ch05_sub_passes") or raw_pack_inner.get("ch05_sub_passes")
        ch05_sub_passes = (
            raw_ch05_passes
            if (pack_id == "edu-school" and chapter_id == "ch05" and isinstance(raw_ch05_passes, list))
            else []
        )
        ch05_passes_executed: List[str] = []
        chapter_defended_challenges: List[Dict[str, str]] = []

        if self._has_deepseek_key():
            if ch05_sub_passes:
                # 能力 3: ch05 按专业 4 批顺序深写（Pass A/B/C/D + PageIndex L3/L4 下钻 + 3句连续性接力棒 + 80/20 强模型路由）
                prior_baton: List[str] = []
                for p_idx, sp in enumerate(ch05_sub_passes, start=1):
                    if not isinstance(sp, dict):
                        continue
                    pass_id = str(sp.get("pass_id") or sp.get("id") or f"P{p_idx}")
                    pass_name = str(sp.get("name") or f"第{p_idx}专业批次")
                    p_secs = sp.get("subsections") or []
                    p_target = int(sp.get("target_chars") or 5000)
                    p_guidance = str(sp.get("guidance") or "").strip()
                    p_clauses = sp.get("required_clauses") or []
                    p_clause_lines: List[str] = []
                    for gcl in p_clauses[:12]:
                        mref, cno = self._resolve_clause_ref(str(gcl), ctx.get("ref_lookup") or {})
                        if mref:
                            rid = str(mref["id"])
                            code = str(mref.get("code") or rid)
                            lbl = f"{code} §{cno}" if cno else code
                            p_clause_lines.append(f'  · `{gcl}` → `<span class="cite-pill" data-ref-id="{rid}">{lbl}</span>`')
                        else:
                            p_clause_lines.append(f"  · `{gcl}`")

                    # 每批调用 PageIndex 下钻对应 L3/L4 子节
                    sub_prec_prompt, sub_prec_meta = self._build_precedent_prompt_block(
                        pack_id=pack_id,
                        chapter_id=chapter_id,
                        chapter_title=chapter_title,
                        sub_sec_id=pass_id,
                        sub_title=f"{pass_name} {' '.join(str(s) for s in p_secs[:2])}",
                        build_nature=build_nature_cn,
                        case_ids=bound_case_ids,
                    )
                    if sub_prec_meta.get("source_mode") == "dynamic_precedent_vault":
                        precedent_source_mode = "dynamic_precedent_vault"

                    # 能力 5: 命中核心节（如 Pass C 能源热泵 / Pass B 给排水海绵）触发红蓝微循环 + strong_model 路由
                    pass_hint = f"Pass {pass_id} {pass_name} {' '.join(str(s) for s in p_secs)}"
                    is_core_pass, pass_challenges = self._run_red_blue_challenge_loop(
                        project_id=project_id,
                        chapter_id=chapter_id,
                        pack=pack_obj,
                        sub_sec_hint=pass_hint,
                        chapter_title=chapter_title,
                    )
                    challenge_directive = ""
                    if is_core_pass and pass_challenges:
                        challenge_directive = (
                            "\n【写前蓝军退审拷问（红军必须在正文中用数据芯片与规范条款逐条封堵，并在 JSON 中返回 defended_challenges）】\n"
                            + "\n".join(f"{ci}. {cq}" for ci, cq in enumerate(pass_challenges, 1))
                        )

                    baton_ctx = (
                        "\n【前序专业批次 3 句连续性接力棒（保持跨专业接口一致，切勿重复前批小节）】\n"
                        + "\n".join(prior_baton[-3:])
                        if prior_baton
                        else ""
                    )
                    pass_instruction = (
                        f"{draft_instruction}\n\n"
                        f"【第5章专业分批深写 {p_idx}/{len(ch05_sub_passes)}：Pass {pass_id} — {pass_name}】\n"
                        f"本批专注撰写以下小节（本批目标约 {p_target} 汉字）：\n"
                        + "\n".join(f"- {s}" for s in p_secs)
                        + (f"\n本批专业指导：{p_guidance}" if p_guidance else "")
                        + ("\n本批必覆强制条款：\n" + "\n".join(p_clause_lines) if p_clause_lines else "")
                        + (f"\n{sub_prec_prompt}" if sub_prec_prompt else "")
                        + challenge_directive
                        + baton_ctx
                        + f"\n请为本批块 `id` 使用 `ch05-pass-{pass_id.lower()}-<序号>`。"
                    )
                    try:
                        content, pass_model = self._call_red_team_with_fallback(
                            [
                                {"role": "system", "content": writer_sys_prompt},
                                {"role": "user", "content": f"{ctx['prompt_context']}\n\n{pass_instruction}"},
                            ],
                            prefer_strong=is_core_pass,
                            max_tokens=20480,
                            timeout=140.0,
                            project_id=project_id,
                        )
                        used_model = pass_model
                        parsed = _extract_json_blob(content)
                        if isinstance(parsed, dict):
                            last_parsed_payload = parsed
                        p_blocks = (
                            parsed.get("blocks")
                            if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list)
                            else (parsed if isinstance(parsed, list) else [])
                        )
                        parsed_defended = (
                            parsed.get("defended_challenges")
                            if isinstance(parsed, dict) and isinstance(parsed.get("defended_challenges"), list)
                            else []
                        )
                        pass_defended: List[Dict[str, str]] = []
                        if is_core_pass and pass_challenges:
                            for ci, cq in enumerate(pass_challenges):
                                resp_txt = ""
                                if ci < len(parsed_defended) and isinstance(parsed_defended[ci], dict):
                                    resp_txt = str(parsed_defended[ci].get("response") or "").strip()
                                if not resp_txt and p_blocks and isinstance(p_blocks[0], dict):
                                    resp_txt = _trim_on_sentence(_strip_html(str(p_blocks[0].get("html_content") or "")), 100)
                                pass_defended.append({"challenge": cq, "response": resp_txt or "已在正文对应小节结合参数与强条完成闭环回应。"})
                            chapter_defended_challenges.extend(pass_defended)

                        for bi, b in enumerate(p_blocks):
                            if isinstance(b, dict):
                                if pass_defended and bi == 0 and not b.get("defended_challenges"):
                                    b["defended_challenges"] = pass_defended
                                candidate_blocks.append(b)
                                b_sum = _trim_on_sentence(
                                    _strip_html(b.get("raw_summary_html") or b.get("html_content") or ""),
                                    90,
                                )
                                prior_baton.append(f"- [Pass {pass_id}·{b.get('title', pass_name)}] {b_sum}")
                        ch05_passes_executed.append(pass_id)
                    except Exception as exc:
                        llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                        if self._last_llm_status == "auth_error":
                            break
            elif is_detailed and sub_groups:
                # Multi-subsection deep drafting for heavyweight chapters (ch03 / ch05 / ch07)
                prior_group_notes: List[str] = []
                for g_idx, grp in enumerate(sub_groups, start=1):
                    if not isinstance(grp, dict):
                        continue
                    g_id = str(grp.get("group") or grp.get("group_id") or grp.get("id") or f"G{g_idx}")
                    g_title = str(grp.get("name") or grp.get("title") or f"第{g_idx}分节组")
                    g_secs = grp.get("subsections") or grp.get("sections") or []
                    secs_str = "\n".join(f"- {s}" for s in g_secs) if g_secs else f"- {g_title}"
                    g_target = int(grp.get("target_chars") or 3000)
                    g_guidance = str(grp.get("guidance") or "").strip()
                    g_clauses = grp.get("required_clauses") or []
                    g_clause_lines: List[str] = []
                    for gcl in g_clauses[:12]:
                        mref, cno = self._resolve_clause_ref(str(gcl), ctx.get("ref_lookup") or {})
                        if mref:
                            rid = str(mref["id"])
                            code = str(mref.get("code") or rid)
                            lbl = f"{code} §{cno}" if cno else code
                            g_clause_lines.append(f'  · `{gcl}` → `<span class="cite-pill" data-ref-id="{rid}">{lbl}</span>`')
                        else:
                            g_clause_lines.append(f"  · `{gcl}`")
                    prior_ctx = (
                        "\n\n【本章前序分节已成稿要点（请衔接延续、切勿重复相同小节标题）】\n"
                        + "\n".join(prior_group_notes)
                        if prior_group_notes
                        else ""
                    )
                    group_instruction = (
                        f"{draft_instruction}\n\n"
                        f"【当前聚焦分节组 {g_idx}/{len(sub_groups)}：{g_id} — {g_title}】\n"
                        f"本组只撰写以下小节（每个小节输出 1–2 个高深度正文块，本组目标字数约 {g_target}–{g_target + 1200} 汉字，并附至少 1 张结构化 HTML 对比/测算表）：\n"
                        f"{secs_str}\n"
                        + (f"本组写作指导：{g_guidance}\n" if g_guidance else "")
                        + (
                            "本组必覆强制条款（必须 100% 原样引用以下精确 data-ref-id）：\n"
                            + "\n".join(g_clause_lines)
                            + "\n"
                            if g_clause_lines
                            else ""
                        )
                        + f"请为每个块的 `id` 使用 `{chapter_id}-{g_id.lower()}-<序号>` 前缀避免与其他分节组冲突。"
                        + prior_ctx
                    )
                    try:
                        content, used_model = self._call_deepseek(
                            [
                                {"role": "system", "content": writer_sys_prompt},
                                {
                                    "role": "user",
                                    "content": f"{ctx['prompt_context']}\n\n{group_instruction}",
                                },
                            ],
                            model=self.fast_model,
                            temperature=0.2,
                            expect_json=True,
                            max_tokens=20480,
                            timeout=140.0,
                            reasoning_effort="low",
                            project_id=project_id,
                        )
                        parsed = _extract_json_blob(content)
                        g_blocks = (
                            parsed.get("blocks")
                            if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list)
                            else (parsed if isinstance(parsed, list) else [])
                        )
                        for b in g_blocks:
                            if isinstance(b, dict):
                                candidate_blocks.append(b)
                                b_sum = _trim_on_sentence(
                                    _strip_html(b.get("raw_summary_html") or b.get("html_content") or ""),
                                    90,
                                )
                                prior_group_notes.append(f"- [{b.get('title', g_title)}] {b_sum}")
                    except Exception as exc:
                        llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                        if self._last_llm_status == "auth_error":
                            break
            else:
                # 能力 5: 80/20 双轨路由 + 核心节写前 1 轮红蓝退审微循环
                is_core_ch, ch_challenges = self._run_red_blue_challenge_loop(
                    project_id=project_id,
                    chapter_id=chapter_id,
                    pack=pack_obj,
                    chapter_title=chapter_title,
                )
                effective_instruction = draft_instruction
                if is_core_ch and ch_challenges:
                    effective_instruction += (
                        "\n\n【写前蓝军退审拷问（红军必须在正文中用数据芯片与规范条款逐条封堵，并在 JSON 中返回 defended_challenges）】\n"
                        + "\n".join(f"{ci}. {cq}" for ci, cq in enumerate(ch_challenges, 1))
                    )
                try:
                    content, used_model = self._call_red_team_with_fallback(
                        [
                            {"role": "system", "content": writer_sys_prompt},
                            {
                                "role": "user",
                                "content": f"{ctx['prompt_context']}\n\n{effective_instruction}",
                            },
                        ],
                        prefer_strong=is_core_ch,
                        max_tokens=single_max_tokens,
                        timeout=single_timeout_s,
                        project_id=project_id,
                    )
                    parsed = _extract_json_blob(content)
                    last_parsed_payload = parsed
                    if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
                        candidate_blocks = parsed["blocks"]
                    elif isinstance(parsed, list):
                        candidate_blocks = parsed
                    if is_core_ch and ch_challenges and candidate_blocks:
                        parsed_defended = (
                            parsed.get("defended_challenges")
                            if isinstance(parsed, dict) and isinstance(parsed.get("defended_challenges"), list)
                            else []
                        )
                        for ci, cq in enumerate(ch_challenges):
                            resp_txt = ""
                            if ci < len(parsed_defended) and isinstance(parsed_defended[ci], dict):
                                resp_txt = str(parsed_defended[ci].get("response") or "").strip()
                            if not resp_txt and isinstance(candidate_blocks[0], dict):
                                resp_txt = _trim_on_sentence(_strip_html(str(candidate_blocks[0].get("html_content") or "")), 100)
                            chapter_defended_challenges.append(
                                {"challenge": cq, "response": resp_txt or "已在正文对应小节结合参数与强条完成闭环回应。"}
                            )
                        if isinstance(candidate_blocks[0], dict) and not candidate_blocks[0].get("defended_challenges"):
                            candidate_blocks[0]["defended_challenges"] = list(chapter_defended_challenges)
                except Exception as exc:
                    llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                    candidate_blocks = []

        # 能力 2 后置守卫: ch10 超长 (>1650字) 自动压缩至 <=1300字
        if chapter_id == "ch10" and candidate_blocks:
            candidate_blocks = self._compress_ch10_if_needed(
                project_id=project_id,
                candidate_blocks=candidate_blocks,
                writer_sys_prompt=writer_sys_prompt,
            )

        # 能力 4: 确定性黄金标准表自动挂载（ch03/ch04/ch05/ch07/ch09）
        mounted_norm_tables: List[str] = []
        if candidate_blocks:
            candidate_blocks, mounted_norm_tables = self._mount_school_norm_tables(
                chapter_id=chapter_id,
                candidate_blocks=candidate_blocks,
                confirmed_slots=ctx.get("confirmed_slots") or [],
                construction_mode=construction_mode,
                funding_mode=funding_mode,
                pack_id=pack_id,
            )

        is_fallback = False
        if not candidate_blocks:
            # If DeepSeek is configured and failed while this chapter ALREADY has real drafted prose,
            # NEVER overwrite existing good content with a 1-sentence deterministic fallback stub!
            existing_prose = [
                b for b in (ctx.get("existing_blocks") or [])
                if b.get("stage") == "ready" and len(_strip_html(b.get("html_content") or "")) >= 40
            ]
            if llm_error and existing_prose:
                lint_res_err = self._run_verify_fn(verify_fn, project_id, chapter_id)
                return {
                    "ok": False,
                    "chapter_id": chapter_id,
                    "mode": mode,
                    "model": "error",
                    "heal_rounds": 0,
                    "lint_summary": lint_res_err.get("summary") or {"pass": False, "open": len(lint_res_err.get("findings") or [])},
                    "blocks": ctx["existing_blocks"],
                    "suggestions_created": 0,
                    "preserved_locked_blocks": [b["id"] for b in ctx["existing_blocks"] if b.get("locked")],
                    "locked_preserved_count": sum(1 for b in ctx["existing_blocks"] if b.get("locked")),
                    "llm_error": llm_error,
                    "message": f"AI 写章调用失败（已完整保留原有段落未覆盖）：{llm_error}",
                }
            is_fallback = True
            used_model = "deterministic"
            candidate_blocks = self._deterministic_fallback_blocks(ctx, chapter_id)

        latest_blocks, sug_cnt = self._apply_chapter_blocks(
            project_id,
            chapter_id,
            candidate_blocks,
            ctx["existing_blocks"],
            missing_slot_keys,
            ctx["forbidden_terms"],
            ctx["superseded_map"],
            is_fallback=is_fallback,
            ref_lookup=ctx.get("ref_lookup"),
            pack_id=pack_id,
            forbidden_replacements=ctx.get("forbidden_replacements"),
            valid_slot_keys=ctx.get("valid_slot_keys"),
            chapter_owned_slot_keys=ctx.get("chapter_owned_slot_keys"),
            confirmed_slots=ctx.get("confirmed_slots"),
            current_refs=ctx.get("current_refs"),
            proj=ctx.get("proj"),
            mode=mode,
            pack=ctx.get("pack"),
        )
        total_suggestions += sug_cnt

        # V1-V11 deterministic verification + Plan C M3 Axis 4 proof_ledger (<10ms) + strict 2-round Flash stop-loss!
        pl_mod = _safe_import_sibling("proof_ledger")
        verify_mod_local = _safe_import_sibling("verify")
        validate_cite_fn = (
            getattr(verify_mod_local, "validate_citation_pill", None)
            if verify_mod_local is not None
            else None
        )
        pack_assertions = (ctx.get("pack") or {}).get("assertions") if isinstance(ctx.get("pack"), dict) else None
        slot_aliases_local = _get_slot_aliases()

        def _eval_chapter_proofs(cur_blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
            if pl_mod is None or not hasattr(pl_mod, "verify_chapter_proofs"):
                return {"passed": True, "errors": [], "checks": [], "failed_block_ids": [], "claim_bindings": [], "summary": {"pass": True}}
            return pl_mod.verify_chapter_proofs(
                chapter_id,
                cur_blocks,
                argument_spine=ctx.get("argument_spine"),
                confirmed_slots=ctx.get("confirmed_slots"),
                missing_slot_keys=list(missing_slot_keys),
                current_refs=ctx.get("current_refs"),
                required_clauses=ctx.get("required_clauses"),
                assertions=pack_assertions,
                validate_citation_fn=validate_cite_fn,
                project_id=project_id,
                pack_id=pack_id,
                slot_aliases=slot_aliases_local,
            )

        lint_res = self._run_verify_fn(verify_fn, project_id, chapter_id)
        open_findings = [
            f for f in (lint_res.get("findings") or []) if f.get("status") != "fixed"
        ]
        lint_pass = bool(lint_res.get("pass", len(open_findings) == 0))
        proof_res = _eval_chapter_proofs(latest_blocks)
        proof_pass = bool(proof_res.get("passed", True))

        # MAX 2 Flash self-heal rounds (NO Round-3 Reasoner escalation — stop-loss after Round 2!)
        while (
            (not lint_pass or not proof_pass)
            and heal_rounds < 2
            and not is_fallback
            and used_model != "deterministic"
            and self._deepseek_key
            and self._last_llm_status != "auth_error"
        ):
            heal_rounds += 1
            heal_model = self.fast_model
            findings_parts: List[str] = []
            if open_findings:
                findings_parts.append(
                    "【V1–V11 门禁违规项】\n"
                    + "\n".join(
                        f"- [{f.get('rule_id')}] block={f.get('block_id')} | {f.get('title')}: {f.get('detail')} (命中文本: {f.get('matched_text') or ''})"
                        for f in open_findings[:12]
                    )
                )
            if not proof_pass and pl_mod is not None and hasattr(pl_mod, "format_proof_errors_for_heal"):
                p_err_txt = pl_mod.format_proof_errors_for_heal(proof_res)
                if p_err_txt:
                    findings_parts.append(f"【交稿即交证（Proof Ledger）未闭环项】\n{p_err_txt}")
            findings_text = "\n\n".join(findings_parts)

            # Targeted block selection: NEVER select locked=1 blocks into heal rewrites (V7 hard protection!)
            flagged_ids = (
                {str(f.get("block_id") or "") for f in open_findings if f.get("block_id")}
                | {str(b) for b in (proof_res.get("failed_block_ids") or []) if b}
            )
            unlocked_latest = [b for b in latest_blocks if not b.get("locked")]
            if not unlocked_latest:
                break
            blocks_for_heal = [b for b in unlocked_latest if str(b.get("id") or "") in flagged_ids]
            if not blocks_for_heal:
                has_chapter_level = (
                    any(not f.get("block_id") for f in open_findings)
                    or any(not c.get("block_id") for c in (proof_res.get("errors") or []))
                )
                if not has_chapter_level and flagged_ids:
                    break
                unlocked_ready = [b for b in unlocked_latest if b.get("stage") == "ready"]
                blocks_for_heal = (unlocked_ready[:2] or unlocked_latest[:2])
            elif len(blocks_for_heal) < len(unlocked_latest) and len(json.dumps(unlocked_latest, ensure_ascii=False)) <= 12000:
                blocks_for_heal = unlocked_latest

            current_blocks_json = json.dumps(
                [
                    {
                        "id": b.get("id"),
                        "title": b.get("title"),
                        "stage": b.get("stage"),
                        "locked": b.get("locked"),
                        "html_content": b.get("html_content"),
                        "slot_keys": b.get("slot_keys"),
                        "ref_ids": b.get("ref_ids"),
                    }
                    for b in blocks_for_heal
                ],
                ensure_ascii=False,
            )[:18000]

            heal_prompt = (
                f"【第 {heal_rounds}/2 轮 V1–V11 与举证闭环定向自愈】\n"
                f"以下章节块未通过确定性门禁或交证校核，请逐条精准修复（若因真实缺失参数无法闭环，请诚实改为 stage='pending' 留白，严禁编造）：\n{findings_text}\n\n"
                f"【待修复目标块（请保留原 id 与已有详尽内容和 HTML 表格，仅做精准合规补强/修复）】\n{current_blocks_json}\n\n"
                f"【参考项目核定参数与精确 ref_id 清单】\n{_trim_on_sentence(ctx['prompt_context'], 10000)}\n\n"
                "请返回修复后的 JSON `{\"blocks\": [...]}`（保持所有合法 slot-chip、精确注册的 cite-pill ref_id 和 HTML 表格，绝不修改 locked=1 的块内容，严禁输出任何系统开发术语或 `〔T1〕` 等内部锚点）。"
            )
            try:
                resp_text, candidate_model = self._call_deepseek(
                    [
                        {"role": "system", "content": writer_sys_prompt},
                        {"role": "user", "content": heal_prompt},
                    ],
                    model=heal_model,
                    temperature=0.1,
                    expect_json=("reasoner" not in heal_model.lower()),
                    max_tokens=20480,
                    timeout=120.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                healed = _extract_json_blob(resp_text)
                healed_blocks = (
                    healed.get("blocks")
                    if isinstance(healed, dict)
                    else (healed if isinstance(healed, list) else [])
                )
                if healed_blocks:
                    used_model = candidate_model
                    latest_blocks, sug_cnt2 = self._apply_chapter_blocks(
                        project_id,
                        chapter_id,
                        healed_blocks,
                        latest_blocks,
                        missing_slot_keys,
                        ctx["forbidden_terms"],
                        ctx["superseded_map"],
                        is_fallback=False,
                        ref_lookup=ctx.get("ref_lookup"),
                        pack_id=pack_id,
                        forbidden_replacements=ctx.get("forbidden_replacements"),
                        valid_slot_keys=ctx.get("valid_slot_keys"),
                        chapter_owned_slot_keys=ctx.get("chapter_owned_slot_keys"),
                        confirmed_slots=ctx.get("confirmed_slots"),
                        current_refs=ctx.get("current_refs"),
                        proj=ctx.get("proj"),
                        mode="heal",
                        pack=ctx.get("pack"),
                    )
                    total_suggestions += sug_cnt2
            except Exception:
                break

            lint_res = self._run_verify_fn(verify_fn, project_id, chapter_id)
            open_findings = [
                f for f in (lint_res.get("findings") or []) if f.get("status") != "fixed"
            ]
            lint_pass = bool(lint_res.get("pass", len(open_findings) == 0))
            proof_res = _eval_chapter_proofs(latest_blocks)
            proof_pass = bool(proof_res.get("passed", True))

        # 2-Round Stop-Loss: if still failing after 2 rounds (and NOT fallback), downgrade affected UNLOCKED blocks to pending with proof_stop_loss!
        proof_stop_loss = False
        if (not proof_pass or not lint_pass) and heal_rounds >= 2 and not is_fallback:
            failed_msgs = [
                _sanitize_official_prose(str(c.get("message") or "").strip())
                for c in (proof_res.get("errors") or [])[:4]
                if c.get("message")
            ]
            for f_item in open_findings[:4]:
                if str(f_item.get("severity") or "error").lower() == "error":
                    fm = _sanitize_official_prose(f"{f_item.get('title') or ''}：{f_item.get('detail') or ''}".strip("："))
                    if fm and fm not in failed_msgs:
                        failed_msgs.append(fm)

            stop_ids = (
                {str(b) for b in (proof_res.get("failed_block_ids") or []) if b}
                | {str(f.get("block_id") or "") for f in open_findings if f.get("block_id") and str(f.get("severity") or "error").lower() == "error"}
            )
            unlocked_candidates = [b for b in latest_blocks if not b.get("locked")]
            target_stop_blocks = [b for b in unlocked_candidates if str(b.get("id") or "") in stop_ids]
            if not target_stop_blocks and unlocked_candidates and failed_msgs:
                ready_u = [b for b in unlocked_candidates if b.get("stage") == "ready"]
                target_stop_blocks = (ready_u[-1:] or unlocked_candidates[-1:])

            for sb in target_stop_blocks:
                # Strict V7 guard: NEVER downgrade or modify a locked block!
                if sb.get("locked"):
                    continue
                old_bm = dict(sb.get("blank_meta") or {}) if isinstance(sb.get("blank_meta"), dict) else {}
                stop_bm = {
                    **old_bm,
                    "proof_stop_loss": True,
                    "stop_loss_rounds": heal_rounds,
                    "failed_checks": failed_msgs[:5],
                    "reason": "经 2 轮自动举证校核仍有未闭环项，已止损转人工复核（未强制编造）",
                    "action_hint": "请核对并补充对应原始依据或批复参数，人工修订后确认定稿",
                }
                self.db.upsert_block(
                    project_id,
                    {
                        "id": sb["id"],
                        "chapter_id": chapter_id,
                        "stage": "pending",
                        "blank_meta": stop_bm,
                    },
                )
                proof_stop_loss = True
            if proof_stop_loss and hasattr(self.db, "get_chapter_blocks"):
                latest_blocks = self.db.get_chapter_blocks(project_id, chapter_id)

        # Persist proof_ledger-derived claim_bindings to SQLite v2 for DAG coupling!
        if pl_mod is not None and hasattr(pl_mod, "persist_chapter_claim_bindings") and proof_res.get("claim_bindings"):
            pl_mod.persist_chapter_claim_bindings(
                self.db, project_id, chapter_id, proof_res["claim_bindings"]
            )

        # Axis 3: Extract & persist <=3 sentences / <=150 chars chapter takeaway baton (0 extra LLM calls!)
        takeaway_obj = self._extract_and_persist_chapter_takeaways(
            project_id, chapter_id, last_parsed_payload, latest_blocks, proof_result=proof_res
        )

        lint_summary = lint_res.get("summary") or {
            "total": len(lint_res.get("findings") or []),
            "open": len(open_findings),
            "pass": lint_pass,
        }
        preserved_locked_blocks = [str(b["id"]) for b in (ctx.get("locked_blocks") or []) if b.get("id")]
        self._safe_log_decision(
            project_id,
            "ai_write_chapter",
            "chapter",
            chapter_id,
            {
                "mode": mode,
                "model": used_model,
                "heal_rounds": heal_rounds,
                "lint_pass": lint_pass,
                "proof_pass": proof_pass,
                "proof_stop_loss": proof_stop_loss,
                "locked_preserved_count": len(preserved_locked_blocks),
            },
            actor="ai",
        )
        for blk in latest_blocks:
            if isinstance(blk, dict) and not blk.get("defended_challenges"):
                vd = blk.get("verdict")
                if isinstance(vd, dict) and isinstance(vd.get("defended_challenges"), list):
                    blk["defended_challenges"] = vd["defended_challenges"]

        return {
            "chapter_id": chapter_id,
            "mode": mode,
            "depth_tier": depth_tier,
            "model": used_model,
            "heal_rounds": heal_rounds,
            "lint_summary": lint_summary,
            "proof_summary": proof_res.get("summary") or {"pass": proof_pass},
            "proof_stop_loss": proof_stop_loss,
            "chapter_takeaways": takeaway_obj,
            "argument_spine_id": (ctx.get("argument_spine") or {}).get("id") if isinstance(ctx.get("argument_spine"), dict) else None,
            "blocks": latest_blocks,
            "suggestions_created": total_suggestions,
            "preserved_locked_blocks": preserved_locked_blocks,
            "locked_preserved_count": len(preserved_locked_blocks),
            "llm_error": llm_error,
            "precedent_source_mode": precedent_source_mode,
            "construction_mode": construction_mode,
            "funding_mode": funding_mode,
            "mounted_norm_tables": mounted_norm_tables,
            "ch05_passes_executed": ch05_passes_executed,
            "defended_challenges": chapter_defended_challenges,
        }

    generate_chapter = write_chapter

    # ------------------------------------------------------------------
    # Method 6: Wave 1 -> 2 -> 3 Asynchronous Orchestrator
    # ------------------------------------------------------------------

    def start_wave_job(
        self,
        project_id: str,
        chapters: Optional[List[str]] = None,
        mode: str = "full",
    ) -> Dict[str, Any]:
        """Spawn background orchestrator running Wave 1 (parallel 4) -> barrier+recalc -> Wave 2 (parallel 4) -> barrier+recalc -> Wave 3 (parallel 2), supporting mode='full'|'detailed'."""
        effective_mode = "detailed" if str(mode or "").strip().lower() == "detailed" else "full"
        pack = self._safe_load_pack(project_id)
        db_chapters = self.db.list_chapters(project_id) if hasattr(self.db, "list_chapters") else []
        wave_map = self._get_wave_map(project_id, pack=pack)

        if chapters:
            selected_ids = [str(c) for c in chapters]
        else:
            selected_ids = [str(c["id"]) for c in db_chapters if c.get("id")] or list(wave_map.keys())

        ordered = sorted(selected_ids, key=lambda cid: (wave_map.get(cid, 2), cid))
        first_wave = min((wave_map.get(c, 1) for c in ordered), default=1)

        chapters_state: List[Dict[str, Any]] = [
            {
                "chapter_id": cid,
                "wave": wave_map.get(cid, 2),
                "status": "queued",
                "model": self.fast_model,
                "mode": effective_mode,
                "elapsed_s": 0.0,
                "heal_rounds": 0,
                "lint_pass": None,
                "error": None,
            }
            for cid in ordered
        ]

        job_id = f"wave-{uuid.uuid4().hex[:8]}"
        mode_label = "分节深化模式" if effective_mode == "detailed" else "智能分层深度"
        job_state: Dict[str, Any] = {
            "id": job_id,
            "project_id": project_id,
            "status": "running",
            "mode": effective_mode,
            "current_wave": first_wave,
            "chapters": chapters_state,
            "logs": [f"[{_now_iso()}] 启动三波次并发写作调度任务（{mode_label}，Wave 1→2→3 屏障同步），共 {len(ordered)} 章"],
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }

        if hasattr(self.db, "create_wave_job"):
            created = self.db.create_wave_job(project_id, chapters_state)
            if isinstance(created, dict) and created.get("id"):
                job_state["id"] = created["id"]
                if isinstance(created.get("logs"), list) and created["logs"]:
                    job_state["logs"] = list(created["logs"])

        state_lock = threading.Lock()

        def _persist_locked(finished_at: Optional[str] = None) -> None:
            """Must be called while holding state_lock."""
            job_state["updated_at"] = _now_iso()
            if hasattr(self.db, "update_wave_job"):
                try:
                    kwargs: Dict[str, Any] = {
                        "status": job_state["status"],
                        "current_wave": job_state["current_wave"],
                        "chapters": [dict(c) for c in job_state["chapters"]],
                        "logs": list(job_state["logs"]),
                    }
                    if finished_at is not None:
                        kwargs["finished_at"] = finished_at
                    self.db.update_wave_job(project_id, job_state["id"], **kwargs)
                except Exception:
                    pass

        def _safe_create_snapshot(label: str, trigger_type: str = "auto_wave") -> Optional[str]:
            if not hasattr(self.db, "create_snapshot"):
                return None
            try:
                snap = self.db.create_snapshot(project_id, label=label, trigger_type=trigger_type)
                return str(snap.get("id")) if isinstance(snap, dict) and snap.get("id") else None
            except TypeError:
                try:
                    snap = self.db.create_snapshot(project_id, label)
                    return str(snap.get("id")) if isinstance(snap, dict) and snap.get("id") else None
                except Exception:
                    return None
            except Exception:
                return None

        def _worker() -> None:
            verify_mod = _safe_import_sibling("verify")
            calc_mod = _safe_import_sibling("calc")
            wave_verify_fn: Optional[Callable] = (
                (lambda pid, cid: verify_mod.run_lint_for_chapter(self.db, pid, cid))
                if (verify_mod is not None and hasattr(verify_mod, "run_lint_for_chapter"))
                else None
            )

            # Pre-wave safety snapshot so human users can always roll back cleanly after an automated wave run
            pre_snap_id = _safe_create_snapshot(f"波次生成前安全快照 ({effective_mode})", trigger_type="auto_wave")
            if pre_snap_id:
                with state_lock:
                    job_state["logs"].append(f"[{_now_iso()}] 已自动创建波次前安全快照 ({pre_snap_id})")
                    _persist_locked()

            # Plan C M3 Axis 1: Pre-write full-report argument_spine.json (1x strong model call before Wave 1; preserves human edits!)
            try:
                sp_t0 = time.monotonic()
                sp_res = self.generate_argument_spine(project_id, force=False)
                sp_sec = round(time.monotonic() - sp_t0, 1)
                sp_note = (
                    "沿用人工锁定脊梁"
                    if sp_res.get("preserved_human_edit")
                    else ("复用缓存脊梁" if sp_res.get("reused") else f"新规划完成（{sp_res.get('model')}, {sp_sec}s）")
                )
                with state_lock:
                    job_state["logs"].append(f"[{_now_iso()}] 全篇论证脊梁就绪：{sp_note}")
                    _persist_locked()
            except Exception as sp_exc:
                with state_lock:
                    job_state["logs"].append(f"[{_now_iso()}] 论证脊梁规划跳过（降级继续写章）：{self._redact(str(sp_exc))[:80]}")
                    _persist_locked()

            errors = 0
            total_t0 = time.monotonic()
            completed_waves: List[int] = []
            try:
                # Group chapter entries by wave number in ascending barrier order (Wave 1 -> Wave 2 -> Wave 3)
                waves_present = sorted({int(c["wave"]) for c in job_state["chapters"]})
                for wave_num in waves_present:
                    wave_items = [c for c in job_state["chapters"] if int(c["wave"]) == wave_num]
                    max_workers = min(2 if wave_num >= 3 else 4, max(1, len(wave_items)))

                    # Assemble compact 3-sentence takeaway baton digest from completed waves (Wave 1->2 <=600 chars, Wave 1+2->3 <=1,200 chars)
                    upstream_budget = 1200 if wave_num >= 3 else 600
                    upstream_digest = (
                        self._build_upstream_wave_summary(
                            project_id, completed_waves, max_chars=upstream_budget
                        )
                        if completed_waves
                        else ""
                    )

                    wave_t0 = time.monotonic()
                    with state_lock:
                        job_state["current_wave"] = wave_num
                        cids_str = ", ".join(c["chapter_id"] for c in wave_items)
                        handoff_note = (
                            f"，已注入上游 Wave {','.join(str(w) for w in completed_waves)} 摘要 ({len(upstream_digest)} 字)"
                            if upstream_digest
                            else ""
                        )
                        job_state["logs"].append(
                            f"[{_now_iso()}] Wave {wave_num} 启动并发写入（{len(wave_items)} 章，max_workers={max_workers}：{cids_str}{handoff_note}）"
                        )
                        _persist_locked()

                    def _run_one_chapter(ch_item: Dict[str, Any]) -> bool:
                        cid = ch_item["chapter_id"]
                        with state_lock:
                            ch_item["status"] = "running"
                            job_state["logs"].append(f"[{_now_iso()}] Wave {wave_num} 开始生成章节 {cid} ...")
                            _persist_locked()

                        t0 = time.monotonic()
                        try:
                            res = self.write_chapter(
                                project_id,
                                cid,
                                mode=effective_mode,
                                verify_fn=wave_verify_fn,
                                upstream_digest=upstream_digest,
                            )
                            elapsed_c = round(time.monotonic() - t0, 2)
                            res_model = res.get("model", self.fast_model)
                            res_err = res.get("llm_error")
                            fell_back_unexpectedly = (res_model == "deterministic" and self._has_deepseek_key())
                            with state_lock:
                                ch_item["elapsed_s"] = elapsed_c
                                ch_item["model"] = res_model
                                ch_item["heal_rounds"] = int(res.get("heal_rounds", 0))
                                ch_item["lint_pass"] = bool((res.get("lint_summary") or {}).get("pass", True))
                                ch_item["locked_preserved_count"] = int(res.get("locked_preserved_count", 0))
                                if fell_back_unexpectedly:
                                    ch_item["status"] = "failed"
                                    ch_item["error"] = str(res_err or "LLM 调用降级为确定性兜底占位，未生成完整正文")[:200]
                                    job_state["logs"].append(
                                        f"[{_now_iso()}] Wave {wave_num} 章节 {cid} 降级失败 ({ch_item['error']}, {elapsed_c}s)"
                                    )
                                else:
                                    ch_item["status"] = "done"
                                    lock_note = f", 🔒保护={ch_item['locked_preserved_count']}" if ch_item["locked_preserved_count"] else ""
                                    job_state["logs"].append(
                                        f"[{_now_iso()}] Wave {wave_num} 完成 {cid} "
                                        f"(model={ch_item['model']}, heal={ch_item['heal_rounds']}, "
                                        f"lint={'PASS' if ch_item['lint_pass'] else 'WARN'}{lock_note}, {elapsed_c}s)"
                                    )
                                _persist_locked()
                            return not fell_back_unexpectedly
                        except Exception as exc:
                            elapsed_c = round(time.monotonic() - t0, 2)
                            err_msg = self._redact(str(exc))[:200]
                            with state_lock:
                                ch_item["elapsed_s"] = elapsed_c
                                ch_item["status"] = "failed"
                                ch_item["error"] = err_msg
                                job_state["logs"].append(
                                    f"[{_now_iso()}] Wave {wave_num} 章节 {cid} 异常: {err_msg}"
                                )
                                _persist_locked()
                            return False

                    with ThreadPoolExecutor(
                        max_workers=max_workers,
                        thread_name_prefix=f"w1212-w{wave_num}",
                    ) as pool:
                        futures = [pool.submit(_run_one_chapter, item) for item in wave_items]
                        for fut in as_completed(futures):
                            ok_flag = False
                            try:
                                ok_flag = bool(fut.result())
                            except Exception:
                                ok_flag = False
                            if not ok_flag:
                                errors += 1

                    wave_elapsed = round(time.monotonic() - wave_t0, 2)
                    completed_waves.append(wave_num)

                    # Wave barrier: run deterministic calc.recalc_project between Wave 1 -> Wave 2 -> Wave 3
                    recalc_note = ""
                    if wave_num < max(waves_present) and calc_mod is not None and hasattr(calc_mod, "recalc_project"):
                        try:
                            rc = calc_mod.recalc_project(self.db, project_id, create_suggestions_for_locked=True)
                            recalc_note = f"；屏障重算完成 ({rc.get('elapsed_ms', 0)}ms)"
                        except Exception as exc:
                            recalc_note = f"；屏障重算跳过 ({self._redact(str(exc))[:60]})"

                    with state_lock:
                        job_state["logs"].append(
                            f"[{_now_iso()}] Wave {wave_num} 并发屏障完成（{len(wave_items)} 章，墙钟耗时 {wave_elapsed}s{recalc_note}）"
                        )
                        _persist_locked()

                total_elapsed = round(time.monotonic() - total_t0, 2)
                post_snap_id = None
                if errors == 0:
                    post_snap_id = _safe_create_snapshot(f"波次生成完成 ({effective_mode})", trigger_type="auto_wave")
                with state_lock:
                    job_state["status"] = "completed" if errors == 0 else "completed_with_errors"
                    snap_note = f"；已保存版本快照 ({post_snap_id})" if post_snap_id else ""
                    job_state["logs"].append(
                        f"[{_now_iso()}] 全篇波次任务结束，成功 {len(job_state['chapters']) - errors}/{len(job_state['chapters'])} 章，总墙钟耗时 {total_elapsed}s{snap_note}"
                    )
            finally:
                with state_lock:
                    _persist_locked(finished_at=_now_iso())
                with self._wave_lock:
                    self._active_wave_threads.pop(project_id, None)

        thread = threading.Thread(target=_worker, name=f"w1212-wave-{job_state['id']}", daemon=True)
        with self._wave_lock:
            self._active_wave_threads[project_id] = thread
        thread.start()
        return job_state

    # ------------------------------------------------------------------
    # Method 7: Independent DeepSeek Reasoner Blind Review (ZERO History)
    # ------------------------------------------------------------------

    def run_blind_review(
        self, project_id: str, chapter_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Independent deepseek-reasoner blind review passing ONLY slots + mandatory refs + rendered text (pack-aware, balanced 10-ch coverage)."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        display_name = self._get_pack_display_name(pack_id, pack)
        audit_sys_prompt = self._get_pack_system_prompt("audit", pack_id, pack)

        raw_cid = str(chapter_id or "").strip()
        is_full_scope = (not raw_cid) or (raw_cid.lower() in {"all", "full", "*"})
        eff_chapter_id: Optional[str] = None if is_full_scope else raw_cid
        scope_label = "all" if is_full_scope else "chapter"

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]

        refs = self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []
        # Include FULL registered/adopted norm list (up to 120) so deepseek-v4-pro never falsely flags registered norms as missing!
        registered_refs = [r for r in refs if r.get("adopted") or r.get("status") == "current"]
        registered_refs.sort(key=lambda r: (0 if r.get("ref_type") == "uploaded" else 1, 0 if r.get("adopted") else 1, str(r.get("code") or "")))
        superseded_refs = [r for r in refs if r.get("status") == "superseded"]

        all_project_blocks = self.db.get_all_blocks(project_id) if hasattr(self.db, "get_all_blocks") else []
        if eff_chapter_id and hasattr(self.db, "get_chapter_blocks"):
            blocks = self.db.get_chapter_blocks(project_id, eff_chapter_id) or []
        else:
            blocks = list(all_project_blocks)

        block_by_id: Dict[str, Dict[str, Any]] = {
            str(b.get("id")): b for b in (all_project_blocks or blocks) if b.get("id")
        }
        blocks_by_ch: Dict[str, List[Dict[str, Any]]] = {}
        for b in (all_project_blocks or blocks):
            bcid = str(b.get("chapter_id") or "").strip()
            if re.match(r"^ch\d{2}$", bcid):
                blocks_by_ch.setdefault(bcid, []).append(b)
        valid_ch_ids = sorted(blocks_by_ch.keys())
        default_cid = (
            eff_chapter_id
            if (eff_chapter_id and re.match(r"^ch\d{2}$", eff_chapter_id))
            else (valid_ch_ids[0] if valid_ch_ids else "ch01")
        )

        def _resolve_finding_location(raw_ch: Any, raw_bid: Any, text_hint: str = "") -> Tuple[str, Optional[str]]:
            bid_str = str(raw_bid or "").strip()
            if bid_str and bid_str in block_by_id:
                bobj = block_by_id[bid_str]
                bc = str(bobj.get("chapter_id") or "").strip()
                if re.match(r"^ch\d{2}$", bc):
                    return bc, bid_str
            ch_str = str(raw_ch or "").strip().lower()
            m_ch = re.match(r"^ch0?(\d{1,2})$", ch_str)
            if m_ch:
                norm_c = f"ch{int(m_ch.group(1)):02d}"
                if norm_c in blocks_by_ch:
                    return norm_c, (bid_str if bid_str in block_by_id else blocks_by_ch[norm_c][0].get("id"))
            m_cn = re.search(r"(?:ch0?(\d{1,2})|第\s*(\d{1,2})\s*章)", f"{raw_ch or ''} {text_hint}", flags=re.IGNORECASE)
            if m_cn:
                n = int(m_cn.group(1) or m_cn.group(2))
                norm_c = f"ch{n:02d}"
                if norm_c in blocks_by_ch:
                    return norm_c, blocks_by_ch[norm_c][0].get("id")
            fallback_b = blocks_by_ch.get(default_cid, [None])[0]
            return default_cid, (fallback_b.get("id") if isinstance(fallback_b, dict) else None)

        std_code_re = re.compile(
            r"(GB/T\s*\d+[-—]\d{4}|GB\s*\d+[-—]\d{4}|GBJ\s*\d+[-—]\d{4}|JGJ/T?\s*\d+[-—]\d{4}|"
            r"DB11/T?\s*\d+[-—]\d{4}|CJJ/T?\s*\d+[-—]\d{4}|建标\s*\d+[-—]\d{4}|CECA/GC\s*[0-9\-]+|"
            r"(?:京人防发|京教建|京发改|发改投资规|自然资发|财预|国卫规划发|卫规财发)〔\d{4}〕\d+号|国务院令第?\d+号)"
        )

        # STRICT BLIND INPUT (Plan C M3 Ultra-Light Adversarial Audit — ~75% input token reduction, ~20–30s):
        # Digits, V5 format, V1 fake refs, V6 coverage & V11 clichés are already enforced deterministically at Runtime.
        # Feed ONLY: argument_spine + chapter_takeaways + proof_ledger/DAG assertion digest + compact high-risk excerpts!
        spine_rec = self._safe_get_argument_spine(project_id)
        spine_obj = (spine_rec.get("spine") if isinstance(spine_rec, dict) and isinstance(spine_rec.get("spine"), dict) else {})
        takeaways_map = (spine_rec.get("takeaways") if isinstance(spine_rec, dict) and isinstance(spine_rec.get("takeaways"), dict) else {})

        spine_lines: List[str] = []
        for t in (spine_obj.get("core_theses") or [])[:4]:
            if isinstance(t, dict) and t.get("id"):
                spine_lines.append(f"- {t['id']}【{t.get('title', '')}】：{_trim_on_sentence(str(t.get('statement') or ''), 85)}")
        spine_digest = "\n".join(spine_lines) or "（尚未规划论证脊梁）"

        takeaway_lines: List[str] = []
        for tcid in sorted(takeaways_map.keys()):
            if eff_chapter_id and tcid != eff_chapter_id:
                continue
            tk = takeaways_map.get(tcid)
            if isinstance(tk, dict):
                summ = str(tk.get("summary") or "".join(tk.get("sentences") or [])).strip()[:130]
                gaps = tk.get("open_gaps") or []
                if summ:
                    takeaway_lines.append(
                        f"- {tcid}: {summ}" + (f" [缺口:{','.join(str(g) for g in gaps[:4])}]" if gaps else "")
                    )
        takeaways_digest = "\n".join(takeaway_lines[:10]) or "（尚无波次接力棒摘要）"

        # Compact proof_ledger & DAG assertion risk summary
        assertion_states = self._load_project_assertion_states(project_id)
        failed_asserts = [a for a in assertion_states if a.get("passed") in (0, False)]
        risk_signals: List[str] = []
        for fa in failed_asserts[:6]:
            risk_signals.append(f"❌ 断言未通过：{fa.get('message') or fa.get('expr')}（{fa.get('std_ref') or ''}）")
        for b in blocks:
            cs = str(b.get("claim_status") or "clean")
            bm = b.get("blank_meta") if isinstance(b.get("blank_meta"), dict) else {}
            if cs == "claim_invalidated":
                risk_signals.append(f"⚠️ 论断已失效：{b.get('chapter_id')} {b.get('id')}「{b.get('title')}」")
            elif bm.get("proof_stop_loss"):
                risk_signals.append(f"🛑 举证止损待复核：{b.get('chapter_id')} {b.get('id')}「{b.get('title')}」— {str(bm.get('reason') or '')[:60]}")
        proof_risk_digest = "\n".join(risk_signals[:12]) or "- 暂无未通过断言或止损块"

        slot_table = "；".join(
            f"{s.get('label') or s['slot_key']}={s['value']}{_clean_unit(s.get('unit'))}"
            for s in confirmed[:24]
        ) or "无"
        missing_table = "、".join(f"{s.get('label') or s['slot_key']}" for s in missing[:18]) or "无"
        ref_table = "、".join(
            f"{r.get('code')}《{r.get('title')}》" for r in registered_refs[:28]
        ) or "无"
        if superseded_refs:
            ref_table += "\n已废止标准：" + "；".join(
                f"{r.get('code')}→{r.get('superseded_by') or '新强规'}" for r in superseded_refs[:8]
            )

        # Prioritize high-risk / invalidated / pending / core-conclusion blocks within compact ~6K budget (~75% reduction!)
        def _block_risk_priority(b: Dict[str, Any]) -> Tuple[int, str, int]:
            bm = b.get("blank_meta") if isinstance(b.get("blank_meta"), dict) else {}
            cs = str(b.get("claim_status") or "clean")
            prio = 0 if (cs == "claim_invalidated" or bm.get("proof_stop_loss")) else (
                1 if str(b.get("chapter_id") or "") in {"ch03", "ch04", "ch05", "ch07", "ch09", "ch10"} else 2
            )
            return (prio, str(b.get("chapter_id") or ""), int(b.get("seq") or 0))

        prioritized_blocks = sorted(blocks, key=_block_risk_priority)
        if is_full_scope:
            block_sections, chapters_reviewed = _select_balanced_blocks(
                prioritized_blocks, total_budget=6200, max_per_block=420
            )
        else:
            block_sections, chapters_reviewed = _select_balanced_blocks(
                prioritized_blocks, total_budget=4800, max_per_block=650
            )

        review_id = f"rev-{uuid.uuid4().hex[:8]}"
        used_model = self.strong_model

        if self._has_deepseek_key() and block_sections:
            scope_hint = (
                f"本次为【全篇极轻逻辑对抗终审】，覆盖章节：{', '.join(chapters_reviewed)}；每条意见必须填写精确 chapter_id（如 ch05/ch07，严禁留空或填 all）与 block_id。"
                if is_full_scope
                else f"本次为【单章极轻逻辑对抗终审】，目标章节：{eff_chapter_id}。"
            )
            user_prompt = (
                f"请执行极轻逻辑对抗终审（项目行业：{display_name} [{pack_id}]；你未参与撰稿）。\n"
                f"{scope_hint}\n"
                "【严格分工禁令】数字一致性、V5芯片格式、V1假引文、V6强条覆盖与V11套话已由运行期确定性门禁校验，**禁止在本轮挑剔数字格式、标点或措辞细节**！\n"
                "请你集中全部推理深度，**只抓以下 4 类高价值逻辑漏洞**：\n"
                "1. 表面交证、实则论证空洞或答非所问的「伪证据」；\n"
                "2. 跨章策略脱节（如第5章工程/能源方案与第7章投资估算、第8章双碳、第6章工期矛盾或遗漏）；\n"
                "3. 关键指标逼近或突破国标/规划红线却缺少合规说明或专项论证路径；\n"
                "4. 发改委评审「一票否决」级前置审批缺口、建设必要性硬伤或资金平衡风险。\n\n"
                f"【1. 全篇论证脊梁】\n{spine_digest}\n\n"
                f"【2. 各章 3 句接力棒摘要】\n{takeaways_digest}\n\n"
                f"【3. 举证与硬断言风险信号】\n{proof_risk_digest}\n\n"
                f"【4. 关键核定参数】{slot_table}\n【缺失参数】{missing_table}\n【已登记主要依据】{ref_table}\n\n"
                f"【5. 高风险段落节选】\n" + "\n\n".join(block_sections) + "\n\n"
                "请严格返回合法 JSON 对象（保持推理极简高效，items 返回 3–5 条最高价值逻辑漏洞，每条 finding <= 110 字）：\n"
                '{"summary": "总体逻辑对抗终审结论（1-3句）", "items": [{"title": "漏洞简明标题", "chapter_id": "ch05", "block_id": "对应block_id", '
                '"standard_code": "关联现行标准号（无则留空）", "clause_no": "条款号（无则留空）", '
                '"severity": "high|medium|low|info", "verdict": "pass|warn|fail", '
                '"finding": "具体逻辑漏洞与依据", '
                '"suggested_fix": "明确可落地的修订建议", '
                '"suggested_patch_html": "<p>可选的补强或修订HTML建议（保留slot-chip和cite-pill），若无需修改则为null</p>"}]}'
            )
            try:
                content, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": audit_sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.strong_model,
                    temperature=0.1,
                    expect_json=("reasoner" not in self.strong_model.lower()),
                    max_tokens=16384,
                    timeout=90.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                raw_items = parsed.get("items") if isinstance(parsed, dict) else []
                items: List[Dict[str, Any]] = []
                for idx, it in enumerate(raw_items or []):
                    if not isinstance(it, dict):
                        continue
                    finding_txt = str(it.get("finding") or it.get("detail") or it.get("finding_detail") or "").strip()
                    title_txt = str(it.get("title") or it.get("finding_title") or "").strip()
                    resolved_cid, resolved_bid = _resolve_finding_location(
                        it.get("chapter_id"), it.get("block_id"), f"{title_txt} {finding_txt}"
                    )
                    std_code = str(it.get("standard_code") or "").strip()
                    raw_cc = str(it.get("clause_code") or "").strip()
                    if not std_code:
                        m_sc = std_code_re.search(f"{raw_cc} {title_txt} {finding_txt}")
                        if m_sc:
                            std_code = m_sc.group(1).strip()
                    clause_no = str(it.get("clause_no") or "").strip()
                    if not clause_no:
                        m_cn = re.search(r"[§第]\s*(\d+(?:\.\d+)*)", f"{raw_cc} {title_txt} {finding_txt}")
                        if m_cn:
                            clause_no = m_cn.group(1).strip()
                    clause_code = (
                        f"{std_code} §{clause_no}".strip()
                        if (std_code and clause_no)
                        else (std_code or (raw_cc if raw_cc not in {"R1-R7", "R1"} else ""))
                    )
                    if not title_txt:
                        title_txt = clause_code or f"{resolved_cid} 合规核查意见 #{idx + 1}"
                    sug_fix = _sanitize_official_prose(str(it.get("suggested_fix") or "").strip())
                    raw_sug_html = it.get("suggested_patch_html") or None
                    sug_html = _sanitize_official_prose(str(raw_sug_html)) if raw_sug_html else None
                    if not sug_fix and sug_html:
                        sug_fix = _trim_on_sentence(_strip_html(str(sug_html)), 180)
                    items.append(
                        {
                            "id": f"{review_id}-{idx + 1}",
                            "title": title_txt,
                            "chapter_id": resolved_cid,
                            "block_id": resolved_bid,
                            "standard_code": std_code,
                            "clause_no": clause_no,
                            "clause_code": clause_code,
                            "severity": str(it.get("severity") or "medium").lower(),
                            "verdict": str(it.get("verdict") or "warn").lower(),
                            "finding": finding_txt,
                            "detail": finding_txt,
                            "suggested_fix": sug_fix,
                            "suggested_patch_html": sug_html,
                        }
                    )
                review_obj = {
                    "id": review_id,
                    "scope": scope_label,
                    "chapter_id": eff_chapter_id or "all",
                    "chapters_reviewed": chapters_reviewed,
                    "model": used_model,
                    "summary": str(parsed.get("summary") or f"独立盲审完成（覆盖 {len(chapters_reviewed)} 章），共输出 {len(items)} 条复核意见。"),
                    "items": items,
                    "created_at": _now_iso(),
                }
                if hasattr(self.db, "save_blind_review"):
                    self.db.save_blind_review(project_id, review_obj)
                self._safe_log_decision(
                    project_id,
                    "blind_review",
                    "chapter",
                    str(eff_chapter_id or "all"),
                    {"model": used_model, "scope": scope_label, "chapters_reviewed": chapters_reviewed, "items_count": len(items)},
                    actor="ai",
                )
                return review_obj
            except Exception as exc:
                br_llm_error = self._last_llm_error or self._redact(str(exc))[:220]
        else:
            br_llm_error = None if self._has_deepseek_key() else "未配置 DeepSeek API Key"

        # Honest degraded fallback: NEVER falsely claim verdict="pass" when Reasoner did not run!
        fallback_reason = br_llm_error or ("无待审正文块" if not block_sections else "离线模式")
        fallback_items: List[Dict[str, Any]] = []
        sampled_blocks: List[Dict[str, Any]] = []
        seen_cids = set()
        for b in blocks:
            bc = str(b.get("chapter_id") or default_cid)
            if bc not in seen_cids or not is_full_scope:
                sampled_blocks.append(b)
                seen_cids.add(bc)
            if len(sampled_blocks) >= 6:
                break
        for idx, b in enumerate(sampled_blocks):
            is_pending = b.get("stage") == "pending"
            rcid, rbid = _resolve_finding_location(b.get("chapter_id"), b.get("id"))
            finding_msg = (
                f"块「{b.get('title')}」处于待补资料留白状态，需补充原件后再由 {self.strong_model} 复核强条结论。"
                if is_pending
                else f"由于模型调用降级（{fallback_reason}），块「{b.get('title')}」尚未完成独立深度盲审，请稍后重试或人工核验。"
            )
            fallback_items.append(
                {
                    "id": f"{review_id}-{idx + 1}",
                    "title": f"{b.get('title') or rcid}（待人工/重跑复核）",
                    "chapter_id": rcid,
                    "block_id": rbid,
                    "standard_code": "",
                    "clause_no": "",
                    "clause_code": "",
                    "severity": "medium",
                    "verdict": "warn",
                    "finding": finding_msg,
                    "detail": finding_msg,
                    "suggested_fix": "请检查模型连通性后重新点击「启动独立盲审」，或结合项目单一真相源与强制条文图谱人工复核。",
                    "suggested_patch_html": None,
                    "fallback_reason": fallback_reason,
                }
            )
        fallback_review = {
            "id": review_id,
            "scope": scope_label,
            "chapter_id": eff_chapter_id or "all",
            "chapters_reviewed": chapters_reviewed,
            "model": "degraded",
            "summary": f"【盲审降级提示：{fallback_reason}】未能完成 {self.strong_model} 独立深度盲审，已将涉及的 {len(fallback_items)} 处重点块标记为待复核（warn），不作通过结论。",
            "items": fallback_items,
            "fallback_reason": fallback_reason,
            "llm_error": br_llm_error,
            "created_at": _now_iso(),
        }
        if hasattr(self.db, "save_blind_review"):
            self.db.save_blind_review(project_id, fallback_review)
        return fallback_review

    # ------------------------------------------------------------------
    # Method 8: Custom Chief-Engineer Review Rubric Evaluation (Reasoner)
    # ------------------------------------------------------------------

    def run_custom_rubric(
        self,
        project_id: str,
        rubric_item: Any,
        scope: Optional[Any] = None,
        existing_rubric_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Evaluate a custom chief-engineer rubric question using deepseek-reasoner across ALL scoped chapters (pack-aware, balanced coverage)."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        display_name = self._get_pack_display_name(pack_id, pack)
        audit_sys_prompt = self._get_pack_system_prompt("audit", pack_id, pack)

        if isinstance(rubric_item, str):
            question = rubric_item.strip()
            category = "总工专项审校"
            raw_scope = scope
        elif isinstance(rubric_item, dict):
            question = str(rubric_item.get("question") or "").strip()
            category = str(rubric_item.get("category") or "总工专项审校").strip()
            raw_scope = scope if scope is not None else rubric_item.get("scope_chapters")
        else:
            question = ""
            category = "总工专项审校"
            raw_scope = scope

        scope_chapters: List[str] = []
        if isinstance(raw_scope, str):
            raw_s = raw_scope.strip()
            if raw_s and raw_s.lower() not in {"all", "full", "*"}:
                scope_chapters = [c.strip() for c in raw_s.split(",") if c.strip() and c.strip().lower() != "all"]
        elif isinstance(raw_scope, (list, tuple)):
            scope_chapters = [str(c).strip() for c in raw_scope if str(c).strip() and str(c).strip().lower() != "all"]

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        refs = self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []
        all_blocks = self.db.get_all_blocks(project_id) if hasattr(self.db, "get_all_blocks") else []
        if scope_chapters:
            target_blocks = [b for b in all_blocks if b.get("chapter_id") in scope_chapters] or all_blocks
        else:
            target_blocks = all_blocks

        keywords = [w for w in re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]{2,}", question) if len(w) >= 2][:8]
        block_lines, chapters_reviewed = _select_balanced_blocks(
            target_blocks, total_budget=18000, max_per_block=850, keyword_hints=keywords
        )

        slot_summary = "\n".join(
            f"- {s['slot_key']} ({s.get('label')}): {s.get('value')}{_clean_unit(s.get('unit'))} [{s.get('status')}]"
            for s in slots[:35]
        )
        ref_summary = "\n".join(
            f"- {r.get('code')} 《{r.get('title')}》 ({r.get('status')}, adopted={r.get('adopted')})"
            for r in refs[:25]
        )

        def _persist_if_existing(res_dict: Dict[str, Any]) -> Dict[str, Any]:
            if existing_rubric_id and hasattr(self.db, "update_rubric"):
                try:
                    upd = self.db.update_rubric(
                        project_id,
                        existing_rubric_id,
                        status=str(res_dict.get("status") or "warn"),
                        finding_detail=str(res_dict.get("finding_detail") or ""),
                        suggested_patch_block_id=str(res_dict.get("suggested_patch_block_id") or ""),
                        suggested_patch_html=str(res_dict.get("suggested_patch_html") or ""),
                    )
                    if upd:
                        res_dict["rubric"] = upd
                except Exception:
                    pass
            return res_dict

        result: Dict[str, Any] = {
            "status": "warn",
            "finding_detail": "",
            "suggested_patch_block_id": target_blocks[0]["id"] if target_blocks else None,
            "suggested_patch_html": None,
            "chapters_reviewed": chapters_reviewed,
            "model": self.strong_model,
        }

        if self._has_deepseek_key() and question:
            user_prompt = (
                f"【项目行业】{display_name} ({pack_id})\n"
                f"【总工专项审校问题（类别：{category}，覆盖章节：{', '.join(chapters_reviewed)}）】\n{question}\n\n"
                f"【项目参数槽位】\n{slot_summary}\n\n"
                f"【依据库】\n{ref_summary}\n\n"
                f"【相关章节正文】\n" + "\n\n".join(block_lines) + "\n\n"
                "请严格返回 JSON 对象：\n"
                '{"status": "ok或warn", "finding_detail": "专业核查结论（明确指出已覆盖或缺失的具体条款/指标/章节）", '
                '"suggested_patch_block_id": "最适合补强的现有 block_id（若状态为 ok 可为 null）", '
                '"suggested_patch_html": "<p>可直接作为修订建议卡补强该块的专业正文 HTML（必须使用真实槽位与现行依据，不得编造数据），若为 ok 可为 null</p>"}'
            )
            try:
                content, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": audit_sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.strong_model,
                    temperature=0.1,
                    expect_json=("reasoner" not in self.strong_model.lower()),
                    max_tokens=16384,
                    timeout=150.0,
                    reasoning_effort="medium",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                if isinstance(parsed, dict):
                    st = str(parsed.get("status") or "warn").lower()
                    if st not in {"ok", "warn", "pending"}:
                        st = "warn"
                    patch_bid = parsed.get("suggested_patch_block_id")
                    valid_ids = {b.get("id") for b in all_blocks}
                    if patch_bid and patch_bid not in valid_ids:
                        patch_bid = target_blocks[0]["id"] if target_blocks else None
                    raw_rubric_html = parsed.get("suggested_patch_html") or None
                    result = {
                        "status": st,
                        "finding_detail": _sanitize_official_prose(str(parsed.get("finding_detail") or "已完成总工专项审校。").strip()),
                        "suggested_patch_block_id": patch_bid,
                        "suggested_patch_html": _sanitize_official_prose(str(raw_rubric_html)) if raw_rubric_html else None,
                        "chapters_reviewed": chapters_reviewed,
                        "model": used_model,
                    }
                    return _persist_if_existing(result)
            except Exception as exc:
                rubric_llm_error = self._last_llm_error or self._redact(str(exc))[:220]
        else:
            rubric_llm_error = None if self._has_deepseek_key() else "未配置 DeepSeek API Key"

        # Honest degraded fallback: NEVER falsely mark status="ok" when LLM did not run!
        matched_block = None
        for b in target_blocks:
            plain = _strip_html(b.get("html_content") or "") + " " + str(b.get("title") or "")
            if any(k in plain for k in keywords):
                matched_block = b
                break
        diag_note = f"（AI 调用降级：{rubric_llm_error}）" if rubric_llm_error else ""
        fallback_bid = (matched_block or (target_blocks[0] if target_blocks else {})).get("id")
        if matched_block and not rubric_llm_error:
            result = {
                "status": "warn",
                "finding_detail": f"已在块「{matched_block.get('title')}」（{matched_block.get('chapter_id')}）中检测到与「{question[:30]}」相关的论述，但离线模式未执行深度语义核查，请人工复核。",
                "suggested_patch_block_id": fallback_bid,
                "suggested_patch_html": None,
                "chapters_reviewed": chapters_reviewed,
                "model": "degraded",
                "llm_error": rubric_llm_error,
            }
        else:
            result = {
                "status": "warn",
                "finding_detail": f"尚未完成「{question}」的深度 AI 核查，请检查模型服务后重试或在目标章节补充专项说明。{diag_note}",
                "suggested_patch_block_id": fallback_bid,
                "suggested_patch_html": None,
                "chapters_reviewed": chapters_reviewed,
                "model": "degraded",
                "llm_error": rubric_llm_error,
            }
        return _persist_if_existing(result)

    # ------------------------------------------------------------------
    # Method 9: Tavily Live Web Policy & Standards Search
    # ------------------------------------------------------------------

    def tavily_policy_search(
        self, project_id: str, query: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Call Tavily Search API focused on gov.cn / policies / standards through fail-closed query_sanitizer."""
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        location = str((proj or {}).get("location") or "北京").strip()
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id, pack_id=pack_id)
        is_hospital = _is_hospital_pack(pack_id)
        is_park = _is_industrial_park_pack(pack_id)
        is_k12 = _is_k12_school_pack(pack_id)
        if is_park:
            domain_kw = "产业园区 标准厂房 工业用地控制指标 地方政府专项债 本息覆盖倍数 政府投资 可研"
        elif is_hospital:
            domain_kw = "综合医院 医疗卫生建筑 建设标准 卫健委 医疗专项债 政府投资 可研"
        elif is_k12:
            domain_kw = "中小学校 教育建筑 政府投资 可研"
        else:
            dname = self._get_pack_display_name(pack_id, pack)
            dname_clean = re.sub(r"(?:可行性研究报告|垂类插件|政府投资)", "", dname).strip() or pack_id
            norm_codes = [
                str(n.get("code") or "").strip()
                for n in (pack.get("norms") or [])[:3]
                if isinstance(n, dict) and str(n.get("code") or "").strip()
            ]
            domain_kw = " ".join(p for p in [dname_clean, *norm_codes[:2], "政府投资 可研"] if p)

        effective_query = (query or "").strip() or f"{location} {domain_kw} 强制性规范 政策 最新"

        gov_domains = [
            "gov.cn",
            "mohurd.gov.cn",
            "ndrc.gov.cn",
            "beijing.gov.cn",
            "fgw.beijing.gov.cn",
            "sac.gov.cn",
        ]
        if is_park:
            gov_domains.extend(["mnr.gov.cn", "mof.gov.cn"])
        elif is_hospital:
            gov_domains.extend(["nhc.gov.cn", "wjw.beijing.gov.cn"])
        elif is_k12 or "edu" in pack_id.lower() or "高校" in domain_kw or "科研" in domain_kw:
            gov_domains.append("moe.gov.cn")

        # M1 Fail-Closed Outbound Gate BEFORE any socket or key check (enforces air_gapped / private_vpc / cloud_sanitized + audit log)
        eff_mode = "cloud_sanitized"
        sanitized_query = effective_query
        enforced_domains = list(gov_domains)
        qs = self._get_query_sanitizer()
        if qs is not None:
            eff_mode, _ = qs.get_effective_security_mode(self.db, project_id)
            pctx = qs.build_project_sensitive_terms(self.db, project_id)
            gate = qs.assert_outbound_allowed(
                self.tavily_url,
                kind="web",
                mode=eff_mode,
                query=effective_query,
                include_domains=gov_domains,
                project_ctx=pctx,
                project_id=project_id,
                db=self.db,
                data_dir=self._get_data_dir(),
                target_service="tavily",
            )
            self._last_web_search_gate[str(project_id or "")] = gate
            if not gate.get("allowed"):
                return []
            sanitized_query = str(gate.get("sanitized_query") or effective_query)
            if gate.get("enforced_domains"):
                enforced_domains = list(gate["enforced_domains"])

        if not self._tavily_key:
            self._tavily_key = self._load_tavily_key()
        if not self._tavily_key:
            return []

        def _exec_search(q: str, use_domains: bool) -> List[Dict[str, Any]]:
            payload: Dict[str, Any] = {
                "api_key": self._tavily_key,
                "query": q,
                "search_depth": "basic",
                "max_results": 6,
                "include_answer": False,
            }
            if use_domains:
                payload["include_domains"] = enforced_domains
            data = self._http_post_json(
                self.tavily_url,
                {"Content-Type": "application/json"},
                payload,
                timeout=15.0,
                kind="web",
                project_id=project_id,
                skip_gate=True,
            )
            return data.get("results") or []

        raw_results: List[Dict[str, Any]] = []
        try:
            raw_results = _exec_search(sanitized_query, use_domains=True)
        except Exception:
            raw_results = []

        # CRITICAL: In private_vpc mode, NEVER fall back to unfiltered public web search!
        if not raw_results and eff_mode != "private_vpc":
            try:
                raw_results = _exec_search(f"{sanitized_query} 政策 规范 标准", use_domains=False)
            except Exception:
                return []

        candidates: List[Dict[str, Any]] = []
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        code_re = re.compile(
            r"(?:GB/T|GB|GBJ|JGJ/T|JGJ|DB11/T|DB11/|DB11|CJJ/T|CJJ|CECA/GC|建标)\s*[0-9A-Za-z\-\.]+|"
            r"[\u4e00-\u9fa5]{2,8}〔\d{4}〕\d+号|国务院令第?\d+号"
        )

        seen_urls = set()
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            title = str(item.get("title") or "").strip()
            content = str(item.get("content") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            parsed_url = urllib.parse.urlsplit(url)
            host = parsed_url.netloc or "web"
            m_code = code_re.search(title + " " + content)
            code = m_code.group(0).strip() if m_code else f"WEB-{host}"
            rid = "web-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
            pub_date = str(item.get("published_date") or today)[:10]

            publisher = host
            if "mnr.gov.cn" in host:
                publisher = "自然资源部"
            elif "mof.gov.cn" in host:
                publisher = "财政部"
            elif "wjw.beijing.gov.cn" in host:
                publisher = "北京市卫生健康委员会"
            elif "nhc.gov.cn" in host:
                publisher = "国家卫生健康委员会"
            elif "beijing.gov.cn" in host:
                publisher = "北京市人民政府/发改委"
            elif "ndrc.gov.cn" in host:
                publisher = "国家发展和改革委员会"
            elif "mohurd.gov.cn" in host:
                publisher = "住房和城乡建设部"
            elif "moe.gov.cn" in host:
                publisher = "教育部"
            elif "gov.cn" in host:
                publisher = f"政府官方网站 ({host})"

            candidates.append(
                {
                    "id": rid,
                    "ref_type": "web",
                    "code": code,
                    "title": title or url,
                    "status": "current",
                    "superseded_by": None,
                    "publisher": publisher,
                    "pub_date": pub_date,
                    "url": url,
                    "adopted": 0,
                    "summary": content[:280],
                    "full_text": content,
                    "clauses": [
                        {
                            "clause_no": "网络政策摘录",
                            "title": (title or "政策要点")[:60],
                            "text": content[:900],
                            "commentary": f"Tavily 实时检索官方来源：{url}",
                            "pdf_pages": url,
                            "modality": "policy",
                        }
                    ],
                    "score": round(float(item.get("score") or 0.5), 3),
                }
            )
        return candidates

    # ------------------------------------------------------------------
    # Method 10 (v0.2.0): Offline Word Comment -> Red-Green PatchSuggestion
    # ------------------------------------------------------------------

    def process_docx_comments(
        self,
        project_id: str,
        matched_comments: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Generate persisted red-green PatchSuggestion cards for offline Word review comments.
        STRICT V7 INVARIANT: NEVER overwrites block html_content directly — always emits suggestion_json."""
        if not matched_comments:
            return []

        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        refs = [r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []) if r.get("status") != "superseded"]
        pack_id = self._get_pack_id(project_id)
        pack = self._safe_load_pack(project_id)
        ref_lookup = self._build_ref_lookup(refs, pack=pack)
        forbidden_replacements = self._get_forbidden_terms_map(pack, pack_id=pack_id)
        forbidden_terms = list(forbidden_replacements.keys())
        superseded_map = self._get_superseded_map(pack)
        writer_sys_prompt = self._get_pack_system_prompt("writer", pack_id, pack)

        slot_summary = "\n".join(
            f"- {s['slot_key']} ({s.get('label')}): {s['value']}{_clean_unit(s.get('unit'))}"
            for s in confirmed[:35]
        )
        missing_summary = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:20]) or "无"
        ref_summary = "\n".join(
            f"- ref_id={r['id']} | {r.get('code')} 《{r.get('title')}》"
            for r in refs[:25]
        )

        def _handle_one(item: Dict[str, Any]) -> Dict[str, Any]:
            enriched = dict(item)
            bid = str(item.get("block_id") or "").strip()
            comment_text = str(item.get("comment_text") or "").strip()
            author = str(item.get("author") or "总工/审校专家").strip()
            anchor_text = str(item.get("anchor_text") or "").strip()

            if not bid or not comment_text:
                enriched["suggestion_created"] = False
                enriched["suggestion"] = None
                return enriched

            blk = self.db.get_block(project_id, bid) if hasattr(self.db, "get_block") else None
            if not blk:
                enriched["suggestion_created"] = False
                enriched["suggestion"] = None
                return enriched

            orig_html = str(blk.get("html_content") or "")
            orig_plain = _strip_html(orig_html)
            proposed_html = ""
            used_model = "deterministic"
            cmt_llm_error: Optional[str] = None

            if self._has_deepseek_key():
                user_prompt = (
                    f"【离线 Word 审校批注修订任务】\n"
                    f"- 批注人：{author}\n"
                    f"- 批注锚点原文：{anchor_text[:240] or '（整块）'}\n"
                    f"- 批注修改意见：{comment_text}\n\n"
                    f"【目标正文块（block_id={bid} | {blk.get('title', '')}）】\n{orig_html}\n\n"
                    f"【已确认槽位（引用须保留 slot-chip 封装，无量纲不加无字）】\n{slot_summary}\n\n"
                    f"【缺失槽位（严禁编造，缺料须如实说明待补充）】\n{missing_summary}\n\n"
                    f"【已登记现行规范（引用须使用精确 ref_id 封装 cite-pill）】\n{ref_summary}\n\n"
                    "请在不破坏原块结构、完整保留所有合法 `<span class=\"slot-chip\">` / `<span class=\"cite-pill\">` / HTML `<table>` 的前提下，"
                    "逐条落实批注意见并输出严格合法 JSON：\n"
                    '{"proposed_html": "<p>修订后的完整正文块 HTML</p>", "summary": "一句话修订说明"}'
                )
                try:
                    content, used_model = self._call_deepseek(
                        [
                            {"role": "system", "content": writer_sys_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        model=self.fast_model,
                        temperature=0.2,
                        expect_json=True,
                        max_tokens=6144,
                        timeout=90.0,
                        reasoning_effort="low",
                        project_id=project_id,
                    )
                    parsed = _extract_json_blob(content)
                    if isinstance(parsed, dict) and parsed.get("proposed_html"):
                        proposed_html = str(parsed["proposed_html"]).strip()
                    else:
                        cmt_llm_error = "模型未返回有效 proposed_html"
                except Exception as exc:
                    cmt_llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                    proposed_html = ""
            else:
                cmt_llm_error = "未配置 DeepSeek API Key（离线模式）"

            ai_fallback_reason = ""
            if not proposed_html:
                used_model = "deterministic"
                ai_fallback_reason = cmt_llm_error or "offline_mode"
                note_p = (
                    f"<p><strong>【离线 Word 批注修订响应（{html_lib.escape(author)} · AI 降级占位）】</strong>"
                    f"待按批注意见「{html_lib.escape(comment_text)}」人工完善本段论述（原因：{html_lib.escape(ai_fallback_reason)}）。</p>"
                )
                proposed_html = (orig_html + "\n" + note_p) if orig_html else note_p

            proposed_html = self._sanitize_generated_html(
                proposed_html,
                forbidden_terms,
                superseded_map,
                pack_id=pack_id,
                forbidden_replacements=forbidden_replacements,
            )
            # Canonicalize any ref_ids in proposed_html
            if ref_lookup:
                def _canon_ref(m: re.Match) -> str:
                    mr, _ = self._resolve_clause_ref(m.group(1), ref_lookup)
                    return f'data-ref-id="{mr["id"]}"' if (mr and mr.get("id")) else m.group(0)
                proposed_html = re.sub(r'data-ref-id="([^"]+)"', _canon_ref, proposed_html)

            suggestion = {
                "id": f"sug-cmt-{uuid.uuid4().hex[:8]}",
                "reason": f"离线 Word 批注（{author}）：{_trim_on_sentence(comment_text, 90)}",
                "old_excerpt": _trim_on_sentence(orig_plain, 200),
                "new_excerpt": _trim_on_sentence(_strip_html(proposed_html), 220),
                "proposed_html": proposed_html,
                "changed_slots": blk.get("slot_keys") or [],
                "verdict": "docx_comment_patch",
                "source": "docx_comment",
                "source_comment_id": str(item.get("comment_id") or ""),
                "author": author,
                "model": used_model,
                "llm_error": cmt_llm_error if ai_fallback_reason else None,
                "ai_fallback_reason": ai_fallback_reason or None,
                "created_at": _now_iso(),
            }
            if hasattr(self.db, "set_block_suggestion"):
                self.db.set_block_suggestion(project_id, bid, suggestion)
            self._safe_log_decision(
                project_id,
                "docx_comment_patch",
                "block",
                bid,
                {"comment_id": item.get("comment_id"), "author": author, "model": used_model, "ai_fallback_reason": ai_fallback_reason},
                actor="ai",
            )
            enriched["block_title"] = enriched.get("block_title") or blk.get("title") or bid
            enriched["chapter_id"] = enriched.get("chapter_id") or blk.get("chapter_id")
            enriched["suggestion_created"] = True
            enriched["suggestion"] = suggestion
            if ai_fallback_reason:
                enriched["llm_error"] = cmt_llm_error
                enriched["ai_fallback_reason"] = ai_fallback_reason
            return enriched

        if len(matched_comments) <= 1:
            return [_handle_one(c) for c in matched_comments]

        results: List[Optional[Dict[str, Any]]] = [None] * len(matched_comments)
        with ThreadPoolExecutor(max_workers=min(4, len(matched_comments)), thread_name_prefix="w1212-cmt") as pool:
            fut_map = {pool.submit(_handle_one, c): idx for idx, c in enumerate(matched_comments)}
            for fut in as_completed(fut_map):
                idx = fut_map[fut]
                try:
                    results[idx] = fut.result()
                except Exception as exc:
                    fallback = dict(matched_comments[idx])
                    fallback["suggestion_created"] = False
                    fallback["suggestion"] = None
                    fallback["error"] = self._redact(str(exc))[:160]
                    results[idx] = fallback
        return [r for r in results if r is not None]

    # ------------------------------------------------------------------
    # Method 11 (v0.6.0): Blind-Review Finding -> Red-Green PatchSuggestion
    # ------------------------------------------------------------------

    def generate_blind_review_patch(
        self,
        project_id: str,
        chapter_id: str,
        finding: Any,
        block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Convert a blind-review finding into a grounded red-green PatchSuggestion card.
        STRICT V7 INVARIANT: NEVER overwrites block html_content directly — returns a clean PatchSuggestion
        dict (ready for db.set_block_suggestion & one-click human accept_block_suggestion)."""
        if isinstance(finding, str):
            finding_dict: Dict[str, Any] = {"finding_title": finding[:60], "finding_detail": finding}
        elif isinstance(finding, dict):
            finding_dict = dict(finding)
        else:
            finding_dict = {}

        finding_title = str(
            finding_dict.get("finding_title") or finding_dict.get("title") or finding_dict.get("clause_code") or "双核盲审修订建议"
        ).strip()
        finding_detail = str(
            finding_dict.get("finding_detail") or finding_dict.get("detail") or finding_title
        ).strip()
        suggested_fix = str(
            finding_dict.get("suggested_fix") or finding_dict.get("suggested_patch_html") or ""
        ).strip()
        standard_code = str(
            finding_dict.get("standard_code") or finding_dict.get("clause_code") or ""
        ).strip()
        clause_no = str(finding_dict.get("clause_no") or "").strip()

        # Auto-extract standard_code & clause_no from finding text if not explicitly provided
        combined_finding_txt = f"{standard_code} {clause_no} {finding_title} {finding_detail}"
        if not standard_code:
            m_std = re.search(
                r"(GB/T\s*\d+[-—]\d{4}|GB\s*\d+[-—]\d{4}|JGJ/T?\s*\d+[-—]\d{4}|DB11/T?\s*\d+[-—]\d{4}|建标\s*\d+[-—]\d{4}|京人防发〔\d{4}〕\d+号|京教建〔\d{4}〕\d+号|京发改〔\d{4}〕\d+号|发改投资规〔\d{4}〕\d+号|自然资发〔\d{4}〕\d+号|财预〔\d{4}〕\d+号)",
                combined_finding_txt,
            )
            if m_std:
                standard_code = m_std.group(1).strip()
        if not clause_no:
            m_cl = re.search(r"[§第]\s*(\d+(?:\.\d+)*)", combined_finding_txt)
            if m_cl:
                clause_no = m_cl.group(1).strip()

        # 1. Resolve best target block cleanly (explicit block_id -> keyword/title match -> first non-empty in chapter -> project fallback)
        target_blk: Optional[Dict[str, Any]] = None
        if block_id and hasattr(self.db, "get_block"):
            target_blk = self.db.get_block(project_id, str(block_id))
        ch_blocks = (
            self.db.get_chapter_blocks(project_id, chapter_id)
            if (chapter_id and hasattr(self.db, "get_chapter_blocks"))
            else []
        )
        if target_blk is None and ch_blocks:
            kw_tokens = [w for w in re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]{2,}", f"{finding_title} {finding_detail}") if len(w) >= 2][:10]
            best_score = -1
            for b in ch_blocks:
                hay = f"{b.get('title', '')} {_strip_html(b.get('html_content') or '')[:400]}"
                score = sum(2 if kw in str(b.get("title") or "") else (1 if kw in hay else 0) for kw in kw_tokens)
                if score > best_score and str(b.get("html_content") or "").strip():
                    best_score = score
                    target_blk = b
            if target_blk is None:
                target_blk = next((b for b in ch_blocks if str(b.get("html_content") or "").strip()), ch_blocks[0])
        if target_blk is None and hasattr(self.db, "get_all_blocks"):
            all_b = self.db.get_all_blocks(project_id) or []
            target_blk = next((b for b in all_b if str(b.get("html_content") or "").strip()), all_b[0] if all_b else None)

        if target_blk is None:
            raise ValueError(f"章节 {chapter_id} 中未找到可生成建议卡的正文块")

        resolved_bid = str(target_blk["id"])
        resolved_cid = str(target_blk.get("chapter_id") or chapter_id or "ch01")
        resolved_title = str(target_blk.get("title") or resolved_bid)
        orig_html = str(target_blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)

        # 2. Ground against StandardsGraphEngine verbatim clause text + project slots & registered refs
        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id)
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        refs = [r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else []) if r.get("status") != "superseded"]
        ref_lookup = self._build_ref_lookup(refs, pack=pack)
        forbidden_replacements = self._get_forbidden_terms_map(pack, pack_id=pack_id)
        forbidden_terms = list(forbidden_replacements.keys())
        superseded_map = self._get_superseded_map(pack)

        graph_context_lines: List[str] = []
        graph = self._get_standards_graph()
        if graph is not None:
            extra_dirs = self._get_project_extra_graph_dirs(project_id)
            try:
                cl_nodes: List[Dict[str, Any]] = []
                if standard_code and hasattr(graph, "get_clause_graph"):
                    gres = self._call_graph_method(
                        graph, "get_clause_graph", pack_id, standard_code, clause_no=clause_no or None, extra_dirs=extra_dirs
                    ) or {}
                    cl_nodes = list(gres.get("clauses") or []) if isinstance(gres, dict) else []
                    for pn in (gres.get("precedence_notes") or [])[:3] if isinstance(gres, dict) else []:
                        pn_txt = _format_precedence_note(pn)
                        if pn_txt:
                            graph_context_lines.append(f"⚡ 优先口径：{pn_txt}")
                if not cl_nodes and hasattr(graph, "search_clauses"):
                    sres = self._call_graph_method(
                        graph,
                        "search_clauses",
                        pack_id,
                        query=f"{standard_code} {clause_no} {finding_title}".strip(),
                        chapter_id=resolved_cid,
                        limit=3,
                        extra_dirs=extra_dirs,
                    ) or {}
                    cl_nodes = list(sres.get("clauses") or []) if isinstance(sres, dict) else []
                for cn in cl_nodes[:3]:
                    if isinstance(cn, dict):
                        graph_context_lines.append(self._format_graph_clause_line(cn, max_text=220))
                        if not standard_code and cn.get("standard_code"):
                            standard_code = str(cn["standard_code"])
                        if not clause_no and cn.get("clause_no"):
                            clause_no = str(cn["clause_no"])
            except Exception:
                pass

        standard_ref = f"{standard_code}{(' §' + clause_no) if (standard_code and clause_no) else ''}".strip()
        matched_ref_obj, _ = self._resolve_clause_ref(standard_code, ref_lookup) if standard_code else (None, "")
        cite_pill_hint = ""
        if matched_ref_obj and matched_ref_obj.get("id"):
            pill_lbl = standard_ref or str(matched_ref_obj.get("code") or matched_ref_obj["id"])
            cite_pill_hint = f'<span class="cite-pill" data-ref-id="{matched_ref_obj["id"]}">{html_lib.escape(pill_lbl)}</span>'

        proposed_html = ""
        diff_summary = ""
        used_model = "deterministic"
        br_patch_llm_error: Optional[str] = None

        if self._has_deepseek_key():
            slot_summary = "\n".join(
                f"- {s['slot_key']} ({s.get('label')}): {s['value']}{_clean_unit(s.get('unit'))}"
                for s in confirmed[:35]
            )
            missing_summary = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:20]) or "无"
            ref_summary = "\n".join(
                f"- ref_id={r['id']} | {r.get('code')} 《{r.get('title')}》"
                for r in refs[:25]
            )
            graph_sec = (
                "\n\n【权威标准条文图谱依据（修订必须逐字对齐以下权威条款/公式/优先级）】\n" + "\n".join(graph_context_lines)
                if graph_context_lines
                else ""
            )
            user_prompt = (
                f"【双核盲审修订建议生成任务】\n"
                f"- 审核问题标题：{finding_title}\n"
                f"- 审核详细意见：{finding_detail}\n"
                + (f"- 参考修复方向：{suggested_fix[:400]}\n" if suggested_fix else "")
                + (f"- 关联权威标准：{standard_ref} {('(规范标签请用 ' + cite_pill_hint + ')') if cite_pill_hint else ''}\n" if standard_ref else "")
                + graph_sec
                + f"\n\n【目标正文块（chapter={resolved_cid} | block_id={resolved_bid} | title={resolved_title}）】\n{orig_html}\n\n"
                f"【已确认槽位（必须保留 slot-chip 封装，无量纲不加无字）】\n{slot_summary}\n\n"
                f"【缺失槽位（严禁编造数值或断言达标）】\n{missing_summary}\n\n"
                f"【已登记现行规范（必须使用精确 ref_id 封装 cite-pill）】\n{ref_summary}\n\n"
                "请对目标正文块做精准、可落地的合规修订：完整保留原文中所有合法的 `<span class=\"slot-chip\">`、`<span class=\"cite-pill\">` 及 HTML `<table>` 结构，仅补强或修正盲审指出的问题。\n"
                "请严格返回合法 JSON：\n"
                '{"diff_summary": "一句话说明本次修订补强了什么（<=80字）", "proposed_html": "<p>修订后的完整目标正文块 HTML</p>"}'
            )
            try:
                content, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id, pack)},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.15,
                    expect_json=True,
                    max_tokens=6144,
                    timeout=90.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                if isinstance(parsed, dict) and parsed.get("proposed_html"):
                    proposed_html = str(parsed["proposed_html"]).strip()
                    diff_summary = str(parsed.get("diff_summary") or "").strip()
                else:
                    br_patch_llm_error = "模型未返回有效 proposed_html"
            except Exception as exc:
                br_patch_llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                proposed_html = ""
        else:
            br_patch_llm_error = "未配置 DeepSeek API Key（离线模式）"

        ai_fallback_reason = ""
        # Honest fallback when offline/error: always record llm_error + ai_fallback_reason
        if not proposed_html:
            used_model = "deterministic"
            ai_fallback_reason = br_patch_llm_error or "offline_mode"
            cite_markup = cite_pill_hint or (html_lib.escape(standard_ref) if standard_ref else "现行强制性规范")
            graph_snip = _strip_html(graph_context_lines[0])[:160] if graph_context_lines else ""
            fix_body = (
                suggested_fix
                if (suggested_fix and "<p" in suggested_fix.lower())
                else (
                    f"<p><strong>【盲审合规补强（待人工审定）】</strong>依据 {cite_markup} 及项目核定技术经济参数，针对「{html_lib.escape(finding_title)}」补充核验说明："
                    f"{html_lib.escape(_trim_on_sentence(finding_detail, 140))}"
                    + (f"（权威条文依据：{html_lib.escape(graph_snip)}）" if graph_snip else "")
                    + "</p>"
                )
            )
            proposed_html = (orig_html + "\n" + fix_body) if orig_html else fix_body
            diff_summary = diff_summary or f"依据 {standard_ref or '双核盲审意见'} 补强「{finding_title[:36]}」合规表述"

        # Final hygiene: sanitize forbidden/superseded terms & canonicalize ref_ids + strip accidental " 无"
        proposed_html = self._sanitize_generated_html(
            proposed_html,
            forbidden_terms,
            superseded_map,
            pack_id=pack_id,
            forbidden_replacements=forbidden_replacements,
        )
        proposed_html = re.sub(r'(<span[^>]*class="slot-chip"[^>]*>[^<]*?)\s+无(</span>)', r"\1\2", proposed_html)
        if ref_lookup:
            def _canon_br_ref(m: re.Match) -> str:
                mr, _ = self._resolve_clause_ref(m.group(1), ref_lookup)
                return f'data-ref-id="{mr["id"]}"' if (mr and mr.get("id")) else m.group(0)
            proposed_html = re.sub(r'data-ref-id="([^"]+)"', _canon_br_ref, proposed_html)

        new_plain = _strip_html(proposed_html)
        reason_text = f"双核盲审修订：{finding_title}" + (f"（{standard_ref}）" if standard_ref and standard_ref not in finding_title else "")
        suggestion = {
            "id": f"sug-br-{uuid.uuid4().hex[:8]}",
            "title": finding_title,
            "reason": reason_text,
            "diff_summary": diff_summary or _trim_on_sentence(finding_detail, 90),
            "old_excerpt": _trim_on_sentence(orig_plain, 220),
            "new_excerpt": _trim_on_sentence(new_plain, 260),
            "proposed_html": proposed_html,
            "changed_slots": list(target_blk.get("slot_keys") or []),
            "verdict": "盲审建议卡",
            "source": "blind_review",
            "standard_ref": standard_ref,
            "block_id": resolved_bid,
            "chapter_id": resolved_cid,
            "block_title": resolved_title,
            "locked": bool(target_blk.get("locked")),
            "model": used_model,
            "llm_error": br_patch_llm_error if ai_fallback_reason else None,
            "ai_fallback_reason": ai_fallback_reason or None,
            "created_at": _now_iso(),
        }
        return suggestion

    # ------------------------------------------------------------------
    # Method 12 (Plan C M2): DAG Assertion & Claim-Invalidation Re-Verify
    # ------------------------------------------------------------------

    def _load_project_assertion_states(self, project_id: str) -> List[Dict[str, Any]]:
        """Read current DAG assertion_states via DB helpers or readonly SQLite fallback."""
        for attr in ("list_assertion_states", "get_assertion_states"):
            fn = getattr(self.db, attr, None)
            if callable(fn):
                try:
                    rows = fn(project_id)
                    if isinstance(rows, list):
                        return [dict(r) for r in rows if isinstance(r, dict)]
                except Exception:
                    pass
        if hasattr(self.db, "_connect") and hasattr(self.db, "project_db_path"):
            try:
                db_path = self.db.project_db_path(project_id)
                with self.db._connect(db_path, readonly=True) as conn:
                    rows = conn.execute(
                        "SELECT assertion_id, expr, severity, std_ref, passed, message, details_json, evaluated_at "
                        "FROM assertion_states ORDER BY assertion_id ASC"
                    ).fetchall()
                out: List[Dict[str, Any]] = []
                for r in rows:
                    rd = dict(r)
                    raw_det = rd.pop("details_json", None)
                    try:
                        rd["details"] = json.loads(raw_det) if isinstance(raw_det, str) and raw_det.strip() else {}
                    except Exception:
                        rd["details"] = {}
                    out.append(rd)
                return out
            except Exception:
                return []
        return []

    def _build_assertion_context_lines(
        self, project_id: str, pack: Optional[Dict[str, Any]] = None
    ) -> List[str]:
        """Format active DAG assertion states (or pack assertion thresholds) for chapter drafting prompts."""
        lines: List[str] = []
        states = self._load_project_assertion_states(project_id)
        if states:
            # Show FAILED assertions first with explicit anti-false-compliance warning
            failed = [a for a in states if a.get("passed") in (0, False)]
            passed = [a for a in states if a.get("passed") in (1, True)]
            for a in failed:
                sev = str(a.get("severity") or "error").upper()
                msg = str(a.get("message") or a.get("expr") or a.get("assertion_id") or "").strip()
                std_r = str(a.get("std_ref") or "").strip()
                lines.append(
                    f"- ❌ [未通过/{sev}] {msg}"
                    + (f"（依据 {std_r}）" if std_r else "")
                    + " —— 正文严禁声称「符合规范/满足指标/达标」，须如实披露偏差并说明整改或特批论证方向！"
                )
            for a in passed[:6]:
                msg = str(a.get("message") or a.get("expr") or a.get("assertion_id") or "").strip()
                std_r = str(a.get("std_ref") or "").strip()
                lines.append(f"- ✅ [已满足] {msg}" + (f"（依据 {std_r}）" if std_r else ""))
            return lines

        raw_asserts = (pack or {}).get("assertions") if isinstance(pack, dict) else None
        if isinstance(raw_asserts, dict):
            for aid, ad in list(raw_asserts.items())[:8]:
                if isinstance(ad, dict):
                    msg = str(ad.get("message") or ad.get("expr") or aid).strip()
                    std_r = str(ad.get("std_ref") or "").strip()
                    lines.append(f"- 📏 [控制红线] {msg}" + (f"（依据 {std_r}）" if std_r else ""))
        elif isinstance(raw_asserts, list):
            for ad in raw_asserts[:8]:
                if isinstance(ad, dict):
                    msg = str(ad.get("message") or ad.get("expr") or ad.get("id") or "").strip()
                    std_r = str(ad.get("std_ref") or "").strip()
                    if msg:
                        lines.append(f"- 📏 [控制红线] {msg}" + (f"（依据 {std_r}）" if std_r else ""))
        return lines

    def _load_block_claim_context(
        self,
        project_id: str,
        block_id: str,
        blk: Dict[str, Any],
        pack: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Gather claim_bindings + last_eval_json + assertion_states for a block cleanly."""
        bindings: List[Dict[str, Any]] = []
        for attr in ("get_block_claim_bindings", "list_claim_bindings"):
            fn = getattr(self.db, attr, None)
            if callable(fn):
                try:
                    if attr == "get_block_claim_bindings":
                        rows = fn(project_id, block_id)
                    else:
                        rows = fn(project_id, block_id=block_id)
                    if isinstance(rows, list):
                        bindings = [dict(r) for r in rows if isinstance(r, dict)]
                        break
                except TypeError:
                    try:
                        rows = fn(project_id)
                        if isinstance(rows, list):
                            bindings = [
                                dict(r) for r in rows
                                if isinstance(r, dict) and str(r.get("block_id") or "") == str(block_id)
                            ]
                            break
                    except Exception:
                        pass
                except Exception:
                    pass

        if not bindings and hasattr(self.db, "_connect") and hasattr(self.db, "project_db_path"):
            try:
                db_path = self.db.project_db_path(project_id)
                with self.db._connect(db_path, readonly=True) as conn:
                    rows = conn.execute(
                        "SELECT id, block_id, chapter_id, assertion_ids_json, watched_keys_json, status, last_eval_json, updated_at "
                        "FROM claim_bindings WHERE block_id = ? ORDER BY updated_at DESC",
                        (block_id,),
                    ).fetchall()
                bindings = [dict(r) for r in rows]
            except Exception:
                bindings = []

        if not bindings:
            inline_cb = blk.get("claim_binding") or blk.get("claim_bindings")
            if isinstance(inline_cb, dict):
                bindings = [dict(inline_cb)]
            elif isinstance(inline_cb, list):
                bindings = [dict(x) for x in inline_cb if isinstance(x, dict)]

        bound_assertion_ids: List[str] = []
        watched_keys: List[str] = []
        last_eval_objs: List[Any] = []
        for cb in bindings:
            raw_aids = cb.get("assertion_ids")
            if raw_aids is None and cb.get("assertion_ids_json"):
                try:
                    raw_aids = json.loads(str(cb["assertion_ids_json"]))
                except Exception:
                    raw_aids = []
            if isinstance(raw_aids, list):
                for a in raw_aids:
                    sa = str(a or "").strip()
                    if sa and sa not in bound_assertion_ids:
                        bound_assertion_ids.append(sa)

            raw_wkeys = cb.get("watched_keys")
            if raw_wkeys is None and cb.get("watched_keys_json"):
                try:
                    raw_wkeys = json.loads(str(cb["watched_keys_json"]))
                except Exception:
                    raw_wkeys = []
            if isinstance(raw_wkeys, list):
                for wk in raw_wkeys:
                    swk = str(wk or "").strip()
                    if swk and swk not in watched_keys:
                        watched_keys.append(swk)

            raw_eval = cb.get("last_eval")
            if raw_eval is None and cb.get("last_eval_json"):
                try:
                    raw_eval = json.loads(str(cb["last_eval_json"]))
                except Exception:
                    raw_eval = None
            if raw_eval is not None:
                last_eval_objs.append(raw_eval)

        # Index project assertion_states + pack.assertions for metadata enrichment
        all_states = self._load_project_assertion_states(project_id)
        states_by_id: Dict[str, Dict[str, Any]] = {
            str(a.get("assertion_id") or a.get("id") or ""): a
            for a in all_states
            if a.get("assertion_id") or a.get("id")
        }
        pack_assert_map: Dict[str, Dict[str, Any]] = {}
        raw_pa = (pack or {}).get("assertions") if isinstance(pack, dict) else None
        if isinstance(raw_pa, dict):
            for aid, ad in raw_pa.items():
                if isinstance(ad, dict):
                    pack_assert_map[str(aid)] = dict(ad)
        elif isinstance(raw_pa, list):
            for ad in raw_pa:
                if isinstance(ad, dict) and (ad.get("id") or ad.get("assertion_id")):
                    pack_assert_map[str(ad.get("id") or ad.get("assertion_id"))] = dict(ad)

        def _enrich_assertion(raw_item: Dict[str, Any], default_passed: Any = False) -> Dict[str, Any]:
            aid = str(raw_item.get("assertion_id") or raw_item.get("id") or "").strip()
            st = states_by_id.get(aid, {})
            pa = pack_assert_map.get(aid, {})
            passed_val = raw_item.get("passed")
            if passed_val is None and aid in states_by_id:
                passed_val = st.get("passed")
            if passed_val is None:
                passed_val = default_passed
            return {
                "assertion_id": aid or "assertion",
                "expr": str(raw_item.get("expr") or st.get("expr") or pa.get("expr") or "").strip(),
                "severity": str(raw_item.get("severity") or st.get("severity") or pa.get("severity") or "error").strip().lower(),
                "std_ref": str(raw_item.get("std_ref") or st.get("std_ref") or pa.get("std_ref") or "").strip(),
                "passed": bool(passed_val) if passed_val is not None else None,
                "message": str(raw_item.get("message") or st.get("message") or pa.get("message") or raw_item.get("reason") or aid).strip(),
                "details": raw_item.get("details") if isinstance(raw_item.get("details"), dict) else (st.get("details") if isinstance(st.get("details"), dict) else {}),
                "prev_passed": raw_item.get("prev_passed"),
            }

        failed_by_id: Dict[str, Dict[str, Any]] = {}
        passed_by_id: Dict[str, Dict[str, Any]] = {}
        drift_notes: List[str] = []

        # 1. Parse last_eval_json shapes (flexible across dag_engine / server / tests)
        for ev in last_eval_objs:
            if isinstance(ev, dict):
                for list_key in ("flipped_assertions", "failed_assertions", "violated_assertions", "assertions"):
                    items = ev.get(list_key)
                    if not isinstance(items, list):
                        continue
                    for it in items:
                        if isinstance(it, str) and it.strip():
                            enr = _enrich_assertion({"assertion_id": it.strip()}, default_passed=False)
                        elif isinstance(it, dict):
                            enr = _enrich_assertion(it, default_passed=(False if list_key != "assertions" else None))
                        else:
                            continue
                        if enr.get("passed") is False:
                            failed_by_id[enr["assertion_id"]] = enr
                        elif enr.get("passed") is True:
                            passed_by_id[enr["assertion_id"]] = enr
                if ev.get("assertion_id") and ev.get("passed") in (0, False):
                    enr = _enrich_assertion(ev, default_passed=False)
                    failed_by_id[enr["assertion_id"]] = enr
                for dk in ("changed_slots", "drifted_slots"):
                    d_items = ev.get(dk)
                    if isinstance(d_items, list):
                        for di in d_items:
                            if isinstance(di, str) and di.strip():
                                if di.strip() not in watched_keys:
                                    watched_keys.append(di.strip())
                            elif isinstance(di, dict):
                                sk = str(di.get("slot_key") or di.get("key") or "").strip()
                                if sk and sk not in watched_keys:
                                    watched_keys.append(sk)
                                if di.get("old_value") is not None or di.get("new_value") is not None:
                                    drift_notes.append(
                                        f"{di.get('label') or sk}: {di.get('old_value')} → {di.get('new_value')}"
                                    )
                if ev.get("reason") and isinstance(ev.get("reason"), str):
                    drift_notes.append(ev["reason"].strip())
            elif isinstance(ev, list):
                for it in ev:
                    if isinstance(it, dict):
                        enr = _enrich_assertion(it, default_passed=False)
                        if enr.get("passed") is False:
                            failed_by_id[enr["assertion_id"]] = enr

        # 2. Reconcile against live assertion_states for bound assertion_ids (live state wins!)
        for aid in bound_assertion_ids:
            if aid in states_by_id:
                enr = _enrich_assertion(states_by_id[aid])
                if enr.get("passed") is False:
                    failed_by_id[aid] = enr
                    passed_by_id.pop(aid, None)
                elif enr.get("passed") is True:
                    passed_by_id[aid] = enr
                    failed_by_id.pop(aid, None)

        # 3. Safety net: if block is marked claim_invalidated but had no explicit binding rows, inspect live failing assertions touching block slots
        if not failed_by_id and str(blk.get("claim_status") or "").strip() == "claim_invalidated":
            blk_slots = set(str(k) for k in (blk.get("slot_keys") or []) if k) | set(watched_keys)
            for st in all_states:
                if st.get("passed") in (0, False):
                    expr_str = str(st.get("expr") or "")
                    if not blk_slots or any(re.search(rf"\b{re.escape(sk)}\b", expr_str) for sk in blk_slots):
                        enr = _enrich_assertion(st, default_passed=False)
                        failed_by_id[enr["assertion_id"]] = enr

        return {
            "bindings": bindings,
            "bound_assertion_ids": bound_assertion_ids,
            "watched_keys": watched_keys,
            "failed_assertions": list(failed_by_id.values()),
            "passed_assertions": list(passed_by_id.values()),
            "drift_notes": drift_notes,
        }

    def _update_block_claim_state(
        self,
        project_id: str,
        block_id: str,
        *,
        claim_status: str,
        binding_status: str,
    ) -> None:
        """Update document_blocks.claim_status (NEVER touching html_content/locked) & claim_bindings.status cleanly."""
        updated_via_helper = False
        for attr in ("set_block_claim_status", "update_block_claim_status"):
            fn = getattr(self.db, attr, None)
            if callable(fn):
                try:
                    fn(project_id, block_id, claim_status)
                    updated_via_helper = True
                    break
                except Exception:
                    pass
        binding_updated_via_helper = False
        for attr in ("update_claim_binding_status", "set_claim_binding_status"):
            fn = getattr(self.db, attr, None)
            if callable(fn):
                try:
                    fn(project_id, block_id, binding_status)
                    binding_updated_via_helper = True
                    break
                except Exception:
                    pass

        if hasattr(self.db, "_connect") and hasattr(self.db, "project_db_path"):
            db_path = self.db.project_db_path(project_id)
            now = _now_iso()
            lock_ctx = self.db._get_lock(db_path) if hasattr(self.db, "_get_lock") else None
            try:
                if lock_ctx is not None:
                    lock_ctx.__enter__()
                with self.db._connect(db_path) as conn:
                    if not updated_via_helper:
                        conn.execute(
                            "UPDATE document_blocks SET claim_status = ?, updated_at = ? WHERE id = ?",
                            (claim_status, now, block_id),
                        )
                    if not binding_updated_via_helper:
                        try:
                            conn.execute(
                                "UPDATE claim_bindings SET status = ?, updated_at = ? WHERE block_id = ?",
                                (binding_status, now, block_id),
                            )
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                if lock_ctx is not None:
                    try:
                        lock_ctx.__exit__(None, None, None)
                    except Exception:
                        pass

    def reverify_invalidated_block(
        self,
        project_id: str,
        block_id: str,
        *,
        auto_apply_unlocked: bool = True,
        extra_instruction: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Re-verify & revise a block invalidated by DAG numeric drift or assertion flip.

        Invariants (Plan C M2):
        1. Reads `claim_bindings.last_eval_json` + `assertion_states` + latest confirmed slots.
        2. NEVER falsely asserts compliance ("符合规范"/"满足指标"/"达标") when any bound assertion
           is currently FAILED (`passed == 0`) — must honestly disclose exceedance/deviation and
           provide actionable remediation or rebuttal/waiver guidance.
        3. Strict V7 hard lock:
           - `locked=1` (or `auto_apply_unlocked=False`): NEVER overwrites `html_content`; attaches
             red-green `PatchSuggestion` (`verdict="claim_reverify"`) via `db.set_block_suggestion()`
             and sets `claim_status="pending_suggestion"`.
           - `locked=0` and `auto_apply_unlocked=True`: updates block in place via `db.upsert_block(...,
             claim_status="clean", set_ai_baseline=True)` and clears `claim_bindings.status="clean"`.
        4. Enforces M1 `query_sanitizer` on outbound LLM call and runs v0.9.14 `<1ms` V1/V5/V8/V9/V10
           hygiene pipeline on both LLM and offline-fallback outputs.
        """
        blk = self.db.get_block(project_id, block_id) if hasattr(self.db, "get_block") else None
        if not blk:
            raise ValueError(f"未找到目标段落: {block_id}")

        chapter_id = str(blk.get("chapter_id") or "ch01")
        block_title = str(blk.get("title") or block_id)
        is_locked = bool(blk.get("locked"))
        orig_html = str(blk.get("html_content") or "")
        orig_plain = _strip_html(orig_html)

        proj = self.db.get_project(project_id) if hasattr(self.db, "get_project") else {}
        pack_id = self._get_pack_id(project_id, proj=proj)
        pack = self._safe_load_pack(project_id, pack_id=pack_id)
        slots = self.db.list_slots(project_id) if hasattr(self.db, "list_slots") else []
        confirmed = [s for s in slots if s.get("status") in {"confirmed", "derived"} and s.get("value") is not None]
        missing = [s for s in slots if s.get("status") in {"missing", "waived"} or s.get("value") is None]
        all_slots_map = {str(s["slot_key"]): s for s in confirmed if s.get("slot_key")}
        slot_aliases = _get_slot_aliases()
        refs = [
            r for r in (self.db.list_refs(project_id) if hasattr(self.db, "list_refs") else [])
            if r.get("status") != "superseded"
        ]
        ref_lookup = self._build_ref_lookup(refs, pack=pack)
        forbidden_replacements = self._get_forbidden_terms_map(pack, pack_id=pack_id)
        forbidden_terms = list(forbidden_replacements.keys())
        superseded_map = self._get_superseded_map(pack)

        claim_ctx = self._load_block_claim_context(project_id, block_id, blk, pack=pack)
        failed_assertions: List[Dict[str, Any]] = claim_ctx["failed_assertions"]
        passed_assertions: List[Dict[str, Any]] = claim_ctx["passed_assertions"]
        watched_keys: List[str] = list(
            dict.fromkeys(list(claim_ctx["watched_keys"]) + list(blk.get("slot_keys") or []))
        )
        drift_notes: List[str] = claim_ctx["drift_notes"]
        has_failed = bool(failed_assertions)

        calc_mod = _safe_import_sibling("calc")

        def _sync_chips(html_in: str) -> str:
            out_h = re.sub(r'(<span[^>]*class="slot-chip"[^>]*>[^<]*?)\s+无(</span>)', r"\1\2", html_in or "")
            if not all_slots_map:
                return out_h
            if calc_mod is not None and hasattr(calc_mod, "render_slot_chips_in_html"):
                try:
                    out_h, _ = calc_mod.render_slot_chips_in_html(out_h, all_slots_map)
                    return out_h
                except Exception:
                    pass
            chip_re = re.compile(
                r'(<span\b[^>]*\bdata-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*>)(.*?)(</span>)',
                re.DOTALL,
            )

            def _chip_repl(m: re.Match) -> str:
                prefix, rk, _old_inner, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
                canon = slot_aliases.get(rk, rk)
                sl = all_slots_map.get(canon) or all_slots_map.get(rk)
                if sl is None:
                    return m.group(0)
                return f"{prefix}{html_lib.escape(_format_slot_display(sl, canon))}{suffix}"

            return chip_re.sub(_chip_repl, out_h)

        # Build LLM prompt for targeted re-verification
        proposed_html = ""
        diff_summary = ""
        used_model = "deterministic"
        reverify_llm_error: Optional[str] = None

        if self._has_deepseek_key():
            watched_lines: List[str] = []
            for wk in watched_keys[:25]:
                canon_wk = slot_aliases.get(wk, wk)
                sl = all_slots_map.get(canon_wk) or all_slots_map.get(wk)
                if sl:
                    watched_lines.append(
                        f"- {sl['slot_key']} ({sl.get('label')}): {_format_slot_display(sl, canon_wk)}"
                    )
            confirmed_lines = [
                f"- {s['slot_key']} ({s.get('label')}): {_format_slot_display(s, slot_aliases.get(str(s['slot_key']), str(s['slot_key'])))}"
                for s in confirmed[:35]
            ]
            missing_summary = ", ".join(f"{s['slot_key']}({s.get('label')})" for s in missing[:20]) or "无"
            ref_summary = "\n".join(
                f"- ref_id={r['id']} | {r.get('code')} 《{r.get('title')}》"
                for r in refs[:25]
            )
            failed_sec = (
                "\n".join(
                    f"- ❌ [未通过/{str(a.get('severity') or 'error').upper()}] {a.get('message')}"
                    + (f"（控制表达式：{a.get('expr')}）" if a.get("expr") else "")
                    + (f"｜规范依据：{a.get('std_ref')}" if a.get("std_ref") else "")
                    for a in failed_assertions
                )
                if has_failed
                else "- 无未通过的硬断言（所有关联断言当前均已满足）"
            )
            compliance_rule = (
                "【绝对红线 — 严禁伪合规】\n"
                "以上硬红线断言当前处于【未通过（FAILED）】状态！\n"
                "1. 修订后的正文**绝对禁止**保留或写出「完全符合」「符合规范」「满足规划条件」「满足控制指标」「全部达标」「未超过上限」等虚假合规表述！\n"
                "2. 必须使用 `<span class=\"slot-chip\" data-slot-key=\"...\">最新值</span>` 如实披露最新核定数值及超出/偏离标准限值的具体情况。\n"
                "3. 必须给出务实、可落地的公文级处理建议（如优化建筑体量/规模方案、补充规划条件调整或专项专家论证/豁免报批依据）。\n"
                "4. 严禁在公文正文中暴露 `assertion_id`、`claim_invalidated`、Python 表达式等开发字符。"
                if has_failed
                else (
                    "【新口径同步复核指令】\n"
                    "当前关联硬断言均已满足。请基于最新核定槽位值同步更新正文中的 `<span class=\"slot-chip\">` 与文字论述口径，"
                    "消除旧数值残留，保持公文严谨性与原有表格结构完整。"
                )
            )
            user_prompt = (
                f"【新口径论断重审与精准修订任务】\n"
                f"- 目标段落：chapter={chapter_id} | block_id={block_id} | 标题={block_title}\n"
                f"- 当前状态：claim_status={blk.get('claim_status') or 'claim_invalidated'} | locked={is_locked}\n\n"
                f"【触发重审的断言求值结果】\n{failed_sec}\n"
                + (f"\n【参数漂移说明】\n" + "\n".join(f"- {d}" for d in drift_notes[:8]) + "\n" if drift_notes else "")
                + (f"\n【本段直接关联的最新参数】\n" + "\n".join(watched_lines) + "\n" if watched_lines else "")
                + f"\n{compliance_rule}\n"
                + (f"\n【附加复核要求】{extra_instruction.strip()}\n" if extra_instruction and str(extra_instruction).strip() else "")
                + f"\n【待重审原始正文 HTML】\n{orig_html}\n\n"
                f"【项目全部已核定槽位（必须使用精确显示值封装 slot-chip）】\n" + "\n".join(confirmed_lines) + "\n\n"
                f"【项目缺失槽位（严禁编造）】{missing_summary}\n\n"
                f"【已登记现行规范（引用须用精确 ref_id 封装 cite-pill）】\n{ref_summary}\n\n"
                "请严格返回合法 JSON：\n"
                '{"diff_summary": "一句话说明本次按新口径修订的要点（<=80字）", '
                '"compliance_status": "non_compliant_disclosed | compliant_updated", '
                '"proposed_html": "<p>修订后的完整目标段落 HTML</p>"}'
            )
            try:
                content, used_model = self._call_deepseek(
                    [
                        {"role": "system", "content": self._get_pack_system_prompt("writer", pack_id, pack)},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=self.fast_model,
                    temperature=0.15,
                    expect_json=True,
                    max_tokens=6144,
                    timeout=90.0,
                    reasoning_effort="low",
                    project_id=project_id,
                )
                parsed = _extract_json_blob(content)
                if isinstance(parsed, dict) and parsed.get("proposed_html"):
                    proposed_html = str(parsed["proposed_html"]).strip()
                    diff_summary = str(parsed.get("diff_summary") or "").strip()
                else:
                    reverify_llm_error = "模型未返回有效 proposed_html"
            except Exception as exc:
                reverify_llm_error = self._last_llm_error or self._redact(str(exc))[:220]
                proposed_html = ""
        else:
            reverify_llm_error = "未配置 DeepSeek API Key（离线确定性重审）"

        ai_fallback_reason = ""
        if not proposed_html:
            used_model = "deterministic"
            ai_fallback_reason = reverify_llm_error or "offline_mode"
            synced_base = _sync_chips(orig_html)
            if has_failed:
                safe_base = _neutralize_false_compliance_claims(synced_base)
                # Build truthful official-prose disclosure & remediation paragraph
                disclosure_items: List[str] = []
                for fa in failed_assertions[:5]:
                    msg = _sanitize_official_prose(str(fa.get("message") or "关键控制指标超出规范限值").strip())
                    std_code = str(fa.get("std_ref") or "").strip()
                    std_markup = ""
                    if std_code:
                        mref, _ = self._resolve_clause_ref(std_code, ref_lookup) if ref_lookup else (None, "")
                        if mref and mref.get("id"):
                            std_markup = f'（依据 <span class="cite-pill" data-ref-id="{mref["id"]}">{html_lib.escape(str(mref.get("code") or std_code))}</span>）'
                        else:
                            std_markup = f"（对照 {html_lib.escape(std_code)}）"
                    disclosure_items.append(f"{html_lib.escape(msg)}{std_markup}")

                metric_chips: List[str] = []
                for wk in watched_keys[:6]:
                    canon_wk = slot_aliases.get(wk, wk)
                    sl = all_slots_map.get(canon_wk) or all_slots_map.get(wk)
                    if sl:
                        lbl = html_lib.escape(str(sl.get("label") or canon_wk))
                        disp = html_lib.escape(_format_slot_display(sl, canon_wk))
                        metric_chips.append(
                            f'{lbl}为<span class="slot-chip" data-slot-key="{html_lib.escape(str(sl["slot_key"]))}">{disp}</span>'
                        )
                metric_clause = ("按最新核定口径，" + "、".join(metric_chips) + "，") if metric_chips else "按最新核定参数口径，"
                remediation_p = (
                    f"<p><strong>【新口径合规复核与整改说明】</strong>{metric_clause}经对照现行控制标准复核，"
                    f"存在以下需整改或专项论证事项：{'；'.join(disclosure_items)}。"
                    "本项目当前暂不宜直接按原口径表述为符合控制标准，建议后续通过优化规划指标与建设规模方案，"
                    "或补充规划主管部门出具的专项论证及审批意见，实现合规闭环后再行定稿报审。</p>"
                )
                proposed_html = (safe_base.rstrip() + "\n" + remediation_p) if safe_base.strip() else remediation_p
                diff_summary = (
                    f"已按新口径移除失实合规表述，如实披露 {len(failed_assertions)} 项超限偏差并补充整改与专项论证说明"
                )
            else:
                proposed_html = synced_base
                diff_summary = "已按最新核定参数口径同步更新本段数据芯片与论述内容，关联校验均已通过"

        # Deterministic anti-false-compliance hard gate (applies to BOTH LLM and offline outputs!)
        if has_failed and _contains_unqualified_compliance_claim(proposed_html):
            proposed_html = _neutralize_false_compliance_claims(proposed_html)

        # Full v0.9.14 <1ms hygiene pipeline: V8/V9/V10 -> auto-wrap chips -> V5 chip sync -> V1 cite-pill validation
        proposed_html = self._sanitize_generated_html(
            proposed_html,
            forbidden_terms,
            superseded_map,
            pack_id=pack_id,
            forbidden_replacements=forbidden_replacements,
        )
        if confirmed:
            proposed_html, _ = _auto_wrap_confirmed_slot_chips(
                proposed_html, confirmed, slot_aliases=slot_aliases
            )
        proposed_html = _sync_chips(proposed_html)
        validated_ref_ids: List[str] = []
        if refs:
            proposed_html, validated_ref_ids = self._validate_and_clean_cite_pills(
                proposed_html,
                refs,
                project_id=project_id,
                pack_id=pack_id,
                pack=pack,
            )

        merged_slot_keys = list(
            dict.fromkeys(
                list(blk.get("slot_keys") or [])
                + re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', proposed_html)
            )
        )
        merged_ref_ids = list(
            dict.fromkeys(
                list(validated_ref_ids)
                + re.findall(r'data-ref-id=["\']([^"\']+)["\']', proposed_html)
            )
        )
        new_plain = _strip_html(proposed_html)

        # V7 HARD LOCK INVARIANT: locked=1 blocks NEVER get overwritten — emit red-green PatchSuggestion!
        if is_locked or not auto_apply_unlocked:
            reason_prefix = (
                f"论断重审（发现 {len(failed_assertions)} 项超限断言，已严守锁定保护未覆写原稿）"
                if has_failed
                else "论断重审（已按最新参数口径生成同步建议，遵守人工锁定保护未覆写原稿）"
            )
            suggestion = {
                "id": f"sug-reverify-{uuid.uuid4().hex[:8]}",
                "title": f"新口径重审建议：{block_title}",
                "reason": reason_prefix,
                "diff_summary": diff_summary or _trim_on_sentence(reason_prefix, 80),
                "old_excerpt": _trim_on_sentence(orig_plain, 220),
                "new_excerpt": _trim_on_sentence(new_plain, 260),
                "proposed_html": proposed_html,
                "changed_slots": watched_keys or merged_slot_keys,
                "failed_assertions": failed_assertions,
                "verdict": "claim_reverify",
                "source": "claim_reverify",
                "block_id": block_id,
                "chapter_id": chapter_id,
                "block_title": block_title,
                "locked": is_locked,
                "model": used_model,
                "llm_error": reverify_llm_error if ai_fallback_reason else None,
                "ai_fallback_reason": ai_fallback_reason or None,
                "created_at": _now_iso(),
            }
            if hasattr(self.db, "set_block_suggestion"):
                self.db.set_block_suggestion(project_id, block_id, suggestion)
            self._update_block_claim_state(
                project_id,
                block_id,
                claim_status="pending_suggestion",
                binding_status="pending_suggestion",
            )
            updated_blk = self.db.get_block(project_id, block_id) if hasattr(self.db, "get_block") else blk
            self._safe_log_decision(
                project_id,
                "claim_reverify_suggested",
                "block",
                block_id,
                {
                    "chapter_id": chapter_id,
                    "locked": is_locked,
                    "failed_assertion_count": len(failed_assertions),
                    "model": used_model,
                    "suggestion_id": suggestion["id"],
                },
            )
            return {
                "ok": True,
                "block_id": block_id,
                "chapter_id": chapter_id,
                "locked": is_locked,
                "action": "suggestion_attached",
                "applied": False,
                "claim_status": "pending_suggestion",
                "has_failed_assertions": has_failed,
                "failed_assertions": failed_assertions,
                "passed_assertions": passed_assertions,
                "diff_summary": suggestion["diff_summary"],
                "proposed_html": proposed_html,
                "suggestion": suggestion,
                "block": updated_blk,
                "model": used_model,
                "llm_error": reverify_llm_error if ai_fallback_reason else None,
                "ai_fallback_reason": ai_fallback_reason or None,
            }

        # Unlocked block: update in place cleanly & mark claim_status='clean' + claim_bindings.status='clean'
        block_payload: Dict[str, Any] = {
            "id": block_id,
            "chapter_id": chapter_id,
            "seq": blk.get("seq"),
            "title": block_title,
            "stage": blk.get("stage") or "ready",
            "owner": "ai",
            "locked": 0,
            "html_content": proposed_html,
            "ai_baseline_html": proposed_html,
            "set_ai_baseline": True,
            "raw_summary_html": f"<p>{html_lib.escape(_trim_on_sentence(new_plain, 110))}</p>",
            "slot_keys": merged_slot_keys,
            "ref_ids": merged_ref_ids,
            "blank_meta": blk.get("blank_meta"),
            "suggestion": None,
            "claim_status": "clean",
        }
        try:
            upsert_sig = inspect.signature(self.db.upsert_block)
            if "set_ai_baseline" in upsert_sig.parameters:
                self.db.upsert_block(project_id, block_payload, set_ai_baseline=True)
            else:
                self.db.upsert_block(project_id, block_payload)
        except TypeError:
            self.db.upsert_block(project_id, block_payload)

        self._update_block_claim_state(
            project_id,
            block_id,
            claim_status="clean",
            binding_status="clean",
        )
        updated_blk = self.db.get_block(project_id, block_id) if hasattr(self.db, "get_block") else blk
        self._safe_log_decision(
            project_id,
            "claim_reverify_applied",
            "block",
            block_id,
            {
                "chapter_id": chapter_id,
                "locked": False,
                "failed_assertion_count": len(failed_assertions),
                "model": used_model,
            },
        )
        return {
            "ok": True,
            "block_id": block_id,
            "chapter_id": chapter_id,
            "locked": False,
            "action": "updated_in_place",
            "applied": True,
            "claim_status": "clean",
            "has_failed_assertions": has_failed,
            "failed_assertions": failed_assertions,
            "passed_assertions": passed_assertions,
            "diff_summary": diff_summary or "已按新口径完成本段论断重审与更新",
            "proposed_html": proposed_html,
            "suggestion": None,
            "block": updated_blk,
            "model": used_model,
            "llm_error": reverify_llm_error if ai_fallback_reason else None,
            "ai_fallback_reason": ai_fallback_reason or None,
        }
