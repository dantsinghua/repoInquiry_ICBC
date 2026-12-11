"""Owned loopback fixture for browser acceptance; stores are disposable, previews are rendered synthetic forms."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from io import BytesIO
from tempfile import TemporaryDirectory
from icbc_review.repo_nas_auth import write_credentials
from icbc_review.repo_nas_server import RepoApp, make_server
from tests.repo_nas_support import SYNTH, make_template, values


def paper(caption, rows):
    from PIL import Image, ImageDraw, ImageFont
    candidates=[Path(os.environ.get('WINDIR','/mnt/c/Windows'))/'Fonts/msyh.ttc',
                Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
                Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')]
    fontpath=next((p for p in candidates if p.is_file()),None)
    if fontpath is None:
        raise RuntimeError('A Chinese font is required for legible fixture screenshots')
    def font(size):return ImageFont.truetype(str(fontpath),size)
    img=Image.new('RGB',(1190,960),'white');pen=ImageDraw.Draw(img)
    pen.text((70,64),'回购业务尽职调查表',font=font(52),fill='#2a323d')
    pen.text((72,155),caption+' · 隔离测试样本',font=font(26),fill='#556272')
    labels=['编号','产品全称','产品规模（亿元）','主动管理']
    xs=[72,210,690,970,1115];y=262
    for i,label in enumerate(labels):
        pen.rectangle((xs[i],y,xs[i+1],y+76),fill='#edf0f2',outline='#87919c',width=2)
        pen.text((xs[i]+10,y+20),label,font=font(22),fill='#2a323d')
    for line in rows:
        y+=76
        for i,col in enumerate(line[:4]):
            pen.rectangle((xs[i],y,xs[i+1],y+76),outline='#87919c',width=2)
            pen.text((xs[i]+10,y+21),col,font=font(22),fill='#253044')
    pen.ellipse((870,650,1000,780),outline='#bd3747',width=6);pen.text((894,690),'样章',font=font(39),fill='#bd3747')
    out=BytesIO();img.save(out,format='PNG');return out.getvalue()


def serve():
    with TemporaryDirectory(prefix='repo-browser-gate-') as tmp:
        root=Path(tmp);tpl=root/'ledger.xls'
        rows=lambda n,sc,idx:[str(idx),n,sc,*SYNTH[3:]]
        duplicate='独立验收同名3号'
        make_template(tpl,[rows(duplicate,'15',310)+['2026-09-01 09:00:00','原经办甲'],
            rows(duplicate,'47',410)+['2026-09-02 09:00:00','原经办乙'],
            rows('保留原行','27',515)+['','']])
        key=secrets.token_urlsafe(24);write_credentials(root/'auth.json',key)
        with make_server(None,'127.0.0.1',0) as http:
            base=f'http://127.0.0.1:{http.server_port}/repo'
            app=RepoApp(root/'data',root/'auth.json',tpl,public_url=base);http.app=app
            docs=[]
            for num,products in enumerate([[duplicate,'跨文件新增甲','待补联系电话'],['跨文件新增乙','保留待审',duplicate],['单文件批量甲','单文件批量乙']],1):
                raw=[rows(n,'15',i) for i,n in enumerate(products,1)]
                image=paper('尽调文件 '+str(num),raw)
                d=app.store.ingest(image,f'演练尽调文件{num}.png')
                app.store.claim()
                dd=app.store.complete(d['id'],dict(pages=2,has_stamp=True,institution='',
                    warnings=['填报机构未能唯一识别，请对照原件确认','请核对来源页'],
                    signed_date='2026年11月26日',stamp_pages=[1],
                    products=[values(line if line[1]!='待补联系电话' else line[:-1]+[''],1) for line in raw]))
                pagefolder=app.store.preview_dir(d['id'])
                (pagefolder/'page-1.png').write_bytes(image)
                (pagefolder/'page-2.png').write_bytes(paper('尽调文件 '+str(num)+' 第 2 页',[]))
                docs.append({'id':dd['id'],'products':{a['values']['product_name']:a['id'] for a in dd['products']}})
            th=threading.Thread(target=http.serve_forever,daemon=True);th.start()
            print(json.dumps({'url':base+'/','key':key,'docs':docs},ensure_ascii=True),flush=True)
            try:sys.stdin.readline()
            finally:http.shutdown();th.join()


if __name__=='__main__':serve()
