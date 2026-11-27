import copy,io,json,unittest
from unittest.mock import patch
from openpyxl import load_workbook
from fastapi.testclient import TestClient
import test_bwcj as base
from test_store_excel import scenario,version
from app.bwcj import api
from app.bwcj.forecast_rules import evaluate,check_definition,run_rule,BUILTINS
from app.bwcj.forecast_inputs import workbook,preview,validate_cell
from app.bwcj.integer_cups import allocation,daily_totals,week_plans
from app.bwcj.engine import compute
from app.bwcj.material_rounding import POLICY,material_rows
from app.bwcj.material_lineage import lineage
from app.bwcj.planning_reports import build_report,excel
from app.bwcj.store_matrix import store_matrix

def state():
    s=scenario(2,3);s['material_rounding']=POLICY;return s

class Expressions(unittest.TestCase):
    def test_safe_decimal_and_lazy_if(self):
        self.assertEqual(evaluate('CEIL(0.1 * 10)',{}),1)
        self.assertEqual(evaluate('IF(x > 0, 9 / x, 0)',{'x':0}),0)
        for expression in ['__import__("os")','x.__class__','[1][0]','2 ** 999','1/0','-1','MAX()','IF(1,2)','True','1e309']:
            with self.subTest(expression=expression),self.assertRaises(ValueError):evaluate(expression,{'x':2})
    def test_undefined_cycle_bounds(self):
        for expression in ['forecast_sales','unknown']:
            with self.assertRaises(ValueError):check_definition({**BUILTINS[0],'sales':expression})
        with self.assertRaises(ValueError):check_definition({**BUILTINS[0],'parameters':[{'key':'x','min':10,'default':1}]})
    def test_product_adu_and_direct_week_quantity(self):
        s=state();p=s['products'][0];w=s['weeks'][0]
        p.update(forecast_rule='product_adu@1',forecast_params={'default':{'product_adu':1.1}})
        self.assertEqual(run_rule(s,p,w,0,7),(16,19))
        p.update(forecast_rule='quantity@1',forecast_params={'W01':{'quantity':10.01}})
        plans=list(week_plans(s));self.assertEqual(len(plans),1);self.assertEqual(plans[0]['sales'],11);self.assertEqual(plans[0]['stock'],13)

class DirectForecast(unittest.TestCase):
    def test_imported_daily_shape_safety_once_and_source_replacement(self):
        s=state();p=s['products'][0];p.update(forecast_source='import')
        s['forecast_inputs']={'2026-08-12|P001|S00001':{'sales':5},'2026-08-13|P001|S00001':{'stock':11}}
        rows=list(allocation(s,daily_totals(s)));self.assertEqual(sum(r['sales'] for r in rows),5);self.assertEqual(sum(r['stock'] for r in rows),17)
        day=store_matrix(s,'P001',grain='day')['rows'][0]['cells'];self.assertEqual(day['2026-08-12']['stock'],6);self.assertEqual(day['2026-08-13']['stock'],11)
        s['forecast_inputs']['2026-08-12|P001|S00001']['stock']=9
        self.assertEqual(sum(r['stock'] for r in allocation(s,daily_totals(s))),20)
    def test_rule_fallback_and_overrides_conserve(self):
        s=state();p=s['products'][0];p.update(forecast_source='import',input_fallback='rule');s['forecast_inputs']={'2026-08-12|P001|S00001':{'stock':0}}
        s['total_overrides']={'W01|P001':{'stock':100}};s['overrides']={'W01|P001|S00001':{'value':35}};s['allocation_mode']='fixed'
        plan=list(week_plans(s))[0];self.assertEqual(plan['store_stock'],[35,65]);self.assertEqual(sum(sum(row) for row in plan['daily_stock']),100)
    def test_stock_upload_without_market_parameters(self):
        s=state();s['products'][0].update(forecast_source='import');s['weeks'][0].update(adu=None,stores=None,days=None)
        s['forecast_inputs']={'2026-08-12|P001|S00001':{'stock':123}}
        self.assertEqual(sum(r['stock'] for r in allocation(s,daily_totals(s))),123)
    def test_daily_and_weekly_file_validation(self):
        s=state();v=version();wb=load_workbook(io.BytesIO(workbook(s,v,True)));sheet=wb['预测明细'];sheet.append(['2026-08-12','周','S00001','P001',None,10.1]);out=io.BytesIO();wb.save(out)
        r=preview(s,v,out.getvalue(),'x.xlsx');self.assertTrue(r['valid']);self.assertEqual(sum(c['values']['stock'] for c in r['changes'] if c['entity']=='forecast_inputs'),11)
        sheet.append(['2026-08-13','日','S00001','P001',1,None]);out=io.BytesIO();wb.save(out)
        r=preview(s,v,out.getvalue(),'x.xlsx');self.assertFalse(r['valid'])
        with self.assertRaises(ValueError):preview(s,{**v,'revision':2},out.getvalue(),'x.xlsx')
    def test_cells_reject_unknown_entities_negative_and_outside_date(self):
        s=state()
        for key,v in [('2026-01-01|P001|S00001',{'stock':1}),('2026-08-12|P001|X',{'stock':1}),('2026-08-12|P001|S00001',{'stock':-1})]:
            with self.assertRaises(ValueError):validate_cell(s,key,v)

