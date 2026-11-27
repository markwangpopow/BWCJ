"""Independent collected forecasts, immutable partitions and explicit adoption."""
import copy
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from .integer_cups import ceil_cups, apportion, integer_weights, day_matrix

SOURCES = {'top_down': 'Top-down', 'bottom_up': 'Bottom-up', 'legacy': '原有计划'}

@lru_cache(maxsize=32)
def read_part(ref):
    from .olap import olap
    from . import document_cache
    value=document_cache.load(ref)
    if value is None:
        value=olap.get_document(ref)
        if value is None:raise ValueError('填报分区数据缺失，请联系管理员')
        document_cache.save(ref,value)
    return value

def partition(s, pid, wid, submitted=False):
    ref = s.get('collection', {}).get('submitted' if submitted else 'draft', {}).get(pid+'|'+wid)
    if ref is not None:return read_part(ref) if isinstance(ref,str) else ref
    if not s.get('forecast_inputs'):return {}
    cal=calendar(s)
    return {sid+'|'+day:v for key,v in s['forecast_inputs'].items() for day,product,sid in [key.split('|')] if product==pid and cal.get(day)==wid}

def calendar(s):
    out = {}
    for w in s['weeks']:
        for n in range(7):
            day = (date.fromisoformat(w['date'])+timedelta(days=n)).isoformat()
            if day in out: raise ValueError('计划周日期重叠')
            out[day] = w['id']
    return out

def planning_rows(s, kind):
    ref = s.get('planning_data', {}).get(kind)
    return read_part(ref).get('rows', []) if ref else []

def eligible(s, p, store, day):
    if not p['enabled'] or not store['active']: return False
    if s['project'].get('apply_launch') and day < p.get('launch_date', ''): return False
    ref=s.get('planning_data',{}).get('assortment')
    index=assortment_index(ref) if ref else None
    if index:
        return any(r['start']<=day<=r['end'] and r.get('active',True) for r in index.get((p['id'],store['id']),[]))
    scopes = s.get('_assortment', [])
    if scopes:
        matches = [r for r in scopes if r['product_id'] == p['id'] and r['store_id'] == store['id'] and r['start'] <= day <= r['end']]
        return bool(matches and matches[-1].get('active', True))
    return True

def policy(s, p, day):
    cfg = s.get('forecast_adoption')
    if not cfg: return {'source': 'legacy', 'missing': 'strict'}
    r = cfg['defaults'].get(p.get('product_type', '新品'), {'source':'legacy','missing':'strict'})
    for exception in cfg.get('exceptions', []):
        if exception['product_id'] == p['id'] and exception['start'] <= day <= exception['end']: r = exception
    return r

def ensure_top_down_adjustment(s, coordinate):
    if not s.get('forecast_adoption'):return
    parts=str(coordinate).split('|')
    if len(parts)<2:return
    w=next((w for w in s['weeks'] if w['id']==parts[0]),None);p=next((p for p in s['products'] if p['id']==parts[1]),None)
    if w and p and any(policy(s,p,(date.fromisoformat(w['date'])+timedelta(days=i)).isoformat())['source']=='bottom_up' for i in range(7)):
        raise ValueError('此产品期间采用 Bottom-up，请在底层填报中修改后重新提交采用')

def check_policy(s, cfg):
    cfg = copy.deepcopy(cfg)
    if set(cfg)-{'defaults','exceptions'}: raise ValueError('预测来源配置字段无效')
    if set(cfg.get('defaults', {})) != {'新品', '常规品'}: raise ValueError('请配置新品和常规品默认来源')
    products = {p['id'] for p in s['products']}; seen = []
    for r in list(cfg['defaults'].values()) + cfg.get('exceptions', []):
        if r.get('source') not in SOURCES or r.get('missing') not in ['strict','top_down','zero']: raise ValueError('预测来源或缺失处理方式无效')
        if 'product_id' in r:
            if r['product_id'] not in products: raise ValueError('例外产品不存在')
            date.fromisoformat(r['start']); date.fromisoformat(r['end'])
            if r['start'] > r['end']: raise ValueError('例外生效日期范围无效')
            if any(x['product_id'] == r['product_id'] and max(x['start'],r['start']) <= min(x['end'],r['end']) for x in seen): raise ValueError('同一产品的例外生效日期不能重叠')
            seen.append(r)
    return cfg

