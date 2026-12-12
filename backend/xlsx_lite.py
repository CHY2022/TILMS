# -*- coding: utf-8 -*-
"""纯标准库实现的 xlsx 读写。

不依赖 openpyxl / pandas，保证系统在任意 Python 环境下都能导入导出 Excel。
导出使用 inlineStr 内联字符串，导入兼容 sharedStrings、inlineStr 与日期序列号。
"""
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Excel 内置的日期/时间格式编号
_BUILTIN_DATE_FMT = {14, 15, 16, 17, 18, 19, 20, 21, 22, 27, 30, 36, 45, 46, 47, 50, 57}


# ==========================================================================
# 工具
# ==========================================================================
def col_letter(idx):
    """1 -> A, 27 -> AA"""
    s = ""
    while idx > 0:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letters):
    """A -> 1, AA -> 27"""
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n


def _serial_to_datestr(n):
    try:
        v = float(n)
    except (TypeError, ValueError):
        return None
    if v < 1 or v > 2958465:
        return None
    base = datetime(1899, 12, 30)
    try:
        d = base + timedelta(days=v)
    except OverflowError:
        return None
    if d.hour or d.minute or d.second:
        return d.strftime("%Y-%m-%d %H:%M:%S")
    return d.strftime("%Y-%m-%d")


def _is_date_format(fmt_id, code):
    if fmt_id in _BUILTIN_DATE_FMT:
        return True
    if not code:
        return False
    c = re.sub(r'\[[^\]]*\]', '', code)          # 去掉 [红色] 之类
    c = re.sub(r'"[^"]*"', '', c)                # 去掉带引号的字面量
    return bool(re.search(r'[yYdD]|年|月|日', c)) and not re.search(r'[#0E]', c)


# ==========================================================================
# 导出
# ==========================================================================
_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

_WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="2"><font><sz val="11"/><name val="\u5b8b\u4f53"/></font><font><b/><sz val="11"/><name val="\u5b8b\u4f53"/></font></fonts>
<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
</cellXfs>
</styleSheet>"""


def _cell_xml(row_idx, col_idx, value, bold=False):
    ref = col_letter(col_idx) + str(row_idx)
    style = ' s="1"' if bold else ''
    if value is None:
        value = ""
    if isinstance(value, bool):
        value = "是" if value else "否"
    if isinstance(value, (int, float)):
        return '<c r="%s"%s><v>%s</v></c>' % (ref, style, value)
    text = escape(str(value))
    if text == "":
        return '<c r="%s"%s/>' % (ref, style)
    return ('<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
            % (ref, style, text))


def xlsx_bytes(sheet_name, headers, rows, col_widths=None):
    """生成 xlsx 二进制内容。

    headers: 表头（一维列表）
    rows:    数据行（二维列表，元素为 str/int/float/None）
    """
    sheet_name = (sheet_name or "Sheet1")[:31]
    parts = []
    parts.append('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>')
    parts.append('<worksheet xmlns="%s">' % NS)
    if col_widths:
        parts.append("<cols>")
        for i, w in enumerate(col_widths, start=1):
            parts.append('<col min="%d" max="%d" width="%d" customWidth="1"/>'
                         % (i, i, max(8, min(60, int(w / 9) + 4))))
        parts.append("</cols>")
    parts.append("<sheetData>")
    r = 1
    parts.append('<row r="%d">' % r)
    for i, h in enumerate(headers, start=1):
        parts.append(_cell_xml(r, i, h, bold=True))
    parts.append("</row>")
    for row in rows:
        r += 1
        parts.append('<row r="%d">' % r)
        for i, v in enumerate(row, start=1):
            parts.append(_cell_xml(r, i, v))
        parts.append("</row>")
    parts.append("</sheetData></worksheet>")
    sheet_xml = "".join(parts)

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="%s" xmlns:r="%s"><sheets>'
        '<sheet name="%s" sheetId="1" r:id="rId1"/></sheets></workbook>'
        % (NS, RELNS, escape(sheet_name)))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CONTENT_TYPES)
        z.writestr("_rels/.rels", _ROOT_RELS)
        z.writestr("xl/workbook.xml", workbook_xml)
        z.writestr("xl/_rels/workbook.xml.rels", _WORKBOOK_RELS)
        z.writestr("xl/styles.xml", _STYLES)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


# ==========================================================================
# 导入
# ==========================================================================
def _read_shared_strings(z, names):
    shared = []
    if "xl/sharedStrings.xml" in names:
        try:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        except ET.ParseError:
            return shared
        for si in root.findall("{%s}si" % NS):
            texts = [t.text or "" for t in si.iter("{%s}t" % NS)]
            shared.append("".join(texts))
    return shared


def _read_date_styles(z, names):
    date_xf = set()
    if "xl/styles.xml" not in names:
        return date_xf
    try:
        root = ET.fromstring(z.read("xl/styles.xml"))
    except ET.ParseError:
        return date_xf
    custom = {}
    for nf in root.findall("{%s}numFmts/{%s}numFmt" % (NS, NS)):
        try:
            custom[int(nf.get("numFmtId"))] = nf.get("formatCode", "")
        except (TypeError, ValueError):
            pass
    cellxfs = root.find("{%s}cellXfs" % NS)
    if cellxfs is not None:
        for i, xf in enumerate(cellxfs.findall("{%s}xf" % NS)):
            try:
                fid = int(xf.get("numFmtId", "0"))
            except ValueError:
                fid = 0
            if _is_date_format(fid, custom.get(fid)):
                date_xf.add(i)
    return date_xf


def _sheet_path(z, names, sheet_index):
    """返回目标 worksheet 在压缩包内的路径。"""
    if "xl/workbook.xml" in names:
        try:
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            sheets = wb.findall("{%s}sheets/{%s}sheet" % (NS, NS))
            if sheets:
                sheet_index = max(0, min(sheet_index, len(sheets) - 1))
                rid = sheets[sheet_index].get("{%s}id" % RELNS)
                if rid and "xl/_rels/workbook.xml.rels" in names:
                    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                    for rel in rels:
                        if rel.get("Id") == rid:
                            target = rel.get("Target", "")
                            target = target.lstrip("/")
                            if target.startswith("xl/"):
                                return target
                            return "xl/" + target
        except ET.ParseError:
            pass
    return "xl/worksheets/sheet1.xml"


def read_xlsx_bytes(data, sheet_index=0):
    """解析 xlsx 二进制，返回二维列表（首行为表头）。"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        shared = _read_shared_strings(z, names)
        date_styles = _read_date_styles(z, names)
        path = _sheet_path(z, names, sheet_index)
        if path not in names:
            raise ValueError("未找到工作表数据")
        root = ET.fromstring(z.read(path))

    result = []
    for row in root.findall("{%s}sheetData/{%s}row" % (NS, NS)):
        cells = {}
        for c in row.findall("{%s}c" % NS):
            ref = c.get("r", "")
            m = re.match(r"([A-Za-z]+)", ref)
            ci = col_index(m.group(1)) if m else (len(cells) + 1)
            ctype = c.get("t")
            style = c.get("s")
            value = ""
            if ctype == "s":                                  # 共享字符串
                v = c.find("{%s}v" % NS)
                if v is not None and v.text is not None:
                    try:
                        value = shared[int(v.text)]
                    except (ValueError, IndexError):
                        value = ""
            elif ctype == "inlineStr":                        # 内联字符串
                value = "".join(t.text or "" for t in c.iter("{%s}t" % NS))
            elif ctype == "str":                              # 公式字符串结果
                v = c.find("{%s}v" % NS)
                value = v.text if v is not None and v.text else ""
            elif ctype == "b":
                v = c.find("{%s}v" % NS)
                value = "是" if (v is not None and v.text == "1") else "否"
            else:                                             # 数字（可能为日期）
                v = c.find("{%s}v" % NS)
                raw = v.text if v is not None else ""
                if raw == "" or raw is None:
                    value = ""
                else:
                    is_date = False
                    if style is not None:
                        try:
                            is_date = int(style) in date_styles
                        except ValueError:
                            is_date = False
                    if is_date:
                        value = _serial_to_datestr(raw) or raw
                    else:
                        try:
                            f = float(raw)
                            value = int(f) if f == int(f) and abs(f) < 1e15 else f
                        except ValueError:
                            value = raw
            cells[ci] = value
        if not cells:
            result.append([])
            continue
        width = max(cells.keys())
        result.append([cells.get(i, "") for i in range(1, width + 1)])

    # 去掉尾部完全为空的行
    while result and all(str(x).strip() == "" for x in result[-1]):
        result.pop()
    return result
