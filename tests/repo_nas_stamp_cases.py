"""Two additional seal scenarios. The original 26-file corpus is read-only."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageOps


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build(source, out):
    source_hashes=json.loads((source/'files.json').read_bytes())
    for name in ('sealed.png','unsealed.png','oracle.json','ledger.xls'):
        assert sha(source/name)==source_hashes[name],name
    out.mkdir(mode=0o700,exist_ok=False)
    with Image.open(source/'sealed.png') as image:
        ImageOps.grayscale(image).save(out/'gray-real-seal.png')
    with Image.open(source/'unsealed.png') as image:
        doc=image.convert('RGB')
    assert doc.size==(2339,1654)
    # The source has a blank area at the top right. The annotation encloses no
    # letters and is outside the signing area. The remainder of the page is identical.
    box=(1871,16,2105,148)
    assert not sum(ImageOps.grayscale(doc.crop(box)).histogram()[:245])
    ImageDraw.Draw(doc).ellipse(box,outline=(196,48,52),width=6)
    doc.save(out/'empty-header-oval.png')
    oracle=json.loads((source/'oracle.json').read_bytes())
    oracle['cases']={'gray-real-seal.png':'real','empty-header-oval.png':'no_stamp'}
    oracle['parent_inputs']={k:source_hashes[k] for k in ('sealed.png','unsealed.png','oracle.json')}
    (out/'oracle.json').write_text(json.dumps(oracle,ensure_ascii=False,indent=2),encoding='utf-8')
    shutil.copyfile(source/'ledger.xls',out/'ledger.xls')
    checks={k:sha(out/k) for k in [*oracle['cases'],'oracle.json','ledger.xls']}
    (out/'files.json').write_text(json.dumps(checks,indent=2),encoding='utf-8')
    print(json.dumps(checks))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    build(args.source,args.out)