class LineageReports(unittest.TestCase):
    def fixture(self):
        s=state();p=copy.deepcopy(s['products'][0]);p.update(id='P002',name='常规茶',product_type='常规品');s['products'].append(p)
        s['recipes'].append({**s['recipes'][0],'id':'R002','product_id':'P002'});s['bom'].append({**s['bom'][0],'id':'B2','recipe_id':'R002','usage':.13});s['bom'][0]['usage']=.17
        return s
    def test_new_regular_integer_contributions_sum_exactly(self):
        s=self.fixture();result=compute(s);detail=lineage(s,result,'test','M1')
        expected=sum(r['quantity'] for r in result['warehouse_material']);self.assertEqual(detail['summary'][0]['total'],expected)
        self.assertEqual(sum(r['quantity'] for r in detail['rows']),expected)
        self.assertEqual({r['product_type'] for r in detail['rows']},{'新品','常规品'})
        self.assertTrue(all(isinstance(r['quantity'],int) for r in result['material_sources']))
        self.assertAlmostEqual(sum(r['share'] for r in detail['rows']),1)
        for r in detail['rows']:self.assertAlmostEqual(sum(d['theoretical'] for d in r['recipes']),r['theoretical'])
    def test_store_lineage_matches_published_material_cells(self):
        s=self.fixture();result=compute(s);detail=lineage(s,result,'store-test','M1',store_id='S00001')
        expected=sum(r['quantity'] for r in material_rows(s,store_ids={'S00001'}));self.assertEqual(detail['summary'][0]['total'],expected)
    def test_dimensions_filters_do_not_change_contributions(self):
        s=self.fixture();result=compute(s)
        for dims in [[],['material'],['product_type','material'],['store','product','material']]:
            d=build_report(s,result,'rep','materials',{'dims':dims});self.assertEqual(sum(r['total'] for r in d['rows']),sum(r['quantity'] for r in result['warehouse_material']))
        d=build_report(s,result,'rep','materials',{'dims':['product'],'filters':{'product_type':'常规品'}})
        self.assertTrue(all(r['codes']['product']=='P002' for r in d['rows']))
    def test_inventory_balance_periods_and_mixed_units(self):
        s=state();result={'ready':True,'inventory_plan':[{'date':'2026-08-12','warehouse':'A','material_id':'M1','opening':100,'closing':80,'demand':20,'status':'已平衡'},{'date':'2026-08-13','warehouse':'A','material_id':'M1','opening':80,'closing':50,'demand':30,'status':'已平衡'}]}
        for metric,expected in [('opening',100),('closing',50),('demand',50)]:
            d=build_report(s,result,'inv','inventory',{'metric':metric,'dims':[]});self.assertEqual(d['rows'][0]['total'],expected)
        d=build_report(s,None,'cups','cups',{'dims':['store'],'filters':{'warehouse':'A'}});self.assertEqual(len(d['rows']),1)
        raw=excel(d,'cups');wb=load_workbook(io.BytesIO(raw));self.assertEqual(wb['计划视图'].max_row,2)

