"""Independent NAS repository for due-diligence originals, product reviews and the XLS ledger."""
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import tempfile
import unicodedata
import uuid

from .domain import name_key
from .repo_registry_xls import FIELDS, export_rows, initial_review_metadata, initial_rows, verify_export

BEIJING = timezone(timedelta(hours=8))
MAX_FILE = 16 * 1024 * 1024
EXTENSIONS = {'.xls', '.xlsx', '.doc', '.docx', '.png', '.jpg', '.pdf'}


class RepoVersionError(ValueError):
    """The selected row, ledger slot or processing claim has changed."""

    def __init__(self, message, code='VERSION_CONFLICT', items=None):
        super().__init__(message)
        self.code, self.items = code, items


ConflictError = RepoVersionError


def _stamp():
    return datetime.now(BEIJING).isoformat(timespec='microseconds')


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _text(value, key, limit=32767):
    if not isinstance(value, str) or len(value.encode('utf-16le')) > 2*limit or '\x00' in value:
        raise ValueError(f'{key}须为有效文本且不超过{limit}字')
    return value


def _values(raw, pages):
    if not isinstance(raw, dict) or set(raw) - set(FIELDS):
        raise ValueError('产品字段无效')
    values = {}
    for field in FIELDS:
        if field == 'holders':
            holders = raw.get(field, [])
            if not isinstance(holders, list) or len(holders) > 5:
                raise ValueError('委托人须按G至K列提供，最多五格')
            values[field] = [_text(h, field) for h in holders] + [''] * (5 - len(holders))
        elif field == 'source_page':
            page = raw.get(field, 1)
            if type(page) is not int or not 1 <= page <= pages:
                raise ValueError('来源页必须位于本文件实际页数内')
            values[field] = page
        else:
            value = raw.get(field, '')
            if field in ('row_number', 'scale_yi') and type(value) in (int, float):
                value = _dump(value)
            values[field] = _text(value, field)
    return values


def _approval_fields(values):
    # Validate a view of the text. Originals, corrections and XLS retain the submitted representation.
    def normalized(key):
        return unicodedata.normalize('NFKC', values[key]).strip()

    missing = {'', '无', '未知', '不详', '未填写', '待补', '-', '--', '—', '/', 'n/a'}
    issues = []
    for key, label in (('product_name', '产品全称'), ('contact_name', '联系人')):
        if normalized(key).casefold() in missing:
            issues.append(f'{label}须填写')
    flag = normalized('active_management')
    if flag not in ('是', '否'):
        issues.append('是否主动管理须明确为是或否')
    elif flag == '否' and normalized('actual_manager').casefold() in missing:
        issues.append('非主动管理须填写实际管理人')
    scale = normalized('scale_yi')
    if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]+)(?:\s*亿元)?', scale):
        issues.append('产品规模须为明确的非负数字（亿元）')
    phone = normalized('contact_phone')
    # Country/area codes and printed separators are allowed. OCR substitutions,
    # multiple candidate numbers and punctuation-only cells require human correction.
    phone = re.sub(r'[‐‑–—]', '-', phone)
    if (len(phone) > 160 or not 3 <= len(re.findall(r'[0-9]', phone)) <= 30
            or not re.fullmatch(r'\+?(?:[0-9]+[ -]*(?=\())?(?:\([0-9]+\)[ -]*)?[0-9]+(?:[ -][0-9]+)*', phone)):
        issues.append('联系电话须为明确的数字号码，可保留区号和连字符')
    if issues:
        raise ValueError('；'.join(issues))


SCHEMA = (
    'CREATE TABLE baseline(id INTEGER PRIMARY KEY CHECK(id=1),sha256 TEXT NOT NULL,source BLOB NOT NULL,last_row INTEGER NOT NULL)',
    'CREATE TABLE initial_rows(number INTEGER PRIMARY KEY,name_key TEXT NOT NULL,values_json TEXT NOT NULL)',
    'CREATE INDEX initial_name ON initial_rows(name_key)',
    '''CREATE TABLE documents(id TEXT PRIMARY KEY,filename TEXT NOT NULL,sha256 TEXT NOT NULL,ext TEXT NOT NULL,
        status TEXT NOT NULL,created_at TEXT NOT NULL,institution TEXT NOT NULL DEFAULT '',pages INTEGER NOT NULL DEFAULT 0,
        has_stamp INTEGER NOT NULL DEFAULT 0,recognition TEXT,error TEXT,worker TEXT)''',
    'CREATE INDEX queue ON documents(status,created_at,id)',
    '''CREATE TABLE products(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),origin TEXT NOT NULL,
        version INTEGER NOT NULL,status TEXT NOT NULL,institution TEXT NOT NULL,original TEXT NOT NULL,values_json TEXT NOT NULL,
        operator TEXT NOT NULL DEFAULT '',reviewed_at TEXT,ledger_row INTEGER)''',
    'CREATE INDEX product_docs ON products(document_id)',
    '''CREATE TABLE revisions(id INTEGER PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id),
        version INTEGER NOT NULL,action TEXT NOT NULL,at TEXT NOT NULL,institution TEXT NOT NULL,operator TEXT NOT NULL,
        values_json TEXT NOT NULL,ledger_row INTEGER,note TEXT NOT NULL,UNIQUE(product_id,version))''',
    '''CREATE TABLE ledger(number INTEGER PRIMARY KEY,institution_key TEXT NOT NULL,product_key TEXT NOT NULL,
        revision_id INTEGER NOT NULL REFERENCES revisions(id),UNIQUE(institution_key,product_key))''',
)

