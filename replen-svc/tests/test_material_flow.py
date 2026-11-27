import unittest,copy
from datetime import date,timedelta
from unittest.mock import patch
from fastapi.testclient import TestClient
from test_bwcj import fixture,supplier
import test_bwcj as fixtures
from app.bwcj.engine import compute,aggregate_supply
from app.bwcj.supply import supply_plan
from app.bwcj.material_views import material_matrix,inventory_matrix
from app.bwcj import api

class MaterialFlowTests(unittest.TestCase):
    def test_material_matrix_all_grains_pagination_units_and_filters(self):
        s=fixture();s['weeks'].append({**s['weeks'][0],'id':'W02','name':'W2','date':'2026-08-19','adu':None});s['products'][0]['shares'].append(None)
        s['materials'].append({**s['materials'][0],'id':'M2','unit':'个','consumption':'循环使用'})
        s['utensils']=[{'id':'U1','warehouse':'A','material_id':'M2','required':10,'available':3}]
        result=compute(s)
        for grain in ['day','week','month','quarter','year']:
            view=material_matrix(s,result,grain)
            self.assertEqual(len(view['rows']),2);self.assertEqual({r['unit'] for r in view['totals']},{'g','个'})
            for mid in ['M1','M2']:
                row=next(r for r in view['rows'] if r['material_id']==mid)
                self.assertAlmostEqual(sum(row['cells'].values()),sum(r['quantity'] for r in result['warehouse_material'] if r['material_id']==mid))
        view=material_matrix(s,result);self.assertEqual(len(view['periods']),2);self.assertNotIn('2026-08-19',view['rows'][0]['cells'])
        bywh=material_matrix(s,result,group='warehouse');one=material_matrix(s,result,group='warehouse',size=1);self.assertEqual(one['totals'],bywh['totals'])
        filtered=material_matrix(s,result,store_id='S1');self.assertEqual(len(filtered['rows']),1);self.assertTrue(filtered['consumption_only'])
        self.assertAlmostEqual(sum(filtered['rows'][0]['cells'].values()),sum(r['quantity'] for r in result['warehouse_material'] if r['warehouse']=='A' and r['material_id']=='M1'))
        self.assertEqual(material_matrix(s,result,store_id='NO-SUCH-STORE')['rows'],[])

    def test_stock_then_receipts_then_pack_rounding_and_carry(self):
        s=fixture();s['materials'][0]['factor']=50;s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'I','warehouse':'A','material_id':'M1','available':20}]
        s['receipts']=[{'id':'R','warehouse':'A','material_id':'M1','date':'2026-08-12','quantity':10}];s['suppliers']=[supplier()]
        demands=[{'date':d,'warehouse':'A','material_id':'M1','quantity':q} for d,q in [('2026-08-12',100),('2026-08-13',30)]]
        result=supply_plan(s,demands)
        self.assertEqual(len(result['purchases']),1);self.assertEqual(result['purchases'][0]['quantity'],2);self.assertEqual(result['purchases'][0]['excess'],30)
        self.assertEqual(result['inventory_plan'][0]['closing'],30);self.assertEqual(result['inventory_plan'][1]['opening'],30);self.assertEqual(result['inventory_plan'][1]['closing'],0)
        for grain in ['day','week','month','quarter','year']:
            view=inventory_matrix(s,result,grain,'A','M1');metrics={r['id']:r for r in view['rows']}
            self.assertEqual(sum(metrics['purchase_quantity']['cells'].values()),2)
            self.assertEqual(sum(metrics['purchase']['cells'].values()),100)
        week=inventory_matrix(s,result,'week','A','M1');metrics={r['id']:r['cells']['2026-08-12'] for r in week['rows']}
        self.assertEqual(metrics['net_requirement'],100);self.assertEqual(metrics['opening'],20);self.assertEqual(metrics['closing'],0)

    def test_conservation_expiry_transfer_and_unknown_inventory(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'IA','warehouse':'A','material_id':'M1','available':1000},{'id':'IB','warehouse':'B','material_id':'M1','available':0}]
        s['lanes']=[{'id':'L','from':'A','to':'B','days':1,'cost':1,'enabled':True}];s['suppliers']=[supplier(lead=1)]
        demands=[{'date':'2026-08-13','warehouse':'A','material_id':'M1','quantity':200},{'date':'2026-08-13','warehouse':'B','material_id':'M1','quantity':300}]
        result=supply_plan(s,demands);self.assertEqual(len(result['transfers']),1);self.assertEqual(result['purchases'],[])
        for r in result['inventory_plan']:
            self.assertAlmostEqual(r['closing'],r['opening']+r['receipts']+r['transfer_in']+r['purchase']-r['demand']-r['transfer_out']-r['expired'])
        s['inventory'][0]['expiry']='2026-08-12';s['lanes']=[]
        result=supply_plan(s,demands);self.assertEqual(next(r for r in result['inventory_plan'] if r['warehouse']=='A')['expired'],1000)
        s['inventory']=[];result=supply_plan(s,demands);view=inventory_matrix(s,result,'week','A','M1')
        self.assertTrue(all(v is None for r in view['rows'] if r['id']!='demand' for v in r['cells'].values()))
        self.assertEqual(result['purchases'],[])

    def test_late_purchase_has_ledger_and_period_peak_keeps_early_shortage(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'I','warehouse':'A','material_id':'M1','available':0}];s['suppliers']=[supplier(lead=2)]
        result=supply_plan(s,[{'date':'2026-08-12','warehouse':'A','material_id':'M1','quantity':1000}])
        self.assertEqual(result['purchases'][0]['date'],'2026-08-14');last=result['inventory_plan'][-1]
        self.assertEqual(last['date'],'2026-08-14');self.assertEqual(last['purchase'],1000);self.assertEqual(last['closing'],0)
        week=inventory_matrix(s,result,'week','A','M1');cells={r['id']:r['cells']['2026-08-12'] for r in week['rows']}
        self.assertEqual(cells['shortage'],0);self.assertEqual(cells['peak_shortage'],1000)