class UpgradeTransactions(unittest.TestCase):
    setUp=base.VersionTransactionTests.setUp
    tearDown=base.VersionTransactionTests.tearDown
    def client(self,role='admin'):
        api.app.dependency_overrides[api.actor]=lambda:{'username':'test','role':role}
        self.addCleanup(api.app.dependency_overrides.clear)
        return TestClient(api.app)
    def test_rules_permission_publication_immutable_and_revision(self):
        v=self.st.create_version(title='rules',actor='test');vid=v['id']
        with patch.object(api,'get_store',return_value=self.st):
            cl=self.client('planner');body={'revision':v['revision'],'request_id':'draft1','rule':BUILTINS[0]}
            self.assertEqual(cl.post(f'/api/v1/bwcj/versions/{vid}/forecast-rules',json=body).status_code,403)
            cl=self.client('core');r=cl.post(f'/api/v1/bwcj/versions/{vid}/forecast-rules',json=body);self.assertEqual(r.status_code,200,r.text)
            rule=self.st.state(vid)['forecast_rules'][0];self.assertEqual(rule['status'],'draft')
            r=cl.post(f'/api/v1/bwcj/versions/{vid}/forecast-rules',json={'revision':2,'request_id':'publish1','id':rule['id'],'action':'publish'});self.assertEqual(r.status_code,200,r.text)
            r=cl.post(f'/api/v1/bwcj/versions/{vid}/forecast-rules',json={**body,'revision':3,'request_id':'draft2','id':rule['id']});self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(len(self.st.state(vid)['forecast_rules']),2);self.assertEqual(self.st.state(vid)['forecast_rules'][0]['status'],'published')
    def test_personal_public_views_permissions(self):
        with patch.object(api,'get_store',return_value=self.st):
            cl=self.client('planner');body={'name':'个人视图','config':{'dims':['company','store']},'default':True}
            r=cl.post('/api/v1/bwcj/report-views/cups',json=body);self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(cl.get('/api/v1/bwcj/report-views/cups').json()['default'],r.json()['id'])
            self.assertEqual(cl.post('/api/v1/bwcj/report-views/cups',json={**body,'visibility':'public'}).status_code,403)

    def test_formula_undo_cannot_orphan_binding_or_bypass_role(self):
        v=self.st.create_version(title='protected-undo');vid=v['id']
        with patch.object(api,'get_store',return_value=self.st):
            cl=self.client('core');url=f'/api/v1/bwcj/versions/{vid}'
            cl.post(url+'/forecast-rules',json={'revision':1,'request_id':'d','rule':BUILTINS[0]})
            rule=self.st.state(vid)['forecast_rules'][0]
            published=cl.post(url+'/forecast-rules',json={'revision':2,'request_id':'p','id':rule['id'],'action':'publish'}).json()
            cl.post(url+'/changes',json={'revision':3,'request_id':'bind','changes':[{'entity':'products','id':'P001','values':{'forecast_rule':rule['id']}}]})
            cl=self.client('planner');r=cl.post(url+'/undo/'+published['command_id'],json={'revision':4,'request_id':'unauthorized'});self.assertEqual(r.status_code,403)
            cl=self.client('core');r=cl.post(url+'/undo/'+published['command_id'],json={'revision':4,'request_id':'orphan'});self.assertEqual(r.status_code,409,r.text);self.assertEqual(self.st.version(vid)['revision'],4)

    def test_input_atomic_commit_refresh_and_undo(self):
        from app.bwcj.store_excel_api import import_pool
        with patch('app.bwcj.store.load_source',return_value=state()):v=self.st.create_version(title='inputs')
        vid=v['id'];wb=load_workbook(io.BytesIO(workbook(state(),v,True)));wb['预测明细'].append(['2026-08-12','日','S00001','P001',None,33.1]);out=io.BytesIO();wb.save(out)
        with patch.object(api,'get_store',return_value=self.st),patch.object(api,'calculate',return_value={'job_id':'fake'}),patch.object(import_pool,'submit',side_effect=lambda fn,*args:fn(*args)):
            cl=self.client('planner');url=f'/api/v1/bwcj/versions/{vid}'
            r=cl.post(url+'/forecast-inputs/preview',files={'file':('input.xlsx',out.getvalue())});self.assertEqual(r.status_code,200,r.text);batch=r.json();self.assertEqual(self.st.version(vid)['revision'],1)
            committed=cl.post(url+f'/store-imports/{batch["id"]}/commit',json={'revision':1,'request_id':'input1'});self.assertEqual(committed.status_code,200,committed.text)
            result=committed.json()['result'];s=self.st.state(vid);self.assertEqual(s['forecast_inputs']['2026-08-12|P001|S00001']['stock'],34);self.assertEqual(s['products'][0].get('forecast_source','rule'),'rule')
            replay=cl.post(url+f'/store-imports/{batch["id"]}/commit',json={'revision':1,'request_id':'input1'});self.assertEqual(replay.status_code,200);self.assertEqual(self.st.version(vid)['revision'],2)
            data=cl.get(url+'/forecast-inputs').json();self.assertEqual(data['rows'][0]['stock'],34)
            audit=next(r for r in self.st.audit(vid) if r['id']==result['command_id']);self.assertEqual(audit['action'],'forecast_import')
            undone=cl.post(url+f'/undo/{result["command_id"]}',json={'revision':2,'request_id':'undo-input'});self.assertEqual(undone.status_code,200,undone.text);self.assertFalse(self.st.state(vid).get('forecast_inputs'))

    def test_snapshot_pinning_and_classification_history(self):
        s=state()
        with patch('app.bwcj.store.load_source',return_value=s):v=self.st.create_version(title='lineage')
        result=compute(s);result.update(source_document=v['document'],revision=1);self.documents['published']=result
        with self.st.db() as db:db.execute('UPDATE versions SET result_document=?,result_revision=? WHERE id=?',('published',1,v['id']))
        with patch.object(api,'get_store',return_value=self.st):
            cl=self.client();url=f'/api/v1/bwcj/versions/{v["id"]}'
            r=cl.post(url+'/changes',json={'revision':1,'request_id':'classification','changes':[{'entity':'products','id':'P001','values':{'product_type':'常规品'}}]});self.assertEqual(r.status_code,200,r.text)
            detail=cl.get(url+'/material-lineage?material=M1&expected_result=published');self.assertEqual(detail.status_code,200,detail.text);self.assertEqual(detail.json()['rows'][0]['product_type'],'新品')
            self.assertEqual(cl.get(url+'/material-lineage?expected_result=obsolete').status_code,409)
            self.assertEqual(self.st.state(v['id'])['products'][0]['product_type'],'常规品')

