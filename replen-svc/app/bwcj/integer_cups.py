"""Exact integer cups with conserved store, date and product margins."""
from collections import defaultdict
from datetime import date,timedelta
from decimal import Decimal,ROUND_CEILING,InvalidOperation

POLICY='integer_total_v1'

def ceil_cups(value):
    if isinstance(value,bool):raise ValueError('杯数必须是非负有限数')
    try:value=Decimal(str(value))
    except (InvalidOperation,ValueError):raise ValueError('杯数必须是非负有限数') from None
    if not value.is_finite() or value<0:raise ValueError('杯数必须是非负有限数')
    return int(value.to_integral_value(rounding=ROUND_CEILING))

def integer_weights(values):
    values=[Decimal(str(v)) for v in values]
    if any(not v.is_finite() or v<0 for v in values):raise ValueError('历史销量必须是非负有限数')
    scale=max((max(0,-v.as_tuple().exponent) for v in values),default=0)
    return [int(v.scaleb(scale)) for v in values]

def apportion(total,weights,keys):
    """Largest remainder; exact integer arithmetic, stable code tie break."""
    total=ceil_cups(total);denominator=sum(weights)
    if not denominator:
        if total:raise ValueError('存在待分摊杯数，但可分摊门店权重为零')
        return [0]*len(weights)
    pairs=[divmod(total*w,denominator) for w in weights]
    quantities=[q for q,r in pairs]
    residual=total-sum(quantities)
    ranking=sorted(range(len(weights)),key=lambda i:(-pairs[i][1],keys[i]))
    for i in ranking[:residual]:quantities[i]+=1
    assert sum(quantities)==total
    return quantities

def day_matrix(quantities,days):
    """Balanced row/column integer margins; zero cup stores stay zero.

    Each store receives q//days per day. Remainders rotate through dates,
    so date totals also equal the balanced split of the product total.
    """
    cursor=0;rows=[]
    for q in quantities:
        base,remainder=divmod(q,days)
        rows.append([base+int((d-cursor)%days<remainder) for d in range(days)])
        cursor=(cursor+remainder)%days
    return rows

def week_plans(s,stores=None):
    if s.get('forecast_adoption'):
        from .dual_forecast import plans as adopted_plans
        yield from adopted_plans(s,stores)
        return
    from .forecast_plans import advanced,plans
    if advanced(s):
        yield from plans(s,stores)
        return
    active=sorted(stores if stores is not None else [r for r in s['stores'] if r['active']],key=lambda r:r['id'])
    weights=integer_weights([r['history'] for r in active]);keys=[r['id'] for r in active]
    allocatable=bool(sum(weights))
    for wi,week in enumerate(s['weeks']):
        if any(week.get(k) is None for k in ['stores','days','adu']):continue
        if not 0<=week['days']<=7 or int(week['days'])!=week['days']:continue
        for product in s['products']:
            if s.get('_requested_groups') is not None and (week['id'],product['id']) not in s['_requested_groups']:continue
            share=product['shares'][wi]
            if not product['enabled'] or share is None:continue
            days=[(date.fromisoformat(week['date'])+timedelta(days=d)).isoformat() for d in range(int(week['days']))]
            if s['project'].get('apply_launch'):days=[d for d in days if d>=product['launch_date']]
            if not days:continue
            n=len(days);coordinate=f"{week['id']}|{product['id']}"
            override=s['total_overrides'].get(coordinate,{})
            raw=Decimal(str(week['stores']))*Decimal(str(week['adu']))*Decimal(str(share))*n
            sales=ceil_cups(override.get('sales',raw))
            target_stock=ceil_cups(override.get('stock',Decimal(sales)*Decimal(str(product['safety']))))
            adu=ceil_cups(Decimal(sales)/(Decimal(str(week['stores']))*n)) if week['stores'] else 0
            store_sales=apportion(sales,weights,keys) if allocatable else [0]*len(active)
            store_stock=apportion(target_stock,weights,keys) if allocatable else [0]*len(active)
            locked={i:ceil_cups(s['overrides'][coordinate+'|'+key]['value']) for i,key in enumerate(keys) if coordinate+'|'+key in s['overrides']}
            if s['allocation_mode']=='fixed' and locked:
                remaining=target_stock-sum(locked.values())
                if remaining<0:raise ValueError('已调整门店的杯数合计超过锁定总量')
                free=[i for i in range(len(active)) if i not in locked]
                amounts=apportion(remaining,[weights[i] for i in free],[keys[i] for i in free])
                for i,q in zip(free,amounts):store_stock[i]=q
            for i,q in locked.items():store_stock[i]=q
            stock=sum(store_stock) if allocatable else target_stock
            yield {'week':week['id'],'product_id':product['id'],'dates':days,'days':n,'adu':adu,
                   'sales':sales,'stock':stock,'target_stock':target_stock,'stores':active,'weights':weights,
                   'store_sales':store_sales,'store_stock':store_stock,'locked':set(locked),'allocatable':allocatable}

def daily_totals(s):
    result=[]
    for p in week_plans(s):
        sales=[sum(row[d] for row in p['daily_sales']) for d in range(p['days'])] if 'daily_sales' in p else apportion(p['sales'],[1]*p['days'],p['dates'])
        stock=[sum(row[d] for row in p['daily_stock']) for d in range(p['days'])] if 'daily_stock' in p else apportion(p['stock'],[1]*p['days'],p['dates'])
        for d,day in enumerate(p['dates']):
            result.append({'date':day,'week':p['week'],'product_id':p['product_id'],'adu':p['adu'],
                           'sales':sales[d],'stock':stock[d],'days':p['days']})
    return result

def allocation(s,daily,stores=None,store_ids=None):
    requested={(r['week'],r['product_id'],r['date']):r for r in daily}
    requested_groups={(w,p) for w,p,d in requested}
    for p in week_plans({**s,'_requested_groups':requested_groups},stores):
        if not p['allocatable'] or (p['week'],p['product_id']) not in requested_groups:continue
        selected=[i for i,r in enumerate(p['stores']) if store_ids is None or r['id'] in store_ids]
        def selected_days(metric):
            if p.get('daily_'+metric) is not None:return {i:p['daily_'+metric][i] for i in selected}
            rows={};cursor=0;wanted=set(selected);n=p['days']
            for i,q in enumerate(p['store_'+metric]):
                base,remainder=divmod(q,n)
                if i in wanted:rows[i]=[base+int((d-cursor)%n<remainder) for d in range(n)]
                cursor=(cursor+remainder)%n
            return rows
        sales=selected_days('sales');stock=selected_days('stock')
        total_weight=sum(p['weights']) or 1
        for d,day in enumerate(p['dates']):
            item=requested.get((p['week'],p['product_id'],day))
            if item is None:continue
            for i in selected:
                store=p['stores'][i]
                yield {**item,'store_id':store['id'],'warehouse':store['warehouse'],'company':store['company'],
                       'region':store['region'],'weight':p['weights'][i]/total_weight,
                       'sales':sales[i][d],'stock':stock[i][d],'adjusted':i in p['locked'],'forecast_origin':p['origins'][i][d] if p.get('origins') else ('bottom_up' if next(x for x in s['products'] if x['id']==p['product_id']).get('forecast_source')=='import' else 'top_down')}

def cup_summary(s,by_date=False):
    result={}
    for row in daily_totals(s):
        key=f"{row['date'] if by_date else row['week']}|{row['product_id']}"
        totals=result.setdefault(key,{'sales':0,'stock':0,'adu':row['adu']})
        totals['sales']+=row['sales'];totals['stock']+=row['stock']
    return result
