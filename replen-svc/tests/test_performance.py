import copy,unittest
from unittest.mock import patch
import test_bwcj as base
from app.bwcj.store import Store
from app.bwcj.checkpoints import Checkpoints
from app.bwcj import document_cache
from app.bwcj.engine import compute,daily_totals,allocation
from app.bwcj.material_views import material_matrix
from app.bwcj.material_rounding import material_rows,POLICY
from app.bwcj.collection_api import matrix

class DurableSaves(base.VersionTransactionTests):
    def journal(self):
        self.st.checkpoints=Checkpoints(self.st)
        return self.st.checkpoints
    def test_deferred_save_is_remote_acknowledged_and_durable(self):
        v=self.st.create_version(day='2026-08-12');j=self.journal();s=self.st.state(v['id']);s['products'][0]['safety']=1.2
        with patch('app.bwcj.store.olap.save',side_effect=RuntimeError('checkpoint unavailable')):
            out=self.st.replace_state(v['id'],s,'u','edit','','journal-1',1,[])
            self.assertEqual(out['version']['revision'],2)
            self.assertEqual(self.documents[out['version']['document']],s)
            with self.assertRaises(RuntimeError):j.flush()
        with self.st.db() as c:row=c.execute('SELECT * FROM document_journal').fetchone()
        self.assertEqual(row['written'],1);self.assertIn('unavailable',row['error'])
        self.documents.pop(row['document']);j.recover()
        self.assertEqual(self.documents[row['document']],s)
        self.assertEqual(j.flush(),1)
        with self.st.db() as c:self.assertIsNone(c.execute('SELECT * FROM document_journal').fetchone())
    def test_remote_failure_does_not_publish_revision(self):
        v=self.st.create_version(day='2026-08-12');self.journal()
        with patch('app.bwcj.store.olap.put_document',side_effect=RuntimeError('write failed')):
            with self.assertRaises(RuntimeError):self.st.replace_state(v['id'],self.st.state(v['id']),'u','edit','','bad-write',1,[])
        self.assertEqual(self.st.version(v['id'])['revision'],1)
        with self.st.db() as c:self.assertEqual(c.execute('SELECT written FROM document_journal').fetchone()['written'],0)
    def test_checkpoint_does_not_discard_inflight_document(self):
        j=self.journal()
        with self.st.db() as c:c.execute("INSERT INTO document_journal(document,payload,created) VALUES('inflight','x','now')")
        self.assertEqual(j.flush(),0)
        with self.st.db() as c:self.assertIsNotNone(c.execute('SELECT document FROM document_journal').fetchone())
    def test_checkpoint_removes_only_selected_documents(self):
        j=self.journal();j.put('done',{'n':1})
        def newer():j.put('newer',{'n':2})
        with patch('app.bwcj.store.olap.save',side_effect=newer):self.assertEqual(j.flush(),1)
        with self.st.db() as c:self.assertEqual([r['document'] for r in c.execute('SELECT document FROM document_journal')],['newer'])
    def test_cache_clones_writes_and_recovers_corrupt_disk(self):
        self.documents['immutable']={'items':[1]}
        first=self.st.read_document('immutable');first['items'].append(2)
        self.assertEqual(self.st.read_document('immutable'),{'items':[1]})
        self.st.cache.clear();document_cache.path('immutable').write_bytes(b'corrupt')
        self.assertEqual(self.st.read_document('immutable'),{'items':[1]})
        self.st.cache.clear()
        with patch('app.bwcj.store.olap.get_document',side_effect=AssertionError('cache miss')):
            self.assertEqual(self.st.read_document('immutable'),{'items':[1]})

class Equivalence(unittest.TestCase):
    def state(self):
        s=base.fixture();s.update(cup_rounding='integer_total_v1',material_rounding=POLICY)
        return s
    def test_sparse_store_dates_keep_global_integer_remainders(self):
        s=self.state();d=daily_totals(s);all_rows=list(allocation(s,d))
        for sid in [r['id'] for r in s['stores']]:
            self.assertEqual(list(allocation(s,d,store_ids={sid})),[r for r in all_rows if r['store_id']==sid])
    def test_material_org_aggregation_equals_leaf_rounding(self):
        s=self.state();r=compute(s);before=copy.deepcopy(r)
        for company in {st['company'] for st in s['stores']}:
            fast=material_matrix(s,r,company=company)
            fallback=material_matrix(s,{k:v for k,v in r.items() if k!='material_sources'},company=company)
            self.assertEqual(fast,fallback)
        self.assertEqual(r,before)
    def test_collection_reads_only_visible_product_partitions(self):
        s=self.state();s['products']*=20;calls=[]
        with patch('app.bwcj.collection_api.partition',side_effect=lambda s,p,w:calls.append((p,w)) or {}):
            matrix(s,{'size':10},{'role':'admin'})
        self.assertEqual(len(calls),len(s['weeks']))

    def test_material_store_pages_match_full_report_including_totals(self):
        from app.bwcj.planning_reports import build_report,material_store_page,cache
        cache.clear();s=self.state()
        s['stores']=[{**s['stores'][i%2],'id':f'S{i:03d}'} for i in range(23)]
        result=compute(s)
        for dims in [['store'],['store','material'],['material','store','product_type','product']]:
            conf={'dims':dims,'grain':'week'};full=build_report(s,result,'page-test','materials',conf)
            combined=[]
            for page in range(1,(full['total']+9)//10+1):
                data=material_store_page(s,result,'page-test',conf,page,10)
                self.assertEqual(data['totals'],full['totals']);self.assertEqual(data['total'],full['total'])
                self.assertEqual(data['periods'],full['periods']);combined.extend(data['rows'])
            self.assertEqual(combined,full['rows'])
