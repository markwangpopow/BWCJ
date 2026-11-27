"""Deterministic planning math, independent of HTTP and persistence."""
from __future__ import annotations
from collections import defaultdict
from datetime import date,timedelta
from decimal import Decimal, ROUND_CEILING
import math

def finite(value,minimum=0):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=minimum

def validation_target(code,entity,source=None):
    if code=='CONFIRM_REQUIRED':return {'page':'validation','field':entity}
    if code in ['WEEK_INCOMPLETE','WEEK_INVALID','STORE_COUNT']:
        return {'page':'forecast','tab':'parameters','week':entity}
    if code in ['SHARE_MISSING','SHARE_INVALID']:
        return {'page':'forecast','tab':'products','week':entity}
    maintenance={
        'RECIPE_RATIO':'recipes','RECIPE_INVALID':'recipes',
        'SAFETY':'products','BOM_INVALID':'bom','MATERIAL_MISSING':'bom',
        'UNIT_MISMATCH':'bom','RECIPE_EMPTY':'bom','RECIPE_MISSING':'bom','BOM_DUPLICATE':'bom',
        'FACTOR_INVALID':'materials','UTENSIL_MISSING':'utensils',
        'WEIGHTS_EMPTY':'stores','WAREHOUSE_INVALID':'stores','HISTORY_INVALID':'stores',
        'INVENTORY_MISSING':'inventory','SNAPSHOT_INVALID':'inventory','SNAPSHOT_AFTER_DEMAND':'inventory',
        'SUPPLIER_MISSING':'suppliers','SUPPLIER_INVALID':'suppliers','LANE_INVALID':'lanes',
    }
    destination=source if code in ['REFERENCE_INVALID','FORECAST_RULE'] else maintenance.get(code)
    if not destination:return None
    query='' if code in ['WEIGHTS_EMPTY','INVENTORY_MISSING','SNAPSHOT_INVALID','SNAPSHOT_AFTER_DEMAND','SUPPLIER_MISSING'] else entity
    return {'page':'master','entity':destination,'query':query}

