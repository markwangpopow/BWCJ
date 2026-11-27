import unittest
from test_bwcj import fixture
from app.bwcj.engine import validate


class ValidationNavigationTests(unittest.TestCase):
    def test_identical_record_ids_still_link_to_their_own_maintenance_screen(self):
        state=fixture()
        for entity in ['inventory','receipts','suppliers','utensils']:
            state[entity]=[{'id':'SHARED-001','material_id':'MISSING','warehouse':'MISSING','multiple':1,'share':1,'lead_days':0}]
        issues=[r for r in validate(state) if r['code']=='REFERENCE_INVALID']
        self.assertEqual(len(issues),4)
        self.assertEqual({r['target']['entity'] for r in issues},{'inventory','receipts','suppliers','utensils'})
        self.assertTrue(all(r['target']['query']=='SHARED-001' for r in issues))

    def test_related_records_are_located_by_the_correct_relationship(self):
        state=fixture()
        state['recipes'][0]['ratio']=0.5
        state['bom'][0]['unit']='ml'
        state['recipes'].append({'id':'R002','product_id':'P001','name':'另一做法','ratio':0,'enabled':True})
        issues={r['code']:r for r in validate(state)}
        self.assertEqual(issues['RECIPE_RATIO']['target'],{'page':'master','entity':'recipes','query':'P001'})
        self.assertEqual(issues['UNIT_MISMATCH']['target'],{'page':'master','entity':'bom','query':'B1'})
        self.assertEqual(issues['RECIPE_EMPTY']['target'],{'page':'master','entity':'bom','query':'R002'})


if __name__=='__main__':unittest.main()
