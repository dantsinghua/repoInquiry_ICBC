"""Prepare a fresh local development volume and fictitious examples; never use NAS data."""
import argparse
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from openpyxl.drawing.image import Image as EmbeddedImage
from openpyxl.utils import get_column_letter
from PIL import Image, ImageDraw
from icbc_review.repo_nas_auth import write_credentials
from tests.repo_nas_support import HEAD1, HEAD2, MERGES, make_template


def make_example(output, rows, stamp):
    book = Workbook()
    sheet = book.active
    sheet.title = "演练尽调表"
    sheet.cell(1,1,"工银理财有限责任公司回购业务尽职调查表")
    sheet.merge_cells(start_row=1,end_row=1,start_column=1,end_column=13)
    for c,name in enumerate(HEAD1[:13],1):
        if name: sheet.cell(4,c,name)
        sheet.column_dimensions[get_column_letter(c)].width=15 if c!=2 else 36
    for c,name in enumerate(HEAD2[:13],1):
        if name: sheet.cell(5,c,name)
    for r1,r2,c1,c2 in MERGES:
        if c2<=13: sheet.merge_cells(start_row=4+r1,end_row=3+r2,start_column=1+c1,end_column=c2)
    for row in rows:
        sheet.append(row)
    sheet.cell(12,1,"机构盖章/签字：本机示范专用")
    sheet.cell(18,8,"日期：2026年11月26日")
    image=EmbeddedImage(stamp);image.width=image.height=102;sheet.add_image(image,'K12')
    sheet.print_area="A1:M19";sheet.sheet_properties.pageSetUpPr.fitToPage=True
    sheet.page_setup.orientation='landscape';sheet.page_setup.paperSize=sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth=1;sheet.page_setup.fitToHeight=1
    book.save(output); book.close()


def prepare(directory):
    """Only create a new dedicated directory. Repeated launches keep the same store."""
    directory=directory.resolve()
    if directory.exists():
        raise ValueError('开发目录已存在。沿用已有凭据、样表和数据库，不重新初始化。')
    directory.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=directory.parent,prefix='.repo-dev-init-') as tmp:
        root=Path(tmp)/'new'; root.mkdir(mode=0o700)
        for part in ('data','secrets','seed','samples'):
            (root/part).mkdir(mode=0o700)
        password=secrets.token_urlsafe(24)
        key=root/'local-password.txt'; key.touch(mode=0o600);key.write_text(password+'\n',encoding='utf-8')
        write_credentials(root/'secrets/admin.json',password)
        def row(n,product,scale):
            return [str(n),product,str(scale),'是','','无','演练委托人甲65%','演练委托人乙35%','','','','演练经办','010-00001000']
        sample='本机演练稳健3号'
        make_template(root/'seed/initial.xls',[row(1,sample,15)+['2026-11-20 09:00:00','演练员甲']])
        img=Image.new('RGB',(220,220),'white');draw=ImageDraw.Draw(img)
        draw.ellipse((11,11,209,209),outline='#c02232',width=12)
        draw.polygon([(109,55),(125,94),(169,94),(135,119),(147,164),(109,138),(74,164),(85,119),(50,94),(94,94)],fill='#c02232')
        stamp=Path(tmp)/'sample-seal.png';img.save(stamp)
        make_example(root/'samples/本机演练-三个产品.xlsx',[row(1,'本机演练稳健1号',20),row(2,'本机演练稳健2号',10),row(3,sample,18)],stamp)
        make_example(root/'samples/本机演练-补充材料.xlsx',[row(1,'本机演练增强1号',8)],stamp)
        (root/'LOCAL_ONLY').write_text('icbc-repo-dev\n',encoding='ascii')
        root.rename(directory)


if __name__=='__main__':
    p=argparse.ArgumentParser(description='仅初始化本机回购开发样本')
    p.add_argument('new_directory',type=Path)
    os.umask(0o077)
    prepare(p.parse_args().new_directory)