def validate(s):
    issues=[]
    def add(code,level,entity,message,source=None):issues.append({'code':code,'level':level,'entity':entity,'message':message,'target':validation_target(code,entity,source)})
    active=[r for r in s['stores'] if r['active']]
    for w in s['weeks']:
        if any(w.get(k) is None for k in ['stores','days','adu']):
            add('WEEK_INCOMPLETE','warning',w['id'],f"{w['name']} 预测参数未维护")
            continue
        if not finite(w['stores']) or int(w['stores'])!=w['stores'] or not finite(w['days']) or int(w['days'])!=w['days'] or not 0<=w['days']<=7 or not finite(w['adu']):
            add('WEEK_INVALID','error',w['id'],f"{w['name']} 参数不合法")
        if w['stores']!=len(active):add('STORE_COUNT','warning',w['id'],f"{w['name']} 计划门店数 {w['stores']}，实际参与门店 {len(active)}，按计划总量分摊")
        shares=[p['shares'][s['weeks'].index(w)] for p in s['products'] if p['enabled'] and p.get('forecast_source','rule')=='rule' and p.get('forecast_rule','market@1')=='market@1']
        if any(x is None for x in shares):add('SHARE_MISSING','warning',w['id'],f"{w['name']} 产品杯占比未维护")
        if any(x is not None and (not finite(x) or x>1) for x in shares) or sum(x or 0 for x in shares)>1+1e-9:add('SHARE_INVALID','error',w['id'],f"{w['name']} 杯占比超过允许范围")
    for p in s['products']:
        if not p['enabled']:continue
        from .forecast_rules import selected_rule,run_rule
        try:
            selected_rule(s,p)
            if p.get('forecast_source','rule')=='rule' or p.get('input_fallback')=='rule':
                for wi,w in enumerate(s['weeks']):
                    if not w.get('days'):continue
                    try:run_rule(s,p,w,wi,int(w['days']))
                    except ValueError as exc:
                        add('FORECAST_RULE','warning' if '缺少参数' in str(exc) and p.get('forecast_rule','market@1')=='market@1' else 'error',p['id'],p['name']+' / '+w['name']+'：'+str(exc),source='products')
        except ValueError as exc:add('FORECAST_RULE','error',p['id'],str(exc),source='products')
        ratio=sum(r['ratio'] for r in s['recipes'] if r['product_id']==p['id'] and r['enabled'])
        if abs(ratio-1)>1e-8:add('RECIPE_RATIO','error',p['id'],f"{p['name']} 做法比例合计 {ratio:.2%}")
        if not finite(p['safety'],1):add('SAFETY','error',p['id'],f"{p['name']} 安全系数不能小于 1")
    materials={m['id']:m for m in s['materials']}
    for b in s['bom']:
        if not finite(b['usage']) or not finite(b['cr'],1e-12) or b['cr']>1:add('BOM_INVALID','error',b['id'],f"BOM {b['id']} 单耗或 CR 不合法")
        m=materials.get(b['material_id'])
        if not m:add('MATERIAL_MISSING','error',b['id'],'BOM 物料不存在')
        elif unit_factor(b['unit'],m['unit']) is None:add('UNIT_MISMATCH','error',b['id'],f"{m['name']} BOM 单位 {b['unit']} 与物料单位 {m['unit']} 不一致")
    for m in s['materials']:
        if not finite(m['factor'],1e-12):add('FACTOR_INVALID','error',m['id'],f"{m['name']} 单位换算系数不合法")
        if m['consumption']=='循环使用' and not any(u['material_id']==m['id'] for u in s['utensils']):add('UTENSIL_MISSING','error',m['id'],f"{m['name']} 未维护器具配置及可用库存")
    for flag,label in [('roster_confirmed','门店编码及参与范围'),('calendar_confirmed','上市日与预测周口径'),('history_confirmed','历史销量口径')]:
        if not s['project'].get(flag):add('CONFIRM_REQUIRED','error',flag,f'{label}待确认')
    if not active or sum(max(0,r['history']) for r in active)<=0:add('WEIGHTS_EMPTY','error','stores','有效门店历史销量合计必须大于零')
    if not s.get('inventory_snapshot'):add('INVENTORY_MISSING','warning','inventory','尚未导入库存快照')
    if not s['suppliers']:add('SUPPLIER_MISSING','warning','suppliers','尚未维护供应商供货条件')
    warehouse_ids={r['id'] for r in s['warehouses'] if r['enabled']}
    recipe_ids={r['id'] for r in s['recipes']}
    product_ids={r['id'] for r in s['products']}
    material_ids=set(materials)
    for r in active:
        if r['warehouse'] not in warehouse_ids:add('WAREHOUSE_INVALID','error',r['id'],f"{r['name']} 供货仓库无效")
        if not finite(r['history']):add('HISTORY_INVALID','error',r['id'],'历史销量不能为负数')
    for r in s['recipes']:
        if r['product_id'] not in product_ids or not finite(r['ratio']) or r['ratio']>1:add('RECIPE_INVALID','error',r['id'],'产品做法引用或比例无效')
        if r['enabled'] and not any(b['recipe_id']==r['id'] for b in s['bom']):add('RECIPE_EMPTY','error',r['id'],'启用的做法缺少 BOM 配方')
    seen=set()
    for b in s['bom']:
        if b['recipe_id'] not in recipe_ids:add('RECIPE_MISSING','error',b['id'],'BOM 引用的做法不存在')
        key=(b['recipe_id'],b['material_id'])
        if key in seen:add('BOM_DUPLICATE','error',b['id'],'同一做法存在重复物料，请合并单耗')
        seen.add(key)
    for entity in ['inventory','receipts','suppliers','utensils']:
        for r in s[entity]:
            if r['material_id'] not in material_ids or (r['warehouse'] not in warehouse_ids and not (entity=='suppliers' and r['warehouse']=='ALL')):add('REFERENCE_INVALID','error',r['id'],'物料或仓库引用无效',source=entity)
    for r in s['suppliers']:
        if not finite(r['multiple'],1e-12) or not finite(r['share']) or r['share']>1 or int(r['lead_days'])!=r['lead_days']:add('SUPPLIER_INVALID','error',r['id'],'供应商包装倍数、份额或提前期无效')
    for r in s['lanes']:
        if r['from'] not in warehouse_ids or r['to'] not in warehouse_ids or r['from']==r['to'] or int(r['days'])!=r['days']:add('LANE_INVALID','error',r['id'],'调拨路线或运输天数无效')
    if s.get('inventory_snapshot'):
        try:date.fromisoformat(s['inventory_snapshot']['date'])
        except (KeyError,TypeError,ValueError):add('SNAPSHOT_INVALID','error','inventory','库存快照日期无效')
        if s['inventory_snapshot'].get('date','')>min((w['date'] for w in s['weeks'] if w.get('days')),default='9999-12-31'):add('SNAPSHOT_AFTER_DEMAND','warning','inventory','部分需求早于库存快照，将不参与补货计算')
    return issues

def unit_factor(source,target):
    if source==target:return 1.0
    return {('kg','g'):1000.,('g','kg'):.001,('L','ml'):1000.,('ml','L'):.001,('套','个'):1.}.get((source,target))

