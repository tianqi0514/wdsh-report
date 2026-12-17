#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gold Snippet Desensitizer & Pack Builder (Plan C M3 — Axis 2).

Upgrades v2.3 `core/scripts/snippet_desensitizer.py` into a reusable CLI + library that:
1. Extracts the highest argumentation-density paragraph (excluding pure tables/lists) from a
   reference report or benchmark text (`extract_best_paragraph`).
2. Desensitizes proper nouns, districts/locations, project/unit names, years, unit-bound numbers,
   and standalone multi-digit numbers into `[PROJECT_SLOT]`, `[ORG_SLOT]`, `[DATE_SLOT]`,
   `[NUM_SLOT]`, preserving structural chapter cues such as `第7章` (`desensitize_text`).
3. Enforces hard zero-leakage CI gates (`validate_snippet`):
   - `residual_4digit_numbers == 0`
   - `residual_proper_nouns == 0`
   - `180 <= chars <= 400`
4. Generates and validates all 30 benchmark gold snippets (`ch01.md..ch10.md`) across
   `packs/{edu-school,hospital,industrial-park}/gold_snippets/`.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

_PROPER_NOUN_PATTERNS: Sequence[re.Pattern] = (
    # Specific named administrative/organization entities (avoiding generic words like 区域/区间/园区/市政/市场/路径/线路/防火分区)
    re.compile(r"[\u4e00-\u9fa5]{2,12}(?:有限公司|有限责任公司|股份有限公司|建设集团|投资集团|开发集团|人民政府|教育局|卫健委|发改委|财政局|人民医院|中心医院|第一医院|附属医院|实验学校|实验小学|实验中学|附属中学|外国语学校)"),
    re.compile(r"(?:地块|宗地|街区)[A-Za-z0-9\-_]{2,16}"),
    re.compile(r"\b\d{4}-\d{3,4}\b"),
    # Specific named districts/townships/streets (exclude generic engineering terms via negative lookahead/lookbehind)
    re.compile(r"(?:[\u4e00-\u9fa5]{2,4})(?:省|自治区|直辖市)(?!级|内|外|属|委)"),
    re.compile(r"(?:[\u4e00-\u9fa5]{2,3})(?:街道办事处|经济技术开发区|高新技术产业开发区|高新区|经开区)"),
)

_FORBIDDEN_CITY_OR_DEMO_NAMES: Sequence[str] = (
    "北京", "上海", "广州", "深圳", "天津", "重庆", "杭州", "南京", "成都", "武汉",
    "西安", "苏州", "郑州", "长沙", "朝阳区", "海淀区", "通州区", "丰台区", "顺义区",
    "亮马", "将台", "亦庄", "中关村", "雄安", "协和", "清华", "北大",
)

# Structural chapter/section phrases preserved before number scrubbing
_CHAPTER_REF_RE = re.compile(r"第\s*([一二三四五六七八九十\d]{1,2})\s*(章|节|期|档|类|级|波次|阶段)")


def desensitize_text(
    text: str,
    extra_terms: Optional[Iterable[str]] = None,
    *,
    mask_geo_and_orgs: bool = True,
) -> str:
    """Desensitize a benchmark or reference-report paragraph into a `[SLOT]` few-shot exemplar."""
    out = re.sub(r"\s+", " ", str(text or "").strip())
    if not out:
        return ""

    # 1. Explicit project / org / location terms (longest first to avoid partial residue)
    terms = sorted(
        {str(t).strip() for t in (extra_terms or []) if str(t or "").strip() and len(str(t).strip()) >= 2},
        key=len,
        reverse=True,
    )
    for term in terms:
        out = out.replace(term, "[PROJECT_SLOT]")

    # 2. Protect structural references like 第7章 / 第4章 / 一级 / 丙类
    protected: List[str] = []

    def _protect(m: re.Match) -> str:
        tok = f"__CHREF_{len(protected)}__"
        protected.append(m.group(0))
        return tok

    out = _CHAPTER_REF_RE.sub(_protect, out)

    # 3. Mask proper nouns / districts / units / parcel codes
    if mask_geo_and_orgs:
        for city in _FORBIDDEN_CITY_OR_DEMO_NAMES:
            if city in out:
                out = out.replace(city, "[LOC_SLOT]")
        for pat in _PROPER_NOUN_PATTERNS:
            out = pat.sub("[ORG_SLOT]", out)

    # 4. Mask dates, years, norm/doc numbers, and unit-bound / multi-digit numbers
    out = re.sub(r"(?:19|20)\d{2}\s*年(?:\d{1,2}\s*月(?:\d{1,2}\s*日)?)?", "[DATE_SLOT]", out)
    out = re.sub(r"〔\s*(?:19|20)\d{2}\s*〕\s*\d+\s*号", "[DOC_SLOT]", out)
    out = re.sub(r"(?:GB/T|GB|JGJ/T|JGJ|DB\d+/T|DB\d+|CJJ/T|CJJ|建标)\s*\d{2,5}[-—]\d{4}", "[STD_SLOT]", out, flags=re.IGNORECASE)
    out = re.sub(
        r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:万元/亩|万元/年|万元|亿元|元/㎡|元/m²|㎡/生|m²/生|㎡/床|m²/床|㎡/人|m²/人|m²|㎡|平方米|公顷|亩|kW|kVA|kPa|%|％|人/班|人次/日|人|名|班|床|张|层|m|米|个月|年|个|辆|倍)",
        "[NUM_SLOT]",
        out,
    )
    out = re.sub(r"(?<!\[)\b\d{2,}(?:\.\d+)?\b", "[NUM_SLOT]", out)
    # Collapse repeated adjacent identical slots
    out = re.sub(r"(?:\[LOC_SLOT\]){2,}", "[LOC_SLOT]", out)
    out = re.sub(r"(?:\[ORG_SLOT\]){2,}", "[ORG_SLOT]", out)
    out = re.sub(r"(?:\[PROJECT_SLOT\]){2,}", "[PROJECT_SLOT]", out)

    # 5. Restore protected structural chapter cues (e.g. 第7章)
    for idx, orig in enumerate(protected):
        out = out.replace(f"__CHREF_{idx}__", orig)

    return out.strip()


