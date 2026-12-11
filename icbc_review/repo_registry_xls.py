"""Read the hand-maintained BIFF8 baseline and project approved rows into its layout."""
from decimal import Decimal
import io
import math
import re
import struct

import xlrd
from xlrd.compdoc import CompDoc
from xlutils.filter import XLRDReader, XLWTWriter, process


FIELDS = ('row_number', 'product_name', 'scale_yi', 'active_management', 'actual_manager',
          'advisor', 'holders', 'contact_name', 'contact_phone', 'source_page')


def _text(value):
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _book(data):
    return xlrd.open_workbook(file_contents=data, formatting_info=True)


def _ledger_tab(book):
    candidates = []
    for index, sheet in enumerate(book.sheets()):
        if (sheet.nrows >= 2 and sheet.ncols >= 15 and
                '产品全称' in str(sheet.cell_value(0, 1)) and
                str(sheet.cell_value(0, 13)).strip() == '尽调时间' and
                str(sheet.cell_value(0, 14)).strip() == '经办'):
            candidates.append(index)
    if len(candidates) != 1 or book.biff_version != 80:
        raise ValueError('请选择包含唯一双层表头及 A–O 列的原始 XLS 清单')
    return candidates[0]


def initial_rows(data):
    book = _book(data)
    sheet = book.sheet_by_index(_ledger_tab(book))
    rows = []
    for index in range(2, sheet.nrows):
        cells = [_text(v) for v in sheet.row_values(index, 0, 15)]
        if cells[1].strip():
            vals = dict(zip(FIELDS[:6], cells[:6]))
            vals.update(holders=cells[6:11], contact_name=cells[11], contact_phone=cells[12])
            rows.append((index + 1, vals))
    return rows, sheet.nrows


def initial_review_metadata(data):
    """Read N/O from the immutable baseline when explaining an unclaimed row."""
    book = _book(data)
    sheet = book.sheet_by_index(_ledger_tab(book))
    result = {}
    for index in range(2, sheet.nrows):
        if not _text(sheet.cell_value(index, 1)).strip():
            continue
        when = sheet.cell(index, 13)
        stamp = (xlrd.xldate_as_datetime(when.value, book.datemode).isoformat(sep=' ')
                 if when.ctype == xlrd.XL_CELL_DATE else _text(when.value))
        result[index+1] = (stamp, _text(sheet.cell_value(index, 14)))
    return result


def _format_table(template):
    # Retain BIFF8 FONT, FORMAT, XF, STYLE, theme and extension records verbatim.
    # xlwt ordinarily builds a new XF table and normalizes several border flags.
    stream = CompDoc(template).get_named_stream('Workbook')
    if not stream:
        raise ValueError('原清单缺少BIFF8 Workbook流')
    position = 0
    table = []
    while position + 4 <= len(stream):
        code, size = struct.unpack_from('<HH', stream, position)
        end = position + 4 + size
        if end > len(stream):
            raise ValueError('模板工作簿记录不完整')
        if code == 0x000A:  # EOF of the workbook globals
            return b''.join(table)
        if code in (0x0031, 0x041E, 0x00E0, 0x0293, 0x087C, 0x087D, 0x0892, 0x0896):
            table.append(stream[position:end])
        position = end
    raise ValueError('模板工作簿没有完整的全局格式表')


class _LedgerWriter(XLWTWriter):
    """Keep original cell XF indices while xlwt writes fresh, valid BIFF8 strings and row blocks."""
    def __init__(self, template):
        super().__init__()
        self.formats = _format_table(template)

    def workbook(self, rdbook, name):
        super().workbook(rdbook, name)
        styles = {id(style): index for index, style in enumerate(self.style_list)}
        # These two serialization hooks are scoped to this output workbook (xlwt 1.3.0).
        self.wtbook.add_style = lambda style: styles[id(style)]
        self.wtbook._Workbook__all_fonts_num_formats_xf_styles_rec = lambda: self.formats
        for index, rgb in enumerate(rdbook.palette_record, 8):
            self.wtbook.set_colour_RGB(index, *rgb)

    def sheet(self, rdsheet, wtsheet_name):
        super().sheet(rdsheet, wtsheet_name)
        # A merged cell's individual blanks can have distinct borders and alignment.
        self.merged_cell_top_left_map.clear()
        self.merged_cell_already_set.clear()
        self.wtsheet.get_merged_ranges().extend(
            (r1, r2 - 1, c1, c2 - 1) for r1, r2, c1, c2 in rdsheet.merged_cells)
        widths = b''.join(struct.pack('<HHH', code, 2, value)
                          for code, value in ((0x0055, rdsheet.defcolwidth), (0x0099, rdsheet.standardwidth))
                          if value is not None)
        write_cols = self.wtsheet._Worksheet__colinfo_rec
        self.wtsheet._Worksheet__colinfo_rec = lambda: widths + write_cols()