def _legacy_daily_totals(s):
    result=[]
    for wi,w in enumerate(s['weeks']):
        if any(w.get(k) is None for k in ['stores','days','adu']):continue
        if not 0<=int(w['days'])<=7:continue
        for product in s['products']:
            share=product['shares'][wi]
            if not product['enabled'] or share is None:continue
            days=[date.fromisoformat(w['date'])+timedelta(days=i) for i in range(int(w['days']))]
            if s['project'].get('apply_launch'):
                days=[d for d in days if d.isoformat()>=product['launch_date']]
            sale=w['stores']*w['adu']*share*len(days)
            override=s['total_overrides'].get(f"{w['id']}|{product['id']}",{})
            sale=override.get('sales',sale)
            stock=override.get('stock',sale*product['safety'])
            for day in days:
                result.append({'date':day.isoformat(),'week':w['id'],'product_id':product['id'],'adu':sale/(w['stores']*len(days)) if w['stores'] and days else 0,'sales':sale/len(days),'stock':stock/len(days),'days':len(days)})
    return result

def _legacy_allocation(s, daily, stores=None):
    active=stores if stores is not None else [r for r in s['stores'] if r['active']]
    history=sum(r['history'] for r in active)
    if history<=0:return
    for item in daily:
        overrides={}
        for store in active:
            key=f"{item['week']}|{item['product_id']}|{store['id']}"
            if key in s['overrides']:overrides[store['id']]=float(s['overrides'][key]['value'])/item['days']
        locked=sum(overrides.values())
        free_history=sum(r['history'] for r in active if r['id'] not in overrides)
        if s['allocation_mode']=='fixed' and (locked>item['stock']+1e-7 or (not free_history and abs(locked-item['stock'])>1e-7)):
            raise ValueError('已锁定门店数量超出总量或不存在可分摊门店')
        for store in active:
            weight=store['history']/history
            stock=overrides.get(store['id'])
            if stock is None:
                stock=(item['stock']-locked)*store['history']/free_history if s['allocation_mode']=='fixed' and free_history else item['stock']*weight
            yield {**item,'store_id':store['id'],'warehouse':store['warehouse'],'company':store['company'],'region':store['region'],'weight':weight,'sales':item['sales']*weight,'stock':stock,'adjusted':store['id'] in overrides}

def coefficients(s):
    recipes={r['id']:r for r in s['recipes'] if r['enabled']}
    mats={m['id']:m for m in s['materials'] if m['enabled']}
    result=defaultdict(lambda:defaultdict(float))
    for b in s['bom']:
        r=recipes.get(b['recipe_id']);m=mats.get(b['material_id'])
        if not r or not m or m['consumption']=='循环使用':continue
        factor=unit_factor(b['unit'],m['unit'])
        if factor is None or b['cr']<=0:continue
        result[r['product_id']][m['id']]+=r['ratio']*b['usage']*factor/b['cr']
    return dict(result)

def compute(s,artifacts=None,progress=None):
    if progress:progress('validate','检查计划参数')
    issues=validate(s)
    daily=daily_totals(s)
    product_week=defaultdict(lambda:{'sales':0,'stock':0})
    for r in daily:
        key=f"{r['week']}|{r['product_id']}";product_week[key]['sales']+=r['sales'];product_week[key]['stock']+=r['stock']
    blockers=[x for x in issues if x['level']=='error']
    result={'issues':issues,'daily_totals':daily,'product_week':dict(product_week),'warehouse_material':[],'inventory_plan':[],'transfers':[],'purchases':[],'ready':not blockers}
    if blockers:return result
    from .material_rounding import POLICY as MATERIAL_POLICY,material_rows,utensil_quantity
    rounded=s.get('material_rounding')==MATERIAL_POLICY
    coeff={} if rounded else coefficients(s); grouped=defaultdict(int if rounded else float)
    actual_totals=defaultdict(int)
    total_cups=len(daily)*sum(r['active'] for r in s['stores'])
    if progress:progress('cups','门店杯数分摊',0,total_cups,'行')
    store_index={r['id']:r for r in s['stores']}
    from .dual_forecast import dispatch_day
    for row_index,row in enumerate(allocation(s,daily),1):
        if artifacts is not None and s.get('cup_rounding')==integer_cups.POLICY:artifacts.cups(row)
        if progress and row_index%5000==0:progress('cups','门店杯数分摊',row_index,total_cups,'行')
        actual_totals[f"{row['week']}|{row['product_id']}"]+=row['stock']
        for material,factor in coeff.get(row['product_id'],{}).items():
            grouped[(dispatch_day(s,store_index[row['store_id']],row['date']),row['warehouse'],material)]+=row['stock']*factor
    if artifacts is not None and s.get('cup_rounding')==integer_cups.POLICY:artifacts.available.add('cups')
    if rounded:
        if progress:progress('materials','BOM 物料展开',0,None,'行')
        material_sources={}
        for row_index,row in enumerate(material_rows(s,daily,sources=material_sources),1):
            grouped[(dispatch_day(s,store_index[row['store_id']],row['date']),row['warehouse'],row['material_id'])]+=row['quantity']
            if artifacts is not None:artifacts.material(row)
            if progress and row_index%5000==0:progress('materials','BOM 物料展开',row_index,None,'行')
        if artifacts is not None:artifacts.available.add('materials')
        result['material_sources']=list(material_sources.values())
    for key,value in actual_totals.items():result['product_week'][key]['stock']=value
    # Reusable utensils use explicit per-warehouse configuration, never per-cup BOM.
    first=min((r['date'] for r in daily),default=None)
    for u in s['utensils']:
        if first:grouped[(first,u['warehouse'],u['material_id'])]+=utensil_quantity(u['required'],u['available'],rounded)
    result['warehouse_material']=[{'date':d,'warehouse':w,'material_id':m,'quantity':q} for (d,w,m),q in sorted(grouped.items())]
    if s.get('inventory_snapshot'):
        if progress:progress('supply','库存结转、调拨与采购计划')
        result.update(supply_plan(s,result['warehouse_material']))
    return result