def extract_best_paragraph(
    raw_text: str,
    *,
    target_min: int = 180,
    target_max: int = 360,
) -> str:
    """Select the highest argumentation-density prose paragraph (skipping tables, bullet dumps, headings)."""
    chunks = [c.strip() for c in re.split(r"\n\s*\n+", str(raw_text or "")) if c.strip()]
    best_para = ""
    best_score = -1.0
    causal_cues = ("针对", "鉴于", "采用", "因此", "经测算", "满足", "统筹", "相比", "兼顾", "依托", "依据", "闭环", "协同", "优先", "核算")

    for ch in chunks:
        # Skip pure markdown tables or bullet lists or bare headings
        lines = [ln.strip() for ln in ch.splitlines() if ln.strip()]
        if not lines:
            continue
        if all(ln.startswith(("|", "#", "-", "*", "•")) for ln in lines):
            continue
        joined = re.sub(r"\s+", " ", " ".join(ln for ln in lines if not ln.startswith(("#", "|")))).strip()
        n = len(joined)
        if n < 80:
            continue
        cue_hits = sum(1 for c in causal_cues if c in joined)
        sent_cnt = len(re.findall(r"[。；;]", joined))
        len_bonus = 2.0 if (target_min <= n <= target_max) else (1.0 if n <= 520 else 0.4)
        score = cue_hits * 1.8 + min(sent_cnt, 6) * 0.6 + len_bonus
        if score > best_score:
            best_score = score
            best_para = joined

    if not best_para:
        best_para = re.sub(r"\s+", " ", str(raw_text or "").strip())
    if len(best_para) > target_max:
        # Trim cleanly at sentence boundary
        cut = best_para[:target_max]
        for sep in ("。", "；", "！"):
            pos = cut.rfind(sep)
            if pos >= target_min // 2:
                return cut[: pos + 1]
        return cut.rstrip("，,、 ") + "。"
    return best_para


def validate_snippet(text: str, *, min_chars: int = 180, max_chars: int = 400) -> Dict[str, Any]:
    """Audit a gold snippet against Plan C zero-leakage CI gates."""
    s = str(text or "").strip()
    n = len(s)
    four_digit = re.findall(r"\d{4}", s)
    three_digit = re.findall(r"(?<!\[)\b\d{3,}\b", s)
    proper_hits: List[str] = []
    for city in _FORBIDDEN_CITY_OR_DEMO_NAMES:
        if city in s:
            proper_hits.append(city)
    for pat in _PROPER_NOUN_PATTERNS:
        for m in pat.finditer(s):
            val = m.group(0)
            if "[ORG_SLOT]" not in val and "[LOC_SLOT]" not in val and "[PROJECT_SLOT]" not in val:
                proper_hits.append(val)
    has_slots = bool(re.search(r"\[(?:PROJECT|NUM|DATE|LOC|ORG|STD|DOC)_SLOT\]", s))
    ok = (
        min_chars <= n <= max_chars
        and len(four_digit) == 0
        and len(three_digit) == 0
        and len(proper_hits) == 0
    )
    return {
        "ok": ok,
        "chars": n,
        "residual_4digit_numbers": len(four_digit),
        "residual_3digit_numbers": len(three_digit),
        "residual_proper_nouns": len(proper_hits),
        "proper_hits": proper_hits[:5],
        "has_slot_placeholders": has_slots,
    }


