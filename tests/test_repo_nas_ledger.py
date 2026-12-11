"""Independent BIFF8 slot and history tests for ambiguous hand-maintained input."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from uuid import uuid4
from unittest.mock import patch

from tests.fixtures import png
from tests.repo_nas_support import SYNTH, make_template, read_ledger, values


class ManualLedgerAcceptance(unittest.TestCase):
    def setUp(self):
        from icbc_review.repo_registry import RepoStore
        temp=tempfile.TemporaryDirectory(prefix='repo-dupe-baseline-')
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.template=self.root/'ledger.xls'
        other=['2',SYNTH[1],'57',*SYNTH[3:]]
        self.original=[[*SYNTH,'',''],[*other,'','']]
        make_template(self.template,self.original)
        self.store=RepoStore(self.root/'data',self.template)

    def feedback(self,i):
        doc=self.store.ingest(png(i),f'qa-{i}.png')
        self.assertEqual(self.store.claim()['id'],doc['id'])
        return self.store.complete(doc['id'],dict(institution=f'模拟机构{i}',has_stamp=True,pages=1,
                                                   products=[values(SYNTH)]))

    def decision(self, doc, selected):
        row,=doc['products']
        source={'product_id':row['id'],'document_id':doc['id'],'version':row['version']}
        request={'mode':'single','items':[source],'operator':'测试经办'}
        item,=self.store.preview_reviews(request)['items']
        return {**request,'request_id':uuid4().hex,'items':[{**source,'check_token':item['check_token'],
            **({'target_row':selected} if selected is not None else {})}]}

    def approve(self,doc,selected):
        self.store.commit_reviews(self.decision(doc,selected))
        return self.store.get(doc['id'])

    def test_two_distinct_source_rows_with_same_name_require_choosing_exact_physical_slot(self):
        from icbc_review.repo_registry import RepoVersionError
        doc=self.feedback(1)
        row,=doc['products']
        self.assertEqual([c['row'] for c in row['initial_candidates']],[3,4])
        with self.assertRaises(RepoVersionError):
            self.approve(doc,None)
        self.assertEqual(self.store.export_ledger(),self.template.read_bytes())
        saved=self.approve(doc,4)
        self.assertEqual(saved['products'][0]['ledger_row'],4)
        downloaded=read_ledger(self.store.export_ledger())
        self.assertEqual(downloaded[0],self.original[0])
        self.assertEqual((downloaded[1][:13],downloaded[1][14]),(SYNTH,'测试经办'))

    def test_two_institutions_racing_for_one_unbound_physical_row_cannot_overwrite_each_other(self):
        from icbc_review.repo_registry import RepoVersionError, RepoStore
        docs=[self.feedback(i) for i in (1,2)]
        gate=threading.Barrier(2,timeout=5)
        decisions=[self.decision(doc,3) for doc in docs]
        def compete(request):
            gate.wait()
            try:
                self.store.commit_reviews(request)
            except RepoVersionError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            won=list(pool.map(compete,decisions))
        self.assertCountEqual(won,[True,False])
        reopened=RepoStore(self.root/'data',self.template)
        for doc,approved in zip(docs,won):
            row,=reopened.get(doc['id'])['products']
            self.assertEqual(row['status'],'approved' if approved else 'pending')
            self.assertEqual(len(row['history']),int(approved))
        fixed=read_ledger(reopened.export_ledger())
        self.assertEqual(fixed[1],self.original[1])
        self.assertEqual(fixed[0][14],'测试经办')

    def exercise_failed_biff(self, fault):
        previous=self.feedback(1)
        self.approve(previous,3)
        doc=self.feedback(2)
        before=self.store.get(doc['id'])
        listing=self.store.list()
        frozen=self.store.export_ledger()
        options=({'side_effect':OSError('injected recoverable BIFF writer failure')} if fault=='exception'
                 else {'return_value':b'bogus' if fault=='invalid' else frozen})
        with patch('icbc_review.repo_registry.export_rows',**options) as generator:
            with self.assertRaises(Exception):
                self.approve(doc,4)
            generator.assert_called_once()
            self.assertEqual(self.store.get(doc['id']),before)
            self.assertEqual(self.store.list(),listing)
            self.assertEqual(self.store.export_ledger(),frozen)
            generator.assert_called_once()  # Download still serves the previous committed bytes.
        from icbc_review.repo_registry import RepoStore
        self.store=RepoStore(self.root/'data',self.template)
        self.assertEqual(self.store.get(doc['id']),before)
        self.assertEqual(self.store.export_ledger(),frozen)
        approved=self.approve(doc,4)
        row,=approved['products']
        self.assertEqual(row['version'],doc['products'][0]['version']+1)
        self.assertEqual([(a['action'],a['ledger_row']) for a in row['history']],[('approve',4)])
        self.assertEqual(read_ledger(self.store.export_ledger())[1][13:],
                         [row['reviewed_at'][:19].replace('T',' '),'测试经办'])

    def test_approval_and_ledger_rollback_on_writer_failure_then_retry_same_revision(self):
        self.exercise_failed_biff('exception')

    def test_approval_and_ledger_rollback_on_non_biff_bytes_then_retry_same_revision(self):
        self.exercise_failed_biff('invalid')

    def test_well_formed_but_stale_workbook_cannot_commit_as_a_new_approval(self):
        self.exercise_failed_biff('stale')
