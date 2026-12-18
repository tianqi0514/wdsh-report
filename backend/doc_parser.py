"""Multi-format document parser (PDF/DOCX/XLSX/MD/TXT) and deterministic slot extractor."""
from __future__ import annotations

import hashlib
import io
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

try:
    from defusedxml import ElementTree as _DEFUSED_ET  # type: ignore
except Exception:  # pragma: no cover - fallback when defusedxml is absent
    _DEFUSED_ET = None

from .db import (
    DEFAULT_HOSPITAL_SLOT_SCHEMA,
    DEFAULT_INDUSTRIAL_PARK_SLOT_SCHEMA,
    DEFAULT_SLOT_SCHEMA,
    format_slot_value,
    make_id,
    parse_numeric,
)

# ==================== UPLOAD & OFFICE ZIP SECURITY GUARDS (v0.9.14 [D-04]) ====================

ALLOWED_UPLOAD_EXTENSIONS: Set[str] = {".pdf", ".docx", ".xlsx", ".xlsm", ".txt", ".md", ".csv"}
MAX_OFFICE_ZIP_MEMBERS: int = 500
MAX_OFFICE_UNCOMPRESSED_BYTES: int = 50 * 1024 * 1024  # 50 MB
MAX_OFFICE_COMPRESSION_RATIO: float = 100.0
_RATIO_ENFORCE_MIN_BYTES: int = 1 * 1024 * 1024  # 1 MB threshold so tiny legit XML files never false-positive
_XXE_MARKER_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_BINARY_EXEC_PREFIXES: Tuple[bytes, ...] = (
    b"\x7fELF",
    b"MZ",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


def _safe_parse_xml_bytes(xml_bytes: bytes, label: str = "XML") -> ET.Element:
    """Parse XML bytes with XXE / entity-expansion protection (prefers defusedxml when installed)."""
    if _XXE_MARKER_RE.search(xml_bytes):
        raise ValueError(f"检测到不安全的 XML 实体声明（疑似 XXE 攻击，位于 {label}），已拒绝解析。")
    parser_mod = _DEFUSED_ET if _DEFUSED_ET is not None else ET
    try:
        return parser_mod.fromstring(xml_bytes)
    except Exception as exc:
        raise ValueError(f"无法解析不安全或损坏的 {label}：{exc}") from exc


def _validate_office_zip_safe(file_bytes: bytes, label: str = "Office 文档") -> None:
    """Stream-validate an OOXML (.docx/.xlsx/.xlsm) ZIP archive against Zip Bombs, path traversal & XXE."""
    if not file_bytes:
        raise ValueError(f"无法解析空 {label}（0 字节），请上传有效文档。")
    if not file_bytes[:4] in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}:
        raise ValueError(f"上传的 {label} 文件头不是有效的 OOXML ZIP 格式，已拒绝解析。")
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError(f"无法解析损坏或非标准 OOXML 格式的 {label}：{exc}") from exc

    compressed_len = max(1, len(file_bytes))
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_OFFICE_ZIP_MEMBERS:
            raise ValueError(
                f"{label} 压缩包内文件成员过多（{len(infos)} > {MAX_OFFICE_ZIP_MEMBERS}），疑似异常压缩包，已拒绝解析。"
            )
        total_read = 0
        for info in infos:
            name = info.filename or ""
            norm_name = name.replace("\\", "/")
            if norm_name.startswith("/") or ".." in norm_name.split("/"):
                raise ValueError(f"{label} 包含非法路径穿越成员（{name}），已拒绝解析。")
            if info.file_size > MAX_OFFICE_UNCOMPRESSED_BYTES:
                raise ValueError(
                    f"{label} 声明的解压体积超过安全上限（>{MAX_OFFICE_UNCOMPRESSED_BYTES // (1024 * 1024)}MB），疑似压缩炸弹，已拒绝解析。"
                )
            is_xml_member = norm_name.lower().endswith((".xml", ".rels"))
            tail = b""
            try:
                with zf.open(info, "r") as stream:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        total_read += len(chunk)
                        if total_read > MAX_OFFICE_UNCOMPRESSED_BYTES:
                            raise ValueError(
                                f"{label} 解压体积超过安全上限（>{MAX_OFFICE_UNCOMPRESSED_BYTES // (1024 * 1024)}MB），疑似 Zip Bomb，已拒绝解析。"
                            )
                        if total_read >= _RATIO_ENFORCE_MIN_BYTES and (total_read / compressed_len) > MAX_OFFICE_COMPRESSION_RATIO:
                            raise ValueError(
                                f"{label} 压缩膨胀率超过安全上限（>{int(MAX_OFFICE_COMPRESSION_RATIO)}×），疑似 Zip Bomb，已拒绝解析。"
                            )
                        if is_xml_member:
                            probe = tail + chunk
                            if _XXE_MARKER_RE.search(probe):
                                raise ValueError(
                                    f"检测到不安全的 XML 实体声明（疑似 XXE 攻击，位于 {name}），已拒绝解析。"
                                )
                            tail = chunk[-32:] if len(chunk) >= 32 else probe[-32:]
            except ValueError:
                raise
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise ValueError(f"{label} 压缩成员（{name}）损坏或加密无法读取：{exc}") from exc


