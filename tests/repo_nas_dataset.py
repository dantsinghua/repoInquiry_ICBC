"""Build private, reproducible acceptance inputs from the three approved business samples.

prepare needs Pillow, xlrd, xlwt, openpyxl, python-docx and pdftoppm. convert uses
only Python's standard library and LibreOffice. A fresh output directory is required.
"""
import argparse
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

FILES = {
    'feedback.pdf': ('工银理财有限责任公司尽职调查表（反馈样例）.pdf',
                     'ab325a5e101f1ac0cf7285c53a0ca6d1ab87ffacc62e8b9907006841304e3d46'),
    'template.xlsx': ('工银理财有限责任公司尽职调查表-样表.xlsx',
                      '6c5177f260cc87c364f61de5aec2b22ac0d02668fd38be4451111de0856b23ab'),
    'ledger.xls': ('入库交易对手清单.xls',
                   '5454f2bcef45021c8fd68c4bc7037235abeb27df8b6c6db9547938fe065f70cd'),
}
OLE = bytes.fromhex('D0CF11E0A1B11AE1')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def cell_text(value):
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def source_rows(path):
    import xlrd
    sheet = xlrd.open_workbook(str(path), formatting_info=True).sheet_by_index(0)
    if (sheet.nrows, sheet.ncols) != (4, 15):
        raise ValueError('Source ledger layout changed')
    rows = [[cell_text(v) for v in sheet.row_values(i)] for i in range(2, 4)]
    # Cross-checked against the PDF text positions and page rendering, independently
    # of the extractor. Keep real contact details inside the private oracle only.
    for i, row in enumerate(rows, 1):
        assert row[:11] == [str(i), f'华泰资管慧鑫{i}号', ('25' if i == 1 else '30'),
                            '是', '', '无', '浦发银行100%', '', '', '', '']
        assert [hashlib.sha256(s.encode()).hexdigest() for s in row[11:13]] == [
            '95264f699dc478478eef8b90821ccb228b077b03a79830ac16a73b14d791b1ab',
            'e0d8d1d56b78a83f31b395cbbe905042cd6d96c190c51c805d7e242cd82c03a1']
        assert row[13:] == ['', '']
    return [sheet.row_values(i) for i in range(2)], [r[:13] for r in rows]


def render_pair(root, support):
    from PIL import Image, ImageChops, ImageDraw
    subprocess.run(['pdftoppm', '-r', '200', '-png', str(root/'feedback.pdf'), str(support/'page')],
                   check=True, timeout=60)
    with Image.open(support/'page-1.png') as src:
        paper = src.convert('RGB')
    red, green, blue = paper.split()
    mask = ImageChops.darker(ImageChops.subtract(red, green), ImageChops.subtract(red, blue))
    mask = mask.point(lambda v: 255 if v > 5 else 0)
    bounds = mask.getbbox()
    assert bounds and bounds[0] > paper.width * .5 and bounds[1] > paper.height * .5, 'Unexpected seal geometry'
    mark = Image.new('RGB', (260, 260), 'white')
    draw = ImageDraw.Draw(mark)
    draw.ellipse((8, 8, 252, 252), outline=(175, 34, 42), width=8)
    draw.text((130, 130), 'QA TEST', fill='black', anchor='mm', font_size=30)
    mark.save(support/'stamp.png')
    paper.save(root/'sealed.png')
    paper.save(root/'sealed.jpg', quality=96, subsampling=0)
    clean = paper.copy()
    clean.paste('white', (0, 0, *paper.size), mask)
    clean.save(root/'unsealed.png')
    clean.save(root/'unsealed.jpg', quality=96, subsampling=0)
    clean.save(root/'unsealed.pdf', resolution=200)
    paper.save(root/'scan.pdf', resolution=200)
    stamp_page = Image.new('RGB', paper.size, 'white')
    stamp_page.paste(paper.crop(bounds), (bounds[0], bounds[1]))
    clean.save(root/'seal-on-second-page.pdf', save_all=True, append_images=[stamp_page], resolution=200)