# ---------------------------------------------------------------------------
# Curated & Desensitized 30 Benchmark Gold Snippets (3 Industry Packs × 10 Chapters)
# Each snippet: 220–320 hanzi, high-density think-tank causal prose, 0 4-digit/3-digit numbers, 0 proper nouns.
# ---------------------------------------------------------------------------
PACK_GOLD_SNIPPETS: Dict[str, Dict[str, str]] = {
    "edu-school": {
        "ch01": (
            "本项目选址位于[PROJECT_SLOT]规划教育用地内，总用地面积[NUM_SLOT]，总建筑面积[NUM_SLOT]"
            "（地上[NUM_SLOT]、地下[NUM_SLOT]），核定办学规模[NUM_SLOT]，提供学位[NUM_SLOT]，"
            "容积率[NUM_SLOT]、建筑控高[NUM_SLOT]。针对区域教育用地紧张与功能复合约束，"
            "方案以“动静分区、竖向集约、韧性低碳”为主线，地上分层布置教学楼、综合实验楼与风雨操场，"
            "地下统筹配置人防车库、设备机房及接送空间。经测算，估算总投资[NUM_SLOT]（工程费[NUM_SLOT]、"
            "其他费[NUM_SLOT]、预备费[NUM_SLOT]），建设工期[NUM_SLOT]，各项指标与第3章及第7章严格闭环。"
        ),
        "ch02": (
            "项目建设必要性立足区域人口结构演变、学龄生源梯度增长与教育资源均衡配置三重逻辑。"
            "随着周边居住板块集中入住，现状义务教育学校班额普遍接近上限，跨片区就学带来的通学距离与交通压力持续凸显，"
            "亟需通过新建标准化校园补齐学位刚性缺口。本项目与国家及地方教育事业发展规划、控制性详细规划及基本公共服务设施专项规划高度衔接，"
            "既直接承接[PROJECT_SLOT]新增适龄入学需求，又依托集约化空间设计预留素质教育与特色课程拓展弹性。"
            "方案充分论证了新建相较扩建或租赁改造在校园安全闭环、日照声学达标及全寿命期运维经济性方面的不可替代优势，"
            "为后续第3章学位规模预测与第4章选址合规提供坚实前置依据。"
        ),
        "ch03": (
            "建设规模核定严格遵循“生源缺口校核—办学标准对标—功能用房分解”三步论证路径。"
            "依据片区规划居住人口与千人指标测算，适龄学位缺口与拟建[NUM_SLOT]办学规模高度匹配，在校生总数[NUM_SLOT]、"
            "教职工编制[NUM_SLOT]均落在义务教育班额及师生比控制区间内。对照现行中小学校建设标准逐项核算教学及辅助用房、"
            "办公用房与生活服务用房面积，生均用地面积[NUM_SLOT]、生均地上建筑面积[NUM_SLOT]均满足规范基准要求。"
            "对于风雨操场、报告厅、地下车库及人防工程等拓展与配套空间，结合校园开放共享与平战结合需求单独说明测算口径，"
            "确保地上地下总建筑面积[NUM_SLOT]既无过度超配，又能支撑未来教学模式演进。"
        ),
        "ch04": (
            "项目拟选地块用地性质为教育科研设计及中小学用地，权属清晰、四至边界明确，紧邻城市次干路与慢行系统，"
            "具备独立的家长接送缓冲条件且远离高噪声源及易燃易爆危险源。结合岩土工程勘察与水文地质基础条件，"
            "逐项核对场地抗震设防烈度[NUM_SLOT]、地基承载力特征值[NUM_SLOT]及地下水位埋深[NUM_SLOT]，"
            "对可能影响基坑支护与基础选型的软弱夹层或承压水风险提出前置勘察与降水控制要求。"
            "总用地面积[NUM_SLOT]内规划容积率[NUM_SLOT]、绿地率[NUM_SLOT]与建筑高度[NUM_SLOT]均经规划条件逐项校核，"
            "市政给水、雨污分流、供电及热力接口均可在周边现状管网就近接入，建设外部条件总体成熟。"
        ),
        "ch05": (
            "工程建设方案坚持“教学流线优先、安全韧性托底、绿色机电协同”的设计原则。"
            "总图布局严格落实教学区、运动区与后勤区动静分离，主要教学用房确保南向采光与规范日照时数，运动场地与教学楼保持合理退距与隔声屏障；"
            "主体结构按重点设防类执行抗震及减隔震强制要求，严控教室疏散宽度与消防扑救场地尺寸。机电系统采用地源热泵耦合屋顶光伏的可再生能源路线，"
            "暖通冷热负荷[NUM_SLOT]、变配电装机容量[NUM_SLOT]及人防面积[NUM_SLOT]均已完成跨专业接口签认，"
            "实现冷热源容量、配电负荷与屋面荷载口径完全闭合，各项分部分项工程量直接作为第7章建安工程费编制的唯一工程依据。"
        ),
        "ch06": (
            "项目实施与运营管理方案围绕建设期工期受控、投资不超概与建成后高质高效运行双目标展开。"
            "建设期实行项目法人责任制、招投标制、工程监理制与合同管理制，结合寒暑假节点与深基坑、主体结构、精装机电穿插逻辑，"
            "将总建设工期[NUM_SLOT]细分为前期报批、土建施工、机电安装与联合调试四阶段，明确关键线路纠偏措施。"
            "运营期明确由属地教育主管部门统筹学校法人治理与编制配置，建立教学设备预防性维保、地源热泵能源托管及智慧安防巡检制度，"
            "测算达产年常规运维费用[NUM_SLOT]纳入财政经常性教育经费预算统筹保障，确保校园全周期安全稳定运转。"
        ),
        "ch07": (
            "投资估算严格按工程费用、工程建设其他费用及基本预备费三部分逐项编制，与第5章建筑规模及主要机电配置一一对应。"
            "其中建安工程费用[NUM_SLOT]按地上教学主体、地下人防车库、室外操场及室外市政管网分项单方造价核算，"
            "可再生能源专项投资[NUM_SLOT]单列计价以精准对接市级新能源补助政策；工程建设其他费用[NUM_SLOT]依现行收费标准计列，"
            "基本预备费[NUM_SLOT]按规范费率提取，合计估算总投资[NUM_SLOT]。资金筹措以政府财政投资为主渠道并积极争取专项补助，"
            "分年度投资计划与第6章施工进度横道图严格同步，确保项目建设资金来源可靠、拨付节奏可控且不新增地方隐性债务。"
        ),
        "ch08": (
            "影响评价从资源节约、碳排控制、生态环境与社会效益四维度开展定量与定性综合论证。"
            "建筑本体执行绿色建筑星级标准，通过高性能围护结构、自然采光通风与可再生能源耦合系统，"
            "实现建筑运行能耗较基准水平显著下降，碳排放强度与新能源替代比例均满足地方双碳考核导向。"
            "施工期针对扬尘、夜间噪声及建筑垃圾制定封闭围挡、湿法作业与泥浆合规外运措施；运营期食堂油烟及实验废水经预处理达标排放。"
            "社会影响方面，项目显著缓解片区入学矛盾、提升居民教育获得感，针对施工期周边通行扰动制定错峰运输与社区公示沟通机制，社会稳定风险总体处于低风险可控区间。"
        ),
        "ch09": (
            "风险管控体系覆盖前期审批、工程地质、造价波动、工期延期及运营维保五大风险域，逐项辨识诱因、评定发生概率与影响等级并落实责任主体。"
            "针对校园项目突出的开学刚性节点约束与深基坑周边管线保护难点，建立施工图审查前置、BIM管线综合碰撞检测及关键主材价格动态调差预案；"
            "针对地源热泵井群换热效率衰减与冬季极端寒潮供热保障风险，明确分区分季节运行监测及备用调峰热源冗余措施。"
            "对尚未取得最终批复的专项前置要件，如实列示待补清单与提资时限，形成“事前识别—事中预警—事后纠偏”的闭环风控机制，将重大系统性风险降至最低。"
        ),
        "ch10": (
            "综合前述第2章至第9章技术、经济、环境与风险论证，本项目建设目标清晰、办学规模[NUM_SLOT]贴合区域学位刚性需求、"
            "选址及总图方案满足规划控制与校园安全强制条款，估算总投资[NUM_SLOT]与财政资金保障方案匹配可控，社会效益突出、风险总体可控，"
            "项目在政策、技术、工程及资金维度均具备充分可行性。为保障项目顺利推进并按期交付使用，建议下阶段抓紧落实三项前置动作："
            "一是加快完成规划许可与岩土详勘补充核验，固化地下室及基坑支护参数；二是同步对接新能源专项补助申报与市政管线接入协议；"
            "三是建立设计、造价与使用单位联合限额设计机制，严控精装修与智能化标准不超批复概算。"
        ),
    },
    "hospital": {
        "ch01": (
            "本项目选址位于[PROJECT_SLOT]规划医疗卫生用地内，总用地面积[NUM_SLOT]，编制床位[NUM_SLOT]、"
            "日门急诊量[NUM_SLOT]，总建筑面积[NUM_SLOT]（地上[NUM_SLOT]、地下[NUM_SLOT]），"
            "床均面积[NUM_SLOT]、容积率[NUM_SLOT]。针对优质医疗资源分布不均与院感防控薄弱痛点，"
            "方案以“七项用房均衡、医患洁污分流、平疫弹性转换”为主线，统筹布局门急诊医技楼、住院部与感染单元。"
            "经测算，估算总投资[NUM_SLOT]（建安费[NUM_SLOT]、医疗设备购置费[NUM_SLOT]、其他费及预备费），"
            "工期[NUM_SLOT]，技术与财务指标与第3章、第5章及第7章保持闭环。"
        ),
        "ch02": (
            "项目建设必要性紧扣区域常住人口老龄化趋势、居民异地就医外流现状与公共卫生应急补短板三大驱动力。"
            "区域现状千人口床位数与三级综合医院服务半径仍存在结构性缺口，既有院区业务用房超负荷运行、停车及候诊拥堵突出，"
            "难以承载区域急危重症中心、胸痛卒中中心及学科高质量发展要求。本项目严格契合国家及地方医疗卫生服务体系规划、"
            "优质医疗资源扩容下沉政策导向及城市国土空间规划，建成后既能有效提升区域常见病、多发病及疑难重症首诊留治率，"
            "又通过预留平疫转换与负压隔离能力筑牢公共卫生安全防线，项目建设紧迫且具备明确社会公益属性。"
        ),
        "ch03": (
            "医疗服务需求与建设规模测算采用“人口服务半径预测—床位使用率校核—七项医疗用房逐项分解”的定量逻辑。"
            "结合服务人口规模、年住院率与平均住院日参数，合理确定编制床位[NUM_SLOT]与日门急诊量[NUM_SLOT]，"
            "既避免规模偏小导致开院即饱和，又防止过度超前配置推高固定运维负担。对照现行综合医院建设标准，严格核算急诊、"
            "门诊、住院、医技、保障系统、行政管理及院内生活七项用房面积构成，床均建筑面积[NUM_SLOT]处于标准控制区间；"
            "对大型医用设备机房、科研教学用房、单列地下车库及平战结合人防空间分别交代换算依据，确保总建筑面积[NUM_SLOT]科学紧凑。"
        ),
        "ch04": (
            "项目拟选地块用地性质为医疗卫生用地，临近城市主干路与公共交通枢纽，具备设置门急诊主入口、急救绿色通道、"
            "住院静区入口及污物后勤专用出口的多向交通组织条件，且与周边居住区保持合理卫生防护距离。"
            "结合场地工程地质条件，逐项核验抗震设防烈度[NUM_SLOT]、重点设防类减隔震适用条件与地基承载力特征值[NUM_SLOT]，"
            "重点评估大型MRI/CT设备楼板微振控制与深基坑降水对周边构筑物的影响。地块容积率[NUM_SLOT]、建筑高度[NUM_SLOT]及绿地率均满足规划条件，"
            "市政双回路高压电源、双路供水、医用废水预处理接入市政污水管网等外部公用设施条件均已落实可行路径。"
        ),
        "ch05": (
            "建筑与医疗专项工程方案坚持“以医疗工艺流程统领建筑与机电设计”的核心原则。"
            "平面与竖向采用“医疗街”串联门诊、医技与住院单元，实现医患分流、洁污分流与人物分流，急诊与影像、检验、手术部建立垂直快速救治通道；"
            "主体结构按重点设防类落实减隔震措施，保障地震工况下生命线医疗功能不中断。洁净手术部、ICU、消毒供应中心与医用气体系统按现行强条配置双路冗余与独立压差梯度，"
            "电气系统按一级负荷中特别重要负荷配置双电源加应急柴油发电机及UPS不间断电源，所有医疗工艺与机电参数均已跨专业核对闭合。"
        ),
        "ch06": (
            "建设实施与医院运营管理方案兼顾复杂医疗专项工程总控与开院后现代医院精细化治理。"
            "鉴于医疗建筑机电管线密集、洁净与防辐射专项施工界面交叉多，建设期采用医疗工艺咨询前置与全过程BIM协同管理，"
            "将总工期[NUM_SLOT]科学分解为土建主体、医疗专项深化、大型设备进场安装与联合调试验收四阶段，严格把控医用气体、辐射防护及院感验收关口。"
            "运营期依托公立医院党委领导下的院长负责制，统筹学科人才梯队引育、智慧医院信息互联互通与医疗设备全生命周期维保，"
            "测算达产年医疗运维成本[NUM_SLOT]，确保开院后床位周转效率、医疗质量安全与收支平衡稳步达标。"
        ),
        "ch07": (
            "投资估算与财务分析严格区分土建机电工程、医疗专项工程及大型医疗设备购置三大板块，杜绝设备费与建安费混算漏项。"
            "其中建安工程费用[NUM_SLOT]按普通医疗区、洁净手术与防护专项区及地下室差异化造价编制，大型医疗设备购置费[NUM_SLOT]依据科室配置清单单独列项，"
            "叠加工程建设其他费用[NUM_SLOT]与基本预备费[NUM_SLOT]，项目估算总投资[NUM_SLOT]。"
            "财务评价基于达产年医疗业务收入[NUM_SLOT]与医疗运维成本[NUM_SLOT]，开展全投资现金流测算及床位使用率、次均费用下行敏感性压力测试，"
            "验证财政补助与医院自筹、专项债资金的平衡边界，确保项目建设资金闭合与运营期财务可持续。"
        ),
        "ch08": (
            "环境、能耗与社会影响评价聚焦医疗机构特有的院感环保合规与高强度全天候用能特征。"
            "医疗废水按传染病区与普通医疗区分质收集，经预消毒、化粪池及院内一体化污水处理站达标处理后排入市政管网；"
            "医疗废物严格分类暂存并委托具备危废资质单位密闭转运处置，核医学及放射诊疗机房按国家辐射安全标准落实屏蔽防护与环评验收。"
            "能源利用方面，结合医院全年冷热与生活热水刚性负荷特点，采用高效机房、热回收及太阳能/热泵复合系统，降低单位床位综合能耗。"
            "社会层面显著改善群众就医体验、提升突发公共卫生应急保障能力，针对周边交通疏导与施工降噪制定完善缓释方案。"
        ),
        "ch09": (
            "风险识别与防控机制重点覆盖医疗工艺变更、大型设备采购与配置许可、院感环保合规、融资平衡及开院爬坡期运营五大高危领域。"
            "针对医疗专项深化滞后易引发拆改返工与投资超概的问题，确立“先定医疗工艺平面、后出施工图”的刚性冻结点并实行限额设计管控；"
            "针对乙类/甲类大型医用设备配置证审批周期与进口交货波动风险，提前制定国产替代与分批采购排期预案。"
            "针对开院初期门诊住院量爬坡不及预期的财务压力，建立科室分阶段开放与弹性排班机制，同步控制运维固定支出，确保项目在技术、合规与财务层面均处于可控风险区间。"
        ),
        "ch10": (
            "综合全篇需求预测、选址评估、医疗工艺工程、投资财务及环保风控论证，本项目定位准确，编制床位[NUM_SLOT]与日门急诊量[NUM_SLOT]契合区域医疗卫生补短板刚需，"
            "七项用房配比、洁污分流、生命线抗震及一级负荷冗余设计严格满足现行强制性规范，估算总投资[NUM_SLOT]结构清晰、资金筹措与全周期运维平衡方案具备可操作性，项目总体可行。"
            "建议下阶段重点推进三项工作：一是抓紧完成大型医用设备配置许可及辐射环境影响专项评估；"
            "二是提前锁定医疗工艺流程与净化、防辐射二次深化接口；三是统筹筹备核心学科骨干引进与智慧医疗信息系统同步建设，确保竣工即具备高质量开诊条件。"
        ),
    },
    "industrial-park": {
        "ch01": (
            "本项目选址位于[PROJECT_SLOT]规划工业用地内，总用地面积[NUM_SLOT]（折合[NUM_SLOT]），"
            "总建筑面积[NUM_SLOT]（含标准化厂房、研发中试及配套服务设施），可出租经营面积[NUM_SLOT]，"
            "容积率[NUM_SLOT]、固定资产投资强度[NUM_SLOT]。针对区域先进制造与专精特新企业“缺高标准载体、缺专业化市政配套”的发展瓶颈，"
            "方案坚持“产业定位清晰、用地集约高效、产城安环底线严守、融资收益自求平衡”主线，统筹高荷载标准厂房与园区综合管网建设。"
            "经测算，项目估算总投资[NUM_SLOT]，其中申请地方政府专项债券[NUM_SLOT]，专项债本息覆盖倍数[NUM_SLOT]，"
            "各项控制指标与第3章产业招商、第5章工程方案及第7章收益平衡测算完全闭环。"
        ),
        "ch02": (
            "项目建设必要性根植于区域产业集群强链补链、工业用地提质增效与园区基础设施补短板三重战略诉求。"
            "当前区域主导产业正处于由零散加工向智能制造、中试孵化跃升的关键窗口期，而存量老旧厂房普遍存在层高不足、楼面荷载偏低、"
            "配电及排污容量受限等问题，制约优质成长型企业落地扩产。本项目紧密契合国家制造业高质量发展政策、地方产业布局规划及工业用地控制指标导向，"
            "通过集中建设高标准通用厂房与共享市政配套，既能显著降低入驻企业初期重资产投入与投产周期，"
            "又可借助统一安环治理提升单位土地产出效率，为区域稳投资、促就业与税源涵养提供稳定载体支撑。"
        ),
        "ch03": (
            "产业定位与载体规模测算围绕“区域产业链需求研判—准入业态筛选—厂房与配套面积配比”展开定量推演。"
            "基于目标细分产业近三年产值增速、周边同类园区出租率与租金水平调研，合理锁定主导产业方向及入驻企业面积段需求，"
            "核定总建筑面积[NUM_SLOT]及可出租经营面积[NUM_SLOT]，在兼顾中大型产线与小微中试单元灵活分割的同时规避空置风险。"
            "对照工业项目建设用地控制指标，严格核验容积率下限[NUM_SLOT]、建筑系数、投资强度[NUM_SLOT]以及行政办公与生活服务设施用地占比红线，"
            "确保园区生产性核心用房占比充分、产业载体供需节奏与招商储备项目精准匹配。"
        ),
        "ch04": (
            "项目拟选地块位于合规设立的工业园区控制范围内，用地性质为工业用地，符合国土空间规划、园区规划环评及“三线一单”生态环境分区管控要求。"
            "地块毗邻高速互通与主干货运通道，大件物流组织顺畅且与周边敏感居住区保持充足卫生与安全防护距离。"
            "结合场地勘察与现状市政条件，逐项核实场地标高、地基承载力特征值[NUM_SLOT]及抗震设防烈度[NUM_SLOT]，"
            "对重型设备基础不均匀沉降与厂区雨水防涝提出针对性工程措施；园区给水、双回路工业供电、蒸汽/燃气、工业污水预处理及通信光缆均可依托园区既有主干管网延伸接入，"
            "场地平整与外部配套接口具备即期开工条件。"
        ),
        "ch05": (
            "园区工程设计紧扣工业生产工艺适应性、大跨度结构经济性与丙类厂房防火安全红线。"
            "总图布局实行人货分流与环状消防货运通道，合理规划卸货平台、危废暂存间及危险品隔离区，行政办公与生活服务设施集中布置且严控用地占比红线；"
            "标准厂房采用大柱网框架或钢结构体系，首层及标准层荷载、首层层高与吊装预留接口充分覆盖主流先进制造产线需求。"
            "消防设计严格执行建筑防火通用规范关于丙类厂房耐火等级、防火分区面积、排烟及安全疏散距离强制条文；"
            "同步单列园区室外综合管网与屋顶分布式光伏配套工程，各项工程量与第7章建安费及配套费估算精准衔接。"
        ),
        "ch06": (
            "园区建设组织与招商运营方案坚持“以招商定节奏、以服务促去化、以专业化运维保现金流”的系统思路。"
            "建设期实行分区分期滚动开发策略，优先打通园区道路管网与首批招商意向明确的示范厂房，总建设工期[NUM_SLOT]分解为前期报批、"
            "基础设施先行、厂房主体施工与竣工联合验收四个关键节点。运营期构建市场化园区运营平台，建立涵盖产业招商评审、"
            "安环准入负面清单审查、智慧能源计量、共享物流及物业维保的标准化管理体系，设定阶梯式出租率爬坡目标与年度运维成本预算[NUM_SLOT]，"
            "通过“基础租金+专业化增值服务”双轮驱动提升入驻黏性与项目收益稳定性。"
        ),
        "ch07": (
            "投资估算与专项债融资平衡测算严格遵循政府投资概算规范与地方政府专项债券资金绩效管理要求。"
            "项目估算总投资[NUM_SLOT]，分项列明厂房建安工程费用[NUM_SLOT]、园区市政管网配套费[NUM_SLOT]、工程建设其他费及基本预备费[NUM_SLOT]；"
            "资金筹措由项目资本金与地方政府专项债券[NUM_SLOT]组合构成，债券利率[NUM_SLOT]、期限[NUM_SLOT]按现行发债口径测算。"
            "现金流模型以达产年厂房租金收入[NUM_SLOT]、园区运营服务收入[NUM_SLOT]及运维成本[NUM_SLOT]为基准，"
            "测算全投资财务内部收益率、净现值及专项债本息覆盖倍数[NUM_SLOT]，并针对出租率下降与租金波动叠加开展双因素压力测试，验证极端情景下仍能实现收益与融资自求平衡。"
        ),
        "ch08": (
            "生态环境、能源双控与社会影响评价严格贯彻“源头严控、过程减排、末端达标”的绿色园区治理准则。"
            "明确入驻企业环保与能效准入门槛，禁止高耗能、高污染及不符合园区规划环评主导产业清单的项目入驻；"
            "工业废水经企业预处理达接管标准后排入园区污水处理设施，工业废气与固废实行分类收集、在线监测及合规危废转运处置。"
            "园区屋顶规模化铺设分布式光伏并配套智慧能碳管理平台，有效降低单位工业增加值综合能耗与碳排放强度。"
            "社会效益方面，项目建成达产后将显著带动区域产业集聚与稳定就业，并制定施工货运降噪及周边村居协调方案，确保社会稳定风险可控。"
        ),
        "ch09": (
            "风险管控体系重点聚焦招商去化不及预期、租金下行冲击专项债偿付、入驻企业安全生产与环保违约、大宗建材涨价及工期延期五大核心风险。"
            "针对市场与现金流风险，采取“招商前置+定制化预租+多元增值服务”组合策略，在设计阶段即引入意向龙头企业需求锁定首批去化率，"
            "并设立专项债偿债准备金与动态现金流预警阈值；针对安全环保风险，在租赁合同中强制嵌入安环责任清单与一票退出机制，"
            "依托园区智慧安防与环保在线监控实现异常即时处置；针对建设造价风险，推行限额设计与关键主材调价封顶条款，全面筑牢项目全生命周期风险防线。"
        ),
        "ch10": (
            "综合前述产业市场、选址合规、工程设计、专项债收益平衡及风险管控系统论证，本项目产业定位契合区域制造升级方向，"
            "用地容积率[NUM_SLOT]、投资强度[NUM_SLOT]及配套设施用地占比严格满足国家工业用地控制红线，"
            "估算总投资[NUM_SLOT]与专项债本息覆盖倍数[NUM_SLOT]在基准及压力情景下均实现收益与融资自求平衡，经济、社会与环境效益俱佳，项目具备充分可行性。"
            "建议下阶段重点推进三项落地工作：一是加快办理用地审批、园区规划环评衔接及丙类厂房消防审查；"
            "二是同步启动意向企业前置预招商与定制化荷载参数确认，夯实专项债发行收益依据；三是建立工程造价与运营现金流双线闭环考核机制，保障项目高质量达产达效。"
        ),
    },
}


