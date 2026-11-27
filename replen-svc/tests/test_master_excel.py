import copy
import io
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import test_bwcj as base
from app.bwcj import api
from app.bwcj.master_excel import SCHEMAS, preview_import, workbook_bytes


def upload_bytes(headers, rows, sheet='Sheet1'):
    wb = Workbook(); ws = wb.active; ws.title = sheet; ws.append(headers)
    for row in rows: ws.append(row)
    stream = io.BytesIO(); wb.save(stream); wb.close(); return stream.getvalue()


class MasterWorkbookTests(unittest.TestCase):
    def setUp(self):
        self.state = base.fixture(); self.state['suppliers'] = [base.supplier()]

    def test_all_seven_round_trip_without_change_and_empty_templates(self):
        for entity in SCHEMAS:
            with self.subTest(entity=entity):
                data = workbook_bytes(entity,self.state)
                result = preview_import(entity,self.state,data,'export.xlsx')
                self.assertTrue(result['valid'],result['errors'])
                self.assertEqual(result['changes'],[])
                self.assertEqual(result['unchanged'],len(self.state[entity]))
                empty = preview_import(entity,self.state,workbook_bytes(entity,self.state,True),'template.xlsx')
                self.assertFalse(empty['valid']); self.assertEqual(empty['total'],0)

    def test_store_export_all_rows_and_filter(self):
        self.state['stores'] = [{**self.state['stores'][0],'id':f'{i:05d}','name':f'门店{i}'} for i in range(170)]
        for query, expected in [('',170),('00169',1),('没有匹配',0)]:
            wb = load_workbook(io.BytesIO(workbook_bytes('stores',self.state,q=query)))
            ws = wb['门店']; self.assertEqual(ws.max_row-1,expected)
            if expected: self.assertIsInstance(ws['A2'].value,str)
            wb.close()

    def test_names_keep_whitespace_on_round_trip_and_blank_names_fail(self):
        self.state['stores'][0]['name'] = ' 门店名称 '
        result = preview_import('stores',self.state,workbook_bytes('stores',self.state),'stores.xlsx')
        self.assertTrue(result['valid']); self.assertEqual(result['changes'],[])
        bad = preview_import('stores',self.state,upload_bytes(['编码','门店名称'],[['S1','   ']]),'bad.xlsx')
        self.assertFalse(bad['valid'])

    def test_float_serialization_noise_is_not_a_price_edit(self):
        self.state['suppliers'][0]['price'] = 12.600000000000001
        result = preview_import('suppliers',self.state,workbook_bytes('suppliers',self.state),'suppliers.xlsx')
        self.assertTrue(result['valid']); self.assertEqual(result['changes'],[])
        data = upload_bytes(['编码','采购单价'],[['V1',12.6001]])
        changed = preview_import('suppliers',self.state,data,'changed.xlsx')
        self.assertEqual(changed['changes'][0]['values']['price'],12.6001)

    def test_product_date_safety_and_shares_preserved(self):
        data = upload_bytes(['编码','产品名称','上市日期','安全系数','启用'],[['P001','更新产品',datetime(2026,9,1),1.2,'否']])
        before = copy.deepcopy(self.state)
        result = preview_import('products',self.state,data,'products.xlsx')
        self.assertTrue(result['valid'],result['errors']); self.assertEqual(self.state,before)
        change = result['changes'][0]; self.assertNotIn('shares',change['values'])
        self.assertEqual(change['values']['launch_date'],'2026-09-01'); self.assertIs(change['values']['enabled'],False)

    def test_percent_zero_and_boolean_values(self):
        for value, expected in [('60%',.6),(.6,.6),(0,0)]:
            data = upload_bytes(['编码','销售比例','启用'],[['R001',value,'否']])
            result = preview_import('recipes',self.state,data,'recipes.xlsx')
            self.assertTrue(result['valid'],result['errors']); self.assertEqual(result['changes'][0]['values']['ratio'],expected)
        for column, bad in [('销售比例',60),('启用','也许'),('销售比例',-1)]:
            result = preview_import('recipes',self.state,upload_bytes(['编码',column],[['R001',bad]]),'bad.xlsx')
            self.assertFalse(result['valid']); self.assertFalse(result['changes'])
            self.assertEqual(result['rows'][0]['values']['ratio' if column=='销售比例' else 'enabled'],str(bad))

    def test_duplicate_unknown_formula_and_invalid_reference_rejected(self):
        cases = [(['编码','启用'],[['A','否'],['A','是']],'warehouses'),
                 (['编码','未知列'],[['A',1]],'warehouses'),
                 (['编码','启用'],[['A','=1+1']],'warehouses'),
                 (['编码','供货仓库编码'],[['S1','不存在']],'stores'),
                 (['编码','启用','enabled'],[['A','是','否']],'warehouses'),
                 (['编码','启用'],[['','是']],'warehouses'),
                 (['编码','CR'],[['B1',0]],'bom')]
        for headers,rows,entity in cases:
            result = preview_import(entity,self.state,upload_bytes(headers,rows),'bad.xlsx')
            self.assertFalse(result['valid'],(headers,rows)); self.assertEqual(result['changes'],[])
            self.assertTrue(all('row' in x and 'field' in x for x in result['errors']))

    def test_bom_product_reference_and_same_named_recipe_uses_code(self):
        self.state['products'].append({**self.state['products'][0],'id':'P002','name':'另一产品'})
        self.state['recipes'].append({**self.state['recipes'][0],'id':'R002','product_id':'P002'})
        data = workbook_bytes('bom',self.state); wb = load_workbook(io.BytesIO(data))
        sheet = wb['BOM 配方']; headers = [c.value for c in sheet[1]]
        self.assertEqual(sheet.cell(2,headers.index('产品名称（参考）')+1).value,'茶'); wb.close()
        data = upload_bytes(['编码','产品做法编码','产品名称（参考）'],[['B1','R002','旧参考值']])
        result = preview_import('bom',self.state,data,'bom.xlsx')
        self.assertTrue(result['valid'],result['errors']); self.assertEqual(result['changes'][0]['values'],{'recipe_id':'R002'})

    def test_partial_update_required_blank_and_new_codes(self):
        data = upload_bytes(['编码','仓库名称','启用'],[['0001','新仓库','是'],['A','改名','否']])
        result = preview_import('warehouses',self.state,data,'warehouse.xlsx')
        self.assertTrue(result['valid']); self.assertEqual((result['new'],result['updated']),(1,1))
        self.assertEqual(result['changes'][0]['id'],'0001')
        for headers,rows in [(['编码','启用'],[['NEW','是']]),(['编码','仓库名称'],[['A',None]])]:
            self.assertFalse(preview_import('warehouses',self.state,upload_bytes(headers,rows),'bad.xlsx')['valid'])

    def test_supplier_all_warehouses_capacity_and_wrong_template(self):
        data = upload_bytes(['编码','供货仓库编码','每日可供量'],[['V1','ALL',0]])
        result = preview_import('suppliers',self.state,data,'vendors.xlsx')
        self.assertTrue(result['valid']); self.assertEqual(result['changes'][0]['values']['capacity'],0)
        with self.assertRaisesRegex(ValueError,'文件类型'):
            preview_import('stores',self.state,workbook_bytes('warehouses',self.state),'wrong.xlsx')

    def test_csv_legacy_and_formula_like_text_remains_text(self):
        result = preview_import('warehouses',self.state,'编码,仓库名称,启用\nA,改名,是'.encode('utf-8-sig'),'legacy.csv')
        self.assertTrue(result['valid']); self.assertEqual(result['updated'],1)
        self.state['warehouses'][0]['name'] = '=HYPERLINK("example")'
        wb = load_workbook(io.BytesIO(workbook_bytes('warehouses',self.state)))
        self.assertEqual(wb['仓库']['B2'].data_type,'s'); wb.close()


