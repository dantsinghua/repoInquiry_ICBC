"""Opt-in real model/API scoring on a NEW private store. No external URL is accepted."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import time

from tests.repo_nas_support import application, physical, read_ledger


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False,indent=2),encoding='utf-8')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare_rows(products, expected):
    # Errors report physical positions, never write sensitive cell values to stdout.
    assert len(products) == len(expected), f'product count {len(products)} != {len(expected)}'
    differences = []
    for r,(product, wanted) in enumerate(zip(products,expected),1):
        assert product['status'] == 'pending', f'row {r} was not pending'
        actual = physical(product['values'])
        assert len(actual) == 13
        for c,(left,right) in enumerate(zip(actual,wanted)):
            if left != right:
                differences.append(f'{chr(65+c)}{r}')
        assert not any('spv' in key.lower() for key in product['values']), 'Obsolete SPV field'
    assert not differences, 'Unequal source cells: ' + ','.join(differences)


def run(dataset, output, requested):
    from PIL import Image
    from icbc_review.repo_nas_server import RepoWorker
    truth = json.loads((dataset/'oracle.json').read_bytes())
    expected_sha = json.loads((dataset/'files.json').read_bytes())
    assert digest(dataset/'oracle.json') == expected_sha['oracle.json']
    assert digest(dataset/'ledger.xls') == expected_sha['ledger.xls']
    names = list(requested or truth['cases'])
    if len(set(names)) != len(names) or set(names) - set(truth['cases']):
        raise ValueError('Unrecognized or duplicate fixture')
    output.mkdir(mode=0o700, exist_ok=False)
    app, client = application(output,dataset/'ledger.xls')
    client.login('isolated-repo-test-only')
    worker = RepoWorker(app)
    baseline = read_ledger((dataset/'ledger.xls').read_bytes())
    assert client.ledger() == baseline
    items = {}
    # Queue positives and negatives before running the worker, including real feedback.
    for name in names:
        path = dataset/name
        assert digest(path) == expected_sha[name], name
        item = items[name] = {'sha256':expected_sha[name], 'kind':truth['cases'][name], 'passed':False}
        try:
            doc = client.upload(path)
            assert doc['status'] == 'queued'
            item['id'] = doc['id']
        except Exception as exc:
            item['error'] = str(exc)
    report = dict(oracle_sha256=expected_sha['oracle.json'],cases=items)
    write(output/'scores.json',report)
    pending = {n:v['id'] for n,v in items.items() if 'id' in v}
    assert len(set(pending.values())) == len(pending), 'Distinct fixture file hashes were incorrectly deduplicated'
    while pending:
        start = time.monotonic()
        if not worker.run_once():
            raise RuntimeError('Worker stopped with queued documents remaining')
        for name,ident in list(pending.items()):
            doc = client.api('GET','documents/'+ident)
            if doc['status'] in ('queued','processing'):
                continue
            del pending[name]
            item = items[name]
            item.update(status=doc['status'],products=len(doc['products']),pages=doc['pages'],
                        elapsed_seconds=round(time.monotonic()-start,3))
            write(output/(ident+'.json'),doc)
            try:
                if item['kind'] == 'no_stamp':
                    assert doc['has_stamp'] is False and doc['status'] == 'no_stamp', 'No-stamp gate failed'
                    assert doc['products'] == [] and doc['recognition']['products'] == [], 'Unstamped business extraction'
                else:
                    assert doc['has_stamp'] is True and doc['status'] == 'pending', f"Expected pending; got {doc['status']}"
                    compare_rows(doc['products'], truth[item['kind']])
                    assert all(p['original'] == p['values'] for p in doc['products']), 'Raw and initial working values differ'
                if name == 'feedback.pdf':
                    assert doc['pages'] == 2, 'Missing PDF page including residual arc'
                    assert [p['values']['source_page'] for p in doc['products']] == [1,1]
                assert not any('填报机构' in warning and ('未能唯一识别' in warning or '须填写' in warning)
                               for warning in doc.get('warnings', [])), 'Retired institution warning shown'
                assert doc['pages'] > 0
                for page in range(1,doc['pages']+1):
                    code,headers,data = client.request('GET',f'/api/documents/{ident}/pages/{page}.png')
                    assert code == 200 and headers['Content-Type'] == 'image/png'
                    with Image.open(io.BytesIO(data)) as img:
                        assert img.format == 'PNG' and min(img.size)>0
                        img.verify()
                code,_,raw = client.request('GET',f'/api/documents/{ident}/download')
                assert code == 200 and hashlib.sha256(raw).hexdigest() == expected_sha[name]
                item['passed'] = True
            except Exception as exc:
                item['error'] = str(exc) or type(exc).__name__
            print(name, item['status'], item['products'], 'PASS' if item['passed'] else item['error'], flush=True)
            write(output/'scores.json',report)
    listed = client.api('GET','results')
    all_product_ids = [p['id'] for it in items.values() if 'id' in it
                       for p in client.api('GET','documents/'+it['id'])['products']]
    assert sorted(r['id'] for r in listed['rows']) == sorted(all_product_ids)
    assert client.ledger() == baseline, 'Upload/recognition changed the unreviewed ledger'
    report.update(passed=all(i['passed'] for i in items.values()),total=len(items),
                  count_passed=sum(i['passed'] for i in items.values()),unreviewed_ledger_unchanged=True)
    write(output/'scores.json',report)
    return report['passed']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cases', nargs='+')
    args = parser.parse_args()
    raise SystemExit(0 if run(args.dataset,args.output,args.cases) else 1)
