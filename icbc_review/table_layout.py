"""Ruled-table localization confirmed by column headers, not sample values."""
from itertools import product
import math
import re
import unicodedata

from PIL import Image, ImageFilter

from .ocr import LEGACY_FIELDS, SPV_FIELDS, _box, _centers, _join

ALIASES = {
    'row_number': ('编号',),
    'product_name': ('产品全称', '产品名称'),
    'spv_code': ('SPV编码', '人行编码'),
    'scale_yi': ('产品规模', '最新规模'),
    'active_management': ('是否主动管理',),
    # 表头“请填写实际管理人”常折行，末字“人”单独落在格线边缘，截图上 OCR 易漏读；
    # 本列其余表头均不含“实际管理”，按前缀确认即可。
    'actual_manager': ('实际管理人', '实际管理'),
    'investment_advisor': ('投资顾问',),
    'holders_text': ('委托人',),
    'contact_name': ('联系人',),
    'contact_phone': ('联系电话',),
}


def _text(value):
    return re.sub(r'\W', '', unicodedata.normalize('NFKC', value)).upper()


def _header_matches(tokens, columns, fields, top, bottom):
    hits = []
    for index, field in enumerate(fields):
        cell = [(x0, (y0+y1)/2, text, y1-y0) for text, x0, y0, x1, y1 in tokens
                if top <= (y0+y1)/2 < bottom
                and columns[index] <= (x0+x1)/2 < columns[index+1]]
        joined = _text(_join(cell))
        if not any(alias in joined for alias in ALIASES[field]):
            return False
        hits.append(field)
    return len(hits) == len(fields)


def _verticals(binary, top, bottom):
    if bottom-top <= 4:
        return []
    # BOX averages along the line only; its width stays unchanged so a one-pixel
    # vertical rule cannot disappear due to horizontal interpolation.
    projection = binary.crop((0, top+2, binary.width, bottom-2)).resize(
        (binary.width, 1), Image.Resampling.BOX).tobytes()
    return _centers([x for x, value in enumerate(projection) if value <= 255*.14])


def _edge_reached(binary, y, left):
    x = 0 if left else max(0, binary.width-3)
    box = binary.crop((x, max(0, y-1), min(binary.width, x+3), min(binary.height, y+2)))
    return min(box.tobytes()) == 0


def _row_ruled(binary, columns, top, bottom, inferred):
    if bottom-top <= 4:
        return False
    for index, x in enumerate(columns):
        if (index == 0 and 'left' in inferred) or (index == len(columns)-1 and 'right' in inferred):
            continue
        left, right = max(0, x-1), min(binary.width, x+2)
        values = binary.crop((left, top+2, right, bottom-2)).resize(
            (right-left, 1), Image.Resampling.BOX).tobytes()
        if not values or min(values) > 255*.25:
            return False
    return True


def locate_table(image, lines):
    """Return a fully header-confirmed grid or None; never fill missing values.

    Outer boundaries may be the image edges only when horizontal rules reach
    those edges and every column header still maps in order. Interior columns
    are not invented. Extra trustee subdivisions remain one logical field.
    """
    gray = image.convert('L')
    scale = min(1, 3200/max(gray.size))
    binary = gray.point(lambda value: 0 if value < 160 else 255)
    if scale < 1:
        kernel = max(3, int(math.ceil(1/scale)) | 1)
        binary = binary.filter(ImageFilter.MinFilter(kernel)).resize(
            (round(gray.width*scale), round(gray.height*scale)), Image.Resampling.NEAREST)
    width, height = binary.size
    tokens = []
    for line in lines:
        try:
            box = _box(line)
        except (ValueError, TypeError, KeyError):
            continue
        if not isinstance(line.get('text'), str):
            continue
        tokens.append((line['text'], *(value*scale for value in box)))
    if not tokens:
        return None
    raw = binary.tobytes()
    minimum = max(30, round(width*.45))
    needle = bytes(minimum)
    ruled = []
    for y in range(height):
        scan = raw[y*width:(y+1)*width]
        if scan.find(needle) >= 0:
            ruled.append(y)
    horizontal = _centers(ruled)
    if len(horizontal) < 3 or len(horizontal) > 512:
        return None
    spans = {}
    for y in horizontal:
        scan = raw[y*width:(y+1)*width]
        black = [x for x, value in enumerate(scan) if value == 0]
        spans[y] = (black[0], black[-1]) if black else (0, 0)
    longest = max(right-left for left, right in spans.values())
    horizontal = [y for y in horizontal if spans[y][1]-spans[y][0] >= longest*.85]
    candidates = []
    for row_index in range(1, len(horizontal)-1):
        header_top, top, next_row = horizontal[row_index-1:row_index+2]
        gap = next_row-top
        if not height*.008 < gap < height*.35:
            continue
        xs = _verticals(binary, top, next_row)
        if len(xs) < 8 or len(xs) > 32:
            continue
        left_possible = (xs[0] > 2 and xs[0] < width*.12
                         and _edge_reached(binary, top, True) and _edge_reached(binary, next_row, True))
        right_possible = (xs[-1] < width-3 and xs[-1] > width*.75
                          and _edge_reached(binary, top, False) and _edge_reached(binary, next_row, False))
        for add_left, add_right in product((False, True) if left_possible else (False,),
                                           (False, True) if right_possible else (False,)):
            physical = ([0] if add_left else []) + xs + ([width-1] if add_right else [])
            inferred = (['left'] if add_left else []) + (['right'] if add_right else [])
            for fields in (SPV_FIELDS, LEGACY_FIELDS):
                if len(physical) < len(fields)+1:
                    continue
                prefix = len(fields)-2
                columns = physical[:prefix] + physical[-3:]
                if len(columns) != len(fields)+1 or any(a >= b for a,b in zip(columns, columns[1:])):
                    continue
                if not _header_matches(tokens, columns, fields, header_top, top):
                    continue
                rows = [top]
                for bottom in horizontal[row_index+1:]:
                    if not _row_ruled(binary, columns, rows[-1], bottom, inferred):
                        break
                    rows.append(bottom)
                if len(rows) < 2:
                    continue
                # A cut glyph near an inferred edge is not evidence of a complete
                # field. Likewise two ordinals in one band indicate a lost row rule.
                valid = True
                for y0,y1 in zip(rows, rows[1:]):
                    band = [(text,x0,a,x1,b) for text,x0,a,x1,b in tokens if y0 < (a+b)/2 < y1]
                    if any(('left' in inferred and x0 <= 2*scale) or
                           ('right' in inferred and x1 >= width-1-2*scale)
                           for _,x0,_,x1,_ in band):
                        valid = False
                    ordinals = [text for text,x0,_,x1,_ in band
                                if columns[0] <= (x0+x1)/2 < columns[1] and re.fullmatch(r'\d+', text.strip())]
                    if len(ordinals) > 1:
                        valid = False
                if not valid:
                    continue
                candidates.append({'automatic': True, 'fields': tuple(fields),
                    'columns': [x/scale for x in columns], 'rows': [y/scale for y in rows],
                    'physical_columns': [x/scale for x in physical],
                    'method': 'ruled_columns_with_semantic_headers', 'inferred_edges': inferred,
                    'detection_scale': scale, 'header_band': [header_top/scale, top/scale]})
    if not candidates:
        return None
    # Multiple distinct tables/interpretations require review instead of choosing
    # by a guessed number of products. Equivalent nested spans keep the fullest.
    families = {(tuple(c['fields']), tuple(c['columns']), c['header_band'][1]) for c in candidates}
    if len(families) != 1:
        return None
    return max(candidates, key=lambda candidate: len(candidate['rows']))
