"""Independent /repo/ review rules checked through the real dispatcher and a BIFF8 reader."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile
import hashlib
import json
import sqlite3
import unittest

from tests.fixtures import png
from tests.repo_nas_support import Client, SYNTH, application, make_template, read_ledger, values


def entry(doc, index=0, **changes):
    product = doc['products'][index]
    return dict(document_id=doc['id'], product_id=product['id'], version=product['version'],
                values={**product['values'], **changes})


def preflight(c, items, mode='batch', operator='独立测试乙'):
    return c.api('POST','reviews/preview',dict(mode=mode, operator=operator, items=items))['items']


def confirm_payload(items, plan, mode='batch', operator='独立测试乙', targets=None):
    targets = targets or {}
    result = []
    for source, outcome in zip(items,plan,strict=True):
        item = {**source, 'check_token':outcome['check_token']}
        if source['product_id'] in targets:
            item['target_row'] = targets[source['product_id']]
        result.append(item)
    return {'mode':mode,'operator':operator,'request_id':uuid4().hex,'items':result}


class BatchReviewAcceptance(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix='repo-independent-gate-')
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.template=self.root/'baseline.xls'
        self.baseline = [
            ['101','底表同名一号','15',*SYNTH[3:],'2026-09-01 11:12:13','原经办甲'],
            ['705','底表同名一号','42',*SYNTH[3:],'2026-09-02 12:13:14','原经办乙'],
            ['009','保持原样','57.00',*SYNTH[3:],'',''],
        ]
        make_template(self.template,self.baseline,decorated=True)
        self.app,self.c=application(self.root,self.template)
        self.c.login('isolated-repo-test-only')
        self.seq=0

    def doc(self, names, institution=''):
        self.seq+=1
        spec=self.root/f'独立样本-{self.seq}.png'; spec.write_bytes(png(self.seq))
        doc=self.c.upload(spec); self.assertEqual(self.app.store.claim()['id'],doc['id'])
        rows=[values([str(i),name,'15',*SYNTH[3:]]) for i,name in enumerate(names,1)]
        return self.app.store.complete(doc['id'],{'institution':institution,'has_stamp':True,'pages':1,'products':rows})

    def snapshot(self):
        with closing(sqlite3.connect(self.app.store.db)) as c:
            tables = {r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")}
            return {table:c.execute('select * from '+table+' order by rowid').fetchall() for table in sorted(tables)}

    def commit(self,payload,status=200):
        return self.c.api('POST','reviews/commit',payload,status)

    def submit(self, source, target=None, mode='single'):
        plan=preflight(self.c,[source],mode)
        targets={source['product_id']:target} if target is not None else None
        return self.commit(confirm_payload([source],plan,mode,targets=targets))

    def demand_unmodified(self, snap, blob):
        self.assertEqual(self.snapshot(),snap)
        self.assertEqual(self.app.store.export_ledger(),blob)

    def test_empty_institution_new_name_stamps_server_time_and_preserves_every_other_biff_cell(self):
        doc=self.doc(['新产品甲','同文件未选'])
        source=entry(doc,scale_yi='18.00',contact_phone='010-02345670')
        self.assertEqual(self.c.ledger(), self.baseline)
        orig=self.c.api('GET','documents/'+doc['id'])['products'][0]['original']
        low=datetime.now(timezone.utc)
        result=self.submit(source)
        high=datetime.now(timezone.utc)
        stamp=datetime.fromisoformat(result['reviewed_at'])
        self.assertLessEqual(low,stamp); self.assertLessEqual(stamp,high)
        self.assertEqual(stamp.utcoffset().total_seconds(),8*3600)
        self.assertEqual(result['count'],1)
        actual=self.c.ledger()
        self.assertEqual(actual[:-1],self.baseline)
        self.assertEqual(actual[-1],['1','新产品甲','18.00',*SYNTH[3:12],'010-02345670',stamp.strftime('%Y-%m-%d %H:%M:%S'),'独立测试乙'])
        loaded=self.c.api('GET','documents/'+doc['id'])
        self.assertEqual([x['status'] for x in loaded['products']],['approved','pending'])
        self.assertEqual(loaded['products'][0]['original'],orig)
        self.assertEqual(len(loaded['products'][0]['history']),1)

    def test_repeated_duplicate_previews_are_readonly_and_existing_edit_is_the_lookup_name(self):
        doc=self.doc(['草稿名称'])
        changed=entry(doc,product_name='底表同名一号',scale_yi='18')
        before=self.snapshot(); raw=self.app.store.export_ledger()
        for _ in range(2):
            plan=preflight(self.c,[changed],'single')
            self.assertEqual(plan[0]['status'],'overwrite')
            self.assertEqual([x['row'] for x in plan[0]['candidates']],[3,4])
            self.assertEqual([(x['operator'],x['reviewed_at']) for x in plan[0]['candidates']],
                             [('原经办甲','2026-09-01 11:12:13'),('原经办乙','2026-09-02 12:13:14')])
            self.demand_unmodified(before,raw)
        self.assertEqual(preflight(self.c,[entry(doc,product_name='修订后唯一名称')],'single')[0]['status'],'new')
        self.demand_unmodified(before,raw)

    def test_overwrite_exact_slot_with_mixed_baseline_and_registered_candidates(self):
        orig=self.doc(['底表同名一号'],'机构甲')
        self.submit(entry(orig,scale_yi='17'),3)
        next_doc=self.doc(['底表同名一号'],'机构乙')
        changed=entry(next_doc,scale_yi='18')
        plan=preflight(self.c,[changed],'single')
        choices={c['row']:c for c in plan[0]['candidates']}
        self.assertEqual(set(choices),{3,4})
        self.assertEqual((choices[3]['source'],choices[3]['values']['scale_yi'],choices[3]['operator']),('review','17','独立测试乙'))
        self.assertEqual(choices[4]['source'],'baseline')
        before=self.snapshot();raw=self.app.store.export_ledger()
        wrong=confirm_payload([changed],plan,'single',targets={changed['product_id']:5})
        self.commit(wrong,409);self.demand_unmodified(before,raw)
        payload=confirm_payload([changed],plan,'single',targets={changed['product_id']:3})
        receipt=self.commit(payload)
        after=self.c.ledger()
        self.assertEqual(len(after),3);self.assertEqual(after[1:],self.baseline[1:])
        self.assertEqual(after[0][1:3],['底表同名一号','18'])
        self.assertEqual(after[0][13:], [receipt['reviewed_at'][:19].replace('T',' '),'独立测试乙'])
        old=self.c.api('GET','documents/'+orig['id'])['products'][0]
        self.assertFalse(old['is_effective'])
        self.assertEqual(old['history'][0]['values']['scale_yi'],'17')

    def test_product_name_normalization_keeps_punctuation_class_and_series_distinct(self):
        self.submit(entry(self.doc(['组合 A 类 1.0号'])))
        doc=self.doc(['另一个待审名称'])
        for name,expected in [('组 合Ａ类１．０号','overwrite'),('组合a类1.0号','overwrite'),
                              ('组合 A 类 10号','new'),('组合 C 类 1.0号','new'),('组合 A 类 11.0号','new')]:
            with self.subTest(name=name):
                self.assertEqual(preflight(self.c,[entry(doc,product_name=name)],'single')[0]['status'],expected)

    def test_invalid_fields_and_unstamped_material_cannot_commit_or_change_original(self):
        doc=self.doc(['字段样本'])
        src=entry(doc,contact_phone='01O-00008001')
        before=self.snapshot();raw=self.app.store.export_ledger()
        plan=preflight(self.c,[src],'single')
        self.assertEqual(plan[0]['status'],'invalid')
        reply=self.c.request('POST','/api/reviews/commit',confirm_payload([src],plan,'single'))
        self.assertIn(reply[0],(400,409));self.demand_unmodified(before,raw)
        badfile=self.app.store.ingest(png(59),'无章样本.png');self.app.store.claim()
        d=self.app.store.complete(badfile['id'],dict(has_stamp=False,pages=1,products=[values(SYNTH)]))
        self.assertEqual(d['products'],[])
        self.assertIn(self.c.request('POST','/api/documents/'+d['id']+'/products',{'values':src['values']})[0],(400,409))
        self.assertEqual(self.app.store.export_ledger(),raw)

    def test_batch_cross_document_skips_only_explicitly_removed_rows_and_builds_xls_once(self):
        a=self.doc(['批产品一','未选行','批产品二'])
        b=self.doc(['底表同名一号'])
        items=[entry(a,0),entry(b,scale_yi='301'),entry(a,2)]
        plan=preflight(self.c,items)
        self.assertCountEqual([x['status'] for x in plan],['new','new','overwrite'])
        payload=confirm_payload(items,plan,targets={items[1]['product_id']:4})
        from icbc_review.repo_registry_xls import export_rows
        with patch('icbc_review.repo_registry.export_rows',wraps=export_rows) as generator:
            receipt=self.commit(payload);generator.assert_called_once()
        self.assertEqual(receipt['count'],3)
        rows=self.c.ledger();self.assertEqual(len(rows),5)
        self.assertEqual([r[1] for r in rows],['底表同名一号','底表同名一号','保持原样','批产品一','批产品二'])
        self.assertEqual([r[2] for r in rows][:3],['15','301','57.00'])
        for row in [rows[1],rows[3],rows[4]]:
            self.assertEqual(row[13:],[receipt['reviewed_at'][:19].replace('T',' '),'独立测试乙'])
        self.assertEqual(self.c.api('GET','documents/'+a['id'])['status'],'partial')
        self.assertEqual(self.c.api('GET','documents/'+a['id'])['products'][1]['history'],[])

    def test_batch_internal_name_collision_and_repeated_source_are_not_partial_success(self):
        a=self.doc(['同批产品','第二个名称','清洁行'])
        items=[entry(a,0),entry(a,1,product_name=' 同批产品 '),entry(a,2)]
        before=self.snapshot();raw=self.app.store.export_ledger()
        plan=preflight(self.c,items)
        self.assertEqual([x['status'] for x in plan],['invalid','invalid','new'])
        res=self.c.request('POST','/api/reviews/commit',confirm_payload(items,plan))
        self.assertIn(res[0],(400,409));self.demand_unmodified(before,raw)
        duplicate=[items[0],items[0]]
        self.assertEqual(self.c.request('POST','/api/reviews/preview',
            {'mode':'batch','operator':'独立测试乙','items':duplicate})[0],400)
        repeated=confirm_payload([items[0]], preflight(self.c,[items[0]]))
        repeated['items'] *= 2
        self.commit(repeated,400)
        self.demand_unmodified(before,raw)

    def test_candidate_appeared_after_preview_or_source_edited_yields_conflict_and_no_partial_write(self):
        doc=self.doc(['等待甲','等待乙'])
        items=[entry(doc,0),entry(doc,1)]
        payload=confirm_payload(items,preflight(self.c,items))
        self.submit(entry(self.doc(['等待乙'])))
        snap=self.snapshot();blob=self.app.store.export_ledger()
        self.commit(payload,409);self.demand_unmodified(snap,blob)
        pending=self.c.api('GET','documents/'+doc['id'])
        self.assertTrue(all(x['status']=='pending' for x in pending['products']))
        item=entry(pending);old=confirm_payload([item],preflight(self.c,[item],'single'),'single')
        self.c.api('POST',f"documents/{doc['id']}/products/{item['product_id']}/review",{'action':'save','version':item['version'],'values':{'scale_yi':'999'}})
        snap=self.snapshot();blob=self.app.store.export_ledger()
        self.commit(old,409);self.demand_unmodified(snap,blob)

    def test_racing_two_sources_for_same_target_approves_exactly_one(self):
        sources=[entry(self.doc(['底表同名一号']),scale_yi=str(value)) for value in (18,19)]
        payloads=[confirm_payload([src],preflight(self.c,[src],'single'),'single',targets={src['product_id']:3}) for src in sources]
        barrier=Barrier(2,timeout=7)
        def race(payload):
            barrier.wait()
            return self.c.request('POST','/api/reviews/commit',payload)[0]
        with ThreadPoolExecutor(max_workers=2) as pool: codes=list(pool.map(race,payloads))
        self.assertCountEqual(codes,[200,409])
        self.assertEqual(len(self.c.ledger()),3)
        self.assertEqual(self.c.ledger()[1:],self.baseline[1:])
        self.assertCountEqual([self.c.api('GET','documents/'+item['document_id'])['products'][0]['status'] for item in sources],['pending','approved'])

    def test_confirm_token_binds_edited_values_and_target_slot_for_batch(self):
        doc=self.doc(['底表同名一号','可新增'])
        src=[entry(doc,0),entry(doc,1)]
        plan=preflight(self.c,src);payload=confirm_payload(src,plan,targets={src[0]['product_id']:3})
        snap=self.snapshot();blob=self.app.store.export_ledger()
        for change in ('version','value','token'):
            data=deepcopy(payload)
            if change=='version':data['items'][1]['version']+=1
            elif change=='value':data['items'][1]['values']['scale_yi']='999'
            else:data['items'][1]['check_token']=data['items'][0]['check_token']
            self.commit(data,409);self.demand_unmodified(snap,blob)

    def test_concurrent_replay_and_restart_have_one_receipt_timestamp_and_history(self):
        source=entry(self.doc(['只写一次']))
        payload=confirm_payload([source],preflight(self.c,[source],'single'),'single')
        barrier=Barrier(2,timeout=7)
        def race(_):
            barrier.wait()
            return self.commit(payload)
        with ThreadPoolExecutor(max_workers=2) as pool: receipts=list(pool.map(race,range(2)))
        self.assertEqual(receipts[0],receipts[1])
        snap=self.snapshot();blob=self.app.store.export_ledger()
        from icbc_review.repo_registry import RepoStore
        self.app.store=RepoStore(self.root/'data',self.template)
        self.assertEqual(self.commit(payload),receipts[0])
        self.demand_unmodified(snap,blob)
        changed=deepcopy(payload);changed['items'][0]['values']['scale_yi']='998'
        self.commit(changed,409);self.demand_unmodified(snap,blob)
        self.assertEqual(len(self.c.api('GET','documents/'+source['document_id'])['products'][0]['history']),1)

    def test_denied_without_auth_origin_and_csrf_never_writes_ledger(self):
        src=entry(self.doc(['验证权限']))
        payload=confirm_payload([src],preflight(self.c,[src],'single'),'single')
        before=self.snapshot();raw=self.app.store.export_ledger()
        for action,body in [('preview',{'mode':'single','operator':'甲','items':[src]}),('commit',payload)]:
            for headers,status in [({},403),({'Origin':self.app.origin,'Content-Type':'application/json'},401),
                ({**self.c.headers,'Origin':'http://wrong.invalid'},403),({**self.c.headers,'X-CSRF-Token':'wrong'},403)]:
                with self.subTest(action=action,status=status):
                    self.assertEqual(self.c.request('POST','/api/reviews/'+action,body,headers)[0],status)
        self.demand_unmodified(before,raw)

    def test_renaming_own_effective_row_reuses_slot_and_refuses_to_clobber_other_row(self):
        doc=self.doc(['原名称'])
        first=self.submit(entry(doc));slot=first['items'][0]['row']
        live=self.c.api('GET','documents/'+doc['id'])
        target=entry(live,product_name='更正后名称')
        plan=preflight(self.c,[target],'single');self.assertEqual(plan[0]['status'],'rename')
        self.commit(confirm_payload([target],plan,'single',targets={target['product_id']:slot}))
        rows=self.c.ledger(); self.assertEqual(len(rows),4);self.assertEqual(rows[-1][1],'更正后名称')
        self.assertNotIn('原名称',[r[1] for r in rows])
        live=self.c.api('GET','documents/'+doc['id'])
        conflict=entry(live,product_name='底表同名一号')
        before=self.snapshot();raw=self.app.store.export_ledger()
        plan=preflight(self.c,[conflict],'single');self.assertEqual(plan[0]['status'],'invalid')
        self.assertIn(self.c.request('POST','/api/reviews/commit',confirm_payload([conflict],plan,'single'))[0],(400,409))
        self.demand_unmodified(before,raw)

    def test_pending_work_fields_never_replace_current_candidate_snapshot_until_approved(self):
        doc=self.doc(['有效名称']);self.submit(entry(doc,scale_yi='19'))
        live=self.c.api('GET','documents/'+doc['id']);src=live['products'][0]
        self.c.api('POST',f"documents/{doc['id']}/products/{src['id']}/review",{'action':'save','version':src['version'],'values':{'scale_yi':'999'}})
        pending=entry(self.doc(['有效名称']))
        plan=preflight(self.c,[pending],'single')
        self.assertEqual(plan[0]['candidates'][0]['values']['scale_yi'],'19')
        self.assertEqual(plan[0]['candidates'][0]['operator'],'独立测试乙')

    def test_xls_generation_corruption_stale_bytes_and_io_failure_roll_back_entire_batch(self):
        doc=self.doc(['产品甲','产品乙'])
        items=[entry(doc,0),entry(doc,1)]
        payload=confirm_payload(items,preflight(self.c,items))
        snap=self.snapshot();raw=self.app.store.export_ledger()
        for mode in ('io','invalid','stale'):
            opts={'side_effect':OSError('test disk failure')} if mode=='io' else {'return_value':b'broken' if mode=='invalid' else raw}
            with self.subTest(fault=mode), patch('icbc_review.repo_registry.export_rows',**opts) as writer:
                self.assertEqual(self.c.request('POST','/api/reviews/commit',payload)[0],500)
                writer.assert_called_once()
                self.demand_unmodified(snap,raw)
        from icbc_review.repo_registry import RepoStore
        self.app.store=RepoStore(self.root/'data',self.template)
        self.demand_unmodified(snap,raw)
        self.assertEqual(self.commit(payload)['count'],2)
        self.assertEqual(len(self.c.ledger()),5)

    def test_reregistering_a_superseded_origin_under_another_name_is_blocked(self):
        prior=self.doc(['原先同名'])
        self.submit(entry(prior))
        other=entry(self.doc(['原先同名']))
        self.submit(other,6)
        row=entry(self.c.api('GET','documents/'+prior['id']),product_name='另起新名')
        before=self.snapshot();raw=self.app.store.export_ledger()
        plan=preflight(self.c,[row],'single')
        self.assertEqual(plan[0]['status'],'invalid')
        self.assertIn(self.c.request('POST','/api/reviews/commit',confirm_payload([row],plan,'single'))[0],(400,409))
        self.demand_unmodified(before,raw)

    def test_mixed_blank_operator_and_invalid_batch_member_block_all_rows(self):
        d=self.doc(['项目甲','项目乙'])
        items=[entry(d),entry(d,1)]
        payload=confirm_payload(items,preflight(self.c,items))
        before=self.snapshot();raw=self.app.store.export_ledger()
        payload['operator']='　 '
        self.commit(payload,400)
        self.demand_unmodified(before,raw)
        items[1]['values']['contact_name']='未填写'
        invalid=preflight(self.c,items)
        self.assertEqual([x['status'] for x in invalid],['new','invalid'])
        self.commit(confirm_payload(items,invalid),400)
        self.demand_unmodified(before,raw)

    def test_sizes_one_ten_and_fifty_preserve_count_and_original_row_order(self):
        expected=list(self.baseline)
        for size in (1,10,50):
            with self.subTest(size=size):
                doc=self.doc([f'容量{size}第{i:02d}号' for i in range(size)])
                items=[entry(doc,i) for i in range(size)]
                receipt=self.commit(confirm_payload(items,preflight(self.c,items)))
                self.assertEqual(receipt['count'],size)
                stamp=receipt['reviewed_at'][:19].replace('T',' ')
                expected.extend([[str(i+1),f'容量{size}第{i:02d}号','15',*SYNTH[3:13],stamp,'独立测试乙'] for i in range(size)])
                self.assertEqual(self.c.ledger(),expected)

    def test_original_files_and_side_sheet_styles_survive_and_lost_source_blocks_commit(self):
        import xlrd
        def original_layout(blob):
            book=xlrd.open_workbook(file_contents=blob,formatting_info=True)
            first,side=book.sheet_by_index(0),book.sheet_by_name('Sheet2')
            return (book.sheet_names(), first.colinfo_map[1].width, first.colinfo_map[12].width,
                    sorted(first.merged_cells), [first.cell_xf_index(0,i) for i in range(15)],
                    [side.row_values(i) for i in range(side.nrows)], sorted(side.merged_cells), side.colinfo_map[1].width,
                    side.cell_xf_index(2,1),book.font_list[book.xf_list[side.cell_xf_index(2,1)].font_index].bold)
        reference=original_layout(self.template.read_bytes())
        doc=self.doc(['附表保真','保留副本'])
        self.submit(entry(doc))
        self.assertEqual(original_layout(self.app.store.export_ledger()),reference)
        original_file=self.app.store.path(doc['id'])
        saved=original_file.read_bytes()
        candidate=entry(self.c.api('GET','documents/'+doc['id']),1)
        payload=confirm_payload([candidate],preflight(self.c,[candidate],'single'),'single')
        raw=self.app.store.export_ledger()
        original_file.unlink()
        self.assertIn(self.c.request('POST','/api/reviews/commit',payload)[0],(400,409))
        self.assertEqual(self.app.store.export_ledger(),raw)
        original_file.write_bytes(png(244))
        self.assertIn(self.c.request('POST','/api/reviews/commit',payload)[0],(400,409))
        self.assertEqual(self.app.store.export_ledger(),raw)
        original_file.write_bytes(saved)
        self.assertEqual(self.commit(payload)['count'],1)

    def test_batch_rejects_already_approved_and_rejected_even_if_forged_selection_is_current(self):
        d=self.doc(['已批样例','驳回样例','仍待复核'])
        self.submit(entry(d))
        rejected=entry(d,1)
        self.c.api('POST',f"documents/{d['id']}/products/{rejected['product_id']}/review",
                   {'action':'reject','version':rejected['version'],'operator':'独立测试乙'})
        current=self.c.api('GET','documents/'+d['id'])
        picks=[entry(current,i) for i in range(3)]
        snap=self.snapshot();raw=self.app.store.export_ledger()
        plan=preflight(self.c,picks)
        self.assertEqual([i['status'] for i in plan],['invalid','invalid','new'])
        self.commit(confirm_payload(picks,plan),400)
        self.demand_unmodified(snap,raw)

    def test_seven_format_source_whitelist(self):
        # No conversion is simulated by this assertion. Sample-matrix tests run the actual parser.
        from icbc_review.repo_registry import EXTENSIONS
        self.assertEqual(EXTENSIONS,{'.xls','.xlsx','.doc','.docx','.png','.jpg','.pdf'})

class MigrationAcceptance(unittest.TestCase):
    def test_v2_migration_preserves_all_seven_slots_two_groups_and_exact_published_xls(self):
        from icbc_review.repo_registry import migrate_registry,RepoStore
        with TemporaryDirectory(prefix='repo-v2-migration-gate-') as folder:
            root=Path(folder);archive=Path(__file__).with_name('data')/'repo_registry_v2_synthetic.zip'
            with ZipFile(archive) as z:z.extractall(root)
            golden=json.loads((root/'gold.json').read_text())
            db=root/'repo_registry/registry.sqlite3';tpl=root/'ledger.xls'
            def all_rows(file,table):
                with closing(sqlite3.connect(file)) as c:return c.execute('SELECT * FROM '+table+' ORDER BY 1').fetchall()
            before={t:all_rows(db,t) for t in ('baseline','documents','products','revisions','ledger_workbook','initial_rows')}
            logical_slots=[(x[0],x[2],x[3]) for x in all_rows(db,'ledger')]
            self.assertEqual(len(logical_slots),5)
            backup=migrate_registry(root,tpl,backup_path=root/'snapshot.sqlite3')
            self.assertTrue(Path(backup).is_file())
            with closing(sqlite3.connect(backup)) as old:
                self.assertEqual(old.execute('pragma user_version').fetchone()[0],2)
            self.assertIsNone(migrate_registry(root,tpl))
            for t,v in before.items():
                self.assertEqual(all_rows(db,t),v,t)
            store=RepoStore(root,tpl)
            with closing(sqlite3.connect(db)) as c:
                self.assertEqual(c.execute('pragma user_version').fetchone()[0],3)
                self.assertEqual(c.execute('pragma integrity_check').fetchone()[0],'ok')
                self.assertEqual(c.execute('pragma foreign_key_check').fetchall(),[])
                self.assertEqual(c.execute('select number,product_key,revision_id from ledger order by number').fetchall(),logical_slots)
            self.assertEqual(hashlib.sha256(store.export_ledger()).hexdigest(),golden['effective_xls_sha256'])
            self.assertEqual(read_ledger(store.export_ledger()),golden['rows'])

    def test_v2_cannot_start_unmigrated_or_use_wrong_template_or_overwrite_backup(self):
        from icbc_review.repo_registry import migrate_registry,RepoStore
        with TemporaryDirectory(prefix='repo-reject-migration-') as folder:
            root=Path(folder)
            with ZipFile(Path(__file__).with_name('data')/'repo_registry_v2_synthetic.zip') as z:z.extractall(root)
            db=root/'repo_registry/registry.sqlite3';tpl=root/'ledger.xls'
            old=db.read_bytes();backup=root/'existing.sqlite3';backup.write_bytes(b'preserve-this-backup')
            with self.assertRaises(RuntimeError):
                RepoStore(root,tpl)
            bad=root/'other.xls';make_template(bad)
            with self.assertRaises(RuntimeError):
                migrate_registry(root,bad,backup_path=root/'unused.sqlite3')
            self.assertFalse((root/'unused.sqlite3').exists())
            with self.assertRaises(FileExistsError):
                migrate_registry(root,tpl,backup_path=backup)
            self.assertEqual(backup.read_bytes(),b'preserve-this-backup')
            self.assertEqual(db.read_bytes(),old)
