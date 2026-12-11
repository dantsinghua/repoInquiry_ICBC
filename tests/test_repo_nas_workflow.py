"""Isolated authenticated API and BIFF8 ledger transitions, independent of OCR accuracy."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from tests.fixtures import png
from tests.repo_nas_support import Client, SYNTH, application, make_template, values
from tests.test_repo_nas_batch_review import entry, preflight, confirm_payload


class RepoNasAcceptance(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='repo-nas-acceptance-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        template = self.root/'baseline.xls'
        self.seed = [*SYNTH, '', '']
        make_template(template,[self.seed])
        self.clock = 1795104000.
        self.app,self.c = application(self.root,template,clock=lambda:self.clock)
        self.cookie = self.c.login('isolated-repo-test-only')['Set-Cookie']
        self.seq = 0

    def doc(self, names, institution='模拟资产管理甲', stamped=True, recognized=None):
        self.seq += 1
        f = self.root/f'qa-{self.seq}.png'
        f.write_bytes(png(self.seq))
        uploaded = self.c.upload(f)
        self.assertEqual(self.app.store.claim()['id'],uploaded['id'])
        products = []
        for i, title in enumerate(names,1):
            raw = list(SYNTH)
            raw[0],raw[1] = str(i),title
            products.append(dict(values(raw), **(recognized or {})))
        # The HTTP path and stores are real. Here only the completed recognition
        # result is seeded, so audit and collision tests don't depend on a model.
        return self.app.store.complete(uploaded['id'],dict(institution=institution,has_stamp=stamped,
                                                            products=products,pages=1))

    def review(self, doc, idx=0, action='approve', operator='测试经办', expected=200, **kwargs):
        row = doc['products'][idx]
        path = f"documents/{doc['id']}/products/{row['id']}/review"
        payload = dict(version=row['version'], action=action,operator=operator,
                       institution=row['institution'],values=row['values'])
        payload.update(kwargs)
        return self.c.api('POST',path,payload,expected)

    def test_session_cookie_scope_absolute_expiry_and_protected_attachments(self):
        flags = self.cookie.split('; ')
        for value in ('Secure','HttpOnly','SameSite=Strict','Path=/repo/','Max-Age=86400'):
            self.assertIn(value, flags)
        self.assertTrue(self.cookie.startswith('icbc_repo_session='))
        paths = ['/api/results','/api/ledger.xls','/api/documents/'+'a'*32+'/download',
                 '/api/documents/'+'a'*32+'/pages/1.png']
        for path in paths:
            self.assertEqual(self.c.request('GET',path,headers={})[0],401,path)
        self.clock += 86399
        self.assertTrue(self.c.api('GET','session')['authenticated'])
        self.clock += 1
        for path in paths:
            self.assertEqual(self.c.request('GET',path)[0],401,path)

    def test_csrf_origin_json_and_logout_are_specific_to_session(self):
        another = Client(self.app)
        another.login('isolated-repo-test-only')
        for headers,code in [({'Origin':'http://unrelated.invalid'},403),
                             ({'X-CSRF-Token':another.headers['X-CSRF-Token']},403),
                             ({'Content-Type':'text/plain'},415)]:
            altered = dict(self.c.headers,**headers)
            self.assertEqual(self.c.request('POST','/api/logout',{},altered)[0],code)
            self.assertTrue(self.c.api('GET','session')['authenticated'])
        self.c.api('POST','logout',{})
        self.assertEqual(self.c.request('GET','/api/ledger.xls')[0],401)
        self.assertEqual(another.ledger(),[self.seed])

    def test_login_rejects_wrong_credentials_without_session_or_ledger_access(self):
        fresh = Client(self.app)
        code,headers,_ = fresh.request('POST','/api/login',{'username':'admin','password':'incorrect'})
        self.assertEqual(code,401)
        self.assertNotIn('Set-Cookie',headers)
        self.assertFalse(fresh.api('GET','session')['authenticated'])
        self.assertEqual(fresh.request('GET','/api/ledger.xls')[0],401)

    def test_unreviewed_saved_and_rejected_products_preserve_existing_ledger(self):
        doc = self.doc(['派生新一号','派生新二号'])
        self.assertEqual([r['status'] for r in doc['products']],['pending']*2)
        self.assertEqual(self.c.ledger(),[self.seed])
        doc = self.review(doc,action='save',values={'scale_yi':'47.50'})
        self.assertEqual(self.c.ledger(),[self.seed])
        doc = self.review(doc,action='reject',note='数据未获确认')
        self.assertEqual((doc['products'][0]['status'],doc['products'][1]['status']),('rejected','pending'))
        self.assertEqual(self.c.ledger(),[self.seed])

    def test_blank_operator_and_stale_product_version_reject_without_history_or_ledger_mutation(self):
        doc = self.doc(['派生新一号'])
        for name in ('','  ','\t\u3000'):
            with self.subTest(operator=repr(name)):
                self.review(doc,operator=name,expected=400)
                self.assertEqual(self.c.api('GET','documents/'+doc['id']),doc)
        after = self.review(doc,action='save',values={'scale_yi':'47.50'})
        self.review(doc,expected=409)
        self.assertEqual(self.c.api('GET','documents/'+doc['id']),after)
        self.assertEqual(self.c.ledger(),[self.seed])

    def test_approval_writes_all_15_cells_and_server_review_time_only_for_selected_product(self):
        doc = self.doc(['派生新一号','派生新二号'])
        older = deepcopy(doc['products'][0])
        low = datetime.now(timezone.utc)
        result = self.review(doc,0,operator='复核甲',reviewed_at='2001-01-01T00:00:00Z')
        high = datetime.now(timezone.utc)
        row,other = result['products']
        actual = datetime.fromisoformat(row['reviewed_at'])
        self.assertIsNotNone(actual.tzinfo)
        self.assertLessEqual(low,actual)
        self.assertLessEqual(actual,high)
        self.assertEqual((row['operator'],row['status'],other['status']),('复核甲','approved','pending'))
        self.assertEqual(row['original'],older['original'])
        audit, = row['history']
        self.assertEqual((audit['action'],audit['operator'],audit['at'],audit['product_id'],audit['ledger_row']),
                         ('approve','复核甲',row['reviewed_at'],row['id'],row['ledger_row']))
        self.assertEqual(other['history'],[])
        self.assertEqual(self.c.ledger(),[self.seed,[SYNTH[0],'派生新一号',*SYNTH[2:],
                            actual.strftime('%Y-%m-%d %H:%M:%S'),'复核甲']])

    def test_original_ledger_match_requires_explicit_row_binding_with_current_token(self):
        doc = self.doc([SYNTH[1]])
        self.assertEqual([c['row'] for c in doc['products'][0]['initial_candidates']],[3])
        self.review(doc,expected=409)
        self.assertEqual(self.c.ledger(),[self.seed])
        edited=entry(doc,scale_yi='42.50')
        plan=preflight(self.c,[edited],'single','测试经办')
        self.c.api('POST','reviews/commit',confirm_payload([edited],plan,'single','测试经办',
                   targets={edited['product_id']:3}))
        result=self.c.api('GET','documents/'+doc['id'])
        matched, = self.c.ledger()
        self.assertEqual(result['products'][0]['ledger_row'],3)
        self.assertEqual((matched[1],matched[2],matched[12],matched[14]),(SYNTH[1],'42.50',SYNTH[12],'测试经办'))

    def test_duplicate_cannot_use_old_append_or_row_number_to_bypass_confirmation(self):
        doc=self.doc([SYNTH[1]],institution='派生未绑定机构')
        frozen=self.app.store.export_ledger()
        for target in (3,4,'append'):
            with self.subTest(legacy_target=target):
                reply=self.review(doc,initial_row=target,expected=409)
                self.assertEqual(reply['code'],'REVIEW_REQUIRED')
                self.assertEqual(self.app.store.export_ledger(),frozen)
                self.assertEqual(self.c.api('GET','documents/'+doc['id'])['products'][0]['history'],[])
        self.assertEqual(self.c.ledger(),[self.seed])

    def test_subsequent_unapproved_edit_and_rejection_leave_the_previously_approved_cells_intact(self):
        doc = self.doc(['派生存量产品'])
        approved = self.review(doc,operator='第一经办')
        fixed = self.c.ledger()
        saved = self.review(approved,action='save',values={'scale_yi':'88'})
        self.assertEqual(self.c.ledger(),fixed)
        rejected = self.review(saved,action='reject',operator='第二经办')
        self.assertEqual(self.c.ledger(),fixed)
        history = sorted(rejected['products'][0]['history'],key=lambda r:r['version'])
        self.assertEqual([r['action'] for r in history],['approve','save','reject'])

    def test_R04_required_fields_partial_numbers_and_ocr_letters_are_never_auto_approved(self):
        doc = self.doc(['派生必填'])
        for field,bad in [('product_name',''),('scale_yi',''),('active_management',''),
                          ('active_management','未明确'),('contact_name','　'),('contact_phone',''),
                          ('actual_manager',''),('scale_yi','2O.5'),('scale_yi','1/2'),
                          ('contact_phone','01O-00008001')]:
            with self.subTest(field=field,bad=bad):
                self.review(doc,values={field:bad},expected=400)
                self.assertEqual(self.c.api('GET','documents/'+doc['id']),doc)
                self.assertEqual(self.c.ledger(),[self.seed])

    def test_R04_uncertain_ocr_can_be_saved_and_corrected_without_rewriting_original_or_precision(self):
        typed = {'scale_yi':'2O.5','contact_phone':'01O-00008001'}
        doc = self.doc(['派生修正产品'],recognized=typed)
        self.assertEqual({k:doc['products'][0]['original'][k] for k in typed},typed)
        self.review(doc,expected=400)
        saved = self.review(doc,action='save',values=typed)
        row, = saved['products']
        self.assertEqual({k:row['values'][k] for k in typed},typed)
        self.review(saved,expected=400)
        approved = self.review(saved,values={'scale_yi':'25.00','contact_phone':'010-00008001'})
        out = self.c.ledger()[-1]
        self.assertEqual((out[2],out[12]),('25.00','010-00008001'))
        last,=approved['products']
        self.assertEqual(last['original'],doc['products'][0]['original'])
        saved_revision, = [r for r in last['history'] if r['action']=='save']
        self.assertEqual({k:saved_revision['values'][k] for k in typed},typed)

    def test_same_name_across_institutions_needs_explicit_overwrite_and_preserves_sibling_and_history(self):
        name='派生同名产品'
        previous=self.doc([name,'同机构另一产品'])
        newcomer=self.doc([name],'模拟资产管理乙')
        self.review(previous,operator='经办乙',values={'scale_yi':'28'})
        current=self.c.api('GET','documents/'+previous['id'])
        self.review(current,1,operator='兄弟户')
        before=self.c.ledger()
        self.assertEqual([(r[1],r[2],r[14]) for r in before[1:]],
                         [(name,'28','经办乙'),('同机构另一产品','23','兄弟户')])
        self.review(newcomer,operator='经办丙',values={'scale_yi':'39'},expected=409)
        self.assertEqual(self.c.ledger(),before)
        item=entry(newcomer,scale_yi='39')
        plan=preflight(self.c,[item],'single','经办丙')
        self.assertEqual([c['row'] for c in plan[0]['candidates']],[4])
        self.c.api('POST','reviews/commit',confirm_payload([item],plan,'single','经办丙',{item['product_id']:4}))
        after=self.c.ledger()
        self.assertEqual((len(after), after[1][2], after[1][14]),(len(before),'39','经办丙'))
        self.assertEqual(after[:1]+after[2:],before[:1]+before[2:])
        historic=self.c.api('GET','documents/'+previous['id'])['products'][0]
        self.assertEqual((historic['status'],historic['is_effective']),('approved',False))
        self.assertEqual(historic['history'][0]['values']['scale_yi'],'28')
        effective=self.c.api('GET','documents/'+newcomer['id'])['products'][0]
        self.assertTrue(effective['is_effective'])
        self.assertEqual(effective['ledger_row'],historic['history'][0]['ledger_row'])

    def test_unstamped_file_cannot_create_product_or_overwrite_a_sibling_in_mixed_batch(self):
        good = self.doc(['派生甲'])
        bad = self.doc(['不应提取'],stamped=False)
        self.assertEqual((bad['status'],bad['products']),('no_stamp',[]))
        self.assertEqual(self.c.api('GET','results')['rows'][0]['document_id'],good['id'])
        self.assertEqual(len(self.c.api('GET','results')['rows']),1)
        self.assertEqual(self.c.ledger(),[self.seed])
