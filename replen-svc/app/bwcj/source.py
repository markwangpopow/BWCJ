from __future__ import annotations
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import openpyxl

def iso(value):
    return value.date().isoformat() if isinstance(value,datetime) else value.isoformat() if isinstance(value,date) else str(value or '')

def load_source(path):
    path=Path(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    book=openpyxl.load_workbook(path,read_only=True,data_only=True)
    d1,d2,d3,d4,d5=(book[s] for s in ['D1','D2','D3','D4','D5'])
    products=[]
    for r in range(3,6):
        name=d1.cell(r,1).value
        products.append({'id':f'P{r-2:03d}','name':name,'category':'','safety':float(d1.cell(r,3).value),'strategy':d1.cell(r,2).value,'launch_date':'','enabled':True,'shares':[d4.cell(r+19,c).value for c in range(4,16)]})
    product_ids={p['name']:p['id'] for p in products}
    weeks=[{'id':f'W{i+1:02d}','name':f'W{i+1}','date':iso(d4.cell(12,i+4).value),'stores':d4.cell(13,i+4).value,'days':d4.cell(14,i+4).value,'adu':d4.cell(15,i+4).value} for i in range(12)]
    materials=[]
    for i,row in enumerate(d3.iter_rows(min_row=3,values_only=True),1):
        materials.append({'id':f'M{i:03d}','name':row[1],'category':row[0],'unit':row[11],'purchase_unit':row[10], 'factor':float(row[12] or 1),'spec':row[9],'consumption':row[4],'policy':row[5],'supplier_type':row[13],'enabled':True,'safety':0})
    material_ids={m['name']:m['id'] for m in materials}
    recipes=[];bom=[];keys={}
    for i,row in enumerate(d2.iter_rows(min_row=3,values_only=True),3):
        pid=product_ids[row[2]]
        product=next(p for p in products if p['id']==pid)
        product['category']=row[3];product['launch_date']=iso(row[4])
        key=(pid,row[6],row[7],row[8],row[9] or '标准版')
        if key not in keys:
            rid=f'R{len(keys)+1:03d}';keys[key]=rid
            recipes.append({'id':rid,'product_id':pid,'name':' / '.join(str(s) for s in key[1:]),'size':row[6],'temperature':row[7],'sugar':row[8],'variant':row[9] or '标准版','ratio':float(row[10]),'enabled':True})
        bom.append({'id':f'B{i-2:03d}','recipe_id':keys[key],'material_id':material_ids[row[12]],'usage':float(row[14]),'unit':row[15],'cr':float(row[16]),'source_row':i})
    stores=[]
    for i,row in enumerate(d5.iter_rows(min_row=2,values_only=True),2):
        if not row[0]:continue
        stores.append({'id':f'ST{i-1:05d}','name':str(row[0]),'history':float(row[1]),'company':str(row[2]),'warehouse':str(row[3]),'region':'未分配','active':True,'source_row':i})
    warehouses=[{'id':w,'name':w,'enabled':True} for w in sorted({s['warehouse'] for s in stores})]
    book.close()
    return {'schema':1,'material_rounding':'store_material_day_ceil_v1','cup_rounding':'integer_total_v1','project':{'id':'NP001','name':'七夕单丛新品','start':weeks[0]['date'],'apply_launch':False,'calendar_confirmed':False,'roster_confirmed':False,'history_confirmed':False},'source':{'name':path.name,'sha256':digest,'store_count':len(stores)},'weeks':weeks,'products':products,'recipes':recipes,'bom':bom,'materials':materials,'stores':stores,'warehouses':warehouses,'suppliers':[],'inventory':[],'receipts':[],'lanes':[],'utensils':[],'overrides':{},'total_overrides':{},'allocation_mode':'additive','purchase_edits':{},'inventory_snapshot':None,'scope':'new_product'}