def xlsx(path, image, template=None, rows=(), duplicate=None):
    from openpyxl import Workbook, load_workbook
    from openpyxl.drawing.image import Image
    from openpyxl.utils import get_column_letter
    wb = load_workbook(template) if template else Workbook()
    sheet = wb.active
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = sheet.page_setup.fitToHeight = 1
    if template:
        for i, row in enumerate(rows, 6):
            for j, val in enumerate(row, 1):
                sheet.cell(i, j, val)
        sheet.print_area = 'A1:M13'
    else:
        for c in range(1, 16):
            sheet.column_dimensions[get_column_letter(c)].width = 9
        sheet.print_area = 'A1:O38'
    if image:
        embedded = Image(image)
        embedded.width, embedded.height = (95, 95) if template else (980, 693)
        sheet.add_image(embedded, 'K13' if template else 'A1')
    if duplicate:
        # Same two products in a second, image-only sheet.
        image_sheet = wb.create_sheet('附件')
        embedded = Image(duplicate)
        embedded.width, embedded.height = 980, 693
        image_sheet.add_image(embedded, 'A1')
        image_sheet.page_setup.orientation = 'landscape'
        image_sheet.sheet_properties.pageSetUpPr.fitToPage = True
        image_sheet.page_setup.fitToWidth = image_sheet.page_setup.fitToHeight = 1
    wb.save(path)


def docx(path, image, headers=(), rows=()):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Inches, Pt
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Inches(11.69), Inches(8.27)
    sec.left_margin = sec.right_margin = Inches(.35)
    sec.top_margin = sec.bottom_margin = Inches(.3)
    if rows:
        doc.add_paragraph('工银理财有限责任公司回购业务尽职调查表')
        t = doc.add_table(rows=2 + len(rows), cols=13)
        t.style = 'Table Grid'
        for col in (0, 1, 2, 5):
            t.cell(0, col).merge(t.cell(1, col))
        for a, b in ((3, 4), (11, 12)):
            t.cell(0, a).merge(t.cell(0, b))
        t.cell(0, 6).merge(t.cell(1, 10))
        for r, line in enumerate([*headers, *rows]):
            for c, value in enumerate(line[:13]):
                if value:
                    t.cell(r, c).text = value
        doc.add_paragraph('机构盖章/签字：派生测试资产管理有限公司')
    if image:
        doc.add_picture(str(image), width=Inches(1.05 if rows else 10.65))
    doc.styles['Normal'].font.size = Pt(9)
    doc.save(path)


def xls(path, image, headers=(), rows=()):
    import xlwt
    from PIL import Image
    wb = xlwt.Workbook()
    sh = wb.add_sheet('尽调')
    sh.set_portrait(False)
    sh.set_paper_size_code(9)
    sh.set_fit_width_to_pages(1)
    sh.set_fit_height_to_pages(1)
    sh.set_print_scaling(70)
    if rows:
        style = xlwt.easyxf('font: name SimSun, height 180; align: vert centre, wrap on;'
                            'borders: left thin, right thin, top thin, bottom thin')
        sh.write_merge(0,0,0,12,'工银理财有限责任公司回购业务尽职调查表',style)
        for c in (0,1,2,5):
            sh.write_merge(2,3,c,c,headers[0][c],style)
        for l,r in ((3,4),(11,12)):
            sh.write_merge(2,2,l,r,headers[0][l],style)
            for c in range(l,r+1):
                sh.write(3,c,headers[1][c],style)
        sh.write_merge(2,3,6,10,headers[0][6],style)
        for index,row in enumerate(rows,4):
            for c,value in enumerate(row):
                sh.write(index,c,value,style)
        for c,width in enumerate((7,22,11,9,16,14,15,3,3,3,3,12,20)):
            sh.col(c).width = width * 256
        for r in (2,3):
            sh.row(r).height_mismatch = True
            sh.row(r).height = 820
        sh.write(9,1,'机构盖章/签字：派生测试资产管理有限公司')
    if image:
        with Image.open(image) as src:
            pic = src.convert('RGB')
        stream = io.BytesIO()
        pic.save(stream,format='BMP')
        scale = (95 if rows else 980)/pic.width
        sh.insert_bitmap_data(stream.getvalue(),10 if rows else 0,10 if rows else 0,
                              scale_x=scale,scale_y=scale)
    wb.save(str(path))