class PublishedSnapshotTests(unittest.TestCase):
    setUp=fixtures.VersionTransactionTests.setUp
    tearDown=fixtures.VersionTransactionTests.tearDown
    def test_matrix_and_supply_use_published_revision_and_do_not_write(self):
        v=self.st.create_version(day='2026-08-12');s=self.st.state(v['id']);result=compute(s);result['source_document']=v['document'];self.documents['result/test']=result
        with self.st.db() as db:db.execute('UPDATE versions SET result_document=?,result_revision=? WHERE id=?',('result/test',1,v['id']))
        s['materials'][0]['name']='新版名称';s['project']['start']='2026-08-13';self.st.replace_state(v['id'],s,'tester','edit','','edit-snapshot',1,[])
        api.app.dependency_overrides[api.actor]=lambda:{'username':'viewer','role':'viewer'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                c=TestClient(api.app);base=f"/api/v1/bwcj/versions/{v['id']}"
                response=c.get(base+'/material-matrix');self.assertEqual(response.status_code,200,response.text);body=response.json()
                self.assertTrue(body['stale']);self.assertEqual(body['revision'],1);self.assertEqual(body['rows'][0]['name'],'茶叶')
                self.assertEqual(self.st.version(v['id'])['revision'],2)
                self.assertEqual(c.get(base+'/material-matrix',params={'grain':'bad'}).status_code,422)
        finally:api.app.dependency_overrides.pop(api.actor,None)

    def test_inventory_setup_batch_is_audited_and_undoable(self):
        v=self.st.create_version(day='2026-08-12')
        api.app.dependency_overrides[api.actor]=lambda:{'username':'planner','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                c=TestClient(api.app);base=f"/api/v1/bwcj/versions/{v['id']}"
                batch=[{'entity':'inventory_snapshot','values':{'date':'2026-08-05'}},{'entity':'inventory','id':'I1','values':{'warehouse':'A','material_id':'M1','available':100}},{'entity':'suppliers','id':'V1','values':{k:x for k,x in supplier().items() if k!='id'}}]
                response=c.post(base+'/changes',json={'revision':1,'request_id':'seed-test','reason':'测试关联库存批次','changes':batch});self.assertEqual(response.status_code,200,response.text)
                saved=response.json();audit=next(r for r in self.st.audit(v['id']) if r['id']==saved['command_id']);self.assertEqual(len(audit['changes']),3)
                response=c.post(base+'/undo/'+saved['command_id'],json={'revision':2,'request_id':'undo-seed'});self.assertEqual(response.status_code,200,response.text)
                after=self.st.state(v['id']);self.assertIsNone(after['inventory_snapshot']);self.assertEqual(after['inventory'],[]);self.assertEqual(after['suppliers'],[]);self.assertEqual(after['products'],fixture()['products'])
        finally:api.app.dependency_overrides.pop(api.actor,None)

class OlapRetryTests(unittest.TestCase):
    def test_only_idempotent_writes_are_retried_with_identical_coordinates(self):
        import httpx
        from unittest.mock import Mock
        from app.bwcj.olap import Olap,OlapError
        o=Olap();o.client.close();o.client=Mock();o.sid='test-session';o.db=85
        ok=Mock(status_code=200,text='1');o.client.post.side_effect=[httpx.ReadTimeout('slow'),ok]
        params={'database':85,'cube':1,'paths':'1,2,3','values':'100','splash':0}
        self.assertEqual(o.request('/cell/replace_bulk',params),'1');self.assertEqual(o.client.post.call_count,2)
        self.assertEqual(o.client.post.call_args_list[0].kwargs['data'],o.client.post.call_args_list[1].kwargs['data'])
        o.client.post.reset_mock();o.client.post.side_effect=httpx.ConnectError('unavailable')
        with self.assertRaises(OlapError):o.request('/cell/replace_bulk',params)
        self.assertEqual(o.client.post.call_count,2)
        o.client.post.reset_mock()
        with self.assertRaises(OlapError):o.request('/dimension/create',{'database':85,'new_name':'DoNotRetry'})
        self.assertEqual(o.client.post.call_count,1)

if __name__=='__main__':unittest.main()
