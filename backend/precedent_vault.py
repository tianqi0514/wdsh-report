"""
backend/precedent_vault.py — PageIndex v3.0 判例引擎与 §13.7 双轨解析器（纯 Python 标准库）

核心能力：
1. `.docx` 结构化建库（`word/styles.xml` + `word/document.xml` 的 `w:outlineLvl` + 常见中文章节号回退），
   构建 4 级 L1/L2 保护目录树（L2 以下 < min_sub_chars 自动内聚到父节点 `key_items`，>= min_sub_chars 保留 L3/L4 深钻）；
2. 每节生成三维写作参考契约 `agent_reference_contract`（关键内容要点+表头结构、字数配比指南、语体与专业搭配）
   及物理脱敏 `skeleton_text`（将具体地名/项目名/数值脱敏为 `[项目/区域]` 与 `[数值]`）；
3. ReAct 多级目录树检索状态机（L1->L2->L3/L4 下钻、纵向回退父节、横向跨章扫描 `key_items` 重定位、过简 <100 字标记）；
4. 双轨解析器 `resolve_subsection_reference`：优先动态判例库，无判例/未命中/过简时 0ms 回退内置静态 `gold_snippets` + `ref_tree.json`。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W = NS["w"]
COLOR_ROLE = {"yellow": "输入", "green": "标准", "lightGray": "可复用", "cyan": "AI推理"}

STD_RE = re.compile(
    r"(?:GB(?:/T)?|JGJ(?:/T)?|DB\d{2}(?:/T)?|CJ(?:/T)?|建标)\s*\d{2,5}(?:[-—]\d{4})?"
    r"|[京沪粤苏浙川国发改住建教财环水]{1,6}〔\d{4}〕\d{1,4}号"
)

STATUTORY_CTX_RE = re.compile(r"(?:GB|JGJ|DB\d{2}|CJ|建标|〔\d{4}〕|\d{4}年)")

CASE_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9\-])\d[\d,]*(?:\.\d+)?\s*"
    r"(?:万元|亿元|元/m2|元/㎡|平方米|m2|㎡|公顷|亩|万人|个|人|班|层|米|m|%|kW|kVA|MW|床|辆|台)"
)

DOMAIN_TERM_RE = re.compile(
    r"(?:贯彻落实|统筹配置|优化配置|均衡发展|集约高效|综合利用|复合利用|划拨方式|钉桩成果|服务半径|"
    r"用地性质|规划指标|容积率|建筑密度|绿地率|地下空间|风雨操场|发展用地|功能分区|交通流线|"
    r"学位缺口|生均用地|生均建筑面积|重点设防类|耐火等级|防水等级|无机活性保温|绿建三星|海绵城市|"
    r"雨水调蓄|日用水定额|时变化系数|火灾延续时间|一次灭火用水量|有效容积|一用一备|两用一备|"
    r"放射式|树干式|干式变压器|功率密度|地源热泵|空气源热泵|土壤热平衡|分项计量|达标排放|隔油池|"
    r"公开招标|委托招标|低于招标限额|工程建设其他费|基本预备费|限额设计|资金筹措|财政拨款|风险可控)"
)

SENT_PATTERN_TRIGGERS = [
    r"^根据《[^》]+》[^。]{6,95}。",
    r"^按照[^，。]{3,35}的要求，[^。]{8,95}。",
    r"^由上表[^。]{6,95}。",
    r"^本项目(?:采用|拟建|规划|设置|配置|按照|位于)[^。]{8,95}。",
    r"^本工程(?:采用|最大|设|配置)[^。]{8,95}。",
    r"^为(?:满足|落实|缓解|保障|提升)[^。]{8,95}。",
    r"^经(?:测算|分析|核定|比选)[^。]{8,95}。",
]

GENERIC_NON_PROPER_NOUNS = {
    "完全中学",
    "初级中学",
    "高级中学",
    "中小学校",
    "义务教育",
    "普通高中",
    "九年一贯制学校",
    "综合性医院",
    "专科医院",
    "综合医院",
    "教学区",
    "运动区",
    "生活区",
    "办公区",
    "功能区",
    "规划区",
    "核心区",
    "缓冲区",
    "示范区",
    "建成区",
    "市区",
    "城区",
    "郊区",
    "地区",
    "区域",
    "城市",
    "省市",
    "地市",
    "乡镇",
    "城镇",
    "街道",
    "园区",
    "厂区",
    "校区",
    "院区",
    "中心",
    "学校",
    "中学",
    "小学",
    "医院",
}

SPARSE_CHAR_THRESHOLD = 100

PACK_SECTOR_HINTS = {
    "edu": ("教育", "学校", "中学", "小学", "校园"),
    "school": ("教育", "学校", "中学", "小学", "校园"),
    "hospital": ("医疗", "医院", "卫生", "临床"),
    "industrial": ("产业", "园区", "工业", "厂房"),
}


def _parse_style_levels(styles_xml: Optional[ET.Element]) -> Tuple[Dict[str, int], set]:
    """从 word/styles.xml 解析标题大纲层级 (1..4) 与 TOC 目录样式集合。"""
    style_level: Dict[str, int] = {}
    toc_styles: set = set()
    if styles_xml is None:
        return style_level, toc_styles
    for s in styles_xml.findall(".//w:style", NS):
        sid = s.attrib.get(f"{{{W}}}styleId", "")
        nm_el = s.find("./w:name", NS)
        nm = (nm_el.attrib.get(f"{{{W}}}val", "") if nm_el is not None else "").strip().lower()
        if nm.startswith("toc") or sid.upper().startswith("TOC"):
            toc_styles.add(sid)
            continue
        ol_el = s.find(".//w:outlineLvl", NS)
        if ol_el is not None:
            val = ol_el.attrib.get(f"{{{W}}}val", "")
            if val.isdigit() and 0 <= int(val) <= 5:
                style_level[sid] = min(int(val) + 1, 4)
                continue
        m = re.match(r"^heading\s*(\d)$", nm)
        if m:
            style_level[sid] = min(int(m.group(1)), 4)
        elif re.match(r"^heading(\d)$", sid.lower()):
            style_level[sid] = min(int(sid[-1]), 4)
        elif sid.isdigit() and 1 <= int(sid) <= 4:
            style_level[sid] = int(sid)
    return style_level, toc_styles


def _para_heading_level(p: ET.Element, style_level: Dict[str, int], toc_styles: set) -> int:
    st = p.find("./w:pPr/w:pStyle", NS)
    sid = st.attrib.get(f"{{{W}}}val", "") if st is not None else ""
    if sid in toc_styles or sid.upper().startswith("TOC"):
        return -1
    if sid in style_level:
        return min(style_level[sid], 4)
    p_ol = p.find("./w:pPr/w:outlineLvl", NS)
    if p_ol is not None:
        v = p_ol.attrib.get(f"{{{W}}}val", "")
        if v.isdigit() and 0 <= int(v) <= 5:
            return min(int(v) + 1, 4)
    return 0


def _infer_cn_heading_fallback(txt: str) -> Tuple[int, str]:
    """常见中文章节号回退解析（当段落未绑定 Word 大纲样式时启用）。"""
    if len(txt) > 56 or "。" in txt:
        return 0, txt
    m_ch = re.match(r"^(第[一二三四五六七八九十百0-9]+章)\s*[:：]?\s*(\S.{0,48})$", txt)
    if m_ch:
        return 1, m_ch.group(2).strip()
    m_num = re.match(r"^(\d+(?:\.\d+){1,3})\s+([\u4e00-\u9fa5A-Za-z].{0,48})$", txt)
    if m_num:
        token = m_num.group(1)
        body = m_num.group(2).strip()
        if not re.match(r"^(?:万元|亿元|平方米|m2|㎡|%|米|人|班)", body):
            lvl = min(token.count(".") + 1, 4)
            return lvl, body
    return 0, txt


def _detect_proper_nouns(full_head: str, extra_title: str = "") -> List[str]:
    """自动识别文本中的具体地名、地块号、项目专有名称以供物理脱敏。"""
    source = f"{extra_title}\n{full_head}" if extra_title else full_head
    stripped = re.sub(r"《[^》]+》", "", source)
    nouns: List[str] = []

    if extra_title:
        clean_t = re.sub(
            r"(?:项目)?(?:可行性研究报告|可研报告|建设工程|新建工程|改扩建工程|工程|项目)$",
            "",
            extra_title.strip(),
        ).strip()
        if len(clean_t) >= 3:
            nouns.append(clean_t)

    loc_re = re.compile(
        r"([\u4e00-\u9fa5]{2,8}(?:省|市|区|县|乡|镇|街道|园区|学校|中学|小学|医院|学院|片区|社区))"
    )
    for m in loc_re.findall(stripped):
        if m in GENERIC_NON_PROPER_NOUNS:
            continue
        if any(g in m for g in ("中小学校", "义务教育", "完全中学", "初级中学", "高级中学")):
            continue
        # 去掉前缀虚词（如“位于某区”->“某区”）
        cleaned = re.sub(r"^(?:位于|在|拟于|本|该|及|与|和|至|为|由|从|向|将|对)", "", m)
        if len(cleaned) >= 2 and cleaned not in GENERIC_NON_PROPER_NOUNS:
            nouns.append(cleaned)

    for m in re.findall(r"[A-Za-z0-9]{2,8}-\d{2,5}\s*地块", source):
        nouns.append(m)
    for m in re.findall(r"(?:东至|西至|南至|北至)([\u4e00-\u9fa5]{2,10}(?:路|街|河|道|大道|胡同))", source):
        nouns.append(m)

    return sorted(set(nouns), key=len, reverse=True)[:30]


def _mask_case_values(text: str, proper_nouns: List[str]) -> Tuple[str, str]:
    """将具体地名/项目名脱敏为 [项目/区域]，将具体工程数值脱敏为 [数值]。"""
    esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    skel = text

    for pn in sorted(set(proper_nouns), key=len, reverse=True):
        if pn and len(pn) >= 2:
            esc = esc.replace(pn, f"<case_val>{pn}</case_val>")
            skel = skel.replace(pn, "[项目/区域]")

    # 脱敏书名号中含属地/专有名词的规划名称
    def _mask_book_title(m: re.Match) -> str:
        inner = m.group(1)
        if "[项目/区域]" in inner:
            return "《[属地专项规划/批复]》"
        return m.group(0)

    skel = re.sub(r"《([^》]+)》", _mask_book_title, skel)

    def _wrap_num_esc(m: re.Match) -> str:
        val = m.group(0)
        start = max(0, m.start() - 10)
        if STATUTORY_CTX_RE.search(esc[start : m.start()]):
            return val
        return f"<case_val>{val}</case_val>"

    def _wrap_num_skel(m: re.Match) -> str:
        val = m.group(0)
        start = max(0, m.start() - 10)
        if STATUTORY_CTX_RE.search(skel[start : m.start()]):
            return val
        return "[数值]"

    esc = CASE_NUM_RE.sub(_wrap_num_esc, esc)
    skel = CASE_NUM_RE.sub(_wrap_num_skel, skel)
    return esc, skel


def _extract_key_content_points(
    sec_paras: List[str],
    tbl_schemas: List[Dict[str, Any]],
    proper_nouns: List[str],
    key_items: Optional[List[str]] = None,
    child_titles: Optional[List[str]] = None,
) -> List[str]:
    pts: List[str] = []
    for sub_t in (key_items or []) + (child_titles or []):
        clean_t = sub_t.strip()
        if clean_t and clean_t not in pts and len(pts) < 9:
            pts.append(clean_t)

    connector_prefix = re.compile(
        r"^(?:由上表可以看出|由表可知|按照建设方案|基于现有条件|综上|综上所述|因此|此外|同时|根据实际情况)[，、：\s]*"
    )
    for p in sec_paras:
        if len(pts) >= 9:
            break
        t = re.sub(r"\s+", " ", p.strip())
        if not t:
            continue
        if re.match(r"^【([^】]{2,26})】$", t):
            continue
        if re.match(r"^表\s*\d+[-—]?\d*\s+\S+", t) and len(t) <= 36:
            t_name = re.sub(r"^表\s*\d+[-—]?\d*\s+", "内嵌表：", t)
            if t_name not in pts:
                pts.append(t_name)
            continue
        m_br = re.match(r"^【([^】]{2,24})】\s*(\S.*)$", t)
        if m_br and m_br.group(1).strip() not in pts:
            pts.append(m_br.group(1).strip())
            continue
        if len(t) <= 46 and re.match(r"^(?:[（(][一二三四五六七八九十0-9]+[)）]|\d+[、.．])\s*\S", t):
            cand = re.sub(r"^(?:[（(][一二三四五六七八九十0-9]+[)）]|\d+[、.．])\s*", "", t)
        else:
            s0 = re.split(r"[。；;]", t)[0]
            s0 = re.sub(r"^【[^】]+】\s*", "", s0)
            s0 = re.sub(r"^(?:[（(]?[一二三四五六七八九十0-9]+[)）、.．]\s*)", "", s0)
            s0 = connector_prefix.sub("", s0)
            s0 = re.sub(r"《([^》]{4,22})[^》]*》", r"《\1》", s0)
            for pn in proper_nouns:
                s0 = s0.replace(pn, "")
            s0 = CASE_NUM_RE.sub("", s0)
            s0 = re.sub(r"(?:容积率)\s*\d+(?:\.\d+)?", "容积率控制", s0)
            s0 = re.sub(r"本项目|本工程|项目|该校", "", s0)
            clauses = [c.strip(" ：:、，,（）()") for c in s0.split("，") if len(c.strip(" ：:、，,（）()")) >= 4]
            if len(clauses) >= 2 and re.match(r"^(?:根据|按照|依据|参照)《", clauses[0]):
                cand = f"{clauses[0]} → {clauses[1]}"
            elif clauses:
                cand = clauses[0] if len(clauses[0]) >= 7 else "，".join(clauses[:2])
            else:
                cand = ""
        cand = cand[:36].strip(" →，、")
        if len(cand) >= 4 and cand not in pts:
            pts.append(cand)

    for ts in tbl_schemas[:3]:
        cols = "·".join(re.sub(r"\d+班", "[N]班", c) for c in ts.get("columns", [])[:4])
        if cols:
            t_pt = f"表头结构（{cols}）"
            if t_pt not in pts and len(pts) < 10:
                pts.append(t_pt)
    return pts


def _extract_style_diction(
    title: str,
    lineage_str: str,
    sec_paras: List[str],
    proper_nouns: List[str],
) -> Dict[str, Any]:
    ctx = f"{lineage_str} {title}"
    joined = "\n".join(sec_paras)
    if any(k in ctx for k in ("背景", "必要性", "政策", "战略")):
        register = "政务宏观立论语体（上位规划引证 + 区域紧迫性递进）"
    elif any(k in ctx for k in ("需求", "人口", "规模", "标准", "合理性")):
        register = "定量供需推演语体（现状基数 → 缺口测算 → 建设标准对照）"
    elif any(k in ctx for k in ("选址", "场址", "地质", "气象", "水文", "要素", "市政")):
        register = "踏勘要素核验语体（客观条件陈述 + 无制约合规判定）"
    elif any(
        k in ctx
        for k in ("建筑", "结构", "给排水", "暖通", "电气", "能源", "总平面", "室外", "消防", "冷热平衡")
    ):
        register = "工程技术方案说明语体（设计规范前置 + 选型参数定量陈述 + 达标结论）"
    elif any(k in ctx for k in ("投资", "估算", "资金", "财务", "招标")):
        register = "造价与招采合规语体（取费依据列示 + 分项守恒构成 + 法规对齐）"
    elif any(k in ctx for k in ("风险", "环境", "节能", "节水", "社会")):
        register = "影响评估与风险对策语体（影响源识别 → 分期措施 → 可控性结论）"
    else:
        register = "总括派生收口语体（凝练定性判断 + 单源核心指标复述）"

    patterns: List[str] = []
    for p in sec_paras:
        clean_p = re.sub(r"^【[^】]+】\s*", "", p)
        for sent in re.split(r"(?<=。)", clean_p):
            s = sent.strip()
            if len(s) < 14 or len(s) > 115:
                continue
            if any(re.match(tr, s) for tr in SENT_PATTERN_TRIGGERS):
                _, sk = _mask_case_values(s, proper_nouns)
                if sk not in patterns:
                    patterns.append(sk)
            if len(patterns) >= 3:
                break
        if len(patterns) >= 3:
            break

    if not patterns and sec_paras:
        s0 = re.split(r"(?<=。)", re.sub(r"^【[^】]+】\s*", "", sec_paras[0]).strip())[0][:105]
        _, sk0 = _mask_case_values(s0, proper_nouns)
        if sk0:
            patterns.append(sk0 if sk0.endswith("。") else sk0 + "。")

    collocations: List[str] = []
    for m in DOMAIN_TERM_RE.findall(joined):
        if m not in collocations:
            collocations.append(m)
        if len(collocations) >= 8:
            break

    return {
        "register": register,
        "sentence_patterns": patterns,
        "domain_collocations": collocations,
        "anti_cliche_rule": "严禁使用『赋能、抓手、闭环、总而言之、显而易见』等互联网或网文套话；保持客观、定量、有据的工程咨询陈述句式。",
    }


def _render_tables_pair(tbl_list: List[List[List[str]]], proper_nouns: List[str]) -> Tuple[str, str]:
    if not tbl_list:
        return "", ""
    raw_parts: List[str] = []
    skel_parts: List[str] = []
    for rows in tbl_list[:6]:
        if not rows:
            continue
        ncol = max(len(rows[0]), 2)
        hdr_html = "".join(
            f"<th>{c.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</th>"
            for c in rows[0][:ncol]
        )
        r_body = []
        s_body = []
        for r in rows[1:17]:
            r_cells = []
            s_cells = []
            for ci, cell in enumerate(r[:ncol]):
                c_str = cell.strip()
                if not c_str:
                    r_cells.append("<td></td>")
                    s_cells.append("<td></td>")
                elif ci > 0 and re.match(r"^-?\d[\d,]*(?:\.\d+)?%?$", c_str):
                    c_esc = c_str.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    r_cells.append(f"<td><case_val>{c_esc}</case_val></td>")
                    s_cells.append('<td><span class="slot-token">[数值]</span></td>')
                else:
                    m_c, sk_c = _mask_case_values(c_str, proper_nouns)
                    sk_c_esc = sk_c.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    r_cells.append(f"<td>{m_c}</td>")
                    s_cells.append(f"<td>{sk_c_esc}</td>")
            r_body.append("<tr>" + "".join(r_cells) + "</tr>")
            s_body.append("<tr>" + "".join(s_cells) + "</tr>")
        tail = (
            f'<div style="font-size:11px;color:#6E767D;margin:4px 0 8px;">（原表共 {len(rows)} 行，已展示前 16 行）</div>'
            if len(rows) > 17
            else ""
        )
        raw_parts.append(
            f'<table class="sp-tbl"><thead><tr>{hdr_html}</tr></thead><tbody>{"".join(r_body)}</tbody></table>{tail}'
        )
        skel_parts.append(
            f'<table class="sp-tbl"><thead><tr>{hdr_html}</tr></thead><tbody>{"".join(s_body)}</tbody></table>{tail}'
        )
    return "".join(raw_parts), "".join(skel_parts)


def _cjk_bigrams(text: str) -> List[str]:
    cleaned = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text)
    if len(cleaned) < 2:
        return [cleaned] if cleaned else []
    return [cleaned[i : i + 2] for i in range(len(cleaned) - 1)]


class PrecedentVault:
    """PageIndex v3.0 动态判例库与 §13.7 双轨解析器。"""

    def __init__(self, cases_dir: Path, packs_dir: Optional[Path] = None) -> None:
        self.cases_dir = Path(cases_dir)
        self.packs_dir = Path(packs_dir) if packs_dir is not None else None

    def build_case_from_docx(
        self,
        docx_path: Path,
        case_id: str,
        title: str,
        report_date: str = "",
        build_nature: str = "新建",
        sector_path: str = "",
        region_scope: str = "",
        min_sub_chars: int = 2200,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        docx_path = Path(docx_path)
        with zipfile.ZipFile(docx_path, "r") as zf:
            styles_xml = (
                ET.fromstring(zf.read("word/styles.xml"))
                if "word/styles.xml" in zf.namelist()
                else None
            )
            root = ET.fromstring(zf.read("word/document.xml"))
        style_level, toc_styles = _parse_style_levels(styles_xml)
        body = root.find("w:body", NS) or root

        raw_roots: List[Dict[str, Any]] = []
        stack: List[Tuple[int, Dict[str, Any]]] = []
        all_head_texts: List[str] = []
        all_paras_flat: List[str] = []
        tech_kv: Dict[str, Tuple[str, str]] = {}

        def make_raw_node(node_title: str, level: int) -> Dict[str, Any]:
            return {
                "title": node_title,
                "level": level,
                "own_paras": [],
                "own_tables": [],
                "own_stds": [],
                "own_roles": {},
                "key_items": [],
                "nodes": [],
            }

        for elem in list(body):
            tag = elem.tag.split("}")[-1]
            if tag == "p":
                txt = "".join(t.text or "" for t in elem.findall(".//w:t", NS)).strip()
                if not txt or txt == "目录":
                    continue
                lvl = _para_heading_level(elem, style_level, toc_styles)
                if lvl == -1:
                    continue
                if len(all_head_texts) < 120:
                    all_head_texts.append(txt)
                all_paras_flat.append(txt)

                if lvl == 0:
                    fb_lvl, fb_txt = _infer_cn_heading_fallback(txt)
                    if fb_lvl > 0:
                        lvl = fb_lvl
                        txt = fb_txt

                if 1 <= lvl <= 4 and len(txt) <= 80:
                    nd = make_raw_node(txt, lvl)
                    while stack and stack[-1][0] >= lvl:
                        stack.pop()
                    if not stack:
                        raw_roots.append(nd)
                    else:
                        stack[-1][1]["nodes"].append(nd)
                    stack.append((lvl, nd))
                    continue

                if not stack:
                    continue

                cur_nd = stack[-1][1]
                cur_nd["own_paras"].append(txt)
                for r in elem.findall(".//w:r", NS):
                    hl = r.find("./w:rPr/w:highlight", NS)
                    if hl is not None:
                        role = COLOR_ROLE.get(hl.attrib.get(f"{{{W}}}val", ""))
                        if role:
                            rc = len("".join(t.text or "" for t in r.findall(".//w:t", NS)))
                            cur_nd["own_roles"][role] = cur_nd["own_roles"].get(role, 0) + rc
                for sc in STD_RE.findall(txt):
                    sc_clean = re.sub(r"\s+", " ", sc).replace("—", "-")
                    if sc_clean not in cur_nd["own_stds"]:
                        cur_nd["own_stds"].append(sc_clean)

            elif tag == "tbl":
                rows = []
                for tr in elem.findall(".//w:tr", NS):
                    row = [
                        " ".join(
                            "".join(t.text or "" for t in p.findall(".//w:t", NS)).strip()
                            for p in tc.findall("./w:p", NS)
                        ).strip()
                        for tc in tr.findall("./w:tc", NS)
                    ]
                    if any(row):
                        rows.append(row)
                if not rows:
                    continue
                if stack:
                    stack[-1][1]["own_tables"].append(rows)
                if not tech_kv and any("建筑面积" in " ".join(r) or "用地面积" in " ".join(r) for r in rows[:6]):
                    for r in rows[1:]:
                        ne = [c for c in r if c]
                        if len(ne) >= 2:
                            is_idx = bool(re.match(r"^\d+(\.\d+)?$", ne[0]) and len(ne) >= 3)
                            lbl = ne[1] if is_idx else ne[0]
                            rest = ne[2:] if is_idx else ne[1:]
                            val = next((c for c in rest if re.match(r"^[\d,.]+%?$", c)), "")
                            unit = rest[0] if (len(rest) >= 2 and rest[0] != val) else ""
                            if val:
                                tech_kv[lbl] = (val, unit)

        head_joined = "\n".join(all_head_texts)
        proper_nouns = _detect_proper_nouns(head_joined, extra_title=title)

        def subtree_char_sum(nd: Dict[str, Any]) -> int:
            own_c = sum(len(p) for p in nd["own_paras"])
            return own_c + sum(subtree_char_sum(c) for c in nd["nodes"])

        def fold_subtree_into(target: Dict[str, Any], children: List[Dict[str, Any]]) -> None:
            for c in children:
                if c["title"] not in target["key_items"]:
                    target["key_items"].append(c["title"])
                if c["own_paras"]:
                    first_p = c["own_paras"][0]
                    if not first_p.startswith(f"【{c['title']}】"):
                        target["own_paras"].append(f"【{c['title']}】" + first_p)
                    else:
                        target["own_paras"].append(first_p)
                    target["own_paras"].extend(c["own_paras"][1:])
                target["own_tables"].extend(c["own_tables"])
                for s in c["own_stds"]:
                    if s not in target["own_stds"]:
                        target["own_stds"].append(s)
                for rk, rv in c["own_roles"].items():
                    target["own_roles"][rk] = target["own_roles"].get(rk, 0) + rv
                for ki in c["key_items"]:
                    if ki not in target["key_items"]:
                        target["key_items"].append(ki)
                if c["nodes"]:
                    fold_subtree_into(target, c["nodes"])

        def optimize_walk(nd: Dict[str, Any]) -> None:
            for c in list(nd["nodes"]):
                optimize_walk(c)
            if not nd["nodes"]:
                return
            sub_c = subtree_char_sum(nd)
            is_attachment_root = (
                nd["level"] == 1
                and any(k in nd["title"] for k in ("附表", "附图", "附件"))
                and sub_c < 300
            )
            if (nd["level"] >= 2 and sub_c < min_sub_chars) or is_attachment_root:
                kids = list(nd["nodes"])
                nd["nodes"] = []
                fold_subtree_into(nd, kids)

        for r in raw_roots:
            optimize_walk(r)

        flat_nodes: List[Dict[str, Any]] = []
        chunks: List[Dict[str, Any]] = []
        seq_counter = [0]
        total_doc_chars = max(sum(subtree_char_sum(r) for r in raw_roots), 1)

        def build_table_schemas(tbls: List[List[List[str]]]) -> List[Dict[str, Any]]:
            schemas = []
            for rows in tbls:
                hdr = list(dict.fromkeys(re.sub(r"\s+", "", c)[:18] for c in rows[0] if c))[:8]
                if hdr and len(schemas) < 8:
                    schemas.append({"columns": hdr, "rows": len(rows)})
            return schemas

        def finalize_node(
            nd: Dict[str, Any],
            sec_id: str,
            parent_id: str,
            lineage_titles: List[str],
        ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
            nid = f"{seq_counter[0]:04d}"
            seq_counter[0] += 1
            lvl = nd["level"]
            node_title = nd["title"]
            parent_title = lineage_titles[-1] if lineage_titles else ""
            path_str = " / ".join(lineage_titles)

            record: Dict[str, Any] = {
                "node_id": nid,
                "section_id": sec_id,
                "parent_id": parent_id,
                "parent_title": parent_title,
                "path_titles": lineage_titles + [node_title],
                "title": node_title,
                "level": lvl,
                "has_children": bool(nd["nodes"]),
                "children_ids": [],
                "child_titles": [c["title"] for c in nd["nodes"]],
                "descendant_titles": [],
                "key_items": nd["key_items"],
            }
            flat_nodes.append(record)

            child_structs = []
            agg_paras: List[str] = list(nd["own_paras"])
            agg_stds: List[str] = list(nd["own_stds"])
            agg_roles: Dict[str, int] = dict(nd["own_roles"])
            desc_titles: List[str] = []

            for idx, c in enumerate(nd["nodes"], 1):
                c_sid = f"{sec_id}.{idx}"
                c_struct, c_agg = finalize_node(c, c_sid, sec_id, lineage_titles + [node_title])
                record["children_ids"].append(c_sid)
                child_structs.append(c_struct)
                if c["title"] not in desc_titles:
                    desc_titles.append(c["title"])
                for dt in c_agg.get("desc_titles", []):
                    if dt not in desc_titles:
                        desc_titles.append(dt)
                for ki in c.get("key_items", []):
                    if ki not in desc_titles:
                        desc_titles.append(ki)
                if c_agg["paras"]:
                    lead_p = c_agg["paras"][0]
                    prefix = "" if lead_p.startswith("【") else f"【{c['title']}】"
                    agg_paras.append(prefix + lead_p)
                    if len(c_agg["paras"]) > 1 and len(nd["nodes"]) <= 4:
                        agg_paras.append(c_agg["paras"][1])
                for s in c_agg["stds"]:
                    if s not in agg_stds and len(agg_stds) < 14:
                        agg_stds.append(s)
                for rk, rv in c_agg["roles"].items():
                    agg_roles[rk] = agg_roles.get(rk, 0) + rv
            record["descendant_titles"] = desc_titles

            own_chars = sum(len(p) for p in nd["own_paras"])
            sub_chars = own_chars + sum(cs["subtree_chars"] for cs in child_structs)
            own_tbl_cnt = len(nd["own_tables"])
            sub_tbl_cnt = own_tbl_cnt + sum(cs["subtree_tables_count"] for cs in child_structs)
            own_para_cnt = len(nd["own_paras"])
            sub_para_cnt = own_para_cnt + sum(cs["subtree_paras_count"] for cs in child_structs)

            display_tbls = nd["own_tables"] if nd["own_tables"] else []
            if not display_tbls and nd["nodes"]:
                for c in nd["nodes"]:
                    if c["own_tables"]:
                        display_tbls = c["own_tables"][:1]
                        break

            tbl_schemas = build_table_schemas(nd["own_tables"])
            if not tbl_schemas and display_tbls:
                tbl_schemas = build_table_schemas(display_tbls)

            coverage_topics = _extract_key_content_points(
                agg_paras,
                tbl_schemas,
                proper_nouns,
                key_items=nd["key_items"],
                child_titles=record["child_titles"],
            )

            if agg_roles:
                wmode = max(agg_roles.items(), key=lambda x: x[1])[0]
            elif agg_stds and sub_tbl_cnt > 0:
                wmode = "标准+计算"
            elif agg_stds:
                wmode = "标准约束"
            else:
                wmode = "可复用"

            rec_low = max(80, int(round(sub_chars * 0.85, -1))) if sub_chars > 0 else 80
            rec_high = max(180, int(round(sub_chars * 1.15, -1))) if sub_chars > 0 else 200
            is_sparse = (lvl >= 2) and (sub_chars < SPARSE_CHAR_THRESHOLD)

            length_guide = {
                "actual_chars": sub_chars,
                "own_chars": own_chars,
                "recommended_char_range": [rec_low, rec_high],
                "paras_count": max(sub_para_cnt, len(agg_paras)),
                "avg_para_chars": round(sub_chars / max(sub_para_cnt, 1)) if sub_chars > 0 else 0,
                "tables_count": sub_tbl_cnt,
                "own_tables_count": own_tbl_cnt,
                "share_pct": round(sub_chars * 100.0 / total_doc_chars, 2),
                "is_sparse_fallback_needed": is_sparse,
            }

            style_diction = _extract_style_diction(node_title, path_str, agg_paras, proper_nouns)

            agent_reference_contract = {
                "1_key_content_points": coverage_topics,
                "table_schemas": tbl_schemas,
                "2_length_guide": length_guide,
                "3_style_and_diction": style_diction,
            }

            if record["child_titles"]:
                c_preview = "、".join(record["child_titles"][:6]) + (
                    f" 等{len(record['child_titles'])}个下级子节" if len(record["child_titles"]) > 6 else ""
                )
                summary = f"下辖子节：{c_preview}（合计 {sub_chars} 字，{sub_tbl_cnt} 张表）"
            elif nd["key_items"]:
                k_preview = "、".join(nd["key_items"][:7]) + (
                    f" 等{len(nd['key_items'])}项" if len(nd["key_items"]) > 7 else ""
                )
                lead_raw = re.split(r"[。；]", re.sub(r"^【[^】]+】", "", agg_paras[0] if agg_paras else ""))[0][:64]
                _, lead_s = _mask_case_values(lead_raw, proper_nouns)
                summary = f"内聚子项：{k_preview}。" + (lead_s if lead_s else f"共 {sub_chars} 字")
            else:
                lead_raw = (agg_paras[0][:96] if agg_paras else "").strip()
                _, lead_s = _mask_case_values(lead_raw, proper_nouns)
                summary = lead_s or f"共 {sub_chars} 字，{sub_tbl_cnt} 张表"

            chunk_id = f"chk_{sec_id.replace('.', '_')}"
            record.update(
                {
                    "summary": summary,
                    "coverage_topics": coverage_topics,
                    "cited_standards": agg_stds[:12],
                    "table_schemas": tbl_schemas,
                    "role_mix": agg_roles,
                    "writing_mode": wmode,
                    "chars": sub_chars,
                    "own_chars": own_chars,
                    "tables_count": sub_tbl_cnt,
                    "own_tables_count": own_tbl_cnt,
                    "paras_count": max(sub_para_cnt, len(agg_paras)),
                    "is_sparse": is_sparse,
                    "char_budget": {
                        "chars": sub_chars,
                        "share_pct": length_guide["share_pct"],
                        "recommended_range": length_guide["recommended_char_range"],
                        "paras_count": length_guide["paras_count"],
                        "is_sparse": is_sparse,
                    },
                    "style_diction": style_diction,
                    "agent_reference_contract": agent_reference_contract,
                    "chunk_id": chunk_id,
                }
            )

            shown_paras = agg_paras[:30]
            raw_joined = "\n\n".join(shown_paras)
            p_html_list = []
            p_skel_list = []
            for p_txt in shown_paras:
                mh, sk = _mask_case_values(p_txt, proper_nouns)
                p_html_list.append(f"<p>{mh}</p>")
                p_skel_list.append(sk)
            tbl_raw_html, tbl_skel_html = _render_tables_pair(display_tbls, proper_nouns)
            masked_html = "".join(p_html_list) + tbl_raw_html
            skel_text = "\n\n".join(p_skel_list)
            if not masked_html:
                if nd["key_items"]:
                    items_li = "".join(f"<li>{k}</li>" for k in nd["key_items"])
                    masked_html = f"<p>（本节为目录清单节，内聚条目如下：）</p><ul>{items_li}</ul>"
                else:
                    masked_html = "<p>（本节原文未展开具体段落，写作时将自动回退静态预置基准兜底）</p>"

            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "node_id": nid,
                    "section_id": sec_id,
                    "parent_id": parent_id,
                    "parent_title": parent_title,
                    "path_titles": record["path_titles"],
                    "title": node_title,
                    "level": lvl,
                    "has_children": record["has_children"],
                    "children_ids": record["children_ids"],
                    "child_titles": record["child_titles"],
                    "key_items": nd["key_items"],
                    "writing_mode": wmode,
                    "paras_count": record["paras_count"],
                    "tables_count": sub_tbl_cnt,
                    "own_tables_count": own_tbl_cnt,
                    "chars": sub_chars,
                    "own_chars": own_chars,
                    "is_sparse": is_sparse,
                    "share_pct": length_guide["share_pct"],
                    "length_guide": length_guide,
                    "coverage_topics": coverage_topics,
                    "style_diction": style_diction,
                    "agent_reference_contract": agent_reference_contract,
                    "cited_standards": record["cited_standards"],
                    "table_schemas": tbl_schemas,
                    "summary": summary,
                    "raw_text": raw_joined,
                    "masked_html": masked_html,
                    "skeleton_text": skel_text,
                    "skeleton_tables_html": tbl_skel_html,
                }
            )

            nested_struct: Dict[str, Any] = {
                "node_id": nid,
                "section_id": sec_id,
                "title": node_title,
                "level": lvl,
                "summary": summary,
                "subtree_chars": sub_chars,
                "subtree_tables_count": sub_tbl_cnt,
                "subtree_paras_count": max(sub_para_cnt, len(agg_paras)),
                "is_sparse": is_sparse,
            }
            if nd["key_items"]:
                nested_struct["key_items"] = nd["key_items"]
            if child_structs:
                nested_struct["nodes"] = child_structs

            return nested_struct, {
                "paras": agg_paras,
                "stds": agg_stds,
                "roles": agg_roles,
                "desc_titles": desc_titles,
            }

        nested_structure = []
        for r_idx, r_node in enumerate(raw_roots, 1):
            ns, _ = finalize_node(r_node, f"ch{r_idx:02d}", "", [])
            nested_structure.append(ns)

        fn_date = re.search(r"(20\d{2})(0[1-9]|1[0-2])", docx_path.name)
        resolved_date = report_date or (f"{fn_date.group(1)}-{fn_date.group(2)}" if fn_date else "2025-01")
        resolved_nature = build_nature or (
            "改扩建"
            if "改扩建" in head_joined[:600]
            else ("装修改造" if "装修改造" in head_joined[:600] else "新建")
        )

        def _fnum(k: str) -> float:
            v = tech_kv.get(k, ("0", ""))[0].replace(",", "")
            try:
                return float(v)
            except ValueError:
                return 0.0

        tot_area = _fnum("总建筑面积")
        site_area = _fnum("总用地面积")
        under_area = _fnum("地下面积")

        full_txt = "\n".join(all_paras_flat)
        inv_candidates = []
        for m in re.finditer(
            r"总投资[^0-9。]{0,12}([0-9][0-9,]*\.?[0-9]*)万元[^。]{0,40}?工程费用?([0-9][0-9,]*\.?[0-9]*)万元"
            r"[^。]{0,20}?其他费用?([0-9][0-9,]*\.?[0-9]*)万元[^。]{0,12}?预备费([0-9][0-9,]*\.?[0-9]*)",
            full_txt,
        ):
            t_v, e_v, o_v, r_v = (float(x.replace(",", "")) for x in m.groups())
            inv_candidates.append((abs(t_v - (e_v + o_v + r_v)), t_v, e_v, o_v, r_v))
        inv_candidates.sort(key=lambda x: x[0])

        cost_benchmark: Dict[str, Any] = {}
        tot_inv = 0.0
        if inv_candidates and tot_area > 0:
            _, tot_inv, eng_v, oth_v, res_v = inv_candidates[0]
            p_m = re.search(r"(20\d{2}年[度第0-9期]*[^，。]{2,14}造价[^，。]{0,8})", full_txt)
            cost_benchmark = {
                "eng_unit_cost_yuan_m2": round(eng_v * 10000.0 / tot_area),
                "total_unit_cost_yuan_m2": round(tot_inv * 10000.0 / tot_area),
                "underground_area_ratio_pct": round(under_area * 100.0 / tot_area, 1),
                "other_fee_rate_pct": round(oth_v * 100.0 / max(eng_v, 1e-6), 2),
                "reserve_fee_rate_pct": round(res_v * 100.0 / max(eng_v + oth_v, 1e-6), 2),
                "price_base_period": p_m.group(1) if p_m else "现行地方造价指导",
            }

        auto_tags: List[str] = []
        for kw, tag in [
            ("教学楼", "建筑工程-教学楼"),
            ("食堂", "建筑工程-食堂"),
            ("风雨操场", "建筑工程-风雨操场"),
            ("人防", "建筑工程-人防车库"),
            ("实验室", "建筑工程-实验室"),
            ("宿舍", "建筑工程-宿舍"),
            ("绿建三星", "#绿建三星"),
            ("地源热泵", "#地源热泵"),
            ("用地标准应达", "#用地紧缺集约论证"),
            ("海绵城市", "#海绵城市"),
        ]:
            if kw in full_txt and tag not in auto_tags:
                auto_tags.append(tag)

        slug = hashlib.md5(docx_path.name.encode("utf-8")).hexdigest()[:6]
        resolved_case_id = case_id or f"case-{resolved_date.replace('-', '')}-{slug}"
        out_dir = self.cases_dir / resolved_case_id
        out_dir.mkdir(parents=True, exist_ok=True)

        level_breakdown: Dict[str, int] = {}
        for nd in flat_nodes:
            lv_k = f"L{nd['level']}"
            level_breakdown[lv_k] = level_breakdown.get(lv_k, 0) + 1
        unique_tables_total = sum(nd["own_tables_count"] for nd in flat_nodes)

        resolved_sector = sector_path or (
            "教育 / 基础教育 / 完全中学"
            if ("完全中学" in full_txt[:12000] or "完全中学" in title)
            else "政府投资工程"
        )
        resolved_region = region_scope or "全国通用"

        manifest: Dict[str, Any] = {
            "schema_version": "pageindex-case-manifest-v3",
            "case_id": resolved_case_id,
            "title": title or docx_path.stem,
            "source_file": docx_path.name,
            "report_date": resolved_date,
            "build_nature": resolved_nature,
            "sector_path": resolved_sector,
            "region_scope": resolved_region,
            "enabled_for_agent": True,
            "scale_metrics": {
                "site_area_m2": site_area,
                "total_area_m2": tot_area,
                "underground_area_m2": under_area,
                "total_inv_wan": tot_inv,
                "raw_indicators": {k: {"value": v[0], "unit": v[1]} for k, v in tech_kv.items()},
            },
            "cost_benchmark": cost_benchmark,
            "category_tags": auto_tags,
            "detected_case_entities": proper_nouns,
            "stats": {
                "paragraphs": len(all_paras_flat),
                "tree_nodes": len(flat_nodes),
                "level_breakdown": level_breakdown,
                "tables_total": unique_tables_total,
                "chunks": len(chunks),
                "min_sub_chars_threshold": min_sub_chars,
                "index_elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        }

        case_tree = {
            "schema_version": "pageindex-single-case-tree-v3",
            "case_id": resolved_case_id,
            "title": manifest["title"],
            "report_date": resolved_date,
            "build_nature": resolved_nature,
            "level_breakdown": level_breakdown,
            "structure": nested_structure,
            "nodes": flat_nodes,
        }

        (out_dir / "case_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "case_tree.json").write_text(
            json.dumps(case_tree, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with (out_dir / "case_chunks.jsonl").open("w", encoding="utf-8") as f:
            for chk in chunks:
                f.write(json.dumps(chk, ensure_ascii=False) + "\n")

        return manifest

    def _load_case(self, case_id: str) -> Optional[Dict[str, Any]]:
        cdir = self.cases_dir / case_id
        mf_path = cdir / "case_manifest.json"
        tree_path = cdir / "case_tree.json"
        if not mf_path.is_file() or not tree_path.is_file():
            return None
        return {
            "dir": cdir,
            "manifest": json.loads(mf_path.read_text(encoding="utf-8")),
            "tree": json.loads(tree_path.read_text(encoding="utf-8")),
        }

    def list_cases(
        self,
        build_nature: Optional[str] = None,
        enabled_only: bool = False,
    ) -> List[Dict[str, Any]]:
        if not self.cases_dir.is_dir():
            return []
        items: List[Dict[str, Any]] = []
        for mf_path in sorted(self.cases_dir.glob("*/case_manifest.json")):
            try:
                manifest = json.loads(mf_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if enabled_only and not manifest.get("enabled_for_agent", True):
                continue
            if build_nature and build_nature != "ALL" and manifest.get("build_nature") != build_nature:
                continue
            items.append(manifest)
        items.sort(key=lambda m: (m.get("report_date", ""), m.get("case_id", "")), reverse=True)
        return items

    def set_case_enabled(self, case_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
        mf_path = self.cases_dir / case_id / "case_manifest.json"
        if not mf_path.is_file():
            return None
        manifest = json.loads(mf_path.read_text(encoding="utf-8"))
        manifest["enabled_for_agent"] = bool(enabled)
        mf_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest

    def auto_select_case_ids(self, pack_id: str, build_nature: str = "新建") -> List[str]:
        enabled = self.list_cases(enabled_only=True)
        if not enabled:
            return []
        pack_lower = (pack_id or "").lower()
        sector_kws: List[str] = []
        for k, kws in PACK_SECTOR_HINTS.items():
            if k in pack_lower:
                sector_kws.extend(kws)

        def _sort_key(m: Dict[str, Any]) -> Tuple[int, int, str, str]:
            nature_match = 1 if (build_nature and m.get("build_nature") == build_nature) else 0
            sector_blob = f"{m.get('sector_path', '')} {m.get('title', '')}"
            sector_match = 1 if (sector_kws and any(kw in sector_blob for kw in sector_kws)) else 0
            return (nature_match, sector_match, m.get("report_date", ""), m.get("case_id", ""))

        enabled.sort(key=_sort_key, reverse=True)
        return [m["case_id"] for m in enabled]

    def browse_directory(
        self,
        case_id: str,
        parent_id: str = "root",
        include_l2_overview: bool = False,
    ) -> Dict[str, Any]:
        item = self._load_case(case_id)
        if not item:
            return {"error": "case_not_found", "case_id": case_id}
        nodes = item["tree"].get("nodes", [])
        by_sid = {n["section_id"]: n for n in nodes}

        if parent_id in ("root", "", None):
            children = [n for n in nodes if n["level"] == 1]
            current: Dict[str, Any] = {
                "section_id": "root",
                "parent_id": "",
                "level": 0,
                "title": item["manifest"]["title"],
            }
        else:
            cur_nd = next(
                (n for n in nodes if n["section_id"] == parent_id or n.get("node_id") == parent_id),
                None,
            )
            if not cur_nd:
                return {"error": "node_not_found", "case_id": case_id, "parent_id": parent_id}
            children = [by_sid[cid] for cid in cur_nd.get("children_ids", []) if cid in by_sid]
            current = {
                "node_id": cur_nd.get("node_id"),
                "section_id": cur_nd["section_id"],
                "parent_id": cur_nd.get("parent_id") or "root",
                "level": cur_nd["level"],
                "title": cur_nd["title"],
                "chars": cur_nd.get("chars", 0),
                "tables_count": cur_nd.get("tables_count", 0),
                "key_items": cur_nd.get("key_items", []),
                "is_sparse": cur_nd.get("is_sparse", False),
            }

        cards = []
        for c in children:
            card: Dict[str, Any] = {
                "node_id": c.get("node_id"),
                "section_id": c["section_id"],
                "parent_id": c.get("parent_id") or "root",
                "level": c["level"],
                "title": c["title"],
                "chars": c.get("chars", 0),
                "tables_count": c.get("tables_count", 0),
                "has_children": bool(c.get("children_ids")),
                "children_count": len(c.get("children_ids", [])),
                "key_items": c.get("key_items", []),
                "child_titles": c.get("child_titles", []),
                "descendant_titles": c.get("descendant_titles", []),
                "is_sparse": c.get("is_sparse", False),
                "summary": c.get("summary", ""),
            }
            if include_l2_overview and c["level"] == 1:
                l2_kids = [by_sid[cid] for cid in c.get("children_ids", []) if cid in by_sid]
                card["l2_outline"] = [
                    {
                        "section_id": k["section_id"],
                        "title": k["title"],
                        "chars": k.get("chars", 0),
                        "key_items": k.get("key_items", [])[:12],
                        "child_titles": k.get("child_titles", [])[:12],
                        "descendant_titles": k.get("descendant_titles", [])[:24],
                        "summary": k.get("summary", ""),
                    }
                    for k in l2_kids
                ]
            cards.append(card)

        return {"case_id": case_id, "current": current, "children": cards}

    def read_section(
        self,
        case_id: str,
        section_id: str,
        mode: str = "skeleton_only",
    ) -> Dict[str, Any]:
        item = self._load_case(case_id)
        if not item:
            return {"error": "case_not_found", "case_id": case_id}
        chunks_path = item["dir"] / "case_chunks.jsonl"
        if not chunks_path.is_file():
            return {"error": "chunks_not_found", "case_id": case_id}
        for line in chunks_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            c = json.loads(line)
            if c["section_id"] == section_id or c.get("node_id") == section_id:
                is_sparse = bool(c.get("is_sparse")) or (c.get("chars", 0) < SPARSE_CHAR_THRESHOLD)
                fallback_hint = (
                    "当前判例该节原文不足 100 字，建议自动切换次选判例或回退内置静态 gold_snippets 兜底。"
                    if is_sparse
                    else None
                )
                contract = c.get("agent_reference_contract") or {
                    "1_key_content_points": c.get("coverage_topics", []),
                    "table_schemas": c.get("table_schemas", []),
                    "2_length_guide": c.get("length_guide", {"actual_chars": c.get("chars", 0)}),
                    "3_style_and_diction": c.get("style_diction", {}),
                }
                base: Dict[str, Any] = {
                    "case_id": case_id,
                    "node_id": c.get("node_id"),
                    "section_id": c["section_id"],
                    "parent_id": c.get("parent_id") or "root",
                    "parent_title": c.get("parent_title", ""),
                    "path_titles": c.get("path_titles", []),
                    "level": c.get("level", 2),
                    "title": c["title"],
                    "has_children": c.get("has_children", False),
                    "key_items": c.get("key_items", []),
                    "mode": mode,
                    "writing_mode": c.get("writing_mode", "可复用"),
                    "is_sparse_fallback_needed": is_sparse,
                    "fallback_recommendation": fallback_hint,
                    "agent_reference_contract": contract,
                    "table_schemas": c.get("table_schemas", []),
                    "cited_standards": c.get("cited_standards", []),
                    "skeleton_text": c.get("skeleton_text", ""),
                }
                if mode != "skeleton_only":
                    base["masked_html"] = c.get("masked_html", "")
                return base
        return {"error": "section_not_found", "case_id": case_id, "section_id": section_id}

    def react_tree_retrieve(
        self,
        case_id: str,
        chapter_hint: str,
        target_topic: str,
        max_hops: int = 4,
        drill_threshold_chars: int = 3500,
    ) -> Dict[str, Any]:
        trace: List[Dict[str, Any]] = []
        terms = [
            t.strip()
            for t in re.split(r"[\s，,、/]+", target_topic or "")
            if t.strip()
        ]
        if not terms and chapter_hint:
            terms = [chapter_hint.strip()]

        def score_card(card: Dict[str, Any], kw_list: List[str]) -> Tuple[float, str, bool]:
            sc = 0.0
            reasons: List[str] = []
            matched_own = False
            matched_desc = False
            title_s = card.get("title", "")
            sid_s = card.get("section_id", "")
            ki_list = card.get("key_items", [])
            ct_list = card.get("child_titles", [])
            dt_list = card.get("descendant_titles", [])
            summary_s = card.get("summary", "")
            for kw in kw_list:
                if not kw:
                    continue
                if kw == sid_s or kw in title_s:
                    sc += 10.0
                    matched_own = True
                    reasons.append(f"标题命中『{kw}』")
                elif any(kw in ki for ki in ki_list):
                    sc += 8.0
                    matched_own = True
                    reasons.append(f"内聚子项 key_items 命中『{kw}』")
                elif any(kw in ct for ct in ct_list):
                    sc += 7.0
                    matched_desc = True
                    reasons.append(f"下辖子节命中『{kw}』")
                elif any(kw in dt for dt in dt_list):
                    sc += 6.0
                    matched_desc = True
                    reasons.append(f"深层子节命中『{kw}』")
                elif kw in summary_s:
                    sc += 4.0
                    matched_own = True
                    reasons.append(f"摘要命中『{kw}』")
                else:
                    bgs = _cjk_bigrams(kw)
                    if len(bgs) >= 2:
                        hay = f"{title_s} {' '.join(ki_list)} {' '.join(ct_list)} {' '.join(dt_list)}"
                        hit_bg = sum(1 for bg in bgs if bg in hay)
                        if hit_bg >= 2 and hit_bg / len(bgs) >= 0.5:
                            sc += round(5.0 * hit_bg / len(bgs), 2)
                            if any(bg in f"{title_s} {' '.join(ki_list)}" for bg in bgs):
                                matched_own = True
                            else:
                                matched_desc = True
                            reasons.append(f"语义片语命中『{kw}』")
            return sc, "；".join(reasons), (matched_desc and not matched_own)

        hops = 1
        root_dir = self.browse_directory(case_id, "root", include_l2_overview=False)
        if "error" in root_dir:
            return root_dir
        root_children = root_dir.get("children", [])
        if not root_children:
            return {
                "status": "fallback_to_static_plugin",
                "case_id": case_id,
                "hops_used": hops,
                "react_trace": trace,
                "fallback_action": "判例目录树为空，已回退静态内置基准",
            }

        ch_terms = [t.strip() for t in re.split(r"[\s，,、/]+", chapter_hint or "") if t.strip()]
        ch_candidates = sorted(
            ((score_card(c, ch_terms)[0], c) for c in root_children),
            key=lambda x: -x[0],
        )
        target_ch = ch_candidates[0][1] if (ch_candidates and ch_candidates[0][0] > 0) else root_children[0]
        trace.append(
            {
                "hop": hops,
                "action": "browse_directory(root)",
                "thought": f"定位一级章『{chapter_hint}』-> 选中 [{target_ch['section_id']}] {target_ch['title']} ({target_ch['chars']}字)",
            }
        )

        cur_parent_id = target_ch["section_id"]
        selected_card: Optional[Dict[str, Any]] = None

        while hops < max_hops:
            hops += 1
            sub_dir = self.browse_directory(case_id, cur_parent_id)
            kids = sub_dir.get("children", [])
            if not kids:
                trace.append(
                    {
                        "hop": hops,
                        "action": f"backtrack_up({cur_parent_id})",
                        "thought": f"节点 [{cur_parent_id}] 无下一级子目录，纵向回退停靠该父节整节读取",
                    }
                )
                if selected_card is None and score_card(target_ch, terms)[0] > 0:
                    selected_card = target_ch
                break

            scored = []
            for c in kids:
                sc, rsn, desc_only = score_card(c, terms)
                scored.append((sc, rsn, desc_only, c))
            scored.sort(key=lambda x: -x[0])

            best_sc, best_rsn, best_desc_only, best_c = scored[0]
            if best_sc <= 0:
                if selected_card is not None:
                    trace.append(
                        {
                            "hop": hops,
                            "action": f"backtrack_up({selected_card['section_id']})",
                            "thought": f"下一级子目录未细分出『{target_topic}』，纵向回退至上一级 [{selected_card['section_id']}]《{selected_card['title']}》整节参考",
                        }
                    )
                else:
                    trace.append(
                        {
                            "hop": hops,
                            "action": f"browse_directory({cur_parent_id}) -> miss",
                            "thought": f"在 [{cur_parent_id}] 下属 {len(kids)} 个子节中未匹配到『{target_topic}』，准备回退全书总目录跨章重定位",
                        }
                    )
                break

            selected_card = best_c
            should_drill = (
                best_c["has_children"]
                and (best_c["chars"] > drill_threshold_chars or best_desc_only)
                and hops < max_hops
            )
            if should_drill:
                trace.append(
                    {
                        "hop": hops,
                        "action": f"drill_down({best_c['section_id']})",
                        "thought": f"命中 [{best_c['section_id']}]《{best_c['title']}》（{best_rsn}），因整节达 {best_c['chars']} 字或命中深层子节且含 {best_c['children_count']} 个下级子节，继续下钻下一级",
                    }
                )
                cur_parent_id = best_c["section_id"]
                continue
            else:
                trace.append(
                    {
                        "hop": hops,
                        "action": f"stop_at_node({best_c['section_id']})",
                        "thought": f"精准停靠 [{best_c['section_id']}]《{best_c['title']}》（{best_rsn}；共 {best_c['chars']} 字，内聚子项={len(best_c.get('key_items', []))}）",
                    }
                )
                break

        # 横向跨章回退：扫描全书 L1 + L2 的标题、key_items、child_titles 与 descendant_titles
        if selected_card is None and hops <= max_hops:
            hops += 1
            full_overview = self.browse_directory(case_id, "root", include_l2_overview=True)
            cross_hits = []
            for ch_c in full_overview.get("children", []):
                for l2 in ch_c.get("l2_outline", []):
                    fake_card = {
                        "section_id": l2["section_id"],
                        "title": l2["title"],
                        "chars": l2["chars"],
                        "key_items": l2.get("key_items", []),
                        "child_titles": l2.get("child_titles", []),
                        "descendant_titles": l2.get("descendant_titles", []),
                        "summary": l2.get("summary", ""),
                    }
                    sc, rsn, _ = score_card(fake_card, terms)
                    if sc > 0:
                        cross_hits.append((sc, rsn, ch_c["title"], fake_card))
            cross_hits.sort(key=lambda x: -x[0])
            if cross_hits:
                _, rsn, hit_ch_title, hit_l2 = cross_hits[0]
                selected_card = hit_l2
                trace.append(
                    {
                        "hop": hops,
                        "action": f"backtrack_root_and_reroute({hit_l2['section_id']})",
                        "thought": f"回退全书二级目录树重扫描 -> 跨章在《{hit_ch_title}》下重定位命中 [{hit_l2['section_id']}]《{hit_l2['title']}》（{rsn}）",
                    }
                )

        if selected_card is None:
            return {
                "status": "fallback_to_static_plugin",
                "case_id": case_id,
                "hops_used": hops,
                "react_trace": trace,
                "fallback_action": "未在动态判例树中命中对应子节，已无缝切换至内置静态 ref_tree.json + gold_snippets 兜底",
            }

        ref_payload = self.read_section(case_id, selected_card["section_id"], mode="skeleton_only")
        status = (
            "hit_sparse_need_secondary_fallback"
            if ref_payload.get("is_sparse_fallback_needed")
            else "hit_dynamic_precedent"
        )
        return {
            "status": status,
            "case_id": case_id,
            "hops_used": hops,
            "selected_section_id": selected_card["section_id"],
            "selected_title": selected_card["title"],
            "react_trace": trace,
            "reference": ref_payload,
        }

    def _load_static_fallback(
        self,
        pack_id: str,
        chapter_id: str,
        chapter_title: str,
        sub_sec_id: str,
        sub_title: str,
        fallback_reasons: List[str],
    ) -> Dict[str, Any]:
        snippet_text = ""
        snippet_path_str = ""
        ref_tree_entry: Optional[Dict[str, Any]] = None

        if self.packs_dir is not None and pack_id:
            pack_root = self.packs_dir / pack_id
            snippet_path = pack_root / "gold_snippets" / f"{chapter_id}.md"
            if snippet_path.is_file():
                snippet_text = snippet_path.read_text(encoding="utf-8").strip()
                snippet_path_str = str(snippet_path.name)

            ref_tree_path = pack_root / "ref_tree.json"
            if ref_tree_path.is_file():
                try:
                    rt_data = json.loads(ref_tree_path.read_text(encoding="utf-8"))
                    nodes = rt_data.get("nodes", []) if isinstance(rt_data, dict) else (rt_data if isinstance(rt_data, list) else [])
                    for nd in nodes:
                        if not isinstance(nd, dict):
                            continue
                        if (sub_sec_id and nd.get("section_id") == sub_sec_id) or (
                            sub_title and sub_title in nd.get("title", "")
                        ):
                            ref_tree_entry = nd
                            break
                    if ref_tree_entry is None:
                        for nd in nodes:
                            if isinstance(nd, dict) and (
                                nd.get("section_id") == chapter_id or nd.get("chapter_id") == chapter_id
                            ):
                                ref_tree_entry = nd
                                break
                except (OSError, json.JSONDecodeError):
                    ref_tree_entry = None

        snippet_chars = len(snippet_text)
        style_diction = (
            ref_tree_entry.get("style_diction")
            if isinstance(ref_tree_entry, dict) and ref_tree_entry.get("style_diction")
            else _extract_style_diction(
                sub_title or chapter_title,
                chapter_title,
                [snippet_text] if snippet_text else [],
                [],
            )
        )
        key_points = (
            ref_tree_entry.get("coverage_topics", [])
            if isinstance(ref_tree_entry, dict) and ref_tree_entry.get("coverage_topics")
            else ([sub_title] if sub_title else [chapter_title] if chapter_title else [])
        )
        contract = {
            "1_key_content_points": key_points,
            "table_schemas": ref_tree_entry.get("table_schemas", []) if isinstance(ref_tree_entry, dict) else [],
            "2_length_guide": {
                "actual_chars": snippet_chars,
                "recommended_char_range": [max(200, int(snippet_chars * 0.85)), max(400, int(snippet_chars * 1.3))],
                "paras_count": max(1, snippet_text.count("\n\n") + 1) if snippet_text else 0,
                "tables_count": 0,
                "share_pct": 0.0,
                "is_sparse_fallback_needed": False,
            },
            "3_style_and_diction": style_diction,
        }

        return {
            "source_mode": "static_builtin_fallback",
            "pack_id": pack_id,
            "chapter_id": chapter_id,
            "chapter_title": chapter_title,
            "sub_sec_id": sub_sec_id,
            "sub_title": sub_title,
            "snippet_file": snippet_path_str,
            "skeleton_text": snippet_text,
            "agent_reference_contract": contract,
            "ref_tree_entry": ref_tree_entry,
            "fallback_reasons": fallback_reasons,
        }

    def resolve_subsection_reference(
        self,
        pack_id: str,
        chapter_id: str,
        chapter_title: str,
        sub_sec_id: str = "",
        sub_title: str = "",
        build_nature: str = "新建",
        case_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        candidate_ids = (
            list(case_ids)
            if case_ids is not None
            else self.auto_select_case_ids(pack_id, build_nature=build_nature)
        )
        chapter_hint = chapter_title or chapter_id
        target_topic = sub_title or chapter_title or sub_sec_id or chapter_id
        fallback_reasons: List[str] = []

        for cid in candidate_ids:
            res = self.react_tree_retrieve(
                case_id=cid,
                chapter_hint=chapter_hint,
                target_topic=target_topic,
            )
            status = res.get("status")
            if status == "hit_dynamic_precedent":
                ref = res["reference"]
                return {
                    "source_mode": "dynamic_precedent_vault",
                    "case_id": cid,
                    "pack_id": pack_id,
                    "chapter_id": chapter_id,
                    "chapter_title": chapter_title,
                    "sub_sec_id": sub_sec_id,
                    "sub_title": sub_title,
                    "selected_section_id": res.get("selected_section_id", ""),
                    "selected_title": res.get("selected_title", ""),
                    "hops_used": res.get("hops_used", 0),
                    "react_trace": res.get("react_trace", []),
                    "agent_reference_contract": ref.get("agent_reference_contract", {}),
                    "skeleton_text": ref.get("skeleton_text", ""),
                    "table_schemas": ref.get("table_schemas", []),
                    "cited_standards": ref.get("cited_standards", []),
                    "reference": ref,
                }
            fallback_reasons.append(f"{cid}:{status or res.get('error', 'unknown')}")

        if not candidate_ids:
            fallback_reasons.append("no_enabled_cases")

        return self._load_static_fallback(
            pack_id=pack_id,
            chapter_id=chapter_id,
            chapter_title=chapter_title,
            sub_sec_id=sub_sec_id,
            sub_title=sub_title,
            fallback_reasons=fallback_reasons,
        )