def baseline(s, p, wi, active, force_rule=True):
    """All store weights remain global; never renormalize against a UI filter."""
    from .integer_cups import week_plans
    w = s['weeks'][wi]
    pp = {**p, 'shares':[p['shares'][wi]]}
    if force_rule: pp['forecast_source'] = 'rule'
    base = {k:v for k,v in s.items() if k not in ['forecast_adoption','collection']}
    base.update(products=[pp], weeks=[w])
    result = next(iter(week_plans(base, active)), None)
    return result

def plans(s, stores=None):
    active = sorted(stores if stores is not None else [r for r in s['stores'] if r['active']], key=lambda r:r['id'])
    weights = integer_weights([r['history'] for r in active]); s = {**s, '_assortment':planning_rows(s,'assortment')}
    for wi,w in enumerate(s['weeks']):
        for p in s['products']:
            if s.get('_requested_groups') is not None and (w['id'],p['id']) not in s['_requested_groups']:continue
            if not p['enabled']: continue
            dates = [(date.fromisoformat(w['date'])+timedelta(days=d)).isoformat() for d in range(7)]
            policies = [policy(s,p,d) for d in dates]
            if all(r['source']=='legacy' for r in policies):
                old = baseline(s,p,wi,active,False)
                if old: yield old
                continue
            td = baseline(s,p,wi,active); legacy = baseline(s,p,wi,active,False) if any(r['source']=='legacy' for r in policies) else None
            def values(plan):
                if not plan: return {},{}
                sm = plan.get('daily_sales') or day_matrix(plan['store_sales'],plan['days'])
                tm = plan.get('daily_stock') or day_matrix(plan['store_stock'],plan['days'])
                return ({d:[r[i] for r in sm] for i,d in enumerate(plan['dates'])}, {d:[r[i] for r in tm] for i,d in enumerate(plan['dates'])})
            ts,tt = values(td); ls,lt = values(legacy)
            submitted = partition(s,p['id'],w['id'],True)
            sm = [[0]*7 for _ in active]; tm = [[0]*7 for _ in active]; origins = [['top_down']*7 for _ in active]
            safety_cells = []; used_dates = set()
            for i,store in enumerate(active):
                for j,day in enumerate(dates):
                    if not eligible(s,p,store,day): continue
                    pol = policies[j]; src = pol['source']; cell = submitted.get(store['id']+'|'+day, {})
                    if src == 'bottom_up' and 'sales' in cell:
                        sm[i][j] = cell['sales']; origins[i][j] = 'bottom_up'; used_dates.add(j)
                        if 'stock' in cell: tm[i][j] = cell['stock']
                        else: safety_cells.append((i,j))
                    elif src == 'bottom_up' and pol['missing'] == 'strict':
                        raise ValueError(f"{p['name']} / {store['id']} / {day} 未提交销售预测")
                    elif src == 'bottom_up' and pol['missing'] == 'zero':
                        origins[i][j] = 'missing_zero'; used_dates.add(j)
                    else:
                        a,b = (ls,lt) if src=='legacy' else (ts,tt)
                        if src=='bottom_up' and day not in a: raise ValueError(f"{p['name']} / {day} 未填报且没有可用 Top-down 数据")
                        sm[i][j] = a[day][i] if day in a else 0; tm[i][j] = b[day][i] if day in b else 0
                        origins[i][j] = 'top_down_fallback' if src=='bottom_up' else src
                        if day in a: used_dates.add(j)
            # Safety once per SKU/week, then exact integer allocation to submitted days.
            if safety_cells:
                quantities = [sm[i][j] for i,j in safety_cells]
                total = ceil_cups(sum(quantities)*Decimal(str(p['safety'])))
                amounts = apportion(total,quantities,[active[i]['id']+'|'+dates[j] for i,j in safety_cells])
                for (i,j),n in zip(safety_cells,amounts): tm[i][j] = n
            if not used_dates: continue
            js = sorted(used_dates); final_dates = [dates[j] for j in js]
            sm = [[r[j] for j in js] for r in sm]; tm = [[r[j] for j in js] for r in tm]; origins = [[r[j] for j in js] for r in origins]
            sales = sum(map(sum,sm)); stock = sum(map(sum,tm))
            yield {'week':w['id'],'product_id':p['id'],'dates':final_dates,'days':len(js),'adu':ceil_cups(Decimal(sales)/(Decimal(str(w['stores']))*len(js))) if w.get('stores') else 0,
                   'sales':sales,'stock':stock,'target_stock':stock,'stores':active,'weights':weights,'store_sales':list(map(sum,sm)),'store_stock':list(map(sum,tm)),
                   'daily_sales':sm,'daily_stock':tm,'origins':origins,'locked':set(),'allocatable':True}

