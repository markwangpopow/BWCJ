import unittest,copy
import tempfile,os,json
from pathlib import Path
from datetime import date,timedelta
from unittest.mock import patch
from app.bwcj.engine import compute,allocation,daily_totals,cup_summary,period_key,aggregate_supply
from app.bwcj.supply import supply_plan
from app.bwcj.store import invert_state,Conflict,Store
from app.bwcj.contracts import check_purchase,check_record
from app.bwcj.api import normalize_change

def fixture():
    return {'project':{'start':'2026-08-12','apply_launch':False,'calendar_confirmed':True,'roster_confirmed':True,'history_confirmed':True},
      'weeks':[{'id':'W01','name':'W1','date':'2026-08-12','stores':2,'days':7,'adu':600}],
      'products':[{'id':'P001','name':'茶','category':'茶饮','enabled':True,'shares':[.24],'safety':1.15,'launch_date':'2026-08-12'}],
      'recipes':[{'id':'R001','product_id':'P001','name':'标准','ratio':1.,'enabled':True}],
      'bom':[{'id':'B1','recipe_id':'R001','material_id':'M1','usage':10.,'unit':'g','cr':.8}],
      'materials':[{'id':'M1','name':'茶叶','category':'茶','unit':'g','purchase_unit':'箱','factor':1000.,'consumption':'按杯量消耗','enabled':True,'safety':0}],
      'stores':[{'id':'S1','name':'一店','history':3.,'warehouse':'A','company':'C1','region':'华东','active':True},{'id':'S2','name':'二店','history':1.,'warehouse':'B','company':'C1','region':'华东','active':True}],
      'warehouses':[{'id':'A','name':'一仓','enabled':True},{'id':'B','name':'二仓','enabled':True}],
      'inventory':[],'receipts':[],'suppliers':[],'lanes':[],'utensils':[],
      'inventory_snapshot':None,'overrides':{},'total_overrides':{},'purchase_edits':{},'allocation_mode':'additive'}

def supplier(code='V1',wh='ALL',capacity=None,lead=0):
    return {'id':code,'name':code,'material_id':'M1','warehouse':wh,'share':1,'price':20.,'lead_days':lead,'moq':1.,'multiple':1.,'capacity':capacity,'priority':1,'enabled':True,'approved':True}