class MasterImportTransactionTests(unittest.TestCase):
    setUp = base.VersionTransactionTests.setUp
    tearDown = base.VersionTransactionTests.tearDown

    def test_preview_commit_audit_undo_and_conflicts(self):
        version = self.st.create_version(day='2026-08-12'); vid = version['id']
        api.app.dependency_overrides[api.actor] = lambda:{'username':'excel-test','role':'planner'}
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client = TestClient(api.app); root = f'/api/v1/bwcj/versions/{vid}'
                data = upload_bytes(['编码','仓库名称','启用'],[['A','更新一仓','是'],['0001','新增仓','否']])
                response = client.post(root+'/master/warehouses/preview',files={'file':('warehouses.xlsx',data)})
                self.assertEqual(response.status_code,200,response.text); p = response.json()
                self.assertTrue(p['valid']); self.assertEqual(self.st.version(vid)['revision'],1)
                saved = client.post(root+'/changes',json={'revision':p['revision'],'request_id':'excel-batch','changes':p['changes']})
                self.assertEqual(saved.status_code,200,saved.text)
                command = next(r for r in self.st.audit(vid) if r['id']==saved.json()['command_id'])
                self.assertEqual(len(command['changes']),2); self.assertEqual(command['reason'],'')
                self.assertEqual(command['changes'][0]['before']['name'],'一仓')
                stale = client.post(root+'/changes',json={'revision':1,'request_id':'stale-excel','changes':p['changes']})
                self.assertEqual(stale.status_code,409)
                undone = client.post(root+'/undo/'+saved.json()['command_id'],json={'revision':2,'request_id':'undo-excel'})
                self.assertEqual(undone.status_code,200,undone.text)
                self.assertEqual(self.st.state(vid)['warehouses'],base.fixture()['warehouses'])
                exported = client.get(root+'/master/warehouses/excel')
                self.assertEqual(exported.status_code,200); self.assertIn('spreadsheetml',exported.headers['content-type'])
        finally: api.app.dependency_overrides.pop(api.actor,None)

    def test_invalid_batch_atomic_permissions_and_frozen_version(self):
        version = self.st.create_version(day='2026-08-12'); vid = version['id']
        role = {'username':'excel-test','role':'planner'}
        api.app.dependency_overrides[api.actor] = lambda:role
        try:
            with patch.object(api,'get_store',return_value=self.st):
                client = TestClient(api.app); root = f'/api/v1/bwcj/versions/{vid}'
                before = self.st.state(vid)
                data = upload_bytes(['编码','仓库名称','启用'],[['A','好记录','是'],['NEW','坏记录','不知道']])
                response = client.post(root+'/master/warehouses/preview',files={'file':('test.xlsx',data)})
                self.assertEqual(response.status_code,200); self.assertFalse(response.json()['valid']); self.assertEqual(response.json()['changes'],[])
                invalid = client.post(root+'/changes',json={'revision':1,'request_id':'invalid-excel','changes':[{'entity':'warehouses','id':'A','values':{'name':'不应保存'}},{'entity':'warehouses','id':'B','values':{'enabled':'bad'}}]})
                self.assertEqual(invalid.status_code,422); self.assertEqual(self.st.state(vid),before)
                role['role']='buyer'
                self.assertEqual(client.post(root+'/master/warehouses/preview',files={'file':('test.xlsx',data)}).status_code,403)
                role['role']='viewer'
                self.assertEqual(client.post(root+'/master/suppliers/preview',files={'file':('test.xlsx',data)}).status_code,403)
                self.assertEqual(client.get(root+'/master/warehouses/excel').status_code,200)
                role['role']='planner'
                with self.st.db() as conn:conn.execute("UPDATE versions SET status='frozen' WHERE id=?",(vid,))
                self.assertEqual(client.post(root+'/master/warehouses/preview',files={'file':('test.xlsx',data)}).status_code,409)
                self.assertEqual(client.get(root+'/master/warehouses/excel?template=true').status_code,200)
        finally: api.app.dependency_overrides.pop(api.actor,None)

if __name__ == '__main__': unittest.main()
