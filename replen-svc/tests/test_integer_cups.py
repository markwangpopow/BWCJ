import unittest,random,copy
from collections import defaultdict
from test_bwcj import fixture
from app.bwcj.engine import daily_totals,allocation,cup_summary,compute,period_key
from app.bwcj.integer_cups import POLICY,apportion,integer_weights,ceil_cups
from app.bwcj.api import normalize_change

def scenario():
    s=fixture();s['cup_rounding']=POLICY
    return s

class IntegerCupTests(unittest.TestCase):
    def reconcile(self,s):
        daily=daily_totals(s);rows=list(allocation(s,daily));totals=defaultdict(lambda:{'sales':0,'stock':0})
        for r in rows:
            for metric in ['sales','stock']:
                self.assertIs(type(r[metric]),int);self.assertGreaterEqual(r[metric],0)
                totals[(r['date'],r['product_id'])][metric]+=r[metric]
        for r in daily:
            for metric in ['sales','stock']:
                self.assertIs(type(r[metric]),int)
                self.assertEqual(totals[(r['date'],r['product_id'])][metric],r[metric])
        for grain in ['day','week','month','quarter','year']:
            child=defaultdict(int);parent=defaultdict(int)
            for r in rows:child[(period_key(r['date'],grain,s['project']['start']),r['product_id'])]+=r['stock']
            for r in daily:parent[(period_key(r['date'],grain,s['project']['start']),r['product_id'])]+=r['stock']
            self.assertEqual(child,parent)
        return rows
    def test_total_ceil_then_largest_remainder(self):
        s=scenario();rows=self.reconcile(s)
        self.assertEqual(cup_summary(s)['W01|P001']['stock'],2319)
        self.assertEqual(sum(r['stock'] for r in rows if r['store_id']=='S1'),1739)
        self.assertEqual(sum(r['stock'] for r in rows if r['store_id']=='S2'),580)
        self.assertAlmostEqual(sum(r['quantity'] for r in compute(s)['warehouse_material']),2319*12.5)
    def test_does_not_multiply_rounded_adu(self):
        s=scenario();s['weeks'][0].update(adu=610,stores=7000);s['products'][0]['shares']=[.15]
        self.assertEqual(cup_summary(s)['W01|P001']['sales'],4483500)
        self.assertEqual(cup_summary(s)['W01|P001']['adu'],92)
        self.reconcile(s)
    def test_exact_decimal_no_spurious_extra_cup(self):
        self.assertEqual(ceil_cups('1.00000000000000001'),2)
        s=scenario();s['weeks'][0].update(stores=10,adu=.1,days=1);s['products'][0]['shares']=[1.];s['products'][0]['safety']=1
        self.assertEqual(cup_summary(s)['W01|P001']['sales'],1)
    def test_ties_and_zero_weights(self):
        self.assertEqual(apportion(2,[1,1,1,0],['C','A','B','D']),[0,1,1,0])
        s=scenario();s['total_overrides']['W01|P001']={'sales':1,'stock':1};self.reconcile(s)
        s['stores'][0]['history']=0;rows=self.reconcile(s)
        self.assertEqual(sum(r['stock'] for r in rows if r['store_id']=='S1'),0)
    def test_fixed_partial_and_all_locked(self):
        s=scenario();s['allocation_mode']='fixed';s['overrides']['W01|P001|S1']={'value':0}
        rows=self.reconcile(s);self.assertEqual(sum(r['stock'] for r in rows if r['store_id']=='S2'),2319)
        s['overrides']['W01|P001|S2']={'value':2319};self.reconcile(s)
        s['overrides']['W01|P001|S2']={'value':2320}
        with self.assertRaises(ValueError):daily_totals(s)
    def test_additive_manual_override_updates_parent(self):
        s=scenario();s['overrides']['W01|P001|S1']={'value':0}
        rows=self.reconcile(s);self.assertEqual(cup_summary(s)['W01|P001']['stock'],580)
        self.assertEqual(sum(r['stock'] for r in rows),580)
    def test_input_decimal_is_normalized_before_audit(self):
        s=scenario();a=normalize_change(s,{'entity':'overrides','id':'W01|P001|S1','values':{'value':1.2}})
        self.assertEqual(a['after']['value'],2)
        normalize_change(s,{'entity':'total_overrides','id':'W01|P001','values':{'sales':8.1,'stock':9.1}})
        self.assertEqual(s['total_overrides']['W01|P001'],{'sales':9,'stock':10})
    def test_day_filter_and_store_order_do_not_change_allocation(self):
        s=scenario();complete=self.reconcile(s);day=daily_totals(s)[3:4]
        selected=list(allocation(s,day));self.assertEqual(selected,[r for r in complete if r['date']==day[0]['date']])
        s['stores'].reverse();self.assertEqual(complete,self.reconcile(s))
    def test_randomized_integer_margins(self):
        rng=random.Random(37)
        for _ in range(60):
            s=scenario();n=rng.randrange(1,35);s['weeks'][0].update(stores=n,days=rng.randrange(1,8),adu=rng.uniform(.01,400));s['products'][0]['shares']=[rng.random()]
            prototype=s['stores'][0];s['stores']=[{**prototype,'id':f'S{i:04d}','history':rng.randrange(0,100)/10} for i in range(n)]
            if not sum(r['history'] for r in s['stores']):s['stores'][0]['history']=1
            self.reconcile(s)
    def test_legacy_snapshots_keep_their_original_policy(self):
        s=fixture();self.assertAlmostEqual(cup_summary(s)['W01|P001']['stock'],2318.4)
    def test_cross_month_quarter_and_multiple_products(self):
        s=scenario();s['project']['start']='2026-09-28';s['weeks'][0]['date']='2026-09-28'
        s['weeks'].append({**s['weeks'][0],'id':'W02','date':'2026-10-05','adu':19.7})
        s['products'][0]['shares']=[.0241,.1234]
        s['products'].append({**s['products'][0],'id':'P002','shares':[.123,.047]})
        self.reconcile(s)

    def test_different_planned_roster_keeps_integer_totals_and_material_calculation(self):
        for planned in [0,1,3]:
            s=scenario();s['weeks'][0]['stores']=planned;s['project']['allow_roster_scale']=False
            rows=self.reconcile(s);result=compute(s)
            self.assertTrue(result['ready'])
            self.assertEqual(result['product_week']['W01|P001']['sales'],planned*7*600*.24)
            self.assertEqual(sum(row['stock'] for row in rows),result['product_week']['W01|P001']['stock'])
            self.assertEqual({row['store_id'] for row in rows},{'S1','S2'})
            self.assertAlmostEqual(sum(row['quantity'] for row in result['warehouse_material']),result['product_week']['W01|P001']['stock']*12.5)
            self.assertEqual(s['weeks'][0]['stores'],planned)

    def test_missing_actual_allocation_weights_still_blocks_material_calculation(self):
        s=scenario();s['weeks'][0]['stores']=7000
        for store in s['stores']:store['history']=0
        result=compute(s)
        self.assertFalse(result['ready'])
        self.assertTrue(any(i['code']=='WEIGHTS_EMPTY' and i['level']=='error' for i in result['issues']))
        self.assertEqual([i['level'] for i in result['issues'] if i['code']=='STORE_COUNT'],['warning'])

if __name__=='__main__':unittest.main()