def build_default_pack_snippets(packs_root: Path) -> Dict[str, Any]:
    """Generate and validate all 30 benchmark gold snippets for edu-school, hospital, and industrial-park."""
    written: List[str] = []
    failures: List[Dict[str, Any]] = []
    for pack_id, ch_map in PACK_GOLD_SNIPPETS.items():
        out_dir = packs_root / pack_id / "gold_snippets"
        out_dir.mkdir(parents=True, exist_ok=True)
        for cid, prose in sorted(ch_map.items()):
            clean = prose.strip()
            audit = validate_snippet(clean)
            fp = out_dir / f"{cid}.md"
            fp.write_text(clean + "\n", encoding="utf-8")
            written.append(str(fp))
            if not audit["ok"]:
                failures.append({"file": str(fp), **audit})
    return {"written_count": len(written), "failures": failures, "files": written}


def audit_packs_gold_snippets(packs_root: Path) -> Dict[str, Any]:
    """Audit all `gold_snippets/ch*.md` files across every pack directory under `packs_root`."""
    results: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for pack_dir in sorted(packs_root.iterdir()):
        if not pack_dir.is_dir() or pack_dir.name.startswith((".", "_")):
            continue
        gs_dir = pack_dir / "gold_snippets"
        if not gs_dir.is_dir():
            continue
        for md in sorted(gs_dir.glob("ch*.md")):
            txt = md.read_text(encoding="utf-8", errors="ignore").strip()
            # Allow slightly wider bounds (120..450) for external hot-plugged v2.3 plugins while keeping 0 4-digit digits!
            audit = validate_snippet(txt, min_chars=120, max_chars=450)
            entry = {"pack_id": pack_dir.name, "chapter_id": md.stem, "path": str(md), **audit}
            results.append(entry)
            if not audit["ok"]:
                failures.append(entry)
    return {"total": len(results), "passed": len(results) - len(failures), "failures": failures, "results": results}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build & audit [SLOT]-desensitized gold snippets for 1212zz industry packs")
    ap.add_argument("--input", help="Source benchmark markdown/text file to desensitize")
    ap.add_argument("--out", help="Target gold_snippets/chXX.md output path")
    ap.add_argument("--mask", action="append", default=[], help="Extra project/location/org names to mask")
    ap.add_argument("--build-defaults", action="store_true", help="Generate all 30 gold_snippets for edu-school/hospital/industrial-park")
    ap.add_argument("--audit-all", action="store_true", help="Audit all packs/*/gold_snippets/ch*.md for zero-leakage CI gate")
    ap.add_argument("--packs-root", default=str(Path(__file__).resolve().parent.parent.parent / "packs"), help="Path to packs directory")
    args = ap.parse_args(argv)

    packs_root = Path(args.packs_root)
    if args.build_defaults:
        res = build_default_pack_snippets(packs_root)
        print(f"BUILT_GOLD_SNIPPETS count={res['written_count']} failures={len(res['failures'])}")
        for f in res["failures"]:
            print("  FAIL:", f)
        if res["failures"]:
            return 1

    if args.input and args.out:
        raw = Path(args.input).read_text(encoding="utf-8")
        best = extract_best_paragraph(raw)
        clean = desensitize_text(best, args.mask)
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(clean + "\n", encoding="utf-8")
        audit = validate_snippet(clean)
        print(f"SNIPPET-OK ok={audit['ok']} chars={audit['chars']} d4={audit['residual_4digit_numbers']} proper={audit['residual_proper_nouns']} -> {out_p}")
        if not audit["ok"]:
            return 1

    if args.audit_all or (not args.build_defaults and not args.input):
        rep = audit_packs_gold_snippets(packs_root)
        print(f"AUDIT_GOLD_SNIPPETS passed={rep['passed']}/{rep['total']} failures={len(rep['failures'])}")
        for f in rep["failures"]:
            print("  FAIL:", f)
        return 0 if not rep["failures"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