def edit_partition(s, p, w, cells, changes):
    """Pure validation and daily/weekly edit; caller commits all partitions atomically."""
    out = copy.deepcopy(cells); stores = {r['id']:r for r in s['stores']}; cal=calendar(s); touched=set()
    for change in changes:
        sid=change['store_id']; period=change['period']; grain=change.get('grain','day')
        if sid not in stores: raise ValueError('门店不存在')
        if grain=='week':
            if period!=w['date']: raise ValueError('周起始日期无效')
            days=[d for d,wid in cal.items() if wid==w['id'] and eligible(s,p,stores[sid],d)]
        elif grain=='day': days=[period] if cal.get(period)==w['id'] and eligible(s,p,stores[sid],period) else []
        else: raise ValueError('仅日和周允许填报')
        if not days: raise ValueError('日期不在有效填报范围')
        keys=[sid+'|'+d for d in days]
        if touched.intersection(keys): raise ValueError('同一门店、产品、日期重复或日周输入重叠')
        touched.update(keys)
        metric=change.get('metric','sales')
        if metric not in ['sales','stock']: raise ValueError('填报指标无效')
        if change.get('clear'):
            for k in keys:
                if out.get(k,{}).get('locked'): raise ValueError('请先解除日明细锁定')
                if metric=='stock':out.get(k,{}).pop('stock',None)
                else:out.pop(k,None)
            continue
        if 'value' not in change and 'locked' in change and grain=='day':
            if 'sales' not in out.get(keys[0],{}): raise ValueError('请先填写销售预测')
            out[keys[0]]['locked']=bool(change['locked']); continue
        value=ceil_cups(change['value'])
        if value>10**12: raise ValueError('杯数超过允许范围')
        if metric=='stock' and any('sales' not in out.get(k,{}) for k in keys): raise ValueError('请先填写销售杯数，再覆盖备货杯数')
        fixed=[k for k in keys if out.get(k,{}).get('locked')]
        if grain=='day' and fixed: raise ValueError('请先解除日明细锁定')
        free=[k for k in keys if k not in fixed]; remaining=value-sum(out[k].get(metric,0) for k in fixed)
        if remaining<0 or not free and remaining: raise ValueError('周总量小于锁定合计或没有可分配日期')
        weights=[out.get(k,{}).get(metric,0) for k in free]
        if not sum(weights): weights=[1]*len(free)
        amounts=apportion(remaining,weights,free)
        for k,n in zip(free,amounts): out.setdefault(k,{})[metric]=n
    return out

def dispatch_day(s, store, day):
    ref=s.get('planning_data',{}).get('delivery_rules')
    if not ref:return day
    r=delivery_index(ref).get((store['id'],store['warehouse']))
    lead=int(r.get('lead_days',0)) if r else 0
    d=date.fromisoformat(day)-timedelta(days=lead)
    weekdays=set(int(x) for x in str(r.get('weekdays','1,2,3,4,5,6,7')).split(',')) if r else set(range(1,8))
    for _ in range(7):
        if d.isoweekday() in weekdays: return d.isoformat()
        d-=timedelta(days=1)
    raise ValueError('配送日历没有可用日期')

@lru_cache(maxsize=8)
def delivery_index(ref):
    return {(r['store_id'],r['warehouse']):r for r in read_part(ref)['rows']}

@lru_cache(maxsize=8)
def assortment_index(ref):
    out=defaultdict(list)
    for r in read_part(ref)['rows']:out[(r['product_id'],r['store_id'])].append(r)
    return dict(out)
