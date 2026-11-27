"""Rule and imported forecasts share one conserved store/day/SKU contract."""
from datetime import date,timedelta
from decimal import Decimal
from .integer_cups import ceil_cups,apportion,integer_weights,day_matrix
from .forecast_rules import run_rule

def advanced(s):
    return bool(s.get('forecast_inputs')) or any(p.get('forecast_source')=='import' or p.get('forecast_rule','market@1')!='market@1' or p.get('forecast_params') for p in s['products'])

def scale(total,values,keys,fallback):
    weights=integer_weights(values)
    if not sum(weights):weights=fallback
    return apportion(total,weights,keys)

def plans(s,stores=None):
    active=sorted(stores if stores is not None else [r for r in s['stores'] if r['active']],key=lambda r:r['id'])
    keys=[r['id'] for r in active];weights=integer_weights([r['history'] for r in active]);inputs=s.get('forecast_inputs',{})
    for wi,w in enumerate(s['weeks']):
        for p in s['products']:
            if s.get('_requested_groups') is not None and (w['id'],p['id']) not in s['_requested_groups']:continue
            if not p['enabled']:continue
            imported=p.get('forecast_source')=='import'
            ndays=w.get('days')
            if ndays is None and imported:ndays=7
            if ndays is None or not 0<=ndays<=7 or int(ndays)!=ndays:continue
            days=[(date.fromisoformat(w['date'])+timedelta(days=d)).isoformat() for d in range(int(ndays))]
            if s['project'].get('apply_launch'):days=[d for d in days if d>=p.get('launch_date','')]
            if not days:continue
            n=len(days);coord=w['id']+'|'+p['id'];override=s['total_overrides'].get(coord,{})
            sales=stock=0
            if not imported or p.get('input_fallback')=='rule':
                try:sales,stock=run_rule(s,p,w,wi,n)
                except ValueError as e:
                    # Validation reports errors while maintenance screens remain usable.
                    if not imported:continue
            locked={i:ceil_cups(s['overrides'][coord+'|'+key]['value']) for i,key in enumerate(keys) if coord+'|'+key in s['overrides']}
            if not imported and not override and not locked:
                yield {'week':w['id'],'product_id':p['id'],'dates':days,'days':n,'adu':ceil_cups(Decimal(sales)/(Decimal(str(w['stores']))*n)) if w.get('stores') else 0,'sales':sales,'stock':stock,'target_stock':stock,'stores':active,'weights':weights,'store_sales':apportion(sales,weights,keys),'store_stock':apportion(stock,weights,keys),'locked':set(),'allocatable':bool(sum(weights)),'imported_cells':set()}
                continue
            sm=day_matrix(apportion(sales,weights,keys),n);tm=day_matrix(apportion(stock,weights,keys),n)
            found=False;explicit_stock={};imported_cells=set()
            if imported:
                for i,key in enumerate(keys):
                    for d,day in enumerate(days):
                        cell=inputs.get(day+'|'+p['id']+'|'+key)
                        if cell is None:continue
                        found=True;imported_cells.add((i,d))
                        if 'sales' in cell:sm[i][d]=ceil_cups(cell['sales'])
                        if 'stock' in cell:explicit_stock[(i,d)]=ceil_cups(cell['stock'])
                if not found and p.get('input_fallback','zero')=='zero' and not override:continue
                # Safety applies once to sales. An explicit stock input replaces its cell.
                if imported_cells:
                    candidates=[(i,d) for i in range(len(keys)) for d in range(n) if (i,d) in imported_cells and 'sales' in inputs[days[d]+'|'+p['id']+'|'+keys[i]] and (i,d) not in explicit_stock]
                    total=ceil_cups(sum(sm[i][d] for i,d in candidates)*Decimal(str(p['safety'])))
                    alloc=apportion(total,[sm[i][d] for i,d in candidates],[keys[i]+'|'+days[d] for i,d in candidates])
                    for (i,d),v in zip(candidates,alloc):tm[i][d]=v
                    for (i,d),v in explicit_stock.items():tm[i][d]=v
            cellkeys=[key+'|'+day for key in keys for day in days];fallback=[weight for weight in weights for day in days]
            for metric,matrix in [('sales',sm),('stock',tm)]:
                if metric in override:
                    v=scale(ceil_cups(override[metric]),[v for row in matrix for v in row],cellkeys,fallback)
                    matrix[:]=[v[i*n:(i+1)*n] for i in range(len(keys))]
            target=sum(sum(row) for row in tm)
            locked={i:ceil_cups(s['overrides'][coord+'|'+key]['value']) for i,key in enumerate(keys) if coord+'|'+key in s['overrides']}
            if s['allocation_mode']=='fixed' and locked:
                remaining=target-sum(locked.values())
                if remaining<0:raise ValueError('已调整门店的杯数合计超过锁定总量')
                free=[i for i in range(len(keys)) if i not in locked]
                quantities=scale(remaining,[sum(tm[i]) for i in free],[keys[i] for i in free],[weights[i] for i in free])
                for i,value in zip(free,quantities):tm[i]=scale(value,tm[i],days,[1]*n)
            for i,value in locked.items():tm[i]=scale(value,tm[i],days,[1]*n)
            sales=sum(sum(row) for row in sm);stock=sum(sum(row) for row in tm)
            adu=ceil_cups(Decimal(sales)/(Decimal(str(w['stores']))*n)) if w.get('stores') else 0
            yield {'week':w['id'],'product_id':p['id'],'dates':days,'days':n,'adu':adu,'sales':sales,'stock':stock,'target_stock':target,'stores':active,'weights':weights,'store_sales':[sum(row) for row in sm],'store_stock':[sum(row) for row in tm],'daily_sales':sm,'daily_stock':tm,'locked':set(locked),'allocatable':bool(sum(weights)),'imported_cells':imported_cells}
