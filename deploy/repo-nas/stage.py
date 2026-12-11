"""Produce a rate-service/desktop-free application context for the NAS repo image."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[2]


def stage(destination):
    destination.mkdir(parents=True, exist_ok=False)
    modules = ['__init__.py', 'repo_nas_auth.py', 'repo_nas_server.py', 'repo_registry.py',
               'repo_registry_xls.py', 'repo_intake.py', 'domain.py', 'ocr.py', 'table_layout.py']
    sources = {ROOT/'icbc_review'/name for name in modules}
    sources.update((ROOT/'icbc_review').glob('repo_intake*.py'))
    sources.update((ROOT/'scripts').glob('repo-nas-*.cjs'))
    sources.add(ROOT/'scripts/ppocr-bridge.cjs')
    sources.update(ROOT/'web/repo-nas'/name for name in ('index.html','login.html','login.js','app.js','style.css'))
    manifest = {}
    for source in sorted(sources):
        if source.is_symlink() or not source.is_file():
            raise ValueError('Missing repo application source: '+source.name)
        rel = source.relative_to(ROOT)
        target = destination/'app'/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(source.read_bytes())
        manifest[rel.as_posix()] = hashlib.sha256(target.read_bytes()).hexdigest()
    (destination/'source-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    shutil.copyfile(Path(__file__).with_name('Dockerfile'),destination/'Dockerfile')
    return len(manifest)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination',type=Path)
    print(stage(parser.parse_args().destination))
