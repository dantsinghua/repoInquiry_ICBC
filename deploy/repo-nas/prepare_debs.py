"""Download the signed Noble index's LibreOffice Calc / ledger dependencies for an offline build."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
from urllib.parse import unquote, urlsplit


def stage(line):
    uri, filename, size, _ = shlex.split(line)
    parsed = urlsplit(uri)
    if parsed.scheme != 'https' or Path(filename).name != filename:
        raise ValueError('Expected an HTTPS package archive')
    name = filename.split('_')[0]
    metadata = subprocess.check_output(['apt-cache','show', name],text=True)
    expected = set()
    for block in metadata.split('\n\n'):
        fields = dict(kv.split(': ',1) for kv in block.splitlines() if ': ' in kv and not kv.startswith(' '))
        if fields.get('Filename') and unquote(parsed.path).endswith('/'+fields['Filename']) and fields.get('Size')==size:
            expected.add(fields['SHA256'])
    if len(expected)!=1:
        raise ValueError('No unique SHA-256 in APT index for '+filename)
    target = output / filename
    subprocess.run(['curl','-fsSL','--retry','2','--max-time','180','-o',str(target),uri],check=True)
    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual not in expected:
        raise ValueError('Archive checksum mismatch: '+name)
    return filename,actual


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('status',type=Path,help='dpkg status from the pinned base image')
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    output=args.destination
    output.mkdir(parents=True,exist_ok=True)
    packages=['libreoffice-calc','python3-uno','poppler-utils','python3-xlwt','python3-olefile','python3-openpyxl','python3-pypdf']
    urls=subprocess.check_output(['apt-get','-o','Dir::State::status='+str(args.status.resolve()),'--print-uris','--yes','--no-install-recommends','install',*packages],text=True)
    with ThreadPoolExecutor(5) as exe:
        manifest=dict(exe.map(stage,(line for line in urls.splitlines() if line.startswith("'"))))
    (output/'SHA256.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print('Verified archives:',len(manifest))