def prepare(sources, root):
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    support = root/'support'
    support.mkdir()
    for short, (original, digest) in FILES.items():
        src = sources/original
        if sha(src) != digest:
            raise ValueError('Source SHA mismatch: ' + original)
        shutil.copyfile(src, root/short)
    headers, real = source_rows(root/'ledger.xls')
    render_pair(root, support)
    native = [list(r) for r in real]
    for i, row in enumerate(native, 1):
        row[1] = f'隔离回购资管{i}号'
        row[2] = str(i * 10 + 3)
        row[11:13] = ['测试员', f'010-0000000{i}']
    native[1][3:6] = ['否', '派生实际管理人', '派生投资顾问']
    for stem in ('sealed', 'unsealed'):
        image = root/(stem + '.png')
        docx(root/(stem + '.docx'), image)
        xlsx(root/(stem + '.xlsx'), image)
        xls(root/(stem + '.xls'), image)
    for stem, stamp in [('native', support/'stamp.png'), ('native-clean', None)]:
        docx(root/(stem + '.docx'), stamp, headers, native)
        xlsx(root/(stem + '.xlsx'), stamp, root/'template.xlsx', native)
        xls(root/(stem + '.xls'), stamp, headers, native)
    xlsx(root/'native-and-image.xlsx', support/'stamp.png', root/'template.xlsx', real, root/'sealed.png')
    cases = {'feedback.pdf': 'real', 'scan.pdf': 'real', 'unsealed.pdf': 'no_stamp',
             'seal-on-second-page.pdf': 'real', 'template.xlsx': 'no_stamp', 'native-and-image.xlsx': 'real'}
    for ext in ('png', 'jpg', 'doc', 'docx', 'xls', 'xlsx'):
        cases['sealed.' + ext] = 'real'
        cases['unsealed.' + ext] = 'no_stamp'
    for ext in ('doc', 'docx', 'xls', 'xlsx'):
        cases['native.' + ext] = 'native'
        cases['native-clean.' + ext] = 'no_stamp'
    save_json(root/'oracle.json', dict(headers=headers, real=real, native=native, cases=cases))


def convert(root, soffice):
    oracle = json.loads((root/'oracle.json').read_text(encoding='utf-8'))
    for name in oracle['cases']:
        path = root/name
        if path.suffix != '.doc':
            continue
        if path.exists():
            raise FileExistsError(path)
        fmt = 'doc:MS Word 97'
        with tempfile.TemporaryDirectory(prefix='repo-qa-lo-') as profile:
            result = subprocess.run([soffice, '-env:UserInstallation=' + Path(profile).as_uri(),
                                     '--headless', '--convert-to', fmt, '--outdir', str(root),
                                     str(path.with_suffix(path.suffix + 'x'))],
                                    capture_output=True, timeout=90)
            # A brand-new LO profile can request one process restart with code 81.
            if result.returncode == 81:
                result = subprocess.run(result.args, capture_output=True, timeout=90)
            result.check_returncode()
        if not path.is_file() or not path.read_bytes().startswith(OLE):
            raise ValueError(f'Genuine OLE conversion failed: {name}: {result.stderr[-200:]!r}')
    save_json(root/'files.json', {n: sha(root/n) for n in [*oracle['cases'], 'ledger.xls', 'oracle.json']})


def check(root):
    import olefile
    import xlrd
    from pypdf import PdfReader
    from zipfile import ZipFile
    manifest = json.loads((root/'files.json').read_bytes())
    truth = json.loads((root/'oracle.json').read_bytes())
    assert set(manifest) == set(truth['cases']) | {'ledger.xls','oracle.json'}
    for name,digest in manifest.items():
        path = root/name
        assert sha(path) == digest, name
        if path.suffix in ('.doc','.xls'):
            with olefile.OleFileIO(path) as ole:
                assert ole.exists('WordDocument' if path.suffix == '.doc' else 'Workbook'), name
            if path.suffix == '.xls':
                assert xlrd.open_workbook(str(path)).biff_version == 80
        if path.suffix in ('.xlsx','.docx'):
            with ZipFile(path) as package:
                parts = package.namelist()
                assert ('xl/workbook.xml' if path.suffix == '.xlsx' else 'word/document.xml') in parts
                if path.stem in ('sealed','unsealed','native','native-and-image'):
                    assert any('/media/' in p for p in parts), name
    feedback = PdfReader(root/'feedback.pdf')
    assert len(feedback.pages) == 2 and not feedback.pages[1].extract_text().strip()
    assert all(not list(page.images) for page in feedback.pages), 'Feedback seal is a vector drawing'
    for short,(_,digest) in FILES.items():
        assert sha(root/short) == digest
    assert source_rows(root/'ledger.xls')[1] == truth['real']
    print(f"{len(truth['cases'])} cases, {len(manifest)} digests, genuine DOC/BIFF8, feedback PDF and ledger verified")


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('command', choices=['prepare','convert','check'])
    cli.add_argument('--out', type=Path, required=True)
    cli.add_argument('--sources', type=Path)
    cli.add_argument('--soffice', default='soffice')
    args = cli.parse_args()
    if args.command == 'prepare':
        if not args.sources:
            cli.error('prepare requires --sources')
        prepare(args.sources, args.out.resolve())
    elif args.command == 'convert':
        convert(args.out.resolve(), args.soffice)
    else:
        check(args.out.resolve())
