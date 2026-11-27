import unittest,threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from test_store_excel import scenario
from app.bwcj import store_matrix as module
from app.bwcj.store_matrix import MatrixCache,IndexedMatrix,build_matrix,select_matrix,store_matrix

class FastStoreMatrixTests(unittest.TestCase):
    def test_full_day_matrix_above_old_limit_is_reused(self):
        state=scenario(7498,6);cache=MatrixCache()
        with patch.object(module,'build_matrix',wraps=build_matrix) as build:
            one=cache.get(('revision','P001','day'),lambda:module.build_matrix(state,'P001','day'))
            two=cache.get(('revision','P001','day'),lambda:module.build_matrix(state,'P001','day'))
        self.assertEqual(cache.cells,7498*42);self.assertEqual(build.call_count,1);self.assertIs(one,two)
        self.assertEqual(select_matrix(one,page=1)['totals'],select_matrix(two,page=2)['totals'])

    def test_filter_page_and_range_match_uncached_canonical_results(self):
        state=scenario(37,4)
        state['allocation_mode']='fixed';state['overrides']['W01|P001|S00001']={'value':0}
        for grain in ['day','week','month','quarter','year']:
            matrix=IndexedMatrix(build_matrix(state,'P001',grain))
            for filters in [{},{'warehouse':'A'},{'q':'s000'},{'warehouse':'B','q':'S0001'},{'q':'missing'}]:
                for page,size in [(1,10),(2,10),(1,50),(1,None)]:
                    options={**filters,'page':page,'size':size}
                    fast=select_matrix(matrix,**options)
                    self.assertEqual(fast,store_matrix(state,'P001',grain,**options))
            if grain=='day':
                for end in ['2026-08-21','2026-08-30']:
                    options={'from_period':'2026-08-19','to_period':end,'warehouse':'B'}
                    self.assertEqual(select_matrix(matrix,**options),store_matrix(state,'P001',grain,**options))
        with self.assertRaises(ValueError):select_matrix(matrix,from_period='invalid')

    def test_filtered_totals_reused_but_page_totals_change(self):
        matrix=IndexedMatrix(build_matrix(scenario(27),'P001'))
        with patch.object(module,'sum_rows',wraps=module.sum_rows) as sums:
            a=select_matrix(matrix,page=1,size=10,q='s000')
            self.assertEqual(sums.call_count,2)
            b=select_matrix(matrix,page=2,size=10,q=' S000 ')
            self.assertEqual(sums.call_count,3)
            self.assertEqual(a['totals'],b['totals']);self.assertNotEqual(a['page_totals'],b['page_totals'])

    def test_unrelated_cached_read_not_blocked_by_matrix_build(self):
        cache=MatrixCache();value=build_matrix(scenario(2),'P001')
        warm=cache.get('warm',lambda:value);started=threading.Event();release=threading.Event()
        def slow():started.set();release.wait(5);return value
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending=pool.submit(cache.get,'slow',slow)
            self.assertTrue(started.wait(1))
            try:
                hit=pool.submit(cache.get,'warm',lambda:self.fail('cached matrix rebuilt'))
                self.assertIs(hit.result(timeout=1),warm)
                second=pool.submit(cache.get,'slow',lambda:self.fail('duplicate matrix build'))
            finally:release.set()
            self.assertIs(pending.result(timeout=2),second.result(timeout=2))

    def test_memory_budget_and_failed_build_recovery(self):
        value=build_matrix(scenario(2),'P001');cost=sum(len(r['cells']) for r in value['rows'])
        cache=MatrixCache(max_cells=cost,max_entries=2)
        cache.get('old',lambda:value);cache.get('new',lambda:value)
        self.assertEqual(list(cache.entries),['new']);self.assertEqual(cache.cells,cost)
        with self.assertRaises(ValueError):cache.get('bad',lambda:(_ for _ in ()).throw(ValueError('failed')))
        self.assertNotIn('bad',cache.pending);self.assertIsInstance(cache.get('bad',lambda:value),IndexedMatrix)
        cache.clear();self.assertEqual(cache.cells,0);self.assertEqual(len(cache.entries),0)

if __name__=='__main__':unittest.main()