def validate_uploaded_file(filename: str, file_bytes: bytes) -> str:
    """Validate uploaded filename extension whitelist + magic bytes + OOXML zip/XXE safety; returns normalized ext."""
    fname = str(filename or "").strip()
    if not fname:
        raise ValueError("缺少有效文件名。")
    ext = Path(fname).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        allowed_str = " / ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
        raise ValueError(f"不支持的文件类型「{ext or '无扩展名'}」，仅允许上传 {allowed_str} 文档。")
    if not file_bytes:
        raise ValueError(f"上传文件「{fname}」为空（0 字节），请检查后重试。")
    if ext == ".pdf":
        if b"%PDF-" not in file_bytes[:1024]:
            raise ValueError(f"文件「{fname}」扩展名为 .pdf 但文件头并非有效 PDF（缺少 %PDF- 标识），已拒绝上传。")
    elif ext in {".docx", ".xlsx", ".xlsm"}:
        _validate_office_zip_safe(file_bytes, label=f"{ext.upper().lstrip('.')} 文档（{fname}）")
    else:
        head = file_bytes[:8192]
        if b"\x00" in head or any(head.startswith(sig) for sig in _BINARY_EXEC_PREFIXES):
            raise ValueError(f"文本文件「{fname}」疑似包含二进制或可执行载荷，已拒绝上传。")
        if head.startswith(b"%PDF-") or head[:4] in {b"PK\x03\x04", b"PK\x05\x06"}:
            raise ValueError(f"文件「{fname}」扩展名与实际文件头不匹配（疑似伪装文本文件），请使用正确扩展名上传。")
    return ext


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_document_file(file_path: Path) -> List[Dict[str, str]]:
    """Parse PDF, DOCX, XLSX, MD, TXT into page-indexed text chunks: [{page, text}]."""
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return _parse_pdf(file_path)
    if ext == ".docx":
        return _parse_docx(file_path)
    if ext in {".xlsx", ".xlsm"}:
        return _parse_xlsx(file_path)
    return _parse_text(file_path)


