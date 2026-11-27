import unittest,copy
from unittest.mock import patch,Mock
from collections import defaultdict
from fractions import Fraction
import test_bwcj as fixtures
from test_bwcj import fixture,supplier
from app.bwcj.material_rounding import POLICY,material_rows,exact_coefficients
from app.bwcj.engine import compute,allocation,daily_totals,period_key
from app.bwcj.material_views import material_matrix
from app.bwcj.materialize import publish

def state():
    s=fixture();s['cup_rounding']='integer_total_v1';s['material_rounding']=POLICY
    s['weeks'][0].update(days=1,adu=2);s['products'][0].update(safety=1,shares=[.5]);s['stores'][0]['history']=1
    s['bom'][0].update(usage=.2,cr=1)
    s['products'].append({**s['products'][0],'id':'P002','name':'茶2'})
    s['recipes'].append({**s['recipes'][0],'id':'R002','product_id':'P002'})
    s['bom'].append({**s['bom'][0],'id':'B2','recipe_id':'R002','usage':.3})
    return s

class MaterialRoundingTests(unittest.TestCase):
    def test_round_after_combining_skus_not_each_bom_line(self):
        s=state();rows=list(material_rows(s));self.assertEqual(len(rows),2)
        self.assertEqual([r['quantity'] for r in rows],[1,1])
        r=compute(s);self.assertEqual(sum(x['quantity'] for x in r['warehouse_material']),2)
        theoretical=sum(x['stock']*float(exact_coefficients(s)[x['product_id']]['M1']) for x in allocation(s,daily_totals(s)))
        self.assertEqual(theoretical,1);self.assertGreater(sum(x['quantity'] for x in r['warehouse_material']),theoretical)

    def test_exact_boundaries_units_and_zero(self):
        s=state();s['bom'][0].update(usage=.0007,unit='kg');s['bom'][1]['usage']=.3
        self.assertEqual([r['quantity'] for r in material_rows(s)],[1,1])
        s['bom'][1]['usage']=.30000001;self.assertEqual([r['quantity'] for r in material_rows(s)],[2,2])
        for b in s['bom']:b['usage']=0
        self.assertTrue(all(r['quantity']==0 for r in material_rows(s)))

    def test_grains_store_and_warehouse_totals_sum_same_leaf_integers(self):
        s=state();s['weeks'][0].update(days=7,date='2026-09-28');s['project']['start']='2026-09-28'
        r=compute(s);leaves=list(material_rows(s));expected=sum(x['quantity'] for x in leaves)
        for grain in ['day','week','month','quarter','year']:
            view=material_matrix(s,r,grain);self.assertEqual(sum(view['rows'][0]['cells'].values()),expected)
            self.assertTrue(all(type(q) is int for q in view['rows'][0]['cells'].values()))
            grouped=material_matrix(s,r,grain,group='warehouse');self.assertEqual(sum(sum(x['cells'].values()) for x in grouped['rows']),expected)
            stores=[material_matrix(s,r,grain,store_id=sid) for sid in ['S1','S2']]
            self.assertEqual(sum(sum(x['rows'][0]['cells'].values()) for x in stores),expected)
            for row in grouped['rows']:
                for p,value in row['cells'].items():self.assertEqual(value,sum(x['quantity'] for x in leaves if x['warehouse']==row['warehouse'] and period_key(x['date'],grain,s['project']['start'])==p))

    def test_rounded_demand_enters_inventory_and_purchase(self):
        s=state();s['materials'][0]['factor']=1;s['inventory_snapshot']={'date':'2026-08-12'}
        s['inventory']=[{'id':wh,'warehouse':wh,'material_id':'M1','available':0} for wh in ['A','B']];s['suppliers']=[supplier()]
        r=compute(s);self.assertEqual(sum(x['demand'] for x in r['inventory_plan']),2);self.assertEqual(sum(x['quantity'] for x in r['purchases']),2)

    def test_legacy_snapshots_keep_precision_and_utensils_round_separately(self):
        s=state();s.pop('material_rounding');r=compute(s);self.assertEqual(sum(x['quantity'] for x in r['warehouse_material']),1)
        s['material_rounding']=POLICY;s['materials'].append({**s['materials'][0],'id':'M2','consumption':'循环使用','unit':'个'})
        s['utensils']=[{'id':'U','warehouse':'A','material_id':'M2','required':2.2,'available':1.1}]
        r=compute(s);self.assertEqual(next(x['quantity'] for x in r['warehouse_material'] if x['material_id']=='M2'),2)

    def test_jedox_publishes_exact_rounded_store_facts(self):
        s=state();r=compute(s);written=defaultdict(list);fake=Mock()
        fake.write.side_effect=lambda cube,cells,**kwargs:written[cube].extend(list(cells))
        with patch('app.bwcj.materialize.olap',fake):publish('test-rounding',s,r)
        facts=written['StoreMaterialDemand'];self.assertEqual(len(facts),2);self.assertTrue(all(type(q) is int and q==1 for path,q in facts));fake.ensure_rules.assert_not_called()
        self.assertEqual(sum(q for path,q in facts),sum(q for path,q in written['WarehouseDemand']))

class VersionPolicyTests(unittest.TestCase):
    setUp=fixtures.VersionTransactionTests.setUp
    tearDown=fixtures.VersionTransactionTests.tearDown
    def test_new_versions_have_policy_and_policy_changes_can_be_undone(self):
        v=self.st.create_version(day='2026-08-12');s=self.st.state(v['id']);self.assertEqual(s['material_rounding'],POLICY)
        before=copy.deepcopy(s);before.pop('material_rounding')
        x=self.st.replace_state(v['id'],before,'admin','material_rounding_update','','remove-policy',1,[{'entity':'material_rounding','before':POLICY,'after':None}])
        self.st.undo(v['id'],x['command_id'],'admin',2,'undo-policy','')
        self.assertEqual(self.st.state(v['id'])['material_rounding'],POLICY)

    def test_child_of_legacy_version_does_not_reuse_legacy_material_result(self):
        v=self.st.create_version(day='2026-08-12');s=self.st.state(v['id']);s.pop('material_rounding')
        legacy=self.st.replace_state(v['id'],s,'admin','edit','','legacy-policy',1,[])['version']
        with self.st.db() as c:
            c.execute("INSERT INTO jobs(id,version,revision,status,created,finished,result_document) VALUES(?,?,?,?,?,?,?)",('legacy-job',v['id'],2,'completed','2026-08-12','2026-08-12','legacy-result'))
            c.execute('UPDATE versions SET result_document=?,result_revision=? WHERE id=?',('legacy-result',2,v['id']))
        child=self.st.create_version(parent=v['id'],day='2026-08-13')
        self.assertEqual(self.st.state(child['id'])['material_rounding'],POLICY)
        self.assertIsNone(child['result_document']);self.assertNotIn('material_rounding',self.st.state(v['id']))

if __name__=='__main__':unittest.main()
