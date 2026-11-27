import copy,unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from test_bwcj import fixture
import test_bwcj as transaction_fixtures
from app.bwcj.integer_cups import POLICY
from app.bwcj.store_matrix import store_matrix
from app.bwcj.engine import daily_totals,allocation,period_key
from app.bwcj import api

def scenario():
    s=fixture();s['cup_rounding']=POLICY
    s['weeks'].append({**s['weeks'][0],'id':'W02','name':'W2','date':'2026-08-19','adu':620})
    s['weeks'].append({**s['weeks'][0],'id':'W03','name':'W3','date':'2026-08-26','adu':None})
    s['products'][0]['shares']=[.24,.15,None]
    return s

class MatrixTests(unittest.TestCase):
    def test_calendar_and_pagination_keep_global_allocation(self):
        s=scenario();full=store_matrix(s,'P001');one=store_matrix(s,'P001',size=1);two=store_matrix(s,'P001',size=1,page=2)
        self.assertEqual(len(full['periods']),3);self.assertFalse(full['periods'][2]['available'])
        self.assertNotIn('2026-08-26',full['rows'][0]['cells'])
        self.assertEqual(one['rows']+two['rows'],full['rows']);self.assertEqual(one['totals'],full['totals'])
        filtered=store_matrix(s,'P001',warehouse='A');self.assertEqual(filtered['rows'],one['rows']);self.assertEqual(filtered['totals'],one['page_totals'])
    def test_zero_and_all_grains_match_canonical_daily_data(self):
        s=scenario();s['overrides']['W01|P001|S1']={'value':0}
        raw=list(allocation(s,daily_totals(s)))
        for grain in ['day','week','month','quarter','year']:
            m=store_matrix(s,'P001',grain)
            for row in m['rows']:
                for period,cell in row['cells'].items():
                    matching=[r for r in raw if r['store_id']==row['id'] and period_key(r['date'],grain,s['project']['start'])==period]
                    self.assertEqual(cell['stock'],sum(r['stock'] for r in matching));self.assertIs(type(cell['stock']),int)
            self.assertEqual(sum(r['stock'] for r in m['totals'].values()),sum(r['stock'] for r in raw))
        self.assertEqual(store_matrix(s,'P001')['rows'][0]['cells']['2026-08-12']['stock'],0)

class MatrixSaveTests(unittest.TestCase):
    setUp=transaction_fixtures.VersionTransactionTests.setUp
    tearDown=transaction_fixtures.VersionTransactionTests.tearDown
    def test_batch_cross_week_zero_restore_and_undo(self):
        with patch('app.bwcj.store.load_source',return_value=scenario()):v=self.st.create_version(day='2026-08-12')
        api.app.dependency_overrides[api.actor]=lambda:{'username':'matrix-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                c=TestClient(api.app);base=f"/api/v1/bwcj/versions/{v['id']}"
                changes=[{'entity':'overrides','id':'W01|P001|S1','values':{'value':0}},{'entity':'overrides','id':'W02|P001|S2','values':{'value':18.1}}]
                r=c.post(base+'/changes',json={'revision':1,'request_id':'matrix-batch','changes':changes});self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(self.st.state(v['id'])['overrides']['W02|P001|S2']['value'],19)
                m=c.get(base+'/store-plan-matrix',params={'product':'P001'}).json();self.assertEqual(m['rows'][0]['cells']['2026-08-12']['stock'],0)
                row=next(x for x in self.st.audit(v['id']) if x['id']==r.json()['command_id']);self.assertEqual(len(row['changes']),2)
                undo=c.post(base+'/undo/'+r.json()['command_id'],json={'revision':2,'request_id':'matrix-undo'});self.assertEqual(undo.status_code,200,undo.text)
                self.assertEqual(self.st.state(v['id'])['overrides'],{})
                c.post(base+'/changes',json={'revision':3,'request_id':'matrix-edit','changes':changes}).raise_for_status()
                restored=c.post(base+'/changes',json={'revision':4,'request_id':'matrix-restore','changes':[{'entity':'overrides','id':'W01|P001|S1','delete':True}]});self.assertEqual(restored.status_code,200)
                self.assertNotIn('W01|P001|S1',self.st.state(v['id'])['overrides']);self.assertIn('W02|P001|S2',self.st.state(v['id'])['overrides'])
        finally:api.app.dependency_overrides.pop(api.actor,None)

    def test_fixed_batch_reallocates_and_rejects_overcommit_without_partial_save(self):
        state=scenario();state['allocation_mode']='fixed'
        with patch('app.bwcj.store.load_source',return_value=state):v=self.st.create_version(day='2026-08-12')
        api.app.dependency_overrides[api.actor]=lambda:{'username':'matrix-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                c=TestClient(api.app);base=f"/api/v1/bwcj/versions/{v['id']}"
                before=c.get(base+'/store-plan-matrix',params={'product':'P001'}).json()
                bad=c.post(base+'/changes',json={'revision':1,'request_id':'fixed-bad','changes':[{'entity':'overrides','id':'W01|P001|S1','values':{'value':0}},{'entity':'overrides','id':'W02|P001|S2','values':{'value':999999}}]})
                self.assertEqual(bad.status_code,422);self.assertEqual(self.st.version(v['id'])['revision'],1);self.assertEqual(self.st.state(v['id'])['overrides'],{})
                good=c.post(base+'/changes',json={'revision':1,'request_id':'fixed-ok','changes':[{'entity':'overrides','id':'W01|P001|S1','values':{'value':0}}]});self.assertEqual(good.status_code,200,good.text)
                after=c.get(base+'/store-plan-matrix',params={'product':'P001'}).json()
                self.assertEqual(after['totals'],before['totals']);self.assertEqual(after['rows'][0]['cells']['2026-08-12']['stock'],0)
                self.assertEqual(after['rows'][1]['cells']['2026-08-12']['stock'],before['totals']['2026-08-12']['stock'])
                conflict=c.post(base+'/changes',json={'revision':1,'request_id':'fixed-stale','changes':[{'entity':'overrides','id':'W01|P001|S1','values':{'value':10}}]});self.assertEqual(conflict.status_code,409)
        finally:api.app.dependency_overrides.pop(api.actor,None)

if __name__=='__main__':unittest.main()