def _run_tesseract_png(png_bytes: bytes, tesseract_bin: str) -> str:
    """Attempt local Tesseract OCR on one rendered PNG page (chi_sim+eng -> eng fallback)."""
    for lang in ("chi_sim+eng", "eng"):
        try:
            proc = subprocess.run(
                [tesseract_bin, "stdin", "stdout", "-l", lang],
                input=png_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            if proc.returncode == 0:
                txt = proc.stdout.decode("utf-8", errors="ignore").strip()
                if txt:
                    return txt
        except Exception:
            continue
    return ""


def parse_pdf(
    data: bytes,
    ocr_callback: Optional[Callable[[List[Tuple[int, bytes]]], Dict[int, str]]] = None,
    max_ocr_pages: int = 6,
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """Parse PDF bytes with automatic scanned/image-only page detection & optional OCR recovery."""
    if not data:
        raise ValueError("无法解析空 PDF 文件（0 字节），请上传有效的 PDF 文档。")

    import fitz  # PyMuPDF

    pages: List[Dict[str, str]] = []
    scanned_pages: List[int] = []
    page_images: List[Tuple[int, bytes]] = []

    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            for idx, page in enumerate(doc, start=1):
                txt = (page.get_text("text") or "").strip()
                non_ws = len(re.sub(r"\s+", "", txt))
                has_imgs = False
                try:
                    has_imgs = len(page.get_images(full=True)) > 0
                except Exception:
                    has_imgs = False
                if non_ws < 30 and (has_imgs or non_ws == 0):
                    scanned_pages.append(idx)
                    if len(page_images) < max_ocr_pages:
                        try:
                            pix = page.get_pixmap(dpi=150)
                            page_images.append((idx, pix.tobytes("png")))
                        except Exception:
                            pass
                pages.append({"page": f"P{idx}", "text": txt})
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法解析损坏或格式不正确的 PDF 文档：{exc}") from exc

    if not pages:
        pages = [{"page": "P1", "text": ""}]

    is_scanned = len(scanned_pages) > 0
    ocr_status = "not_needed"
    recovered_pages = 0

    if is_scanned:
        tesseract_bin = shutil.which("tesseract")
        if tesseract_bin and page_images:
            for p_idx, png_b in page_images:
                ocr_txt = _run_tesseract_png(png_b, tesseract_bin)
                if ocr_txt:
                    pages[p_idx - 1]["text"] = (pages[p_idx - 1]["text"] + "\n" + ocr_txt).strip()
                    recovered_pages += 1
            ocr_status = "tesseract" if recovered_pages > 0 else "needs_ocr"
        elif ocr_callback is not None and page_images:
            try:
                cb_map = ocr_callback(page_images) or {}
                if isinstance(cb_map, dict):
                    for p_idx, ocr_txt in cb_map.items():
                        pi = int(p_idx)
                        if 1 <= pi <= len(pages) and str(ocr_txt or "").strip():
                            pages[pi - 1]["text"] = (pages[pi - 1]["text"] + "\n" + str(ocr_txt).strip()).strip()
                            recovered_pages += 1
            except Exception:
                pass
            ocr_status = "ai_ocr" if recovered_pages > 0 else "needs_ocr"
        else:
            ocr_status = "needs_ocr"

    extracted_chars = sum(len(re.sub(r"\s+", "", p.get("text") or "")) for p in pages)
    warning = ""
    if is_scanned and ocr_status == "needs_ocr":
        pg_str = "、".join(f"P{p}" for p in scanned_pages[:6])
        warning = f"检测到扫描件/纯图片 PDF（{pg_str} 缺少可提取文字层），当前环境未安装 OCR 引擎，建议上传可复制文字版 PDF/DOCX/XLSX 或在参数台账中手工补录。"
    elif is_scanned and ocr_status in {"tesseract", "ai_ocr"}:
        warning = f"检测到扫描件 PDF（共 {len(scanned_pages)} 页），已自动通过 {ocr_status} 识别恢复 {recovered_pages} 页文字。"

    meta = {
        "is_scanned_pdf": is_scanned,
        "scanned_pages": scanned_pages,
        "ocr_status": ocr_status,
        "extracted_chars": extracted_chars,
        "page_count": len(pages),
        "warning": warning,
    }
    return pages, meta


def parse_document_bytes_with_meta(
    filename: str,
    data: bytes,
    ocr_callback: Optional[Callable[[List[Tuple[int, bytes]]], Dict[int, str]]] = None,
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """Parse bytes for PDF/DOCX/XLSX/MD/TXT returning (pages, parse_meta)."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return parse_pdf(data, ocr_callback=ocr_callback)
    if ext == ".docx":
        if not data:
            raise ValueError("无法解析空 DOCX 文件（0 字节），请上传有效的 Word 文档。")
        _validate_office_zip_safe(data, label="DOCX 文档")
        import docx

        try:
            document = docx.Document(io.BytesIO(data))
            pages = _extract_docx_pages(document)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"无法解析损坏或格式不正确的 DOCX 文档：{exc}") from exc
    elif ext in {".xlsx", ".xlsm"}:
        if not data:
            raise ValueError("无法解析空 XLSX 文件（0 字节），请上传有效的 Excel 表格。")
        _validate_office_zip_safe(data, label="XLSX 文档")
        import openpyxl

        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
            pages = _extract_xlsx_pages(wb)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"无法解析损坏或格式不正确的 XLSX 文档：{exc}") from exc
    else:
        text = _decode_bytes(data)
        pages = _split_text_pages(text)
    extracted_chars = sum(len(re.sub(r"\s+", "", p.get("text") or "")) for p in pages)
    return pages, {
        "is_scanned_pdf": False,
        "scanned_pages": [],
        "ocr_status": "not_needed",
        "extracted_chars": extracted_chars,
        "page_count": len(pages),
        "warning": "",
    }


def parse_document_bytes(filename: str, data: bytes) -> List[Dict[str, str]]:
    pages, _meta = parse_document_bytes_with_meta(filename, data)
    return pages


def _parse_pdf(file_path: Path) -> List[Dict[str, str]]:
    pages, _meta = parse_pdf(file_path.read_bytes())
    return pages


def _extract_docx_pages(document: Any) -> List[Dict[str, str]]:
    chunks: List[str] = []
    for para in document.paragraphs:
        t = (para.text or "").strip()
        if t:
            chunks.append(t)
    for t_idx, table in enumerate(document.tables, start=1):
        rows_txt: List[str] = []
        for row in table.rows:
            cells = [re.sub(r"\s+", " ", (c.text or "").strip()) for c in row.cells]
            if any(cells):
                rows_txt.append(" | ".join(cells))
        if rows_txt:
            chunks.append(f"[表{t_idx}]\n" + "\n".join(rows_txt))
    full = "\n".join(chunks)
    return _split_text_pages(full, chars_per_page=1200)


def _parse_docx(file_path: Path) -> List[Dict[str, str]]:
    data = file_path.read_bytes()
    _validate_office_zip_safe(data, label="DOCX 文档")
    import docx

    document = docx.Document(io.BytesIO(data))
    return _extract_docx_pages(document)


def _extract_xlsx_pages(wb: Any) -> List[Dict[str, str]]:
    pages: List[Dict[str, str]] = []
    for name in wb.sheetnames:
        ws = wb[name]
        lines: List[str] = []
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() for v in row if v is not None and str(v).strip() != ""]
            if vals:
                lines.append(" | ".join(vals))
        pages.append({"page": f"Sheet:{name}", "text": "\n".join(lines)})
    return pages or [{"page": "Sheet:1", "text": ""}]


def _parse_xlsx(file_path: Path) -> List[Dict[str, str]]:
    data = file_path.read_bytes()
    _validate_office_zip_safe(data, label="XLSX 文档")
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    return _extract_xlsx_pages(wb)


def _decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def _parse_text(file_path: Path) -> List[Dict[str, str]]:
    return _split_text_pages(_decode_bytes(file_path.read_bytes()), chars_per_page=1800)


def _split_text_pages(text: str, chars_per_page: int = 1500) -> List[Dict[str, str]]:
    text = (text or "").strip()
    if not text:
        return [{"page": "P1", "text": ""}]
    pages: List[Dict[str, str]] = []
    buf: List[str] = []
    buf_len = 0
    page_no = 1
    for line in text.splitlines():
        buf.append(line)
        buf_len += len(line) + 1
        if buf_len >= chars_per_page:
            pages.append({"page": f"P{page_no}", "text": "\n".join(buf)})
            buf = []
            buf_len = 0
            page_no += 1
    if buf:
        pages.append({"page": f"P{page_no}", "text": "\n".join(buf)})
    return pages


# ==================== DETERMINISTIC REGEX SLOT EXTRACTOR ====================

SLOT_META_MAP: Dict[str, Dict[str, str]] = {}
for _schema in (DEFAULT_INDUSTRIAL_PARK_SLOT_SCHEMA, DEFAULT_HOSPITAL_SLOT_SCHEMA, DEFAULT_SLOT_SCHEMA):
    for _s in _schema:
        SLOT_META_MAP[_s["slot_key"]] = {
            "label": _s["label"],
            "unit": _s["unit"],
            "group_name": _s["group_name"],
        }
SLOT_META_MAP.setdefault("school_type", {"label": "办学类型", "unit": "", "group_name": "办学规模"})

# Patterns: (slot_key, regex, target_unit)
_EXTRACTION_RULES: List[Tuple[str, re.Pattern, str]] = [
    # ---- Education / School ----
    (
        "class_count",
        re.compile(r"(?:(?:办学规模|建设规模|规模|新建|拟建|扩建|改扩建|设置|共设|完全中学|九年一贯制|小学|中学)[^0-9\n]{0,16}?(\d{1,3})\s*(?:个)?(?:教学)?班|(\d{1,3})\s*(?:个)?(?:教学)?班(?:制)?(?:完全中学|九年一贯制|小学|初中|高中|中学|学校))"),
        "班",
    ),
    (
        "students_per_class",
        re.compile(r"(?:每班(?:不超过|人数|定额|按)?|班额)[^0-9\n]{0,10}?(\d{2})\s*人"),
        "人/班",
    ),
    # ---- Hospital ----
    (
        "bed_count",
        re.compile(r"(?:总床位数|规划床位|编制床位|床位数|新建床位|拟建床位|设置床位|床位规模)[^0-9\n]{0,14}?([\d,]{2,6})\s*(?:张|床)"),
        "床",
    ),
    (
        "outpatient_daily",
        re.compile(r"(?:日门急诊量|日均门急诊量|门急诊量|日门诊量)[^0-9\n]{0,14}?([\d,]+)\s*(?:人次(?:/日)?|人/日)"),
        "人次/日",
    ),
    (
        "medical_equip_cost",
        re.compile(r"(?:大型医疗设备购置费|医疗设备购置费|医疗设备费|设备购置费)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "annual_medical_revenue",
        re.compile(r"(?:达产年医疗(?:业务)?收入|年医疗(?:业务)?收入)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元/年",
    ),
    # ---- Industrial Park ----
    (
        "site_area_mu",
        re.compile(r"(?:项目占地面积|总占地面积|规划占地面积|建设用地面积|用地面积|占地面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*亩"),
        "亩",
    ),
    (
        "factory_area",
        re.compile(r"(?:标准厂房(?:建筑)?面积|厂房建筑面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "rd_office_area",
        re.compile(r"(?:研发办公(?:建筑)?面积|科研办公(?:建筑)?面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "support_area",
        re.compile(r"(?:配套服务(?:设施)?(?:建筑)?面积|生活配套(?:建筑)?面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "admin_land_ratio_pct",
        re.compile(r"(?:行政办公(?:及生活服务设施|及配套)?用地占比)[^0-9\n]{0,14}?([\d.]+)\s*%"),
        "%",
    ),
    (
        "infra_cost",
        re.compile(r"(?:市政管网及园区配套费|园区市政配套费|室外工程及管网费)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "special_bond_amount",
        re.compile(r"(?:拟申请专项债(?:券)?额度|专项债(?:券)?额度|专项债(?:券)?发行规模)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "bond_interest_rate_pct",
        re.compile(r"(?:专项债(?:券)?(?:发行)?利率|债券利率)[^0-9\n]{0,12}?([\d.]+)\s*%"),
        "%",
    ),
    (
        "bond_term_years",
        re.compile(r"(?:专项债(?:券)?(?:存续)?期限|债券期限)[^0-9\n]{0,12}?(\d{1,2})\s*年"),
        "年",
    ),
    (
        "annual_rent_revenue",
        re.compile(r"(?:满租年租金收入|年租金收入)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元/年",
    ),
    (
        "annual_service_revenue",
        re.compile(r"(?:年物业及增值服务收入|物业及增值服务收入|年物业服务收入)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元/年",
    ),
    (
        "occupancy_rate_pct",
        re.compile(r"(?:稳定期出租率|平均出租率|出租率)[^0-9\n]{0,12}?([\d.]+)\s*%"),
        "%",
    ),
    # ---- Shared Cross-Pack Engineering & Financial ----
    (
        "site_area",
        re.compile(r"(?:总用地面积|规划用地面积|建设用地面积|项目用地面积|用地面积|占地面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(公顷|万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "above_ground_area",
        re.compile(r"(?:地上(?:总|计容)?建筑面积|计容建筑面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "underground_area",
        re.compile(r"(?:地下(?:总)?建筑面积)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(万平方米|万m²|万㎡|m²|㎡|平方米)"),
        "m²",
    ),
    (
        "building_floors",
        re.compile(r"(?:主楼地上层数|厂房地上层数|地上层数)[^0-9\n]{0,12}?(\d{1,2})\s*层"),
        "层",
    ),
    (
        "building_height",
        re.compile(r"(?:建筑控制高度|建筑控高|建筑限高|建筑高度)[^0-9\n]{0,12}?([\d.]+)\s*(?:m|米)"),
        "m",
    ),
    (
        "building_density",
        re.compile(r"(?:建筑密度)[^0-9\n]{0,12}?([\d.]+)\s*%"),
        "%",
    ),
    (
        "green_rate",
        re.compile(r"(?:绿地率|绿化率)[^0-9\n]{0,12}?([\d.]+)\s*%"),
        "%",
    ),
    (
        "eng_cost",
        re.compile(r"(?:建安工程费用|工程费用|建筑安装工程费|建安工程费)[^0-9\n]{0,18}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "other_cost",
        re.compile(r"(?:工程建设其他费(?:用)?)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "annual_operating_cost",
        re.compile(r"(?:达产年运营(?:维护)?成本(?:费用)?|年运营(?:维护)?成本)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元/年",
    ),
    (
        "renewable_energy_cost",
        re.compile(r"(?:新能源(?:建设|系统|供热)?投资|地源热泵(?:系统)?投资)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(亿元|万元)"),
        "万元",
    ),
    (
        "duration_months",
        re.compile(r"(?:建设工期|总工期|施工工期|项目工期)[^0-9\n]{0,14}?(\d{1,3})\s*(?:个月|月)"),
        "个月",
    ),
    (
        "air_defense_parking",
        re.compile(
            r"(?:(?:人防地下停车位|人防地下车位|人防停车位|人防车位|平战结合[^，。\n]{0,14}车位|战时人防[^，。\n]{0,10}车位)[^0-9\n]{0,16}?(\d{1,5})\s*(?:个|辆|泊位)"
            r"|(?:人防地下停车位|人防地下车位|人防停车位|人防车位|平战结合人防车位)(?:\s*[（(](?:个|辆|泊位)[）)])?\s*[：:|｜]\s*(\d{1,5})(?![0-9年号条\.]))"
        ),
        "个",
    ),
    (
        "parking_spaces",
        re.compile(r"(?:机动车停车位|总停车位|规划停车位|配建停车位|停车位)[^0-9\n]{0,14}?(\d{2,5})\s*(?:个|辆)"),
        "个",
    ),
    (
        "seismic_intensity",
        re.compile(r"(?:抗震设防烈度)[^0-9\n]{0,10}?(\d(?:\.\d)?)\s*度"),
        "度",
    ),
    (
        "geotech_bearing",
        re.compile(r"(?:地基承载力特征值|fak)[^0-9\n]{0,14}?([\d.]+)\s*(?:kPa|kpa|KPA|千帕)"),
        "kPa",
    ),
    (
        "hvac_load_kw",
        re.compile(
            r"(?:(?:暖通地源热泵(?:冷热|空调|装机|配电)?负荷|地源热泵(?:冷热|空调|装机|冬季峰值|配电|机房)?[^，。\n]{0,16}负荷|暖通(?:空调)?(?:冷热|峰值|装机|配电)?负荷|冬季(?:峰值)?配电负荷)[^0-9\n]{0,16}?([\d,]+(?:\.\d+)?)\s*(?:kW|kw|KW|千瓦)"
            r"|(?:暖通地源热泵(?:冷热|空调|装机|配电)?负荷|地源热泵(?:冷热|空调|装机|配电)?负荷|暖通(?:空调)?冷热负荷)\s*[（(](?:kW|kw|KW|千瓦)[）)]\s*[：:|｜]\s*([\d,]+(?:\.\d+)?))"
        ),
        "kW",
    ),
]

# Deterministic text-slot patterns: (slot_key, regex, max_len)
_TEXT_EXTRACTION_RULES: List[Tuple[str, re.Pattern, int]] = [
    (
        "project_unit_name",
        re.compile(
            r"(?:项目单位[（(]建设单位[）)]名称|建设单位[（(]项目单位[）)]名称|项目单位名称|建设单位名称|项目法人(?:单位)?(?:名称)?|(?:项目单位|建设单位)(?!性质|职责|概况|简介))\s*(?:[：:|｜]|\t)\s*([^\n|｜;；]{2,100})"
        ),
        100,
    ),
    (
        "project_unit_nature",
        re.compile(
            r"(?:项目单位性质与建设管理职责|项目单位性质与职责|单位性质与建设管理职责|单位性质与职责|建设单位性质与(?:建设管理)?职责|项目单位性质|建设管理职责)\s*(?:[：:|｜]|\t)\s*([^\n|｜。；;]+(?:\n(?!(?:\s*\d+[.、．]|\s*[一二三四五六七八九十]+[、.．]|\s*(?:项目|建设|办学|用地|规划|总投资|地上|地下|人防|暖通|抗震|地基)[^\n]{0,14}[：:]))[^\n|｜。；;]+){0,2})"
        ),
        220,
    ),
    (
        "school_type",
        re.compile(
            r"(?:办学类型|学校类型|办学性质与类型|办学层次)\s*(?:[：:|｜]|\t)\s*([^\n|｜。；;]{2,80})"
        ),
        80,
    ),
]


def _normalize_matched_value(raw_num: str, raw_unit: str, target_unit: str) -> Optional[float]:
    val = parse_numeric(raw_num)
    if val is None:
        return None
    u = (raw_unit or "").strip()
    if target_unit == "m²":
        if u == "公顷":
            val *= 10000.0
        elif u in {"万平方米", "万m²", "万㎡"}:
            val *= 10000.0
    elif target_unit in {"万元", "万元/年"}:
        if u == "亿元":
            val *= 10000.0
    return val


def _extract_quote(text: str, start: int, end: int, radius: int = 45) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    snippet = text[lo:hi].replace("\n", " ").strip()
    return re.sub(r"\s+", " ", snippet)


def extract_slots_deterministic(
    parsed_pages: List[Dict[str, str]],
    existing_slots: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Deterministically extract engineering slot candidates with page + verbatim quote (pack-aware)."""
    allowed_keys: Optional[Set[str]] = None
    existing_meta: Dict[str, Dict[str, str]] = {}
    if existing_slots:
        keys = {str(s.get("slot_key") or "").strip() for s in existing_slots if isinstance(s, dict) and s.get("slot_key")}
        if keys:
            allowed_keys = keys
            for s in existing_slots:
                if isinstance(s, dict) and s.get("slot_key"):
                    existing_meta[str(s["slot_key"])] = {
                        "label": str(s.get("label") or s["slot_key"]),
                        "unit": str(s.get("unit") or ""),
                    }

    found: Dict[str, Dict[str, Any]] = {}
    for page_obj in parsed_pages:
        page_label = str(page_obj.get("page") or "P1")
        text = str(page_obj.get("text") or "")
        if not text:
            continue
        for slot_key, pattern, target_unit in _EXTRACTION_RULES:
            if slot_key in found:
                continue
            if allowed_keys is not None and slot_key not in allowed_keys:
                continue
            m = pattern.search(text)
            if not m:
                continue
            raw_num = m.group(1) or (m.group(2) if m.lastindex and m.lastindex >= 2 else "")
            raw_unit = m.group(2) if (m.group(1) and m.lastindex and m.lastindex >= 2) else target_unit
            if slot_key in {"class_count", "air_defense_parking", "hvac_load_kw"}:
                raw_unit = target_unit
            num_val = _normalize_matched_value(raw_num, raw_unit, target_unit)
            if num_val is None:
                continue
            # Sanity bounds to avoid obvious false positives
            if slot_key == "class_count" and not (3 <= num_val <= 200):
                continue
            if slot_key == "students_per_class" and not (20 <= num_val <= 60):
                continue
            if slot_key == "building_height" and not (3 <= num_val <= 250):
                continue
            if slot_key == "bed_count" and not (20 <= num_val <= 10000):
                continue
            if slot_key == "seismic_intensity" and not (6 <= num_val <= 9):
                continue
            if slot_key == "air_defense_parking" and not (1 <= num_val <= 10000):
                continue
            if slot_key == "hvac_load_kw" and not (1 <= num_val <= 100000):
                continue
            meta = existing_meta.get(slot_key) or SLOT_META_MAP.get(slot_key, {"label": slot_key, "unit": target_unit})
            found[slot_key] = {
                "slot_key": slot_key,
                "slot_label": meta["label"],
                "value": format_slot_value(num_val),
                "unit": meta["unit"] or target_unit,
                "page": page_label,
                "quote": _extract_quote(text, m.start(), m.end()),
                "extractor": "deterministic",
            }

        for slot_key, pattern, max_len in _TEXT_EXTRACTION_RULES:
            if slot_key in found:
                continue
            if allowed_keys is not None and slot_key not in allowed_keys:
                # Allow edu-school school_type extraction whenever class_count is in scope
                if not (slot_key == "school_type" and "class_count" in allowed_keys):
                    continue
            m = pattern.search(text)
            if not m:
                continue
            raw_txt = str(m.group(1) or "").strip()
            raw_txt = re.sub(r"\s*\n\s*", "", raw_txt)
            raw_txt = re.sub(r"^[：:|｜\s]+", "", raw_txt)
            raw_txt = re.sub(r"[。；;，,|｜\s]+$", "", raw_txt).strip()[:max_len]
            if len(raw_txt) < 2:
                continue
            meta = existing_meta.get(slot_key) or SLOT_META_MAP.get(slot_key, {"label": slot_key, "unit": ""})
            found[slot_key] = {
                "slot_key": slot_key,
                "slot_label": meta["label"],
                "value": raw_txt,
                "unit": "",
                "page": page_label,
                "quote": _extract_quote(text, m.start(), m.end()),
                "extractor": "deterministic",
            }
    return list(found.values())


EXTRACTION_KEY_ALIASES: Dict[str, str] = {
    "soil_bearing_capacity": "geotech_bearing",
    "construction_period": "duration_months",
    "construction_period_months": "duration_months",
    "construction_cost": "eng_cost",
    "air_defense_area": "civil_defense_area",
    "total_inv": "total_investment",
    "reserve_cost": "contingency_cost",
    "owner_unit": "project_unit_name",
    "construction_unit": "project_unit_name",
    "unit_name": "project_unit_name",
    "unit_nature": "project_unit_nature",
    "unit_responsibility": "project_unit_nature",
}


def merge_extractions(
    ai_candidates: Optional[List[Dict[str, Any]]],
    regex_candidates: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Combine AI extraction candidates with deterministic regex fallback (dedup by canonical slot_key)."""
    merged: Dict[str, Dict[str, Any]] = {}
    for item in regex_candidates or []:
        raw_sk = str(item.get("slot_key") or "").strip()
        sk = EXTRACTION_KEY_ALIASES.get(raw_sk, raw_sk)
        if sk and item.get("value") is not None:
            c = dict(item)
            c["slot_key"] = sk
            merged[sk] = c
    for item in ai_candidates or []:
        if not isinstance(item, dict):
            continue
        raw_sk = str(item.get("slot_key") or "").strip()
        sk = EXTRACTION_KEY_ALIASES.get(raw_sk, raw_sk)
        val = item.get("value", item.get("new_val"))
        if not sk or val is None or str(val).strip() == "":
            continue
        meta = SLOT_META_MAP.get(sk, {"label": item.get("slot_label") or sk, "unit": item.get("unit") or ""})
        merged[sk] = {
            "slot_key": sk,
            "slot_label": str(item.get("slot_label") or meta["label"]),
            "value": format_slot_value(val),
            "unit": str(item.get("unit") or meta["unit"]),
            "page": str(item.get("page") or "P1"),
            "quote": str(item.get("quote") or ""),
            "extractor": "ai",
        }
    return list(merged.values())


def build_intake_diffs(
    file_rec: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    existing_slots: List[Dict[str, Any]],
    source_text: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Compare extracted candidates against current project_slots to produce file_intake_diffs."""
    slots_map = {s["slot_key"]: s for s in existing_slots}
    effective_cands = list(candidates or [])
    if source_text is not None and str(source_text).strip():
        try:
            from . import extract_guard as _eg

            guarded, g_warns = _eg.guard_extracted_candidates(effective_cands, str(source_text))
            # 拦截 anti_alias_conflict；对 unverified_quote 在保留必要人工复核或过滤的同时确保不静默放行
            unverified_by_key = {
                str(w.get("slot_key") or ""): w
                for w in g_warns
                if w.get("code") == "unverified_quote"
            }
            if unverified_by_key:
                guarded_keys = {str(c.get("slot_key") or "") for c in guarded}
                for orig in effective_cands:
                    sk_o = str(orig.get("slot_key") or "")
                    if sk_o in unverified_by_key and sk_o not in guarded_keys:
                        c_copy = dict(orig)
                        orig_q = str(c_copy.get("quote") or c_copy.get("raw_quote") or "").strip()
                        c_copy["quote"] = f"【引文未核验-降权】{orig_q}" if orig_q else "【引文未核验-降权】原文未命中对应引文，请人工复核"
                        c_copy["quote_verified"] = False
                        guarded.append(c_copy)
            effective_cands = guarded
        except Exception:
            pass

    diffs: List[Dict[str, Any]] = []
    for cand in effective_cands:
        sk = cand["slot_key"]
        new_val = format_slot_value(cand.get("value"))
        if new_val is None:
            continue
        cur = slots_map.get(sk)
        old_val = cur["value"] if cur else None
        old_file = ""
        if cur and cur.get("source_file"):
            old_file = f"{cur['source_file']} {cur.get('source_page', '')}".strip()

        old_num = parse_numeric(old_val)
        new_num = parse_numeric(new_val)
        if old_val is None or (cur and cur.get("status") in {"missing", "waived"}):
            diff_kind = "FILL_BLANK"
            decision = "pending"
        elif old_num is not None and new_num is not None and abs(old_num - new_num) < 1e-4:
            diff_kind = "UNCHANGED"
            decision = "keep"
        elif str(old_val).strip() == str(new_val).strip():
            diff_kind = "UNCHANGED"
            decision = "keep"
        else:
            diff_kind = "CONFLICT"
            decision = "pending"

        diffs.append(
            {
                "id": make_id("diff"),
                "file_id": file_rec["id"],
                "slot_key": sk,
                "slot_label": cand.get("slot_label") or (cur["label"] if cur else sk),
                "old_val": None if old_val is None else str(old_val),
                "old_file": old_file,
                "new_val": str(new_val),
                "unit": cand.get("unit") or (cur["unit"] if cur else ""),
                "page": str(cand.get("page") or "P1"),
                "quote": str(cand.get("quote") or ""),
                "diff_kind": diff_kind,
                "decision": decision,
            }
        )
    return diffs


# ==================== REAL OOXML WORD COMMENT EXTRACTOR ====================

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_CHAPTER_HEADING_RE = re.compile(r"第\s*([0-9０-９一二三四五六七八九十]+)\s*章[^\n]{0,40}")
_SECTION_HEADING_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)*)\s+[^\n]{1,60}")


def _elem_text(elem: ET.Element) -> str:
    parts: List[str] = []
    for node in elem.iter():
        if node.tag == f"{_W}t" and node.text:
            parts.append(node.text)
        elif node.tag in {f"{_W}br", f"{_W}cr"}:
            parts.append("\n")
        elif node.tag == f"{_W}tab":
            parts.append(" ")
    return "".join(parts)


def _para_style_val(p_elem: ET.Element) -> str:
    ppr = p_elem.find(f"{_W}pPr")
    if ppr is None:
        return ""
    ps = ppr.find(f"{_W}pStyle")
    if ps is None:
        return ""
    return str(ps.attrib.get(f"{_W}val") or ps.attrib.get("val") or "")


def extract_docx_comments(file_bytes: bytes) -> List[Dict[str, Any]]:
    """Parse real OOXML word/comments.xml + word/document.xml via stdlib zipfile & hardened XML parser.

    Returns:
        List of dicts: [{comment_id, author, date, comment_text, anchor_text, chapter_hint, section_hint}]
    """
    if not file_bytes:
        raise ValueError("无法解析空 DOCX 批注文件（0 字节），请上传有效的 .docx 文档。")
    _validate_office_zip_safe(file_bytes, label="DOCX 批注文档")
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError(f"无法解析损坏或非标准 OOXML 格式的 DOCX 文档：{exc}") from exc

    with zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names and "[Content_Types].xml" not in names:
            raise ValueError("上传的压缩文件不是有效的 Word (.docx) 文档（缺少 word/document.xml）。")
        if "word/comments.xml" not in names:
            return []
        try:
            comments_root = _safe_parse_xml_bytes(zf.read("word/comments.xml"), label="word/comments.xml")
        except ValueError:
            raise
        except (ET.ParseError, KeyError, zipfile.BadZipFile) as exc:
            raise ValueError(f"无法解析损坏的 DOCX 批注 XML（word/comments.xml）：{exc}") from exc

        comments_meta: List[Dict[str, Any]] = []
        for c_elem in comments_root.findall(f".//{_W}comment"):
            cid = str(c_elem.attrib.get(f"{_W}id") or c_elem.attrib.get("id") or "").strip()
            if not cid:
                continue
            author = str(c_elem.attrib.get(f"{_W}author") or c_elem.attrib.get("author") or "评审专家").strip()
            date_str = str(c_elem.attrib.get(f"{_W}date") or c_elem.attrib.get("date") or "").strip()
            para_lines = []
            for cp in c_elem.findall(f"{_W}p"):
                t = _elem_text(cp).strip()
                if t:
                    para_lines.append(t)
            comment_text = "\n".join(para_lines).strip() or _elem_text(c_elem).strip()
            if not comment_text:
                continue
            comments_meta.append(
                {
                    "comment_id": cid,
                    "author": author,
                    "date": date_str,
                    "comment_text": comment_text,
                }
            )

        if not comments_meta:
            return []

        # Walk word/document.xml to map commentRangeStart..commentRangeEnd & commentReference -> anchor_text + headings
        range_chunks: Dict[str, List[str]] = {}
        para_fallback: Dict[str, str] = {}
        chapter_hints: Dict[str, str] = {}
        section_hints: Dict[str, str] = {}

        if "word/document.xml" in names:
            try:
                doc_root = _safe_parse_xml_bytes(zf.read("word/document.xml"), label="word/document.xml")
                body = doc_root.find(f"{_W}body")
                if body is not None:
                    active_ids: Set[str] = set()
                    current_chapter = ""
                    current_section = ""

                    for p_elem in body.iter(f"{_W}p"):
                        p_text = re.sub(r"\s+", " ", _elem_text(p_elem)).strip()
                        p_style = _para_style_val(p_elem).lower()

                        # Track latest chapter & section headings (ignore TOC/cover lines if possible)
                        if p_text:
                            if p_style in {"heading1", "heading 1", "1", "标题 1"} or _CHAPTER_HEADING_RE.match(p_text):
                                m_ch = _CHAPTER_HEADING_RE.search(p_text)
                                if m_ch:
                                    current_chapter = p_text[:80]
                                    current_section = ""
                            elif p_style in {"heading2", "heading 2", "heading3", "heading 3", "2", "3", "标题 2", "标题 3"} or _SECTION_HEADING_RE.match(p_text):
                                current_section = p_text[:100]

                        for node in p_elem.iter():
                            tag = node.tag
                            if tag == f"{_W}commentRangeStart":
                                cid = str(node.attrib.get(f"{_W}id") or node.attrib.get("id") or "").strip()
                                if cid:
                                    active_ids.add(cid)
                                    range_chunks.setdefault(cid, [])
                                    if p_text and cid not in para_fallback:
                                        para_fallback[cid] = p_text[:300]
                                    if current_chapter and cid not in chapter_hints:
                                        chapter_hints[cid] = current_chapter
                                    if current_section and cid not in section_hints:
                                        section_hints[cid] = current_section
                            elif tag == f"{_W}commentRangeEnd":
                                cid = str(node.attrib.get(f"{_W}id") or node.attrib.get("id") or "").strip()
                                if cid:
                                    active_ids.discard(cid)
                                    if p_text and cid not in para_fallback:
                                        para_fallback[cid] = p_text[:300]
                                    if current_chapter and cid not in chapter_hints:
                                        chapter_hints[cid] = current_chapter
                                    if current_section and cid not in section_hints:
                                        section_hints[cid] = current_section
                            elif tag == f"{_W}commentReference":
                                cid = str(node.attrib.get(f"{_W}id") or node.attrib.get("id") or "").strip()
                                if cid:
                                    if p_text and cid not in para_fallback:
                                        para_fallback[cid] = p_text[:300]
                                    if current_chapter and cid not in chapter_hints:
                                        chapter_hints[cid] = current_chapter
                                    if current_section and cid not in section_hints:
                                        section_hints[cid] = current_section
                            elif tag == f"{_W}t" and node.text and active_ids:
                                for aid in active_ids:
                                    range_chunks.setdefault(aid, []).append(node.text)
            except ET.ParseError:
                pass

        results: List[Dict[str, Any]] = []
        for meta in comments_meta:
            cid = meta["comment_id"]
            rtxt = re.sub(r"\s+", " ", "".join(range_chunks.get(cid, []))).strip()
            anchor = (rtxt or para_fallback.get(cid, ""))[:300]
            results.append(
                {
                    "comment_id": cid,
                    "author": meta["author"],
                    "date": meta["date"],
                    "comment_text": meta["comment_text"],
                    "anchor_text": anchor,
                    "chapter_hint": chapter_hints.get(cid, ""),
                    "section_hint": section_hints.get(cid, ""),
                }
            )
        return results
