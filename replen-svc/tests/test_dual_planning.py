import copy,io,unittest
from unittest.mock import patch
from openpyxl import load_workbook
from fastapi.testclient import TestClient
from app.bwcj import api
from app.bwcj.dual_forecast import edit_partition,check_policy,read_part,dispatch_day
from app.bwcj.collection_api import commit_collection,matrix,adopt,comparison
from app.bwcj.business_data import commit,data_snapshot,normalize,rows_for
from app.bwcj.dashboards import ledger,dc_report,distributed,fulfillment,accuracy
from app.bwcj.engine import compute,daily_totals,allocation
from app.bwcj.material_rounding import POLICY
from app.bwcj.store import Conflict
import test_bwcj as base

USER={'username':'tester','role':'admin','grants':{}}
def state():
    s=base.fixture();s.update(cup_rounding='integer_total_v1',material_rounding=POLICY);return s
def cfg(source='bottom_up',missing='zero'):
    return {'defaults':{t:{'source':source,'missing':missing} for t in ['新品','常规品']},'exceptions':[]}
def data_heads(data):return {k:{'document':k,'revision':1} for k in data}

class Math(unittest.TestCase):
    def test_adopted_bottom_up_rejects_ignored_legacy_edit(self):
        s=state();s['forecast_adoption']=cfg()
        with self.assertRaisesRegex(ValueError,'底层填报'):api.normalize_change(s,{'entity':'overrides','id':'W01|P001|S1','values':{'value':30}})
    def test_clear_stock_override_preserves_sales(self):
        s=state();cells={'S1|2026-08-12':{'sales':10,'stock':15}}
        out=edit_partition(s,s['products'][0],s['weeks'][0],cells,[{'store_id':'S1','period':'2026-08-12','metric':'stock','clear':True}])
        self.assertEqual(out,{'S1|2026-08-12':{'sales':10}})
    def test_week_total_rounds_once(self):
        s=state();out=edit_partition(s,s['products'][0],s['weeks'][0],{},[{'store_id':'S1','period':'2026-08-12','grain':'week','value':10.1}]);self.assertEqual(sum(r['sales'] for r in out.values()),11);self.assertTrue(all(isinstance(r['sales'],int) for r in out.values()))
    def test_day_lock_and_week_remainder(self):
        s=state();cells={'S1|2026-08-12':{'sales':3,'locked':True}};out=edit_partition(s,s['products'][0],s['weeks'][0],cells,[{'store_id':'S1','period':'2026-08-12','grain':'week','value':10}]);self.assertEqual(sum(r['sales'] for r in out.values()),10);self.assertEqual(out['S1|2026-08-12']['sales'],3)
        with self.assertRaises(ValueError):edit_partition(s,s['products'][0],s['weeks'][0],cells,[{'store_id':'S1','period':'2026-08-12','grain':'week','value':2}])
    def test_duplicate_overlap_and_negative_rejected(self):
        s=state();p=s['products'][0];w=s['weeks'][0]
        for changes in [[{'store_id':'S1','period':w['date'],'grain':'week','value':10},{'store_id':'S1','period':w['date'],'value':1}],[{'store_id':'S1','period':w['date'],'value':-1}]]:
            with self.assertRaises(ValueError):edit_partition(s,p,w,{},changes)
    def test_input_independent_of_market_days(self):
        s=state();s['weeks'][0].update(days=None,adu=None,stores=None);s['forecast_adoption']=cfg();s['collection']={'submitted':{'P001|W01':{'S1|2026-08-12':{'sales':120}}}}
        rows=list(allocation(s,daily_totals(s)));self.assertEqual(sum(r['sales'] for r in rows),120);self.assertEqual(sum(r['stock'] for r in rows),138)
    def test_no_double_source_safety_override_and_old_override(self):
        s=state();s['forecast_adoption']=cfg();s['collection']={'submitted':{'P001|W01':{'S1|2026-08-12':{'sales':120,'stock':130}}}};s['overrides']['W01|P001|S1']={'value':9999};s['total_overrides']['W01|P001']={'stock':99999}
        rows=list(allocation(s,daily_totals(s)));self.assertEqual(sum(r['sales'] for r in rows),120);self.assertEqual(sum(r['stock'] for r in rows),130)
    def test_explicit_zero_is_not_fallback(self):
        s=state();s['forecast_adoption']=cfg(missing='top_down');s['collection']={'submitted':{'P001|W01':{'S1|2026-08-12':{'sales':0}}}}
        rows=list(allocation(s,daily_totals(s)));r=next(r for r in rows if r['store_id']=='S1' and r['date']=='2026-08-12');self.assertEqual(r['sales'],0);self.assertEqual(r['stock'],0);self.assertEqual(r['forecast_origin'],'bottom_up');self.assertTrue(any(r['forecast_origin']=='top_down_fallback' for r in rows))
    def test_strict_missing_rejected(self):
        s=state();s['forecast_adoption']=cfg(missing='strict')
        with self.assertRaises(ValueError):daily_totals(s)
    def test_rule_exceptions_cannot_overlap(self):
        s=state();c=cfg();c['exceptions']=[{'product_id':'P001','start':'2026-08-12','end':'2026-08-18','source':'top_down','missing':'strict'}]*2
        with self.assertRaises(ValueError):check_policy(s,c)
    def test_material_origins_reconcile(self):
        s=state();s['forecast_adoption']=cfg(missing='top_down');s['collection']={'submitted':{'P001|W01':{'S1|2026-08-12':{'sales':11}}}}
        r=compute(s);self.assertEqual(sum(x['quantity'] for x in r['material_sources']),sum(x['quantity'] for x in r['warehouse_material']));self.assertEqual({x['forecast_origin'] for x in r['material_sources']},{'bottom_up','top_down_fallback'})
    def test_cross_month_sums(self):
        s=state();s['weeks'][0]['date']='2026-08-29';s['project']['start']='2026-08-29';s['collection']={'draft':{'P001|W01':{f'S1|{d}':{'sales':v} for d,v in [('2026-08-29',3),('2026-09-01',7)]}}}
        m=matrix(s,{'grain':'month'},USER);r=next(r for r in m['rows'] if r['store_id']=='S1');self.assertEqual(r['cells']['2026-08']['value'],3);self.assertEqual(r['cells']['2026-09']['value'],7)
    def test_filtered_matrix_export_scope(self):
        s=state();m=matrix(s,{'warehouse':'A','grain':'week','size':10},USER,True);self.assertEqual(m['total'],1)
    def test_ledger_late_receipts_and_unknowns(self):
        d=[{'date':'2026-08-12','location':'A','material_id':'M1','quantity':10},{'date':'2026-08-13','location':'A','material_id':'M1','quantity':5}];initial={('A','M1'):{'date':'2026-08-12','lots':[{'quantity':2,'expiry':'2026-08-12'}]}};rec=[{'date':'2026-08-13','location':'A','material_id':'M1','quantity':20}]
        r=ledger(d,initial,rec,[],'2026-08-12','2026-08-13');self.assertEqual(r[0]['shortage'],8);self.assertEqual(r[1]['closing'],7);self.assertEqual(r[1]['available'],12)
        self.assertIsNone(ledger(d,{},rec,[],'2026-08-12','2026-08-13')[0]['closing'])
    def test_confirmed_vs_recommended(self):
        s=state();s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'i','warehouse':'A','material_id':'M1','available':0}];s['suppliers']=[base.supplier()];r=compute(s)
        firm=dc_report(s,r,{}, {},USER);planned=dc_report(s,r,{}, {'basis':'planned'},USER)
        self.assertTrue(any(x['status']=='缺货' for x in firm['rows']));self.assertFalse(any(x['status']=='缺货' and x['warehouse']=='A' for x in planned['rows']))
    def test_shared_supply_conservation(self):
        s=state();s['stores'][1]['warehouse']='A';s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'i','warehouse':'A','material_id':'M1','available':100}];r=compute(s);rows=list(distributed(s,r,{},{}));self.assertLessEqual(sum(x['fulfilled'] or 0 for x in rows),100);self.assertTrue(all((x['fulfilled'] or 0)<=x['quantity'] for x in rows))
    def test_accuracy_zero_and_lag_no_hindsight(self):
        s=state();data={'sales':{'rows':[{'date':'2026-08-12','store_id':'S1','product_id':'P001','quantity':0,'complete':True}]},'forecast_history':{'rows':[{'issued_at':'2026-08-11','date':'2026-08-12','store_id':'S1','product_id':'P001','source':'adopted','quantity':5}]}}
        with patch('app.bwcj.business_data.read_part',side_effect=lambda k:data[k]):
            r=accuracy(s,data_heads(data),{'lag':7},USER);self.assertEqual(r['summary']['有效日明细'],0)
            r=accuracy(s,data_heads(data),{'lag':1},USER);self.assertIsNone(r['summary']['WAPE']);self.assertEqual(r['rows'][0]['absolute_error'],5)
    def test_accuracy_abs_error_not_cancelled(self):
        s=state();data={'sales':{'rows':[{'date':d,'store_id':'S1','product_id':'P001','quantity':100,'complete':True} for d in ['2026-08-12','2026-08-13']]},'forecast_history':{'rows':[{'issued_at':'2026-08-01','date':d,'store_id':'S1','product_id':'P001','source':'adopted','quantity':q} for d,q in [('2026-08-12',90),('2026-08-13',110)]]}}
        with patch('app.bwcj.business_data.read_part',side_effect=lambda k:data[k]):
            r=accuracy(s,data_heads(data),{},USER);self.assertEqual(r['summary']['WAPE'],.1);self.assertEqual(r['summary']['偏差率'],0)
    def test_unreconciled_receipts_not_zero_service(self):
        s=state();data={'orders':{'rows':[{'id':'O1','date':'2026-08-12','store_id':'S1','material_id':'M1','quantity':100,'complete':False}]}}
        with patch('app.bwcj.business_data.read_part',side_effect=lambda k:data[k]):
            r=fulfillment(s,{},data_heads(data),{'mode':'actual'},USER);self.assertIsNone(r['rows'][0]['rate']);self.assertEqual(r['summary']['数据待补充'],1)
            data['orders']['rows'][0]['complete']=True;r=fulfillment(s,{},data_heads(data),{'mode':'actual'},USER);self.assertEqual(r['rows'][0]['rate'],0)
    def test_confirmed_transfers_reserve_before_recommendations(self):
        s=state();s['inventory_snapshot']={'date':'2026-08-12'};s['inventory']=[{'id':'a','warehouse':'A','material_id':'M1','available':100},{'id':'b','warehouse':'B','material_id':'M1','available':0}];s['planning_data']={'confirmed_transfers':'transfers-test'}
        from app.bwcj.supply import supply_plan
        with patch('app.bwcj.dual_forecast.read_part',return_value={'rows':[{'id':'T1','from':'A','warehouse':'B','date':'2026-08-12','arrival':'2026-08-13','material_id':'M1','quantity':60}]}):
            r=supply_plan(s,[{'date':'2026-08-13','warehouse':'B','material_id':'M1','quantity':50}]);self.assertEqual(r['transfers'][0]['status'],'已确认');self.assertEqual(next(x for x in r['inventory_plan'] if x['warehouse']=='B' and x['date']=='2026-08-13')['closing'],10)

