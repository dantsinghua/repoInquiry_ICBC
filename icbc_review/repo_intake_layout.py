"""Locate stamp shapes and recover the original A–M cells from page coordinates."""

import math
import re
from collections import deque

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .ocr import _box, _join
from .table_layout import locate_table


def _components(ink):
    blocks = {}
    for x, y in ink:
        blocks.setdefault((x // 5, y // 5), []).append((x, y))
    while blocks:
        start, points = blocks.popitem()
        queue = deque([start])
        while queue:
            x, y = queue.popleft()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbor = (x + dx, y + dy)
                    found = blocks.pop(neighbor, None)
                    if found is not None:
                        points.extend(found)
                        queue.append(neighbor)
        yield points


def _rings(mask):
    ink = ((i % mask.width, i // mask.width) for i, value in enumerate(mask.tobytes()) if value)
    for points in _components(ink):
        if len(points) < 70:
            continue
        left = min(x for x, _ in points)
        top = min(y for _, y in points)
        right = max(x for x, _ in points) + 1
        bottom = max(y for _, y in points) + 1
        width, height = right - left, bottom - top
        if width < 24 or height < 24 or not 0.45 <= width / height <= 2.7:
            continue
        # A ring must have ink around most angles, not just a red dot, a
        # rectangular text box, or a bank name printed in red.
        angles, rim = set(), 0
        for x, y in points:
            nx = (2 * (x - left) + 1) / width - 1
            ny = (2 * (y - top) + 1) / height - 1
            radius = nx * nx + ny * ny
            if 0.72 <= radius <= 1.16:
                rim += 1
                angles.add(int((math.atan2(ny, nx) + math.pi) * 32 / (2 * math.pi)) % 32)
        if len(angles) >= 28 and rim >= 0.45 * len(points):
            yield left, top, right, bottom


def _without_rules(ink):
    """Remove long horizontal/vertical runs without erasing text-sized strokes."""
    length = max(35, round(max(ink.size) * 0.055))
    rule = re.compile(b'\xff{' + str(length).encode() + b',}')

    def horizontal(mask):
        width = mask.width
        data = mask.tobytes()
        rows = (data[start : start + width] for start in range(0, len(data), width))
        cleaned = b''.join(rule.sub(lambda m: bytes(len(m[0])), row) for row in rows)
        return Image.frombytes('L', mask.size, cleaned)

    transpose = Image.Transpose.TRANSPOSE
    return ImageChops.darker(horizontal(ink), horizontal(ink.transpose(transpose)).transpose(transpose))


def _has_imprint(ink, box):
    """Look inside the rim for separated ink strokes; a blank oval has none."""
    crop = ink.crop(box)
    w, h = crop.size
    core = Image.new('L', crop.size)
    ImageDraw.Draw(core).ellipse((w * 0.14, h * 0.14, w * 0.86, h * 0.86), fill=255)
    interior = ImageChops.darker(crop, core)
    bounds = interior.getbbox()
    if not bounds or bounds[2] - bounds[0] < max(5, w * 0.12) or bounds[3] - bounds[1] < max(3, h * 0.035):
        return False
    data = interior.tobytes()
    return sum(len(re.findall(b'\xff+', data[i : i + w])) >= 2 for i in range(0, len(data), w)) >= max(
        2, round(h * 0.025)
    )


FRINGE_WORK_SIZE = 2100


def _without_color_fringes(rgb):
    """Drop 1-px chroma fringes from sub-pixel (ClearType) text in screenshots.

    Screen captures render black glyphs with red/blue edge pixels; after
    downsampling they read as "colored" ink, merge with a seal ring that
    overlaps the signing text and break the ring test. Converting the same
    picture to PDF hides the problem because JPEG chroma subsampling removes
    those fringes. A 3x3 median on the chroma channels does the same: real
    seal strokes (>=2 px at this working size) keep their colour, isolated
    fringe pixels lose it. Luminance is untouched.
    """
    y, cb, cr = rgb.convert('YCbCr').split()
    cb = cb.filter(ImageFilter.MedianFilter(3))
    cr = cr.filter(ImageFilter.MedianFilter(3))
    return Image.merge('YCbCr', (y, cb, cr)).convert('RGB')


def stamp_boxes(image):
    small = image.convert('RGB')
    small.thumbnail((FRINGE_WORK_SIZE, FRINGE_WORK_SIZE))
    small = _without_color_fringes(small)
    small.thumbnail((1050, 1050))
    r, g, b = small.split()
    high = ImageChops.lighter(ImageChops.lighter(r, g), b)
    low = ImageChops.darker(ImageChops.darker(r, g), b)
    colored = ImageChops.darker(
        ImageChops.subtract(high, low).point(lambda v: 255 if v > 40 else 0),
        high.point(lambda v: 255 if v > 90 else 0),
    )
    dark = ImageChops.subtract(high.point(lambda v: 255 if v < 190 else 0), colored)
    evidence = _without_rules(ImageChops.lighter(colored, dark))
    # Keep intact contours too: a large standalone stamp may have a long tangent.
    # The second monochrome pass separates a seal physically touching table rules.
    masks = [colored, dark]
    separated = ImageChops.darker(dark, evidence)
    if ImageChops.difference(dark, separated).getbbox():
        masks.append(separated)
    boxes = []
    for mask in masks:
        for box in _rings(mask):
            if not _has_imprint(evidence, box):
                continue
            if not any(
                max(abs(a - b) for a, b in zip(box, old)) <= max(3, (box[2] - box[0]) * 0.08) for old in boxes
            ):
                boxes.append(box)
    sx, sy = image.width / small.width, image.height / small.height
    return [
        [
            int(x * sx),
            int(y * sy),
            min(image.width, math.ceil(right * sx)),
            min(image.height, math.ceil(bottom * sy)),
        ]
        for x, y, right, bottom in boxes
    ]


FIELDS = (
    'row_number',
    'product_name',
    'scale_yi',
    'active_management',
    'actual_manager',
    'advisor',
    'holder1',
    'holder2',
    'holder3',
    'holder4',
    'holder5',
    'contact_name',
    'contact_phone',
)


def table_grid(image, lines):
    grid = locate_table(image, lines)
    if grid:
        return grid
    # Word may place a pasted form inside large blank page margins.
    ink = ImageOps.grayscale(image).point(lambda p: 255 if p < 185 else 0).getbbox()
    if not ink or (ink[2] - ink[0]) > image.width * 0.9:
        return None
    left, top, right, bottom = ink
    crop = image.crop(
        (max(0, left - 3), max(0, top - 3), min(image.width, right + 3), min(image.height, bottom + 3))
    )
    dx, dy = max(0, left - 3), max(0, top - 3)
    local = [dict(line, box=[dict(x=p['x'] - dx, y=p['y'] - dy) for p in line['box']]) for line in lines]
    grid = locate_table(crop, local)
    if grid:
        for k in ('columns', 'physical_columns'):
            grid[k] = [x + dx for x in grid[k]]
        grid['rows'] = [y + dy for y in grid['rows']]
    return grid


def product(cells, page):
    record = dict(zip(FIELDS, cells))
    return dict(
        row_number=record['row_number'],
        product_name=record['product_name'],
        scale_yi=record['scale_yi'],
        active_management=record['active_management'],
        actual_manager=record['actual_manager'],
        advisor=record['advisor'],
        holders=cells[6:11],
        contact_name=record['contact_name'],
        contact_phone=record['contact_phone'],
        source_page=page,
    )


def grid_products(grid, native, visual, page):
    cols = grid['physical_columns']
    if 'spv_code' in grid['fields']:
        # The upstream recognizer supports legacy SPV layouts. Drop its physical cell.
        spv = grid['fields'].index('spv_code')
    else:
        spv = None
    holder_cols = len(cols) - 1 - (8 if spv is None else 9)
    if not 1 <= holder_cols <= 5:
        return []
    result = []
    for top, bottom in zip(grid['rows'], grid['rows'][1:]):
        cells = []
        for left, right in zip(cols, cols[1:]):
            parts = []
            for lines in (native, visual):
                for line in lines:
                    a, b, c, d = _box(line)
                    if left <= (a + c) / 2 < right and top <= (b + d) / 2 < bottom:
                        parts.append((a, (b + d) / 2, line['text'], d - b))
                if parts:
                    break
            cells.append(_join(parts).strip().replace('\n', ''))
        if spv is not None:
            cells.pop(spv)
        cells[6 + holder_cols : 6 + holder_cols] = [''] * (5 - holder_cols)
        if (
            cells[1]
            and (not cells[0].strip() or re.fullmatch(r'\d+[.、]?', cells[0].strip()))
            and cells[1] not in ('产品名称', '产品全称')
        ):
            result.append(product(cells, page))
    return result


def issuer(lines, stamps=()):
    ordered = sorted(
        [(_box(line), line['text'].strip()) for line in lines], key=lambda item: (item[0][1], item[0][0])
    )
    for box, text in ordered:
        match = re.search(r'(?:机构盖章(?:[/／、]?签字)?|填报机构(?:名称)?|填报单位(?:名称)?)\s*[:：]?', text)
        if not match:
            continue
        label_height = max(1, box[3] - box[1])
        name = text[match.end() :].strip()
        if not re.search(r'(?:公司|银行|信托|基金)$', name):
            candidates = []
            for bb, word in ordered:
                if word == text or bb[1] < box[1] - label_height * 0.25 or bb[1] > box[3] + label_height * 6:
                    continue
                if not box[0] - label_height * 5 <= bb[0] <= box[2] + label_height * 14:
                    continue
                if re.search(r'日期|年\s*月|签字|盖章|^[:：]+$', word):
                    continue
                candidates.append((bb[0], (bb[1] + bb[3]) / 2, word, bb[3] - bb[1]))
            name += _join(candidates).replace('\n', '')
        name = re.sub(r'\s+', '', name).strip(':：')
        found = re.match(
            r'([\w\u3400-\u9fff（）()·]{2,86}?(?:有限公司|股份公司|银行(?:[\u3400-\u9fff]+支行)?|信托公司))',
            name,
        )
        if found:
            return found[1]
    # The printed name can sit inside the seal and hide the signature label.
    for left, top, right, bottom in stamps:
        text = []
        for (a, b, c, d), word in ordered:
            if (
                left - (right - left) * 0.2 <= (a + c) / 2 <= right + (right - left) * 0.2
                and top <= (b + d) / 2 <= bottom
            ):
                text.append((a, (b + d) / 2, word, d - b))
        name = _join(text).replace('\n', '').replace(' ', '')
        found = re.search(
            r'([\u3400-\u9fffA-Za-z（）()·]{2,64}?(?:有限责任公司|股份有限公司|有限公司))', name
        )
        if found:
            return re.split(r'盖章|签字|日期', found[1])[-1]
    return ''


def signature_dates(lines, height, stamps):
    """R06: only the date printed at the signature, independent of approval time."""
    from .ocr import _footer_dates

    dates = []
    for line in lines:
        box = _box(line)
        text = line['text'].strip()
        label = re.match(r'^\s*(?:填报|签署|落款|盖章)?日期\s*[:：]?', text)
        if not label:
            continue
        if box[1] < height * 0.55 and not any(
            left - (right - left) <= box[0] <= right + (right - left)
            and top - (bottom - top) <= box[1] <= bottom + (bottom - top)
            for left, top, right, bottom in stamps
        ):
            continue
        char_height = max(1, box[3] - box[1])
        parts = [(box[0], (box[1] + box[3]) / 2, text[label.end() :], char_height)]
        for other in lines:
            if other is line:
                continue
            a, b, c, d = _box(other)
            if (
                box[2] - char_height * 0.2 <= a <= box[2] + char_height * 20
                and abs((b + d - box[1] - box[3]) / 2) <= char_height * 0.65
            ):
                parts.append((a, (b + d) / 2, other['text'], d - b))
        found = _footer_dates(re.sub(r'\s+', '', _join(parts)))['signed_date']
        if found and found not in dates:
            dates.append(found)
    return dates