SCHEMA_VERSION = 3
OLD_INSTITUTION_WARNING = '填报机构未能唯一识别，请对照原件'


def _upgrade_names(con):
    # Keep physical workbook slots and every historical revision. Two existing
    # slots with the same name remain separate overwrite targets.
    con.execute('CREATE TABLE ledger_v3(number INTEGER PRIMARY KEY,institution_key TEXT NOT NULL, '
                'product_key TEXT NOT NULL,revision_id INTEGER NOT NULL REFERENCES revisions(id))')
    con.execute('INSERT INTO ledger_v3 SELECT number,institution_key,product_key,revision_id FROM ledger')
    con.execute('DROP TABLE ledger')
    con.execute('ALTER TABLE ledger_v3 RENAME TO ledger')
    con.execute('CREATE INDEX ledger_name ON ledger(product_key)')
    con.execute('CREATE INDEX ledger_revision ON ledger(revision_id)')
    con.execute('CREATE INDEX approval_history ON revisions(product_id,action)')
    con.execute('CREATE TABLE review_commits(actor TEXT NOT NULL,request_id TEXT NOT NULL,'
                'signature TEXT NOT NULL,response TEXT NOT NULL,PRIMARY KEY(actor,request_id))')
    con.execute('PRAGMA user_version=3')


def migrate_registry(root, template_path, backup_path=None):
    """Upgrade an existing registry in one transaction after a consistent backup."""
    db = Path(root).resolve()/'repo_registry'/'registry.sqlite3'
    uri = db.as_uri()+'?mode=rw'
    with closing(sqlite3.connect(uri,uri=True,timeout=15)) as con, con:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN IMMEDIATE')
        version = con.execute('PRAGMA user_version').fetchone()[0]
        if version not in (1, 2, SCHEMA_VERSION):
            raise RuntimeError('只支持现有 schema 1/2 回购入库仓储升级')
        baseline = con.execute('SELECT sha256,source FROM baseline WHERE id=1').fetchone()
        digest = hashlib.sha256(Path(template_path).read_bytes()).hexdigest()
        if not baseline or hashlib.sha256(baseline[1]).hexdigest()!=digest or baseline[0]!=digest:
            raise RuntimeError('初始清单摘要不符，未迁移')
        if version == SCHEMA_VERSION:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_commits'").fetchone():
                raise RuntimeError('目标库的复核记录结构不完整')
            return None
        with closing(sqlite3.connect(':memory:')) as expected:
            for statement in SCHEMA:
                expected.execute(statement)
            for name, sql in expected.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL"):
                actual = con.execute('SELECT sql FROM sqlite_master WHERE name=?',(name,)).fetchone()
                if not actual or ''.join(actual[0].split())!=''.join(sql.split()):
                    raise RuntimeError('旧表结构不符，已保留原数据库：'+name)
        if con.execute("SELECT 1 FROM sqlite_master WHERE tbl_name='ledger' AND type IN ('index','trigger') AND sql IS NOT NULL").fetchone():
            raise RuntimeError('原 ledger 含自定义索引或触发器，须先核对再迁移')
        if con.execute('PRAGMA integrity_check').fetchone()!=('ok',) or con.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('原数据库未通过完整性校验')
        if version==2:
            book = con.execute('SELECT source,sha256 FROM ledger_workbook WHERE id=1').fetchone()
            if not book or hashlib.sha256(book[0]).hexdigest()!=book[1]:
                raise RuntimeError('当前有效工作簿摘要不符')
        backup = Path(backup_path).resolve() if backup_path else db.with_name('registry.before-v3-'+uuid.uuid4().hex+'.sqlite3')
        fd = os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        os.close(fd)
        try:
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(backup)) as saved:
                source.backup(saved)
                if saved.execute('PRAGMA integrity_check').fetchone()!=('ok',) or saved.execute('PRAGMA user_version').fetchone()!=(version,):
                    raise RuntimeError('迁移备份校验失败')
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        if version==1:
            con.execute('CREATE TABLE ledger_workbook(id INTEGER PRIMARY KEY CHECK(id=1),source BLOB NOT NULL,sha256 TEXT NOT NULL)')
            RepoStore._persist_ledger(con)
        _upgrade_names(con)
        if con.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('迁移后外键校验失败，已回滚')
    return backup