class EdgeCases(unittest.TestCase):
    def test_bad_formula_remains_maintainable_and_blocks_calculation(self):
        s=state();rule={**BUILTINS[0],'id':'bad@1','family':'bad','sales':'1 / 0'};s['forecast_rules']=[rule];s['products'][0]['forecast_rule']=rule['id']
        result=compute(s);self.assertFalse(result['ready']);self.assertTrue(any(i['code']=='FORECAST_RULE' and i['level']=='error' for i in result['issues']));self.assertEqual(daily_totals(s),[])
    def test_custom_sales_override_recomputes_stock_rule(self):
        s=state();s['products'][0].update(forecast_rule='quantity@1',forecast_params={'default':{'quantity':10}});s['total_overrides']={'W01|P001':{'sales':20}}
        self.assertEqual(next(week_plans(s))['stock'],23)
    def test_day_and_month_report_match_daily_imports(self):
        s=state();s['products'][0]['forecast_source']='import';s['forecast_inputs']={'2026-08-12|P001|S00001':{'stock':3},'2026-08-13|P001|S00001':{'stock':7}}
        for grain in ['day','week','month','quarter','year']:
            report=build_report(s,None,'daily-'+grain,'cups',{'grain':grain,'metric':'stock','dims':[]});self.assertEqual(sum(r['total'] for r in report['rows']),10)
    def test_different_units_and_utensils_do_not_mix(self):
        s=state();s['materials'].append({**s['materials'][0],'id':'M2','unit':'个','consumption':'循环使用'});s['utensils']=[{'id':'U1','material_id':'M2','warehouse':'A','required':5,'available':1}]
        result=compute(s);report=build_report(s,result,'units','materials',{'dims':[]});self.assertEqual({r['unit'] for r in report['rows']},{'g','个'})
        detail=lineage(s,result,'units',product_type='其他',unit='个');self.assertEqual(detail['summary'][0]['other'],4);self.assertFalse(detail['rows'])
