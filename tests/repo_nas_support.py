"""Independent wire client, physical A–O reader and isolated ledger fixture."""
import base64
import json
from pathlib import Path


FIELDS = ('row_number', 'product_name', 'scale_yi', 'active_management', 'actual_manager', 'advisor')
HEAD1 = ['编号', '产品全称\n（与前台名称一致）', '最新产品规模\n（亿元）', '管理人', '',
         '投资顾问（如有请填写名称，如无请填写无）', '持有比例超过20%的委托人名称及持有比例（穿透至底层）',
         '', '', '', '', '业务负责人及联系方式', '', '尽调时间', '经办']
HEAD2 = ['', '', '', '是否主动管理', '如非主动管理，请填写实际管理人', '', '', '', '', '', '',
         '联系人', '联系电话', '', '']
MERGES = {(0, 1, 3, 5), (0, 1, 11, 13), (0, 2, 0, 1), (0, 2, 1, 2), (0, 2, 2, 3),
          (0, 2, 5, 6), (0, 2, 6, 11), (0, 2, 13, 14), (0, 2, 14, 15)}
SYNTH = ['1', '模拟测试一号', '23', '否', '实际管理人甲', '无', '委托甲55%', '委托乙45%',
         '', '', '', '测试员', '010-00008001']


def physical(values):
    holders = values['holders']
    assert isinstance(holders, list) and len(holders) == 5, 'Need all five G–K source cells'
    return [*(values[k] for k in FIELDS), *holders, values['contact_name'], values['contact_phone']]


def values(cells, page=1):
    return {**dict(zip(FIELDS, cells[:6])), 'holders': list(cells[6:11]),
            'contact_name': cells[11], 'contact_phone': cells[12], 'source_page': page}


def read_ledger(blob):
    import xlrd
    assert blob.startswith(bytes.fromhex('D0CF11E0A1B11AE1'))
    book = xlrd.open_workbook(file_contents=blob, formatting_info=True)
    sheet = book.sheet_by_index(0)
    assert book.biff_version == 80 and sheet.ncols == 15, 'Export must be BIFF8 with physical columns A–O'
    assert sheet.row_values(0) == HEAD1 and sheet.row_values(1) == HEAD2, 'Two source header rows changed'
    assert set(sheet.merged_cells) >= MERGES, 'Header lost its row/column spans'
    def text(v):
        return str(int(v)) if isinstance(v,float) and v.is_integer() else str(v)
    return [[text(v) for v in sheet.row_values(r)] for r in range(2, sheet.nrows)]


def make_template(path, base_rows=(), decorated=False):
    import xlwt
    book = xlwt.Workbook()
    sheet = book.add_sheet('Sheet1')
    for r1,r2,c1,c2 in sorted(MERGES):
        sheet.write_merge(r1,r2-1,c1,c2-1,HEAD1[c1])
    for j in (3,4,11,12):
        sheet.write(1,j,HEAD2[j])
    for r,data in enumerate(base_rows,2):
        for c,value in enumerate(data):
            sheet.write(r,c,value)
    side=book.add_sheet('Sheet2')
    book.add_sheet('Sheet3')
    if decorated:
        sheet.col(1).width=8777
        sheet.col(12).width=5967
        side.col(1).width=7311
        fmt=xlwt.easyxf('font: bold on, colour dark_red; align: horiz center; borders: left thin, right thin;')
        side.write_merge(0,1,0,2,'保持不动的附表',fmt)
        side.write(2,1,'0078',fmt)
    book.save(str(path))


class Client:
    """Calls the production dispatcher with a real, test-owned session and store."""
    def __init__(self, app):
        self.app = app
        self.headers = {'Origin': app.origin, 'Content-Type': 'application/json'}

    def request(self, method, path, payload=None, headers=None):
        return self.app.handle(method, '/repo'+path, self.headers if headers is None else headers,
                               b'' if payload is None else json.dumps(payload).encode('utf-8'), 'qa-peer')

    def login(self, password):
        status, headers, raw = self.request('POST','/api/login',{'username':'admin','password':password})
        assert status == 200
        self.headers.update(Cookie=headers['Set-Cookie'].split(';')[0],
                            **{'X-CSRF-Token':json.loads(raw)['csrf_token']})
        return headers

    def api(self, method, path, payload=None, expected=200):
        code, headers, data = self.request(method, '/api/'+path,payload)
        if code != expected:
            raise AssertionError(f'{method} {path}: HTTP {code}, expected {expected}: {data[:200]!r}')
        assert 'application/json' in headers['Content-Type']
        return json.loads(data)

    def upload(self, path):
        return self.api('POST','documents', {'filename': path.name,
                        'file_base64': base64.b64encode(path.read_bytes()).decode('ascii')},201)

    def ledger(self):
        code, headers, blob = self.request('GET','/api/ledger.xls')
        assert code == 200 and 'application/vnd.ms-excel' in headers['Content-Type']
        return read_ledger(blob)


def application(root, template, password='isolated-repo-test-only', **kwargs):
    from icbc_review.repo_nas_auth import write_credentials
    from icbc_review.repo_nas_server import RepoApp
    root = Path(root)
    auth = root/'qa-auth.json'
    write_credentials(auth,password)
    # Acceptance runs as an HTTPS deployment; the code default is a loopback example.
    kwargs.setdefault('public_url', 'https://repo.example.test/repo')
    app = RepoApp(root/'data',auth,template,**kwargs)
    return app, Client(app)


if __name__ == '__main__':
    import argparse
    from datetime import datetime
    p = argparse.ArgumentParser(description='Independently decode a private browser download and compare A–O.')
    p.add_argument('file',type=Path)
    p.add_argument('oracle',type=Path)
    p.add_argument('--operator')
    p.add_argument('--reviewed-at')
    args=p.parse_args()
    assert bool(args.operator) == bool(args.reviewed_at)
    expected = [r+['',''] for r in json.loads(args.oracle.read_bytes())['real']]
    if args.operator:
        expected[0][13:] = [datetime.fromisoformat(args.reviewed_at).strftime('%Y-%m-%d %H:%M:%S'),args.operator]
    actual = read_ledger(args.file.read_bytes())
    assert len(actual)==len(expected)
    for i,row in enumerate(actual):
        for j,value in enumerate(row):
            assert value == expected[i][j], f'Export mismatch at {chr(65+j)}{i+3}'
    print('BIFF8: two header rows, two products, all 15 cells per product verified')