class RepoStore:
    """Serialize claims and product CAS writes; publish verified XLS bytes in the approval transaction."""
    def __init__(self, root, template_path):
        self.root = Path(root).resolve() / 'repo_registry'
        self.root.mkdir(parents=True, exist_ok=True)
        self.files = self.root / 'originals'
        self.files.mkdir(exist_ok=True)
        self.db = self.root / 'registry.sqlite3'
        if not self.db.exists() and (any(self.files.iterdir()) or
                any(Path(str(self.db)+suffix).exists() for suffix in ('-wal','-shm','-journal'))):
            raise RuntimeError('已有原件或数据库日志，不能按空库重新建账')
        self.worker_id = uuid.uuid4().hex
        with self.connection(write=True) as con:
            version = con.execute('PRAGMA user_version').fetchone()[0]
            if version in (1, 2):
                raise RuntimeError('现有回购库须先备份并执行 migrate 升级至 schema 3')
            if version not in (0, SCHEMA_VERSION):
                raise RuntimeError('不支持的回购仓储版本')
            template = Path(template_path).read_bytes()
            digest = hashlib.sha256(template).hexdigest()
            self.baseline_metadata = initial_review_metadata(template)
            self.baseline_hash = digest
            if version == 0:
                rows, last_row = initial_rows(template)
                for statement in SCHEMA:
                    con.execute(statement)
                con.execute('INSERT INTO baseline VALUES (1,?,?,?)', (digest, template, last_row))
                con.executemany('INSERT INTO initial_rows VALUES (?,?,?)',
                                [(n, name_key(v['product_name']), _dump(v)) for n,v in rows])
            elif con.execute('SELECT sha256 FROM baseline WHERE id=1').fetchone()[0] != digest:
                raise RepoVersionError('原始清单已变化，不能替换已经登记的基线')

            if version == 0:
                con.execute('CREATE TABLE ledger_workbook(id INTEGER PRIMARY KEY CHECK(id=1), '
                            'source BLOB NOT NULL, sha256 TEXT NOT NULL)')
                con.execute('INSERT INTO ledger_workbook VALUES (1,?,?)',(template,digest))
                _upgrade_names(con)

    @contextmanager
    def connection(self, write=False):
        con = sqlite3.connect(self.db, timeout=15)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys=ON')
        try:
            con.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield con
            con.commit()
        finally:
            con.close()

    @staticmethod
    def _summaries(con, ident=None):
        query = """SELECT d.id,d.filename,d.ext,d.sha256,d.status,d.created_at,d.institution,
                          d.pages,d.has_stamp,d.error,json_extract(d.recognition,'$.warnings') AS warnings,
                          (SELECT count(*) FROM products p WHERE p.document_id=d.id) AS product_count
                     FROM documents d"""
        where = ' WHERE d.id=?' if ident is not None else ''
        docs = []
        for r in con.execute(query + where + ' ORDER BY d.created_at DESC,d.rowid DESC', (ident,) if where else ()):
            doc = dict(r)
            doc['has_stamp'] = bool(doc['has_stamp'])
            doc['warnings'] = [w for w in json.loads(doc['warnings'] or '[]') if w!=OLD_INSTITUTION_WARNING]
            docs.append(doc)
        return docs

    @classmethod
    def _doc(cls, con, ident):
        docs = cls._summaries(con, ident)
        if not docs:
            raise KeyError(ident)
        return docs[0]

    @staticmethod
    def _row(record):
        row = dict(record)
        row['original'] = json.loads(row['original'])
        row['values'] = json.loads(row.pop('values_json'))
        row['source_page'] = row['values']['source_page']
        return row

    @staticmethod
    def _candidates(con):
        by_name = {}
        for r in con.execute('SELECT i.* FROM initial_rows i LEFT JOIN ledger l ON l.number=i.number '
                             'WHERE l.number IS NULL ORDER BY i.number'):
            values = json.loads(r['values_json'])
            by_name.setdefault(r['name_key'], []).append(dict(row=r['number'],product_name=values['product_name'],values=values))
        return by_name

    def _products(self, con, ident=None):
        by_name = self._candidates(con)
        effective = set()
        for slot in con.execute('SELECT r.product_id,r.version '
                                'FROM ledger l JOIN revisions r ON r.id=l.revision_id'):
            effective.add((slot['product_id'], slot['version']))
        sql = 'SELECT p.*,d.filename FROM products p JOIN documents d ON d.id=p.document_id'
        if ident is not None:
            sql += ' WHERE p.document_id=?'
        rows = []
        for record in con.execute(sql+' ORDER BY d.created_at DESC,p.rowid', (ident,) if ident is not None else ()):
            row = self._row(record)
            row['is_effective'] = (row['id'], row['version']) in effective
            product = name_key(row['values']['product_name'])
            row['initial_candidates'] = by_name.get(product, [])
            rows.append(row)
        return rows

    def _get(self, con, ident):
        doc = self._doc(con, ident)
        recognition = con.execute('SELECT recognition FROM documents WHERE id=?',(ident,)).fetchone()[0]
        doc['recognition'] = json.loads(recognition) if recognition else None
        if doc['recognition'] and 'warnings' in doc['recognition']:
            doc['recognition']['warnings'] = [w for w in doc['recognition']['warnings'] if w!=OLD_INSTITUTION_WARNING]
        doc['products'] = self._products(con, ident)
        by_id = {row['id']:row for row in doc['products']}
        for row in by_id.values():
            row['history'] = []
        for record in con.execute('SELECT r.* FROM revisions r JOIN products p ON r.product_id=p.id '
                                  "WHERE p.document_id=? AND r.action IN ('save','approve','reject') ORDER BY r.id", (ident,)):
            item = dict(record)
            item['values'] = json.loads(item.pop('values_json'))
            by_id[item['product_id']]['history'].append(item)
        return doc

    def get(self, ident):
        with self.connection() as con:
            return self._get(con, ident)

    def list(self):
        with self.connection() as con:
            return {'documents':self._summaries(con), 'rows':self._products(con)}

    def path(self, ident):
        with self.connection() as con:
            doc = self._doc(con, ident)
            return self.files / (doc['sha256'] + doc['ext'])

    def preview_dir(self, ident):
        with self.connection() as con:
            self._doc(con, ident)
        path = self.root / 'previews' / ident
        path.mkdir(parents=True, exist_ok=True)
        return path

    def ingest(self, data, filename):
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_FILE:
            raise ValueError('请选择16MiB以内的非空原件')
        filename = _text(filename,'文件名',250).replace('\\','/').rsplit('/',1)[-1]
        ext = Path(filename).suffix.lower()
        if ext not in EXTENSIONS or any(ord(c)<32 for c in filename):
            raise ValueError('文件名或扩展名无效')
        ident = uuid.uuid4().hex
        digest = hashlib.sha256(data).hexdigest()
        path = self.files / (digest + ext)
        with self.connection(write=True) as con:
            if not path.exists():
                tmp = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.files, delete=False) as f:
                        tmp = Path(f.name)
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, path)
                finally:
                    if tmp is not None:
                        tmp.unlink(missing_ok=True)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RepoVersionError('已存原件摘要不一致')
            con.execute('INSERT INTO documents(id,filename,sha256,ext,status,created_at) VALUES (?,?,?,?,?,?)',
                        (ident,filename,digest,ext,'queued',_stamp()))
            return self._get(con,ident)

    def claim(self):
        with self.connection(write=True) as con:
            doc = con.execute("SELECT * FROM documents WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
            if not doc:
                return None
            con.execute("UPDATE documents SET status='processing',worker=?,error=NULL WHERE id=?", (self.worker_id,doc['id']))
            return dict(id=doc['id'],filename=doc['filename'],path=str(self.files/(doc['sha256']+doc['ext'])))

    def recover(self):
        with self.connection(write=True) as con:
            return con.execute("UPDATE documents SET status='queued',worker=NULL WHERE status='processing'").rowcount

    def _processing(self,con,ident):
        self._doc(con,ident)
        record = con.execute('SELECT status,worker FROM documents WHERE id=?',(ident,)).fetchone()
        if record['status'] != 'processing' or record['worker'] != self.worker_id:
            raise RepoVersionError('识别任务已变化，请刷新')

    def fail(self,ident,message):
        with self.connection(write=True) as con:
            self._processing(con,ident)
            con.execute("UPDATE documents SET status='failed',worker=NULL,error=? WHERE id=?",(str(message)[:2000],ident))
            return self._get(con,ident)

    def complete(self,ident,result):
        if not isinstance(result,dict):
            raise ValueError('无效的识别结果')
        products, pages = result.get('products'), result.get('pages')
        if type(pages) is not int or not 1 <= pages <= 999 or not isinstance(products,list) or len(products)>10000:
            raise ValueError('识别页数或产品集合无效')
        status = result.get('status')
        stamp = result.get('has_stamp')
        if status is not None:
            if status not in ('no_stamp','pending','unrecognized'):
                raise ValueError('无法确定文档验章结果')
            if stamp is not None and (type(stamp) is not bool or stamp != (status!='no_stamp')):
                raise ValueError('验章状态不一致')
            stamp = status != 'no_stamp'
        if type(stamp) is not bool:
            raise ValueError('缺少文件验章结果')
        if not stamp:
            result = dict(result,products=[])
        warnings = result.get('warnings', [])
        if not isinstance(warnings, list) or not all(isinstance(w,str) for w in warnings):
            raise ValueError('识别提示须为文本列表')
        institution = _text(result.get('institution',''),'机构',500)
        with self.connection(write=True) as con:
            self._processing(con,ident)
            state = ('pending' if products else 'unrecognized') if stamp else 'no_stamp'
            con.execute('UPDATE documents SET status=?,worker=NULL,institution=?,pages=?,has_stamp=?,recognition=? '
                        'WHERE id=?',(state,institution,pages,stamp,_dump(result),ident))
            if stamp:
                for raw in products:
                    self._insert(con,ident,raw,pages,institution,'recognition')
            return self._get(con,ident)

    @staticmethod
    def _insert(con, ident, raw, pages, institution, origin):
        values = _values(raw,pages)
        product = uuid.uuid4().hex
        con.execute("INSERT INTO products(id,document_id,origin,version,status,institution,original,values_json) "
                    "VALUES (?,?,?,1,'pending',?,?,?)",(product,ident,origin,institution,_dump(raw),_dump(values)))
        con.execute('INSERT INTO revisions(product_id,version,action,at,institution,operator,values_json,note) '
                    "VALUES (?,1,?,?,?,'',?,'')",(product,origin,_stamp(),institution,_dump(values)))

    @staticmethod
    def _refresh_status(con, docid):
        states = {r[0] for r in con.execute('SELECT DISTINCT status FROM products WHERE document_id=?',(docid,))}
        state = next(iter(states)) if len(states) == 1 else ('partial' if 'pending' in states else 'completed')
        con.execute('UPDATE documents SET status=? WHERE id=?',(state,docid))

    def add_product(self, docid, values, institution=''):
        with self.connection(write=True) as con:
            doc = self._doc(con,docid)
            if not doc['has_stamp'] or doc['status'] in ('queued','processing','failed','no_stamp'):
                raise RepoVersionError('只有已完成验章并检出印记的原件能补录产品')
            self._insert(con,docid,values,doc['pages'],doc['institution'],'manual')
            self._refresh_status(con,docid)
            return self._get(con,docid)

    @staticmethod
    def _envelope(payload):
        if not isinstance(payload,dict):
            raise ValueError('复核请求须为对象')
        rows = payload.get('items')
        if not isinstance(rows,list) or not rows:
            raise ValueError('请至少选择一个产品')
        mode = payload.get('mode','single' if len(rows)==1 else 'batch')
        if mode not in ('single','batch') or mode=='single' and len(rows)!=1:
            raise ValueError('单笔复核每次只能选择一个产品')
        operator = _text(payload.get('operator',''),'经办',200).strip()
        if not operator:
            raise ValueError('复核通过前请填写经办人姓名')
        for row in rows:
            if not isinstance(row,dict) or any(not isinstance(row.get(k),str) or not re.fullmatch('[0-9a-f]{32}',row[k])
                                               for k in ('document_id','product_id')):
                raise ValueError('请选择有效的文件及产品行')
            if type(row.get('version')) is not int or row['version'] < 1:
                raise ValueError('产品版本须为正整数')
        if len({row['product_id'] for row in rows}) != len(rows):
            raise ValueError('同一来源产品不可重复勾选')
        return rows,mode,operator

    @staticmethod
    def _live_rows(con, column, value):
        # Only these two fixed queries locate effective revision snapshots.
        where = {'name':'l.product_key=?','owner':'r.product_id=?'}[column]
        rows = con.execute('SELECT l.number,l.revision_id,r.product_id,r.at,r.operator,r.values_json,d.filename '
                           'FROM ledger l JOIN revisions r ON r.id=l.revision_id '
                           'JOIN products p ON p.id=r.product_id JOIN documents d ON d.id=p.document_id WHERE '
                           +where+' ORDER BY l.number',(value,))
        candidates = []
        for row in rows:
            values = json.loads(row['values_json'])
            candidates.append(dict(row=row['number'],revision_id=row['revision_id'],product_id=row['product_id'],
                                   source='review',product_name=values['product_name'],values=values,
                                   reviewed_at=row['at'],operator=row['operator'],filename=row['filename']))
        return candidates

    def _named_rows(self, con, key):
        candidates = self._live_rows(con,'name',key)
        for r in con.execute('SELECT i.number,i.values_json FROM initial_rows i LEFT JOIN ledger l ON i.number=l.number '
                             'WHERE i.name_key=? AND l.number IS NULL ORDER BY i.number',(key,)):
            vals = json.loads(r['values_json'])
            at,operator = self.baseline_metadata[r['number']]
            candidates.append(dict(row=r['number'],revision_id=None,product_id=None,source='baseline',
                                   product_name=vals['product_name'],values=vals,reviewed_at=at,operator=operator,
                                   filename='初始手工清单'))
        return sorted(candidates,key=lambda c:c['row'])

    def _plan(self, con, rows, mode, operator):
        plans, originals = [], {}
        for item in rows:
            docid, product, version = item['document_id'],item['product_id'],item['version']
            plan = dict(document_id=docid,product_id=product,version=version,product_name='',status='invalid',
                        message='',check_token='',candidates=[],own_row=None)
            plans.append(plan)
            record = con.execute('SELECT p.*,d.has_stamp,d.pages,d.sha256,d.ext,d.status AS doc_status FROM products p '
                                 'JOIN documents d ON d.id=p.document_id WHERE p.id=? AND d.id=?',(product,docid)).fetchone()
            if not record:
                plan.update(message='该来源产品已不存在，请刷新',code='VERSION_CONFLICT')
                continue
            current = json.loads(record['values_json'])
            plan['product_name'] = current.get('product_name','')
            if version!=record['version']:
                plan.update(message='产品版本已变化，请刷新后重新核对',code='VERSION_CONFLICT')
                continue
            try:
                edits = item.get('values',{})
                if not isinstance(edits,dict):
                    raise ValueError('产品修改值须为对象')
                values = _values({**current,**edits},record['pages'])
                plan.update(values=values,product_name=values['product_name'])
                if not record['has_stamp'] or record['doc_status'] in ('queued','processing','failed','no_stamp'):
                    raise ValueError('原件尚未完成识别或未检出印章')
                if mode=='batch' and record['status']!='pending':
                    raise ValueError('批量只处理待复核产品')
                _approval_fields(values)
                filekey = (record['sha256'],record['ext'])
                if filekey not in originals:
                    f = self.files/(''.join(filekey))
                    try:
                        originals[filekey] = f.is_file() and not f.is_symlink() and hashlib.sha256(f.read_bytes()).hexdigest()==filekey[0]
                    except OSError:
                        originals[filekey] = False
                if not originals[filekey]:
                    raise ValueError('原件缺失或内容已变化，请先核对来源')
                key = name_key(values['product_name'])
                candidates = self._named_rows(con,key)
                own = self._live_rows(con,'owner',product)
                if len(own)>1:
                    raise ValueError('该来源占有多条有效清单行，请先人工核对历史行')
                if own:
                    plan['own_row'] = own[0]['row']
                else:
                    history = con.execute("SELECT values_json FROM revisions WHERE product_id=? AND action='approve' "
                                          "ORDER BY version DESC LIMIT 1",(product,)).fetchone()
                    if history and (mode=='batch' or not candidates or
                                    name_key(json.loads(history[0])['product_name'])!=key):
                        raise ValueError('此来源原有的清单行已被替换，请单笔核对原行；不能自动改名或另增')
                if own and name_key(own[0]['product_name'])!=key:
                    if candidates:
                        raise ValueError('更正后的名称已有其他有效行，请返回单笔核对原行与目标行')
                    status, candidates = 'rename', own
                    message = '确认沿用原清单行更正产品名称'
                elif candidates:
                    status, message = 'overwrite','该产品全称已入库，是否覆盖？'
                    if own and len(candidates)>1:
                        message += f' 本来源已绑定第{own[0]["row"]}行，仅可更新该行。'
                else:
                    status, message = 'new','可新增入库'
                target_versions = [(c['row'],c['revision_id'] if c['source']=='review' else self.baseline_hash) for c in candidates]
                fingerprint = json.dumps([docid,product,version,mode,operator,values,status,plan['own_row'],target_versions],
                                         ensure_ascii=False,sort_keys=True,separators=(',',':'))
                plan.update(status=status,message=message,candidates=candidates,
                            check_token=hashlib.sha256(fingerprint.encode()).hexdigest())
            except ValueError as exc:
                plan.update(message=str(exc),code='INVALID_PRODUCT')
        # A new name must not be silently claimed twice within one confirmation.
        names = Counter(name_key(p['product_name']) for p in plans)
        fixed_targets = Counter(p['candidates'][0]['row'] for p in plans if len(p['candidates'])==1)
        for plan in plans:
            if plan['status']=='invalid':
                continue
            if names[name_key(plan['product_name'])]>1:
                plan.update(status='invalid',message='本批含同名产品，请分别核对',code='BATCH_COLLISION',check_token='')
            elif len(plan['candidates'])==1 and fixed_targets[plan['candidates'][0]['row']]>1:
                plan.update(status='invalid',message='本批多项指向同一清单行，请移出冲突项',code='BATCH_COLLISION',check_token='')
        return plans

    def preview_reviews(self,payload):
        rows,mode,operator = self._envelope(payload)
        with self.connection() as con:
            return {'items':self._plan(con,rows,mode,operator)}

    def _publish_reviews(self,con,rows,mode,operator,legacy=False):
        plans = self._plan(con,rows,mode,operator)
        chosen = set()
        for item,plan in zip(rows,plans):
            if plan.get('code')=='VERSION_CONFLICT':
                raise RepoVersionError(plan['message'],items=plans)
            if plan['status']=='invalid':
                if item.get('check_token') and plan.get('code')!='BATCH_COLLISION':
                    raise RepoVersionError(plan['message'],items=plans)
                raise ValueError(plan['message'])
            if legacy and (plan['status']!='new' or item.get('target_row') is not None):
                raise RepoVersionError('同名或已有绑定，须重新预检并明确确认覆盖的行','REVIEW_REQUIRED',plans)
            if not legacy and item.get('check_token')!=plan['check_token']:
                raise RepoVersionError('有效清单或填写内容已变化，请重新预检',items=plans)
            target = item.get('target_row')
            if plan['status']=='new':
                if target is not None:
                    raise RepoVersionError('新产品不能指定原清单行',items=plans)
                continue
            if type(target) is not int or target not in {c['row'] for c in plan['candidates']}:
                raise RepoVersionError('请选择明确的同名清单行并确认覆盖','REVIEW_REQUIRED',plans)
            if plan['own_row'] is not None and target!=plan['own_row']:
                raise RepoVersionError('此来源的有效行应沿用原清单行',items=plans)
            if target in chosen:
                raise ValueError('本批多个产品不能覆盖同一清单行')
            chosen.add(target)

        stamp = _stamp()
        result = []
        last = con.execute('SELECT max(last_row,coalesce((SELECT max(number) FROM ledger),0)) FROM baseline WHERE id=1').fetchone()[0]
        if last+sum(p['status']=='new' for p in plans)>65536:
            raise ValueError('已达到XLS行数上限')
        for item,plan in zip(rows,plans):
            operation = plan['status']
            number = item.get('target_row')
            if operation=='new':
                last += 1
                number = last
            rowid = plan['product_id']
            version = plan['version'] + 1
            encoded = _dump(plan['values'])
            institution = con.execute('SELECT institution FROM products WHERE id=?',(rowid,)).fetchone()[0]
            previous = next((c for c in plan['candidates'] if c['row']==number),None)
            rev = con.execute("INSERT INTO revisions(product_id,version,action,at,institution,operator,values_json,ledger_row,note) "
                              "VALUES (?,?,'approve',?,?,?,?,?,?)",
                              (rowid,version,stamp,institution,operator,encoded,number,_text(item.get('note',''),'备注',2000))).lastrowid
            if operation=='new' or previous['source']=='baseline':
                con.execute("INSERT INTO ledger(number,institution_key,product_key,revision_id) VALUES (?,'',?,?)",
                            (number,name_key(plan['product_name']),rev))
            else:
                con.execute('UPDATE ledger SET product_key=?,revision_id=? WHERE number=?',
                            (name_key(plan['product_name']),rev,number))
            con.execute("UPDATE products SET values_json=?,status='approved',version=?,operator=?,reviewed_at=?,ledger_row=? WHERE id=?",
                        (encoded,version,operator,stamp,number,rowid))
            result.append(dict(document_id=plan['document_id'],product_id=rowid,version=version,row=number,
                               operation=operation,revision_id=rev,previous_source=previous['source'] if previous else None,
                               previous_revision_id=previous['revision_id'] if previous else None))
        for docid in {p['document_id'] for p in plans}:
            self._refresh_status(con,docid)
        self._persist_ledger(con)
        return {'count':len(result),'reviewed_at':stamp,'items':result}

    def commit_reviews(self,payload,actor=''):
        rows,mode,operator = self._envelope(payload)
        request_id = payload.get('request_id')
        if not isinstance(request_id,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}',request_id):
            raise ValueError('请提供有效的本次提交编号')
        signature = hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':'),
                                              allow_nan=False).encode()).hexdigest()
        with self.connection(write=True) as con:
            prior = con.execute('SELECT signature,response FROM review_commits WHERE actor=? AND request_id=?',(actor,request_id)).fetchone()
            if prior:
                if signature!=prior['signature']:
                    raise RepoVersionError('同一提交编号的内容已变化','IDEMPOTENCY_CONFLICT')
                return json.loads(prior['response'])
            receipt = self._publish_reviews(con,rows,mode,operator)
            receipt['request_id'] = request_id
            con.execute('INSERT INTO review_commits VALUES (?,?,?,?)',(actor,request_id,signature,_dump(receipt)))
            return receipt

    def review(self,docid,rowid,payload):
        if not isinstance(payload,dict) or payload.get('action') not in ('save','approve','reject'):
            raise ValueError('请选择保存、通过或驳回')
        action = payload['action']
        with self.connection(write=True) as con:
            doc = self._doc(con,docid)
            record = con.execute('SELECT * FROM products WHERE document_id=? AND id=?',(docid,rowid)).fetchone()
            if not record:
                raise KeyError(rowid)
            if type(payload.get('version')) is not int or payload['version'] != record['version']:
                raise RepoVersionError('产品行版本已变化，请刷新后复核')
            if action=='approve':
                items,mode,operator = self._envelope({'operator':payload.get('operator'),'items':[
                    dict(document_id=docid,product_id=rowid,version=record['version'],values=payload.get('values',{}),
                         note=payload.get('note',''),target_row=payload.get('initial_row'))]})
                self._publish_reviews(con,items,mode,operator,legacy=True)
                return self._get(con,docid)
            edits = payload.get('values',{})
            if not isinstance(edits,dict):
                raise ValueError('修改值须为对象')
            values = _values({**json.loads(record['values_json']),**edits},doc['pages'])
            operator = _text(payload.get('operator',''),'经办',200).strip()
            note = _text(payload.get('note',''),'备注',2000)
            version = record['version']+1
            encoded = _dump(values)
            con.execute('INSERT INTO revisions(product_id,version,action,at,institution,operator,values_json,ledger_row,note) '
                        'VALUES (?,?,?,?,?,?,?,NULL,?)',
                        (rowid,version,action,_stamp(),record['institution'],operator,encoded,note))
            con.execute('UPDATE products SET values_json=?,status=?,version=?,operator=?,reviewed_at=NULL,ledger_row=NULL WHERE id=?',
                        (encoded,'pending' if action=='save' else 'rejected',version,operator,rowid))
            self._refresh_status(con,docid)
            return self._get(con,docid)

    @staticmethod
    def _persist_ledger(con):
        template = con.execute('SELECT source FROM baseline WHERE id=1').fetchone()[0]
        updates = [(r[0],json.loads(r[1]),r[2],r[3]) for r in con.execute(
            'SELECT l.number,r.values_json,r.at,r.operator FROM ledger l JOIN revisions r ON r.id=l.revision_id ORDER BY l.number')]
        try:
            blob = export_rows(template,updates)
            verify_export(template,updates,blob)
        except Exception as exc:
            raise RuntimeError('生成或校验清单失败，本次审批未提交') from exc
        digest = hashlib.sha256(blob).hexdigest()
        con.execute('INSERT INTO ledger_workbook VALUES (1,?,?) ON CONFLICT(id) DO UPDATE '
                    'SET source=excluded.source,sha256=excluded.sha256',(blob,digest))

    def export_ledger(self):
        with self.connection() as con:
            return con.execute('SELECT source FROM ledger_workbook WHERE id=1').fetchone()[0]


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='回购尽调有效清单迁移')
    parser.add_argument('action',choices=['migrate'])
    parser.add_argument('--data-dir',type=Path,required=True)
    parser.add_argument('--template',type=Path,required=True)
    parser.add_argument('--backup',type=Path)
    args = parser.parse_args()
    backup = migrate_registry(args.data_dir,args.template,args.backup)
    print('schema 3；迁移前备份：'+str(backup) if backup else '已为 schema 3')
