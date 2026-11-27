import copy,io,json,unittest
from unittest.mock import patch
from openpyxl import load_workbook
from fastapi.testclient import TestClient
from test_bwcj import fixture
import test_bwcj as base
from app.bwcj import api
from app.bwcj.integer_cups import POLICY
from app.bwcj.engine import allocation,daily_totals,period_key
from app.bwcj.store_matrix import store_matrix,query_matrix,matrix_cache
from app.bwcj.store_excel import workbook_bytes,parse_preview
from app.bwcj.store_excel_api import recover_imports

def scenario(count=2,weeks=3):
    from datetime import date,timedelta
    s=fixture();s['project'].update(id='NP001',name='测试项目');s['cup_rounding']=POLICY
    s['weeks']=[{**s['weeks'][0],'id':f'W{i+1:02d}','name':f'W{i+1}','date':(date(2026,8,12)+timedelta(days=7*i)).isoformat()} for i in range(weeks)]
    s['products'][0]['shares']=[.24]*weeks
    s['stores']=[{**s['stores'][i%2],'id':f'S{i+1:05d}','history':i+1} for i in range(count)]
    return s

def version():return {'id':'BWCJ_TEST','title':'测试版本','revision':1}
def edit_book(data,changes):
    wb=load_workbook(io.BytesIO(data));sheet=wb['门店预测']
    for row,col,value in changes:sheet.cell(row,col,value)
    buf=io.BytesIO();wb.save(buf);wb.close();return buf.getvalue()

class StoreWorkbookTests(unittest.TestCase):
    def test_all_filtered_rows_and_selected_periods_roundtrip(self):
        s=scenario(120);v=version();raw=workbook_bytes(s,v,'P001',warehouse='A',from_period='2026-08-19',to_period='2026-08-26')
        wb=load_workbook(io.BytesIO(raw));sheet=wb['门店预测']
        self.assertEqual(sheet.max_row,61);self.assertEqual(sheet.max_column,8)
        self.assertEqual(sheet['A2'].data_type,'s');self.assertIsInstance(sheet['F2'].value,int);wb.close()
        p=parse_preview(s,v,raw,'test.xlsx','P001',warehouse='A',from_period='2026-08-19',to_period='2026-08-26')
        self.assertTrue(p['valid']);self.assertEqual(p['changes'],[]);self.assertEqual(p['counts']['unchanged'],120)
    def test_zero_blank_decimal_and_unchanged(self):
        s=scenario();v=version();raw=workbook_bytes(s,v,'P001')
        raw=edit_book(raw,[(2,6,0),(2,7,18.1),(2,8,'—')])
        p=parse_preview(s,v,raw,'test.xlsx','P001')
        self.assertTrue(p['valid']);self.assertEqual([c['values']['value'] for c in p['changes']],[0,19]);self.assertEqual(p['counts']['rounded'],1)
        self.assertEqual(p['counts']['updated'],2)
    def test_invalid_file_never_proposes_partial_changes(self):
        s=scenario();v=version();raw=workbook_bytes(s,v,'P001')
        for changes in [[(2,6,0),(3,6,-1)],[(2,6,'=1+2')],[(3,1,'S00001')],[(2,1,'UNKNOWN')]]:
            with self.subTest(changes=changes):
                p=parse_preview(s,v,edit_book(raw,changes),'test.xlsx','P001');self.assertFalse(p['valid']);self.assertEqual(p['changes'],[])
    def test_revision_product_filter_and_readonly_grain(self):
        s=scenario();v=version();raw=workbook_bytes(s,v,'P001')
        with self.assertRaises(ValueError):parse_preview(s,{**v,'revision':2},raw,'test.xlsx','P001')
        p=parse_preview(s,v,raw,'test.xlsx','P001',warehouse='A');self.assertFalse(p['valid'])
        monthly=workbook_bytes(s,v,'P001',grain='month')
        with self.assertRaises(ValueError):parse_preview(s,v,monthly,'test.xlsx','P001')
    def test_fixed_mode_spreads_outside_filter_and_rejects_overcommit(self):
        s=scenario();s['allocation_mode']='fixed';v=version();raw=workbook_bytes(s,v,'P001',warehouse='A')
        p=parse_preview(s,v,edit_book(raw,[(2,6,0)]),'test.xlsx','P001',warehouse='A')
        self.assertTrue(p['valid']);self.assertEqual(p['counts']['outside_stores'],1);self.assertEqual(p['impacts'][0]['difference'],0)
        bad=parse_preview(s,v,edit_book(raw,[(2,6,999999)]),'test.xlsx','P001',warehouse='A');self.assertFalse(bad['valid'])
    def test_inactive_period_and_template_blank(self):
        s=scenario();s['products'][0]['shares'][2]=None;v=version()
        raw=workbook_bytes(s,v,'P001',template=True)
        self.assertEqual(parse_preview(s,v,raw,'test.xlsx','P001')['changes'],[])
        p=parse_preview(s,v,edit_book(raw,[(2,8,0)]),'test.xlsx','P001');self.assertFalse(p['valid'])
    def test_full_scale_7498_stores_12_weeks_has_no_truncation(self):
        s=scenario(7498,12);v=version();raw=workbook_bytes(s,v,'P001',template=True)
        wb=load_workbook(io.BytesIO(raw));sheet=wb['门店预测']
        for row in sheet.iter_rows(min_row=2,min_col=6,max_col=17):
            for cell in row:cell.value=1
        buf=io.BytesIO();wb.save(buf);wb.close()
        p=parse_preview(s,v,buf.getvalue(),'full.xlsx','P001')
        self.assertTrue(p['valid']);self.assertEqual(p['counts']['rows'],7498)
        self.assertGreater(len(p['changes']),10000);self.assertEqual(p['counts']['updated']+p['counts']['unchanged'],7498*12)
        self.assertLessEqual(len(p['rows']),100)