class PlanningTests(unittest.TestCase):
    def test_cups_and_bom_reconcile(self):
        s=fixture();r=compute(s)
        self.assertTrue(r['ready']);self.assertAlmostEqual(r['product_week']['W01|P001']['sales'],2016)
        self.assertAlmostEqual(r['product_week']['W01|P001']['stock'],2318.4)
        self.assertAlmostEqual(sum(x['quantity'] for x in r['warehouse_material']),2318.4*10/.8)
        a=[x for x in r['warehouse_material'] if x['warehouse']=='A']
        self.assertAlmostEqual(sum(x['quantity'] for x in a),2318.4*10/.8*.75)
    def test_precision_no_early_round(self):
        s=fixture();s['weeks'][0].update(adu=610,stores=7000);s['products'][0]['shares']=[.15]
        r=daily_totals(s)
        self.assertEqual(r[0]['adu'],91.5);self.assertAlmostEqual(sum(x['sales'] for x in r),4483500)
    def test_zero_override_and_fixed_conservation(self):
        s=fixture();s['overrides']['W01|P001|S1']={'value':0.}
        rows=list(allocation(s,daily_totals(s)))
        self.assertEqual(sum(x['stock'] for x in rows if x['store_id']=='S1'),0)
        self.assertAlmostEqual(sum(x['stock'] for x in rows),2318.4*.25)
        self.assertAlmostEqual(cup_summary(s)['W01|P001']['stock'],2318.4*.25)
        s['allocation_mode']='fixed';rows=list(allocation(s,daily_totals(s)))
        self.assertAlmostEqual(sum(x['stock'] for x in rows),2318.4)
    def test_fixed_lock_exceeds_total(self):
        s=fixture();s['allocation_mode']='fixed';s['overrides']['W01|P001|S1']={'value':3000}
        with self.assertRaises(ValueError):list(allocation(s,daily_totals(s)))
    def test_bad_recipe_blocks_material(self):
        s=fixture();s['recipes'][0]['ratio']=.86;r=compute(s)
        self.assertFalse(r['ready']);self.assertEqual(r['warehouse_material'],[])
    def test_unknown_inventory_not_zero(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'}
        r=supply_plan(s,[{'date':'2026-08-12','warehouse':'A','material_id':'M1','quantity':1000}])
        self.assertEqual(r['inventory_plan'][0]['shortage'],None);self.assertEqual(r['purchases'],[])
    def test_positive_lead_transfer_and_donor_protection(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'}
        s['inventory']=[{'id':'I1','warehouse':'A','material_id':'M1','available':1000,'expiry':''},{'id':'I2','warehouse':'B','material_id':'M1','available':0,'expiry':''}]
        s['lanes']=[{'id':'L1','from':'A','to':'B','days':2,'cost':1,'capacity':None,'enabled':True}]
        r=supply_plan(s,[{'date':'2026-08-14','warehouse':'B','material_id':'M1','quantity':600},{'date':'2026-08-15','warehouse':'A','material_id':'M1','quantity':500}])
        self.assertEqual(r['transfers'][0]['date'],'2026-08-12');self.assertEqual(r['transfers'][0]['quantity'],500)
        self.assertEqual(next(x for x in r['inventory_plan'] if x['date']=='2026-08-14' and x['warehouse']=='B')['shortage'],100)
    def test_supplier_capacity_shared_across_warehouses(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'};s['suppliers']=[supplier(capacity=1)]
        s['inventory']=[{'id':w,'warehouse':w,'material_id':'M1','available':0} for w in ['A','B']]
        r=supply_plan(s,[{'date':'2026-08-12','warehouse':w,'material_id':'M1','quantity':1000} for w in ['A','B']])
        self.assertEqual(sum(p['quantity'] for p in r['purchases']),1);self.assertEqual(sum(p['shortage'] for p in r['inventory_plan']),1000)
    def test_late_purchase_not_received_early(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'};s['suppliers']=[supplier(lead=2)]
        s['inventory']=[{'id':'I','warehouse':'A','material_id':'M1','available':0}]
        r=supply_plan(s,[{'date':'2026-08-12','warehouse':'A','material_id':'M1','quantity':1000},{'date':'2026-08-14','warehouse':'A','material_id':'M1','quantity':1000}])
        self.assertTrue(all(p['date']>='2026-08-14' for p in r['purchases']))
        self.assertEqual(r['inventory_plan'][0]['purchase'],0);self.assertEqual(r['inventory_plan'][0]['shortage'],1000)
        self.assertEqual(sum(p['quantity'] for p in r['purchases']),2)
    def test_manual_purchase_and_deleted_recommendation(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'};s['suppliers']=[supplier()]
        s['inventory']=[{'id':'I','warehouse':'A','material_id':'M1','available':0}]
        d=[{'date':'2026-08-12','warehouse':'A','material_id':'M1','quantity':1000}]
        pid='PO-2026-08-12-A-M1-V1';s['purchase_edits'][pid]={'deleted':True}
        self.assertEqual(supply_plan(s,d)['purchases'],[])
        s['purchase_edits']['MANUAL-1']={'manual':True,'date':'2026-08-12','warehouse':'A','material_id':'M1','supplier_id':'V1','quantity':2,'price':20}
        r=supply_plan(s,d);self.assertEqual(r['inventory_plan'][0]['closing'],1000);self.assertEqual(len(r['purchases']),1)
    def test_fefo_expiry_no_phantom_stock(self):
        s=fixture();s['inventory_snapshot']={'date':'2026-08-12'}
        s['inventory']=[{'id':'I','warehouse':'A','material_id':'M1','available':1000,'expiry':'2026-08-12'}]
        r=supply_plan(s,[{'date':'2026-08-13','warehouse':'A','material_id':'M1','quantity':100}])
        self.assertEqual(r['inventory_plan'][0]['expired'],1000);self.assertEqual(r['inventory_plan'][0]['shortage'],100)
    def test_balance_aggregation_not_sum(self):
        rows=[{'date':d,'warehouse':'A','material_id':'M1','opening':o,'closing':c,'demand':10,'status':'已平衡','shortage':0} for d,o,c in [('2026-08-12',100,90),('2026-08-13',90,80)]]
        r=aggregate_supply(rows,'inventory','month','2026-08-12')[0]
        self.assertEqual(r['opening'],100);self.assertEqual(r['closing'],80);self.assertEqual(r['demand'],20)
        self.assertEqual(period_key('2026-08-18','week','2026-08-12'),'2026-08-12')
        self.assertEqual(period_key('2026-08-18','quarter'),'2026-Q3')
    def test_selective_undo_preserves_unrelated_edits(self):
        before={'products':[{'id':'P1','safety':1.,'name':'a'}],'overrides':{}}
        after=copy.deepcopy(before);after['products'][0]['safety']=1.2
        current=copy.deepcopy(after);current['products'][0]['name']='b'
        result=invert_state(before,after,current)
        self.assertEqual(result['products'][0],{'id':'P1','safety':1.,'name':'b'})
        current['products'][0]['safety']=1.3
        with self.assertRaises(Conflict):invert_state(before,after,current)
    def test_purchase_contract_rejects_wrong_supplier(self):
        s=fixture();s['suppliers']=[supplier(wh='B')];s['inventory_snapshot']={'date':'2026-08-12'}
        with self.assertRaises(ValueError):check_purchase({'supplier_id':'V1','warehouse':'A','material_id':'M1','quantity':1,'price':20,'date':'2026-08-12'},s)
    def test_daily_snapshot_copied_directly(self):
        st=object.__new__(Store)
        with patch.object(st,'create_version',return_value={'id':'new'}) as fn:
            st.create_from_document('parent','cutoff-document','2026-08-13')
            self.assertEqual(fn.call_args.kwargs['source_document'],'cutoff-document')
    def test_negative_and_foreign_keys_rejected(self):
        s=fixture()
        with self.assertRaises(ValueError):normalize_change(s,{'entity':'bom','id':'B1','values':{'cr':0}})
        with self.assertRaises(ValueError):normalize_change(s,{'entity':'inventory','values':{'warehouse':'UNKNOWN','material_id':'M1','available':0}})
    def test_launch_day_and_missing_parameter(self):
        s=fixture();s['project']['apply_launch']=True;s['products'][0]['launch_date']='2026-08-18'
        self.assertEqual(len(daily_totals(s)),1)
        s['weeks'][0]['adu']=None;self.assertEqual(daily_totals(s),[])
    def test_manual_sales_updates_effective_adu(self):
        s=fixture();s['total_overrides']['W01|P001']={'sales':2800}
        summary=cup_summary(s)['W01|P001']
        self.assertEqual(summary['adu'],200)
        self.assertAlmostEqual(summary['stock'],3220)
    def test_planned_store_count_does_not_require_matching_actual_stores(self):
        for legacy_setting in [None,False,True]:
            s=fixture();s['weeks'][0]['stores']=3
            if legacy_setting is not None:s['project']['allow_roster_scale']=legacy_setting
            r=compute(s)
            self.assertTrue(r['ready']);self.assertEqual(r['product_week']['W01|P001']['sales'],3024)
            self.assertEqual([i['level'] for i in r['issues'] if i['code']=='STORE_COUNT'],['warning'])
            self.assertAlmostEqual(sum(x['stock'] for x in allocation(s,daily_totals(s))),3024*1.15)
            self.assertEqual(s['weeks'][0]['stores'],3)

class VersionTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.documents={}
        self.patches=[patch('app.bwcj.config.PG_DSN',''),patch('app.bwcj.config.LOCAL_DATA',Path(self.tmp.name)),patch.dict(os.environ,{'BWCJ_ADMIN_PASSWORD':'test-only-pass-123'}),patch('app.bwcj.store.load_source',return_value=fixture()),patch('app.bwcj.store.olap.put_document',side_effect=lambda k,v:self.documents.update({k:copy.deepcopy(v)})),patch('app.bwcj.store.olap.get_document',side_effect=lambda k:copy.deepcopy(self.documents.get(k))),patch('app.bwcj.store.olap.save')]
        for p in self.patches:p.start()
        self.st=Store()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def test_idempotence_and_concurrent_revision(self):
        v=self.st.create_version(day='2026-08-12');s=self.st.state(v['id']);s['products'][0]['safety']=1.2
        first=self.st.replace_state(v['id'],s,'u','edit','测试','req-1',1,[])
        again=self.st.replace_state(v['id'],s,'u','edit','测试','req-1',1,[])
        self.assertTrue(again['replayed']);self.assertEqual(first['version']['revision'],2)
        with self.assertRaises(Conflict):self.st.replace_state(v['id'],s,'u','edit','过期','req-2',1,[])
        self.assertEqual(len(self.st.audit(v['id'])),2)
    def test_jedox_failure_does_not_publish_pointer(self):
        v=self.st.create_version(day='2026-08-12');s=self.st.state(v['id'])
        with patch('app.bwcj.store.olap.save',side_effect=RuntimeError('unavailable')):
            with self.assertRaises(RuntimeError):self.st.replace_state(v['id'],s,'u','edit','测试','req-fail',1,[])
        self.assertEqual(self.st.version(v['id'])['revision'],1)
        self.assertEqual(self.st.audit(v['id'])[0]['status'],'failed')
    def test_daily_cutoff_uses_historical_snapshot_once(self):
        v=self.st.create_version(day='2026-08-12');cutoff_doc=v['document'];late=self.st.state(v['id']);late['products'][0]['safety']=1.4
        self.st.replace_state(v['id'],late,'u','edit','跨日修改','late',1,[])
        child=self.st.create_from_document(v['id'],cutoff_doc,'2026-08-13')
        self.assertEqual(self.st.state(child['id'])['products'][0]['safety'],1.15)
        self.assertEqual(child['revision'],1)
        self.assertEqual(self.st.version(v['id'])['status'],'frozen')
        self.assertEqual(self.st.create_from_document(v['id'],cutoff_doc,'2026-08-13')['id'],child['id'])


    def test_optional_reasons_are_saved_with_complete_audit(self):
        from fastapi.testclient import TestClient
        from app.bwcj import api
        v=self.st.create_version(day='2026-08-12')
        api.app.dependency_overrides[api.actor]=lambda:{'username':'reason-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client=TestClient(api.app)
                for i,reason in enumerate([{}, {'reason':''}, {'reason':None}, {'reason':'  \n\t'}, {'reason':'  调整安全系数  '}]):
                    current=self.st.version(v['id']);before=self.st.state(v['id'])['products'][0]['safety'];after=1.2+i/10
                    response=client.post(f"/api/v1/bwcj/versions/{v['id']}/changes",json={**reason,'revision':current['revision'],'request_id':f'optional-{i}','changes':[{'entity':'products','id':'P001','values':{'safety':after}}]})
                    self.assertEqual(response.status_code,200,response.text)
                    cid=response.json()['command_id'];row=next(r for r in self.st.audit(v['id']) if r['id']==cid)
                    self.assertEqual(row['reason'],'调整安全系数' if i==4 else '')
                    self.assertEqual(row['actor'],'reason-test');self.assertEqual(row['status'],'committed');self.assertTrue(row['created'])
                    self.assertEqual(row['changes'][0]['before']['safety'],before);self.assertEqual(row['changes'][0]['after']['safety'],after)
        finally:api.app.dependency_overrides.pop(api.actor,None)

    def test_optional_reason_undo_and_reconcile(self):
        from fastapi.testclient import TestClient
        from app.bwcj import api
        v=self.st.create_version(day='2026-08-12')
        before=self.st.state(v['id'])['products'][0]['safety']
        api.app.dependency_overrides[api.actor]=lambda:{'username':'reason-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client=TestClient(api.app)
                saved=client.post(f"/api/v1/bwcj/versions/{v['id']}/changes",json={'revision':1,'request_id':'edit','changes':[{'entity':'products','id':'P001','values':{'safety':1.5}}]})
                self.assertEqual(saved.status_code,200,saved.text)
                undone=client.post(f"/api/v1/bwcj/versions/{v['id']}/undo/{saved.json()['command_id']}",json={'revision':2,'request_id':'undo','reason':''})
                self.assertEqual(undone.status_code,200,undone.text);self.assertEqual(self.st.state(v['id'])['products'][0]['safety'],before)
                reconciled=client.post(f"/api/v1/bwcj/versions/{v['id']}/reconcile-stores",json={'revision':3,'request_id':'reconcile'})
                self.assertEqual(reconciled.status_code,200,reconciled.text)
                self.assertTrue(all(row['reason']=='' for row in self.st.audit(v['id']) if row['action'] in ['edit','undo','reconcile_stores']))
        finally:api.app.dependency_overrides.pop(api.actor,None)

    def test_optional_reason_keeps_business_validation_and_permissions(self):
        from fastapi.testclient import TestClient
        from app.bwcj import api
        v=self.st.create_version(day='2026-08-12')
        api.app.dependency_overrides[api.actor]=lambda:{'username':'reason-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client=TestClient(api.app)
                payload={'revision':1,'request_id':'invalid','changes':[{'entity':'products','id':'P001','values':{'safety':-1}}]}
                self.assertEqual(client.post(f"/api/v1/bwcj/versions/{v['id']}/changes",json=payload).status_code,422)
                api.app.dependency_overrides[api.actor]=lambda:{'username':'buyer-test','role':'buyer'}
                payload['changes'][0]['values']['safety']=1.5
                self.assertEqual(client.post(f"/api/v1/bwcj/versions/{v['id']}/changes",json=payload).status_code,403)
                self.assertEqual(self.st.version(v['id'])['revision'],1)
        finally:api.app.dependency_overrides.pop(api.actor,None)

if __name__=='__main__':unittest.main()