def round_pack(quantity,moq,multiple):
    if quantity<=1e-10:return 0.
    multiple=Decimal(str(multiple or 1));amount=max(Decimal(str(quantity)),Decimal(str(moq or 0)))
    return float((amount/multiple).to_integral_value(rounding=ROUND_CEILING)*multiple)

from .supply import supply_plan

def period_key(day,grain,project_start=None):
    if grain not in ['day','week','month','quarter','year']:raise ValueError('时间粒度无效')
    d=date.fromisoformat(day)
    if grain=='day':return day
    if grain=='week':
        start=date.fromisoformat(project_start) if project_start else d-timedelta(days=d.weekday())
        return (start+timedelta(days=((d-start).days//7)*7)).isoformat()
    if grain=='month':return day[:7]
    if grain=='quarter':return f'{d.year}-Q{(d.month-1)//3+1}'
    return str(d.year)

def _legacy_cup_summary(s, by_date=False):
    daily=daily_totals(s);result={}
    active=[r for r in s['stores'] if r['active']];history=sum(r['history'] for r in active)
    for row in daily:
        stock=row['stock']
        if s['allocation_mode']=='additive' and history:
            for store in active:
                override=s['overrides'].get(f"{row['week']}|{row['product_id']}|{store['id']}")
                if override is not None:stock+=override['value']/row['days']-row['stock']*store['history']/history
        key=f"{row['date'] if by_date else row['week']}|{row['product_id']}"
        item=result.setdefault(key,{'sales':0.,'stock':0.,'adu':row['adu']})
        item['sales']+=row['sales'];item['stock']+=stock
    return result

def aggregate_supply(rows,kind,grain,start):
    if grain=='day':return rows
    groups={}
    for row in sorted(rows,key=lambda r:r['date']):
        period=period_key(row['date'],grain,start)
        key=(period,row['warehouse'],row['material_id'],row.get('supplier_id') if kind=='purchase' else row.get('from') if kind=='transfer' else '')
        if key not in groups:
            groups[key]={**row,'id':'|'.join(str(x or '') for x in key),'date':period,'line_count':0}
            for metric in (['receipts','demand','transfer_in','transfer_out','purchase','expired'] if kind=='inventory' else ['quantity','recommended','amount','excess']):groups[key][metric]=0.
        item=groups[key];item['line_count']+=1
        for metric in (['receipts','demand','transfer_in','transfer_out','purchase','expired'] if kind=='inventory' else ['quantity','recommended','amount','excess']):item[metric]+=row.get(metric,0) or 0
        if kind=='inventory':
            # Stocks and shortage are balances at period end, never sums.
            for metric in ['closing','safety','shortage','replenishment_gap']:item[metric]=row.get(metric)
            item['peak_shortage']=max(item.get('peak_shortage',0) or 0,row.get('shortage',0) or 0)
        if row.get('status')!=item.get('status'):item['status']='部分待处理'
    return list(groups.values())

# A version keeps its calculation policy, so frozen historical snapshots remain reproducible.
from . import integer_cups
def daily_totals(s):
    return integer_cups.daily_totals(s) if s.get('cup_rounding')==integer_cups.POLICY else _legacy_daily_totals(s)
def allocation(s,daily,stores=None,store_ids=None):
    if s.get('cup_rounding')==integer_cups.POLICY:yield from integer_cups.allocation(s,daily,stores,store_ids)
    else:
        for row in _legacy_allocation(s,daily,stores):
            if store_ids is None or row['store_id'] in store_ids:yield row
def cup_summary(s,by_date=False):
    return integer_cups.cup_summary(s,by_date) if s.get('cup_rounding')==integer_cups.POLICY else _legacy_cup_summary(s,by_date)
