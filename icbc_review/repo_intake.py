"""Offline NAS intake. Inspect every rendered page before extracting business fields."""

import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from .ocr import OfflineOcr
from .repo_intake_layout import (
    grid_products,
    issuer,
    signature_dates,
    stamp_boxes,
    table_grid,
)
from .repo_intake_native import native_products
from .repo_intake_office import convert, validate_binary, validate_package

OFFICE = {'.xls', '.xlsx', '.doc', '.docx'}
MAX_PAGES = 20
MAX_TOTAL_PIXELS = 80_000_000


def _pdf_info(data):
    proc = subprocess.run(
        ['pdfinfo', '-'],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ, LC_ALL='C'),
        timeout=20,
    )
    count = re.search(rb'^Pages:\s+(\d+)\s*$', proc.stdout, re.MULTILINE)
    if (
        proc.returncode
        or not count
        or re.search(rb'^Encrypted:\s+yes', proc.stdout, re.MULTILINE)
        or not 1 <= int(count[1]) <= MAX_PAGES
    ):
        raise ValueError('PDF 损坏、加密或超过20页')
    return int(count[1])


def validate_upload(data: bytes, filename: str):
    if not isinstance(data, bytes) or not 0 < len(data) <= 16 << 20:
        raise ValueError('文件为空或超过16MB')
    if (
        not isinstance(filename, str)
        or not filename.strip()
        or len(filename) > 240
        or any(ord(c) < 32 for c in filename)
    ):
        raise ValueError('文件名无效')
    ext = Path(filename.replace(chr(92), '/')).suffix.lower()
    if ext in ('.docx', '.xlsx'):
        validate_package(data, ext)
    elif ext in ('.doc', '.xls'):
        validate_binary(data, ext)
    elif ext == '.pdf':
        if not re.match(rb'%PDF-(?:1\.[0-7]|2\.0)', data) or b'%%EOF' not in data[-2048:]:
            raise ValueError('PDF 文件头或结尾不完整')
        _pdf_info(data)
    elif ext in ('.jpg', '.png'):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as image:
                    if (
                        image.format != {'.jpg': 'JPEG', '.png': 'PNG'}[ext]
                        or image.width * image.height > 40_000_000
                        or getattr(image, 'n_frames', 1) != 1
                    ):
                        raise ValueError('图像格式、尺寸或帧数不符')
                    image.verify()
                with Image.open(io.BytesIO(data)) as image:
                    image.load()
        except (OSError, SyntaxError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
            raise ValueError('图像无法解码') from exc
    else:
        raise ValueError('仅支持 XLS、XLSX、DOC、DOCX、PNG、JPG、PDF')


def _native_lines(pdf, page, image):
    proc = subprocess.run(
        ['pdftotext', '-f', str(page), '-l', str(page), '-bbox-layout', str(pdf), '-'],
        capture_output=True,
        timeout=20,
    )
    if proc.returncode or len(proc.stdout) > 8 << 20:
        raise ValueError('无法读取有界 PDF 文字坐标')
    node = ET.fromstring(proc.stdout).find('.//{*}page')
    if node is None:
        return []
    sx, sy = image.width / float(node.get('width')), image.height / float(node.get('height'))
    lines = []
    for word in node.iterfind('.//{*}word'):
        if word.text:
            a, b, c, d = (
                float(word.get(k)) * v for k, v in zip(('xMin', 'yMin', 'xMax', 'yMax'), (sx, sy, sx, sy))
            )
            lines.append(
                dict(text=word.text, box=[dict(x=x, y=y) for x, y in ((a, b), (c, b), (c, d), (a, d))])
            )
    return lines


def _raster_pages(pdf):
    p = subprocess.run(['pdfimages', '-list', str(pdf)], capture_output=True, timeout=20)
    if p.returncode:
        raise ValueError('PDF 图像目录无法读取')
    pages = {}
    pixels = 0
    for line in p.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        page, width, height = int(parts[0]), int(parts[3]), int(parts[4])
        pixels += width * height
        if width * height > 40_000_000 or pixels > MAX_TOTAL_PIXELS:
            raise ValueError('PDF 内嵌图像像素超限')
        if parts[2] == b'image':
            pages.setdefault(page, []).append((width, height))
    return pages


def _paper_crop(image):
    """Crop a screenshot of a document viewer to the white page.

    Browser/PDF-viewer captures surround the page with dark toolbars, side
    panels and scroll areas. Those dark bands read as table rules and as
    ink around the page, so neither the grid nor the seal is found, while the
    same page uploaded as PDF works. Only crop when one bright region clearly
    sits inside a darker frame; ordinary scans, photos and renders whose white
    paper fills the picture are returned unchanged.
    """
    gray = image.convert('L')
    cols = 480
    rows = max(1, round(gray.height * cols / gray.width))
    small = gray.resize((cols, rows), Image.Resampling.BOX)
    data = small.tobytes()
    # Close text and table strokes so one page forms one bright region.
    opened = small.filter(ImageFilter.MaxFilter(5)).tobytes()
    bright = bytearray(1 if v >= 225 else 0 for v in opened)
    seen = bytearray(len(bright))
    best = None
    for start in range(len(bright)):
        if not bright[start] or seen[start]:
            continue
        seen[start] = 1
        stack, count = [start], 0
        x0 = x1 = start % cols
        y0 = y1 = start // cols
        while stack:
            i = stack.pop()
            count += 1
            x, y = i % cols, i // cols
            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            for j in ((i - 1) if x else -1, (i + 1) if x + 1 < cols else -1, i - cols, i + cols):
                if 0 <= j < len(bright) and bright[j] and not seen[j]:
                    seen[j] = 1
                    stack.append(j)
        if best is None or count > best[0]:
            best = (count, x0, y0, x1 + 1, y1 + 1)
    if best is None:
        return image
    count, x0, y0, x1, y1 = best
    box_area = (x1 - x0) * (y1 - y0)
    if not 0.15 <= box_area / (cols * rows) <= 0.9 or count < 0.6 * box_area:
        return image
    # Outside the page there must be a substantial dark frame (toolbars, side
    # panels). White margins of an ordinary page never satisfy this.
    outside = dark = 0
    for y in range(rows):
        inside_row = y0 <= y < y1
        for x in range(cols):
            if inside_row and x0 <= x < x1:
                continue
            outside += 1
            dark += data[y * cols + x] < 100
    if not outside or dark < 0.35 * outside:
        return image
    sx, sy = gray.width / cols, gray.height / rows
    left, top = int(x0 * sx), int(y0 * sy)
    right, bottom = min(gray.width, round(x1 * sx)), min(gray.height, round(y1 * sy))
    # The coarse box overlaps the frame by the closing radius; trim remaining
    # dark frame lines at full resolution so they are not read as table rules.
    page = gray.crop((left, top, right, bottom))
    col = page.resize((page.width, 1), Image.Resampling.BOX).tobytes()
    row = page.resize((1, page.height), Image.Resampling.BOX).tobytes()
    limit_x, limit_y = max(1, round(page.width * 0.04)), max(1, round(page.height * 0.04))
    a = next((i for i in range(min(limit_x, len(col))) if col[i] >= 220), 0)
    b = next((i for i in range(min(limit_x, len(col))) if col[-1 - i] >= 220), 0)
    c = next((i for i in range(min(limit_y, len(row))) if row[i] >= 220), 0)
    d = next((i for i in range(min(limit_y, len(row))) if row[-1 - i] >= 220), 0)
    return image.crop((left + a, top + c, right - b, bottom - d))


def _render(pdf, source, work):
    if pdf:
        count = _pdf_info(pdf.read_bytes())
    else:
        count = 1
    paths = []
    pixels = 0
    for i in range(1, count + 1):
        path = work / f'page-{i}.png'
        if pdf:
            proc = subprocess.run(
                [
                    'pdftoppm',
                    '-f',
                    str(i),
                    '-l',
                    str(i),
                    '-singlefile',
                    '-scale-to',
                    '2400',
                    '-png',
                    str(pdf),
                    str(path.with_suffix('')),
                ],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode:
                raise ValueError('PDF 页面渲染失败')
        else:
            with Image.open(source) as im:
                oriented = ImageOps.exif_transpose(im).convert('RGBA')
                bg = Image.new('RGB', oriented.size, 'white')
                bg.paste(oriented, mask=oriented.getchannel('A'))
                _paper_crop(bg).save(path)
        with Image.open(path) as im:
            pixels += im.width * im.height
        if pixels > MAX_TOTAL_PIXELS:
            raise ValueError('文件渲染总像素超限')
        paths.append(path)
    return paths


def _row_identity(row):
    return row['row_number'].strip(), re.sub(r'\s+', '', row['product_name'])


def _extract(pdf, source, paths, work, stamps, rasters):
    engine = OfflineOcr(
        'ppocr',
        os.environ.get('ICBC_REPO_NODE', '/usr/local/bin/node'),
        os.environ.get('ICBC_REPO_OCR_MODULE', '/opt/ocr/node_modules/@arcships/light-ocr'),
    )
    names, products, warnings = [], [], []
    dates = set()
    deadline = time.monotonic() + 300
    by_page = {}
    for page, path in enumerate(paths, 1):
        with Image.open(path) as im:
            by_page[page] = _native_lines(pdf, page, im) if pdf else []
    if source.suffix in OFFICE:
        page_text = {
            p: re.sub(r'\s+', '', ''.join(line['text'] for line in lines)) for p, lines in by_page.items()
        }
        products = native_products(source, work, page_text)

    indexed = {_row_identity(row): row for row in products}

    def remember(name):
        if name and name not in names:
            names.append(name)

    def include(rows):
        for row in rows:
            key = _row_identity(row)
            known = indexed.get(key)
            if known is None:
                products.append(row)
                indexed[key] = row
            elif known['source_page'] is None:
                known['source_page'] = row['source_page']

    def ocr(path):
        if time.monotonic() > deadline:
            raise TimeoutError('整份文件 OCR 超时')
        return engine._recognize(path)

    for page, path in enumerate(paths, 1):
        lines = by_page[page]
        boxes = stamps.get(page, [])
        with Image.open(path) as im:
            remember(issuer(lines, boxes))
            dates.update(signature_dates(lines, im.height, boxes))
            grid = table_grid(im, lines) if lines else None
            # Native and picture tables can coexist on one page. Read large images
            # at their embedded resolution, before PDF fit-to-page downsampling.
            images = rasters.get(page, [])
            embedded_rows = []
            if pdf and any(w >= 480 and h >= 150 for w, h in images):
                prefix = work / f'raster-{page}'
                proc = subprocess.run(
                    ['pdfimages', '-f', str(page), '-l', str(page), '-png', str(pdf), str(prefix)],
                    capture_output=True,
                    timeout=30,
                )
                if proc.returncode:
                    raise ValueError('PDF 内嵌图像读取失败')
                for picture in sorted(work.glob(prefix.name + '-*.png')):
                    with Image.open(picture) as pic:
                        if pic.width < 480 or pic.height < 150 or pic.getextrema() in ((0, 0), (255, 255)):
                            continue
                        visual = ocr(picture)
                        subgrid = table_grid(pic, visual)
                        if subgrid:
                            embedded_rows.extend(grid_products(subgrid, [], visual, page))
                            sub_boxes = stamp_boxes(pic)
                            remember(issuer(visual, sub_boxes))
                            dates.update(signature_dates(visual, pic.height, sub_boxes))
            visual = []
            has_native = any(r['source_page'] == page for r in products)
            if not pdf or (images and not embedded_rows and (grid is not None or not has_native)):
                visual = ocr(path)
                remember(issuer(visual, boxes))
                dates.update(signature_dates(visual, im.height, boxes))
                if not grid:
                    grid = table_grid(im, visual) or table_grid(im, lines + visual)
            if grid:
                include(grid_products(grid, lines, visual, page))
            include(embedded_rows)
    if any(r['source_page'] is None for r in products):
        warnings.append('部分 Word 行缺少可核对的页码，需对照预览')
        products = [r for r in products if r['source_page'] is not None]
    if len(dates) > 1:
        warnings.append('落款日期不唯一，请对照原件')
    return (
        names[0] if len(names) == 1 else '',
        next(iter(dates)) if len(dates) == 1 else '',
        products,
        warnings,
    )


def recognize(path: Path, preview_dir: Path) -> dict:
    path, preview_dir = Path(path), Path(preview_dir)
    if path.stat().st_size > 16 << 20:
        raise ValueError('文件超过16MB')
    data = path.read_bytes()
    validate_upload(data, path.name)
    with tempfile.TemporaryDirectory(prefix='repo-intake-') as tmp:
        work = Path(tmp)
        source = work / ('source' + path.suffix.lower())
        source.write_bytes(data)
        pdf = (
            convert(source, work) if source.suffix in OFFICE else source if source.suffix == '.pdf' else None
        )
        rasters = _raster_pages(pdf) if pdf else {}
        pages = _render(pdf, source, work)
        stamps = {}
        for i, p in enumerate(pages, 1):
            with Image.open(p) as im:
                boxes = stamp_boxes(im)
                if boxes:
                    stamps[i] = boxes
        result = dict(
            status='no_stamp', institution='', signed_date='', products=[], pages=len(pages), warnings=[]
        )
        if stamps:
            try:
                name, signed_date, products, warnings = _extract(pdf, source, pages, work, stamps, rasters)
                result.update(
                    status='pending' if products else 'unrecognized',
                    institution=name,
                    signed_date=signed_date,
                    products=products,
                    warnings=warnings,
                )
            except (RuntimeError, OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as exc:
                result.update(status='unrecognized', warnings=['页面已渲染，字段提取失败：' + str(exc)[:240]])
            result['warnings'].append('识别到章形的页码：' + ','.join(map(str, stamps)))
        preview_dir.mkdir(parents=True, exist_ok=True)
        for p in pages:
            with tempfile.NamedTemporaryFile(dir=preview_dir, prefix='.page-', delete=False) as f:
                staged = Path(f.name)
                try:
                    with p.open('rb') as src:
                        shutil.copyfileobj(src, f)
                    f.flush()
                    os.replace(staged, preview_dir / p.name)
                finally:
                    staged.unlink(missing_ok=True)
        return result
