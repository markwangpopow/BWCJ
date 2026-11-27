from collections import defaultdict
from .olap import olap
from .engine import coefficients,allocation
from .integer_cups import POLICY

def publish(key,s,result,artifacts=None,progress=None,save=True):
    """Each run uses a fresh Version element; failed runs cannot overwrite published facts."""
    if progress:progress('prepare','准备结果写入')
    olap.bootstrap(save=False)
    written=defaultdict(int)
    labels={'StoreCupPlan':'写入门店杯数','StoreMaterialDemand':'写入门店物料需求','ReplenishmentPlan':'写入库存补货计划','PurchasePlan':'写入供应商采购计划'}
    expected={}
    if artifacts is not None:
        if 'cups' in artifacts.available:expected['StoreCupPlan']=artifacts.counts['cups']*2
        if 'materials' in artifacts.available:expected['StoreMaterialDemand']=artifacts.counts['materials']
    def write(cube,cells,batch_size=None):
        cells=list(cells)
        if not cells:return
        label=labels.get(cube,'写入计划参数与汇总')
        total=expected.get(cube,len(cells))
        def acknowledged(count):
            written[cube]+=count
            if progress:progress('write:'+cube,label,written[cube],total,'格')
        if progress:progress('write:'+cube,label,written[cube],total,'格')
        olap.write(cube,cells,batch_size=batch_size,**({'progress':acknowledged} if progress else {}))
    write('ForecastParameters',[((key,w['id'],m),w[m]) for w in s['weeks'] for m in ['stores','days','adu'] if w[m] is not None])
    write('ProductParameters',[((key,w['id'],p['id'],m),value) for i,w in enumerate(s['weeks']) for p in s['products'] for m,value in [('share',p['shares'][i]),('safety',p['safety'])] if value is not None])
    daily=result['daily_totals']
    active=[r for r in s['stores'] if r['active']]
    history=sum(r['history'] for r in active)
    olap.ensure_members('Store',[r['id'] for r in s['stores']])
    olap.ensure_members('Material',[r['id'] for r in s['materials']])
    olap.ensure_members('Product',[r['id'] for r in s['products']])
    if history:
        write('StoreWeights',[((key,r['id'],m),v) for r in active for m,v in [('weight',r['history']/history),('history',r['history'])]])
    write('StoreSupplyMapping',[((key,r['id'],r['warehouse'],'ratio'),1) for r in active])
    write('StoreOrganization',[((key,r['id'],r['company'],r['region'],'ratio'),1) for r in active])
    if s.get('cup_rounding')==POLICY:
        integer_rows=[]
        source=artifacts.rows('cups') if artifacts is not None and 'cups' in artifacts.available else ((r['date'],r['store_id'],r['product_id'],r['sales'],r['stock']) for r in allocation(s,daily))
        for day,store,product,sales,stock in source:
            for measure,value in [('sales',sales),('stock',stock)]:
                if type(value) is not int or value<0:raise ValueError('杯数明细必须是非负整数')
                integer_rows.append(((key,day,store,product,'integer_'+measure),value))
            if len(integer_rows)>=20000:
                write('StoreCupPlan',integer_rows,batch_size=20000);integer_rows=[]
        write('StoreCupPlan',integer_rows,batch_size=20000)
        write('DailyTotals',[((key,row['date'],row['product_id'],m),v) for row in daily for m,v in [('sales',row['sales']),('stock',row['stock']),('adjusted_stock',row['stock']),('integer_mode',1)]])
    else:
        cells=[];overrides=[]
        for row in daily:
            adjusted=row['stock'];locked=[]
            for store in active:
                override=s['overrides'].get(f"{row['week']}|{row['product_id']}|{store['id']}")
                if override is not None:locked.append((store,override['value']/row['days']))
            if s['allocation_mode']=='fixed' and locked:
                ratio=sum(r['history']/history for r,v in locked)
                adjusted=(row['stock']-sum(v for r,v in locked))/(1-ratio) if ratio<1-1e-10 else 0
            cells.extend([((key,row['date'],row['product_id'],m),v) for m,v in [('sales',row['sales']),('stock',row['stock']),('adjusted_stock',adjusted)]])
            for store,value in locked:
                overrides.extend([((key,row['date'],store['id'],row['product_id'],m),v) for m,v in [('has_override',1),('override',value)]])
        write('DailyTotals',cells)
        write('StoreCupPlan',overrides)
    integer_mode='PALO.DATA("","DailyTotals",!\'Version\',!\'Date\',!\'Product\',"integer_mode")'
    legacy_sales='PALO.DATA("","DailyTotals",!\'Version\',!\'Date\',!\'Product\',"sales") * PALO.DATA("","StoreWeights",!\'Version\',!\'Store\',"weight")'
    legacy_stock='IF([\'CupMeasure\':\'has_override\'] > 0, [\'CupMeasure\':\'override\'], PALO.DATA("","DailyTotals",!\'Version\',!\'Date\',!\'Product\',"adjusted_stock") * PALO.DATA("","StoreWeights",!\'Version\',!\'Store\',"weight"))'
    olap.upsert_cup_rules([
        f"['CupMeasure':'sales'] = N: IF({integer_mode} > 0, ['CupMeasure':'integer_sales'], {legacy_sales})",
        f"['CupMeasure':'stock'] = N: IF({integer_mode} > 0, ['CupMeasure':'integer_stock'], {legacy_stock})",
    ])
    write('RecipeMix',[((key,r['product_id'],r['id'],'ratio'),r['ratio']) for r in s['recipes'] if r['enabled']])
    write('RecipeBOM',[((key,b['recipe_id'],b['material_id'],m),b[m]) for b in s['bom'] for m in ['usage','cr']])
    if result['ready']:
        coeff=coefficients(s)
        write('MaterialCoefficients',[((key,p,m,'required'),v) for p,mm in coeff.items() for m,v in mm.items()])
        terms=[f'PALO.DATA("","StoreCupPlan",!\'Version\',!\'Date\',!\'Store\',"{p["id"]}","stock") * PALO.DATA("","MaterialCoefficients",!\'Version\',"{p["id"]}",!\'Material\',"required")' for p in s['products']]
        # Version-targeted rule remains immutable when product assortment changes.
        from .material_rounding import POLICY as MATERIAL_POLICY,material_rows
        if s.get('material_rounding')==MATERIAL_POLICY:
            cells=[]
            source=artifacts.rows('materials') if artifacts is not None and 'materials' in artifacts.available else ((r['date'],r['store_id'],r['material_id'],r['quantity']) for r in material_rows(s,daily))
            for day,store,material,quantity in source:
                cells.append(((key,day,store,material,'required'),quantity))
                if len(cells)>=20000:
                    write('StoreMaterialDemand',cells,batch_size=20000);cells=[]
            write('StoreMaterialDemand',cells,batch_size=20000)
        else:
            olap.ensure_rules('StoreMaterialDemand',[f"['Version':'{key}','MaterialMeasure':'required'] = N: "+' + '.join(terms)])
        write('WarehouseDemand',[((key,r['date'],r['warehouse'],r['material_id'],'required'),r['quantity']) for r in result['warehouse_material']])
        inventory=defaultdict(float)
        if s.get('inventory_snapshot'):
            for r in s['inventory']:
                if not r.get('expiry') or r['expiry']>=s['inventory_snapshot']['date']:inventory[(key,s['inventory_snapshot']['date'],r['warehouse'],r['material_id'],'available')]+=r['available']
        write('InventorySnapshot',inventory.items())
        write('ReplenishmentPlan',[((key,r['date'],r['warehouse'],r['material_id'],m),r[m]) for r in result['inventory_plan'] for m in ['opening','receipts','demand','transfer_in','transfer_out','purchase','closing','shortage','safety','expired','replenishment_gap'] if r.get(m) is not None])
        write('TransferPlan',[((key,r['date'],r['from'],r['warehouse'],r['material_id'],'quantity'),r['quantity']) for r in result['transfers']])
        write('SupplierConditions',[((key,r['material_id'],r['warehouse'],r['id'],m),r.get(m,0) or 0) for r in s['suppliers'] for m in ['share','price','lead_days','moq','multiple','capacity']])
        purchase_cells=defaultdict(float)
        for r in result['purchases']:
            for m,v in [('recommended',r['recommended']),('confirmed',r['quantity']),('excess',r['excess']),('amount',r['amount'])]:purchase_cells[(key,r['date'],r['warehouse'],r['material_id'],r['supplier_id'],m)]+=v
        write('PurchasePlan',purchase_cells.items())
    if save:olap.save()
    return key