class Transactions(unittest.TestCase):
    setUp=base.VersionTransactionTests.setUp
    def tearDown(self):read_part.cache_clear();base.VersionTransactionTests.tearDown(self)
    def version(self):
        with patch('app.bwcj.store.load_source',return_value=state()):return self.st.create_version(day='2026-08-12')
    def test_save_draft_does_not_change_forecast_and_replay(self):
        v=self.version();before=daily_totals(self.st.state(v['id']));body={'revision':1,'request_id':'save','changes':[{'product_id':'P001','store_id':'S1','period':'2026-08-12','grain':'week','value':10}]}
        saved=commit_collection(self.st,v['id'],body,USER);s=self.st.state(v['id']);self.assertEqual(daily_totals(s),before);self.assertTrue(commit_collection(self.st,v['id'],body,USER)['replayed']);self.assertIsInstance(s['collection']['draft']['P001|W01'],str)
        with self.assertRaises(Conflict):commit_collection(self.st,v['id'],{**body,'request_id':'stale'},USER)
    def test_adopt_snapshot_and_undo(self):
        v=self.version();saved=commit_collection(self.st,v['id'],{'revision':1,'request_id':'save','changes':[{'product_id':'P001','store_id':'S1','period':'2026-08-12','grain':'week','value':10}]},USER)
        with patch.object(api,'get_store',return_value=self.st):r=adopt(v['id'],{'revision':2,'request_id':'adopt','config':cfg(),'calculate':False},USER)
        self.assertEqual(sum(x['sales'] for x in daily_totals(self.st.state(v['id']))),10)
        self.st.undo(v['id'],r['command_id'],USER['username'],3,'undo','');self.assertNotIn('forecast_adoption',self.st.state(v['id']))
    def test_atomic_failure_preserves_pointer(self):
        v=self.version()
        with patch.object(api.olap,'save',side_effect=RuntimeError('failed')):
            with self.assertRaises(RuntimeError):commit_collection(self.st,v['id'],{'revision':1,'request_id':'bad','changes':[{'product_id':'P001','store_id':'S1','period':'2026-08-12','value':10}]},USER)
        self.assertEqual(self.st.version(v['id'])['revision'],1)
    def test_business_revisions_do_not_revise_plan(self):
        v=self.version();body={'version':v['id'],'revision':0,'request_id':'sales','rows':[{'date':'2026-08-12','store_id':'S1','product_id':'P001','quantity':123,'complete':'是'}]};r=commit(self.st,'sales',body,USER);self.assertEqual(r['revision'],1);self.assertEqual(self.st.version(v['id'])['revision'],1);self.assertTrue(commit(self.st,'sales',body,USER)['replayed']);self.assertEqual(rows_for(data_snapshot(self.st),'sales')[0]['quantity'],123)
    def test_scope_denies_other_store(self):
        v=self.version();user={**USER,'role':'planner','grants':{'stores':['S2']}}
        with self.assertRaises(Exception):commit_collection(self.st,v['id'],{'revision':1,'request_id':'bad-scope','changes':[{'product_id':'P001','store_id':'S1','period':'2026-08-12','value':10}]},user)
    def test_receipt_cannot_reference_other_order(self):
        v=self.version()
        with self.assertRaises(ValueError):commit(self.st,'store_receipts',{'version':v['id'],'revision':0,'request_id':'receipt','rows':[{'id':'r','order_id':'missing','store_id':'S1','material_id':'M1','expected_date':'2026-08-12','received_date':'2026-08-12','quantity':1,'status':'已收货'}]},USER)
    def test_http_excel_roundtrip_and_locked_version(self):
        v=self.version();vid=v['id'];api.app.dependency_overrides[api.actor]=lambda:USER
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client=TestClient(api.app);url=f'/api/v1/bwcj/versions/{vid}/collection'
                response=client.post(url+'/excel',json={'grain':'week','warehouse':'A','template':True});self.assertEqual(response.status_code,200)
                wb=load_workbook(io.BytesIO(response.content));self.assertEqual(wb['数据'].max_row,2);wb['数据']['E2']=10.1;out=io.BytesIO();wb.save(out)
                preview=client.post(url+'/preview',files={'file':('a.xlsx',out.getvalue())});self.assertEqual(preview.status_code,200,preview.text);self.assertTrue(preview.json()['valid'])
                r=client.post(url+'/import/'+preview.json()['id'],json={'request_id':'http-import'});self.assertEqual(r.status_code,200,r.text)
                query=client.post(url+'/query',json={'grain':'week','warehouse':'A'}).json();self.assertEqual(query['rows'][0]['cells']['2026-08-12']['value'],11)
                self.assertEqual(client.post(url+'/preview',files={'file':('a.xlsx',out.getvalue())}).status_code,409)
                with self.st.db() as db:db.execute("UPDATE versions SET status='frozen' WHERE id=?",(vid,))
                self.assertEqual(client.post(url+'/save',json={'revision':2,'request_id':'frozen','changes':[]}).status_code,409)
        finally:api.app.dependency_overrides.clear()
    def test_http_business_import_preview_failure_and_undo(self):
        v=self.version();api.app.dependency_overrides[api.actor]=lambda:USER
        try:
            with patch.object(api,'get_store',return_value=self.st):
                cl=TestClient(api.app);url='/api/v1/bwcj/business-data/sales'
                x=cl.post(url+'/excel',json={'version':v['id'],'template':True});wb=load_workbook(io.BytesIO(x.content));wb['数据'].append(['2026-08-12','S1','P001',3,'是']);out=io.BytesIO();wb.save(out)
                p=cl.post(url+'/preview?version='+v['id'],files={'file':('a.xlsx',out.getvalue())});self.assertEqual(p.status_code,200,p.text);self.assertTrue(p.json()['valid'])
                r=cl.post(url+'/import/'+p.json()['id'],json={'request_id':'bi'});self.assertEqual(r.status_code,200,r.text);self.assertEqual(cl.get(url).json()['rows'][0]['quantity'],3)
                undone=cl.post(url+'/undo/'+r.json()['command_id'],json={'request_id':'bu','version':v['id']});self.assertEqual(undone.status_code,200,undone.text);self.assertEqual(cl.get(url).json()['total'],0)
        finally:api.app.dependency_overrides.clear()

if __name__=='__main__':unittest.main()