def _excel_value(value):
    # General-format cells that display exactly the original scalar may stay numeric.
    # Keep leading zeroes, precision beyond Excel's 15 digits and explicit trailing decimals.
    text = str(value)
    if re.fullmatch(r'-?(?:0|[1-9]\d*)(?:\.\d+)?', text) and len(text.replace('.', '').lstrip('-')) <= 15:
        number = float(text)
        if math.isfinite(number) and Decimal(str(number)) == Decimal(text) and _text(number) == text:
            return number
    return text


def _cells(values, reviewed_at, operator):
    return [_excel_value(values['row_number']), values['product_name'], _excel_value(values['scale_yi']),
            values['active_management'], values['actual_manager'], values['advisor'], *values['holders'],
            values['contact_name'], values['contact_phone'], reviewed_at[:19].replace('T', ' '), operator]


def export_rows(template, updates):
    if not updates:
        return template
    book = _book(template)
    index = _ledger_tab(book)
    sheet = book.sheet_by_index(index)
    writer = _LedgerWriter(template)
    process(XLRDReader(book, 'ledger.xls'), writer)
    workbook = writer.output[0][1]
    target = workbook.get_sheet(index)
    for number, values, reviewed_at, operator in updates:
        row = number - 1
        style_row = row if row < sheet.nrows else max(2, sheet.nrows - 1)
        style_row = min(style_row, sheet.nrows - 1)
        if row >= sheet.nrows and style_row in sheet.rowinfo_map:
            original = sheet.rowinfo_map[style_row]
            new = target.row(row)
            new.height = original.height
            new.height_mismatch = original.height_mismatch
            new.has_default_height = original.has_default_height
        for col, value in enumerate(_cells(values, reviewed_at, operator)):
            style = writer.style_list[sheet.cell_xf_index(style_row, col)]
            target.write(row, col, value, style)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def verify_export(template, updates, blob):
    """Independently reopen the generated file before publishing any approvals."""
    if not isinstance(blob, bytes) or not blob.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):
        raise ValueError('输出不是二进制XLS工作簿')
    original, written = _book(template), _book(blob)
    target = _ledger_tab(original)
    if (written.biff_version != 80 or original.sheet_names() != written.sheet_names()
            or _format_table(template) != _format_table(blob)):
        raise ValueError('清单工作表或原格式表不一致')
    changes = {n-1: _cells(values, at, operator) for n, values, at, operator in updates}
    for index, (source, sheet) in enumerate(zip(original.sheets(), written.sheets())):
        expected_rows = max(source.nrows, max(changes, default=-1) + 1) if index == target else source.nrows
        if ((sheet.nrows, sheet.ncols) != (expected_rows, source.ncols)
                or set(source.merged_cells) != set(sheet.merged_cells)
                or (source.defcolwidth, source.standardwidth) != (sheet.defcolwidth, sheet.standardwidth)
                or {k:v.width for k,v in source.colinfo_map.items()} != {k:v.width for k,v in sheet.colinfo_map.items()}):
            raise ValueError('清单行列数量、合并区域或列宽不一致')
        for r in range(expected_rows):
            style_row = min(r, source.nrows - 1)
            source_height = source.rowinfo_map.get(style_row)
            height = sheet.rowinfo_map.get(r)
            if source_height and (not height or height.height != source_height.height):
                raise ValueError(f'清单第{r+1}行高度不符')
            edited = changes.get(r) if index == target else None
            for c in range(sheet.ncols):
                expected = (edited[c] if edited is not None and c < 15 else
                            source.cell_value(r,c) if r < source.nrows else '')
                if sheet.cell_value(r,c) != expected or (r < source.nrows or c < 15) and (
                        sheet.cell_xf_index(r,c) != source.cell_xf_index(style_row,c)):
                    raise ValueError(f'清单第{r+1}行第{c+1}列回读值或样式不符')