class FastMatrixTests(unittest.TestCase):
    def test_integer_boundaries_match_canonical_daily_allocation(self):
        s=scenario(17,4);s['allocation_mode']='fixed';s['overrides']['W01|P001|S00001']={'value':0}
        actual=list(allocation(s,daily_totals(s)))
        for grain in ['day','week','month','quarter','year']:
            matrix=store_matrix(s,'P001',grain,size=100)
            for row in matrix['rows']:
                for period,cell in row['cells'].items():
                    lines=[r for r in actual if r['store_id']==row['id'] and period_key(r['date'],grain,s['project']['start'])==period]
                    self.assertEqual(cell['stock'],sum(r['stock'] for r in lines));self.assertEqual(cell['sales'],sum(r['sales'] for r in lines))
        ranged=store_matrix(s,'P001','day',from_period='2026-08-19',to_period='2026-08-21')
        self.assertEqual(set(ranged['totals']),{'2026-08-19','2026-08-20','2026-08-21'})
        self.assertEqual(sum(r['stock'] for r in ranged['totals'].values()),sum(r['stock'] for r in actual if '2026-08-19'<=r['date']<='2026-08-21'))

class ImportTransactions(unittest.TestCase):
    setUp=base.VersionTransactionTests.setUp
    tearDown=base.VersionTransactionTests.tearDown
    def make(self):
        with patch('app.bwcj.store.load_source',return_value=scenario()):v=self.st.create_version(day='2026-08-12')
        return v
    def test_over_10000_changes_commit_as_one_revision(self):
        with patch('app.bwcj.store.load_source',return_value=scenario(1200,12)):v=self.st.create_version(day='2026-08-12')
        u={'username':'bulk-importer','role':'planner'};api.app.dependency_overrides[api.actor]=lambda:u
        try:
            with patch.object(api,'get_store',return_value=self.st),patch('app.bwcj.store_excel_api.import_pool.submit',side_effect=lambda fn,*args:fn(*args)),patch.object(api,'calculate',return_value={'job_id':'bulk-calc'}):
                c=TestClient(api.app);root=f"/api/v1/bwcj/versions/{v['id']}"
                raw=c.get(root+'/store-plan/excel?product=P001&template=true').content
                wb=load_workbook(io.BytesIO(raw))
                for row in wb['门店预测'].iter_rows(min_row=2,min_col=6,max_col=17):
                    for cell in row:cell.value=20
                buf=io.BytesIO();wb.save(buf);wb.close()
                preview=c.post(root+'/store-imports/preview?product=P001',files={'file':('bulk.xlsx',buf.getvalue())}).json()
                self.assertTrue(preview['preview']['valid']);self.assertEqual(preview['preview']['counts']['updated'],14400)
                committed=c.post(root+'/store-imports/'+preview['id']+'/commit',json={'revision':1,'request_id':'bulk-14400'}).json()
                self.assertEqual(committed['status'],'completed');self.assertEqual(self.st.version(v['id'])['revision'],2)
                self.assertEqual(len(self.st.state(v['id'])['overrides']),14400)
                self.assertEqual(len([x for x in self.st.audit(v['id']) if x['action']=='store_import']),1)
        finally:api.app.dependency_overrides.clear();matrix_cache.clear()
    def test_preview_commit_idempotent_refresh_undo_and_audit(self):
        v=self.make();vid=v['id'];u={'username':'importer','role':'planner'};api.app.dependency_overrides[api.actor]=lambda:u
        try:
            with patch.object(api,'get_store',return_value=self.st),patch('app.bwcj.store_excel_api.import_pool.submit',side_effect=lambda fn,*args:fn(*args)),patch.object(api,'calculate',return_value={'job_id':'calculation'}) as calc:
                c=TestClient(api.app);root=f'/api/v1/bwcj/versions/{vid}'
                raw=c.get(root+'/store-plan/excel?product=P001').content
                response=c.post(root+'/store-imports/preview?product=P001',files={'file':('plan.xlsx',edit_book(raw,[(2,6,0)]))});self.assertEqual(response.status_code,200,response.text)
                b=response.json();self.assertEqual(self.st.version(vid)['revision'],1)
                response=c.post(root+f"/store-imports/{b['id']}/commit",json={'revision':1,'request_id':'once'})
                self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['status'],'completed')
                self.assertEqual(self.st.version(vid)['revision'],2);self.assertEqual(self.st.state(vid)['overrides']['W01|P001|S00001']['value'],0);calc.assert_called_once()
                repeated=c.post(root+f"/store-imports/{b['id']}/commit",json={'revision':1,'request_id':'once'});self.assertEqual(repeated.status_code,200);self.assertEqual(calc.call_count,1)
                matrix=c.get(root+'/store-plan-matrix?product=P001&size=10').json();self.assertEqual(matrix['rows'][0]['cells']['2026-08-12']['stock'],0)
                command=response.json()['result']['command_id']
                compact=c.get('/api/v1/bwcj/audit?version='+vid).json();row=next(r for r in compact if r['id']==command);self.assertEqual(row['changes'],[]);self.assertEqual(row['change_count'],1)
                self.assertEqual(c.get('/api/v1/bwcj/audit/'+command+'/details').json()['total'],1)
                undone=c.post(root+'/undo/'+command,json={'revision':2,'request_id':'undo-once'});self.assertEqual(undone.status_code,200,undone.text)
                self.assertEqual(self.st.state(vid)['overrides'],{});self.assertEqual(calc.call_count,2)
        finally:api.app.dependency_overrides.clear();matrix_cache.clear()
    def test_conflicts_permissions_freeze_and_database_failure(self):
        v=self.make();vid=v['id'];u={'username':'importer','role':'planner'};api.app.dependency_overrides[api.actor]=lambda:u
        try:
            with patch.object(api,'get_store',return_value=self.st),patch('app.bwcj.store_excel_api.import_pool.submit',side_effect=lambda fn,*args:fn(*args)),patch.object(api,'calculate'):
                c=TestClient(api.app);root=f'/api/v1/bwcj/versions/{vid}';raw=edit_book(c.get(root+'/store-plan/excel?product=P001').content,[(2,6,0)])
                b=c.post(root+'/store-imports/preview?product=P001',files={'file':('plan.xlsx',raw)}).json()
                u['role']='viewer';self.assertEqual(c.post(root+'/store-imports/'+b['id']+'/commit',json={'revision':1,'request_id':'x'}).status_code,403)
                u['role']='planner'
                with patch('app.bwcj.store.olap.save',side_effect=api.OlapError('storage unavailable')):
                    failed=c.post(root+'/store-imports/'+b['id']+'/commit',json={'revision':1,'request_id':'fail'}).json()
                self.assertEqual(failed['status'],'failed');self.assertEqual(self.st.version(vid)['revision'],1);self.assertEqual(self.st.state(vid)['overrides'],{})
                b2=c.post(root+'/store-imports/preview?product=P001',files={'file':('plan.xlsx',raw)}).json()
                self.st.replace_state(vid,self.st.state(vid),'u','edit','','other',1,[])
                self.assertEqual(c.post(root+'/store-imports/'+b2['id']+'/commit',json={'revision':1,'request_id':'stale'}).status_code,409)
                with self.st.db() as db:db.execute("UPDATE versions SET status='frozen' WHERE id=?",(vid,))
                self.assertEqual(c.post(root+'/store-imports/preview?product=P001',files={'file':('plan.xlsx',raw)}).status_code,409)
        finally:api.app.dependency_overrides.clear();matrix_cache.clear()
    def test_cache_uses_document_revision_and_light_workspace(self):
        v=self.make();vid=v['id']
        with patch.object(self.st,'read_document',wraps=self.st.read_document) as read:
            a=query_matrix(self.st,vid,'P001',size=1);b=query_matrix(self.st,vid,'P001',size=2)
            self.assertEqual(read.call_count,1);self.assertEqual(a['totals'],b['totals'])
            state=self.st.state(vid);state['overrides']['W01|P001|S00001']={'value':0}
            self.st.replace_state(vid,state,'u','edit','','cache-change',1,[])
            changed=query_matrix(self.st,vid,'P001');self.assertEqual(changed['revision'],2);self.assertEqual(changed['rows'][0]['cells']['2026-08-12']['stock'],0)
        from app.bwcj.workspace_views import small_workspace
        ws=small_workspace(self.st,vid);self.assertNotIn('overrides',ws['state']);self.assertEqual(ws['version']['revision'],2)
        with self.st.db() as c:c.execute('INSERT INTO jobs(id,version,revision,status,created) VALUES(?,?,?,?,?)',('refresh-job',vid,2,'running',v['created']))
        self.assertEqual(small_workspace(self.st,vid)['active_job_id'],'refresh-job')
        with self.st.db() as c:c.execute("UPDATE jobs SET status='failed',error='connection failed' WHERE id='refresh-job'")
        failed=small_workspace(self.st,vid);self.assertIsNone(failed['active_job_id']);self.assertEqual(failed['calculation']['error'],'connection failed')
    def test_restart_recovers_committed_import_without_reapplying(self):
        v=self.make();vid=v['id'];stamp=v['created']
        saved=self.st.replace_state(vid,self.st.state(vid),'u','store_import','','recover',1,[])
        with self.st.db() as c:c.execute('INSERT INTO store_imports(id,version,revision,actor,status,payload,summary,created,updated,request_id) VALUES(?,?,?,?,?,?,?,?,?,?)',('recover',vid,1,'u','running','[]',json.dumps({'counts':{}}),stamp,stamp,'recover'))
        recover_imports(self.st)
        with self.st.db() as c:r=dict(c.execute('SELECT * FROM store_imports WHERE id=?',('recover',)).fetchone())
        self.assertEqual(r['status'],'completed');self.assertEqual(json.loads(r['result'])['command_id'],saved['command_id']);self.assertEqual(self.st.version(vid)['revision'],2)
