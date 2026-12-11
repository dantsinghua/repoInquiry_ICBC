"""Recover original Office table cells after the entire document has passed the stamp gate."""

import posixpath
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from zipfile import ZipFile

from .repo_intake_layout import product
from .repo_intake_office import convert


def _records(rows, page):
    armed = False
    out = []
    for cells in rows:
        if len(cells) < 13:
            continue
        name_header = re.sub(r'\s+', '', cells[1])
        scale_header = re.sub(r'\s+', '', cells[2])
        if ('产品全称' in name_header or '产品名称' in name_header) and '规模' in scale_header:
            armed = '管理' in ''.join(cells[3:5]) and '顾问' in cells[5] and '委托人' in ''.join(cells[6:11])
            continue
        if not armed or not cells[1].strip() or not any(c.strip() for c in cells[2:13]):
            continue
        if cells[0] and not re.fullmatch(r'\d+[.、]?', cells[0].strip()):
            continue
        out.append(product(cells[:13], page))
    return out


def _texts(node, tag):
    return ''.join(n.text or '' for n in node.iterfind('.//{*}' + tag))


def _xlsx(path):
    with ZipFile(path) as z:
        ss = []
        if 'xl/sharedStrings.xml' in z.namelist():
            ss = [_texts(si, 't') for si in ET.fromstring(z.read('xl/sharedStrings.xml'))]
        workbook = ET.fromstring(z.read('xl/workbook.xml'))
        rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
        fmt, styles = {}, []
        if 'xl/styles.xml' in z.namelist():
            style = ET.fromstring(z.read('xl/styles.xml'))
            fmt = {n.get('numFmtId'): n.get('formatCode', '') for n in style.findall('{*}numFmts/{*}numFmt')}
            styles = [fmt.get(x.get('numFmtId'), '') for x in style.findall('{*}cellXfs/{*}xf')]
        out = []
        for page, sheet in enumerate(workbook.findall('{*}sheets/{*}sheet'), 1):
            rid = next((v for k, v in sheet.attrib.items() if k.endswith('}id')), None)
            target = rels[rid]
            member = (
                target.lstrip('/')
                if target.startswith('/')
                else posixpath.normpath(posixpath.join('xl', target))
            )
            root = ET.fromstring(z.read(member))
            rows = []
            for row in root.findall('{*}sheetData/{*}row'):
                cells = [''] * 13
                for cell in row.findall('{*}c'):
                    cm = re.fullmatch(r'([A-M])[1-9][0-9]*', cell.get('r', ''))
                    if not cm:
                        continue
                    value = cell.findtext('{*}v', '')
                    kind = cell.get('t', 'n')
                    if kind == 's':
                        value = ss[int(value)]
                    elif kind == 'inlineStr':
                        value = _texts(cell, 't')
                    elif kind == 'n' and value:
                        style = int(cell.get('s', '0'))
                        value = _numeric(value, styles[style] if 0 <= style < len(styles) else '')
                    cells[ord(cm[1]) - 65] = value
                rows.append(cells)
            out.extend(_records(rows, page))
        return out


def _numeric(raw, fmt):
    # Preserve explicit zero masks and decimal places (phones can be formatted numbers).
    section = fmt.split(';')[0].replace('\\', '').replace('"', '')
    try:
        value = Decimal(raw)
        if not value.is_finite() or len(raw) > 128 or abs(value.adjusted()) > 100:
            raise ValueError('Excel 数值超过范围')
        if re.fullmatch(r'0+(?:-0+)+|0{2,}', section) and value == value.to_integral_value():
            digits = iter(str(int(value)).zfill(section.count('0')))
            if len(str(int(value))) <= section.count('0'):
                return ''.join(next(digits) if ch == '0' else ch for ch in section)
        if re.fullmatch(r'0\.0+', section):
            return format(value, '.' + str(len(section) - 2) + 'f')
        return raw.removesuffix('.0')
    except InvalidOperation:
        return raw


def _docx(path, pages_text):
    with ZipFile(path) as z:
        root = ET.fromstring(z.read('word/document.xml'))
    result = []
    for table in root.iterfind('.//{*}tbl'):
        rows = []
        for tr in table.findall('{*}tr'):
            cells = []
            for tc in tr.findall('{*}tc'):
                span = tc.find('{*}tcPr/{*}gridSpan')
                width = int(next(iter(span.attrib.values()))) if span is not None else 1
                if not 1 <= width <= 256:
                    raise ValueError('Word 表格跨度超限')
                cells.append('\n'.join(_texts(p, 't') for p in tc.findall('{*}p')))
                cells.extend([''] * (width - 1))
            rows.append(cells)
        for r in _records(rows, None):
            name = re.sub(r'\s+', '', r['product_name'])
            hits = [page for page, body in pages_text.items() if name in body]
            if len(hits) == 1:
                r['source_page'] = hits[0]
            elif len(pages_text) == 1:
                r['source_page'] = 1
            result.append(r)
    return result


def native_products(source, work, pages_text):
    if source.suffix in ('.doc', '.xls'):
        source = convert(source, work, 'docx' if source.suffix == '.doc' else 'xlsx')
    return _xlsx(source) if source.suffix == '.xlsx' else _docx(source, pages_text)
