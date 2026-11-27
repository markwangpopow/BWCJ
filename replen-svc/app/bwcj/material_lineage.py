"""Explain published material quantities from the exact source snapshot."""
from collections import OrderedDict
from threading import RLock
from datetime import date,timedelta
from .material_rounding import material_rows,utensil_quantity,POLICY
from .engine import daily_totals,period_key,unit_factor

cache=OrderedDict();lock=RLock()

def source_rows(s,result,store_id=''):
    if not store_id and result.get('material_sources') is not None:return result['material_sources']
    sources={}
    for r in material_rows(s,daily_totals(s),{store_id} if store_id else None,sources):
        if s.get('material_rounding')!=POLICY:
            key=tuple(r[k] for k in ['date','warehouse','company','region','material_id','product_id'])
            item=sources.setdefault(key,{k:r[k] for k in ['date','warehouse','company','region','material_id','product_id']}|{'quantity':0,'theoretical':0,'cups':0})
            item['quantity']+=r['quantity'];item['theoretical']+=r['quantity'];item['cups']+=r['stock']
    return list(sources.values())

def cached_sources(s,result,key,store_id=''):
    ck=(key,store_id)
    with lock:
        if ck in cache:cache.move_to_end(ck);return cache[ck]
    rows=source_rows(s,result,store_id)
    with lock:
        cache[ck]=rows
        while len(cache)>4:cache.popitem(last=False)
    return rows

def lineage(s,result,result_id,material='',grain='week',period='',start='',end='',warehouse='',company='',region='',store_id='',product='',product_type='',category='',unit=''):
    products={p['id']:p for p in s['products']};materials={m['id']:m for m in s['materials']}
    day_weeks={(date.fromisoformat(w['date'])+timedelta(days=d)).isoformat():w['id'] for w in s['weeks'] for d in range(7)}
    matched_weeks={}
    def match(r):
        mid=r['material_id'];p=products.get(r['product_id'],{});key=period_key(r['date'],grain,s['project']['start'])
        return (not material or mid==material) and (not unit or materials[mid]['unit']==unit) and (not category or materials[mid]['category']==category) and (not period or key==period) and (not start or key>=start) and (not end or key<=end) and (not warehouse or r['warehouse']==warehouse) and (not company or r['company']==company) and (not region or r['region']==region) and (not product or r['product_id']==product) and (not product_type or (p.get('product_type','新品') if p else '其他')==product_type)
    grouped={};unit_totals={}
    for r in cached_sources(s,result,result_id,store_id):
        if not match(r):continue
        p=products[r['product_id']];mid=r['material_id'];unit=materials[mid]['unit'];origin=r.get('forecast_origin','bottom_up' if p.get('forecast_source')=='import' else 'top_down');key=(mid,p['id'],origin)
        item=grouped.setdefault(key,{'id':mid+'|'+p['id']+'|'+origin,'material_id':mid,'material':materials[mid]['name'],'unit':unit,'product_id':p['id'],'product':p['name'],'product_type':p.get('product_type','新品'),'source':{'top_down':'Top-down','bottom_up':'Bottom-up','top_down_fallback':'Top-down 补齐','missing_zero':'缺失按零','legacy':'原有计划'}.get(origin,origin),'forecast_origin':origin,'rule':p.get('forecast_rule','market@1'),'quantity':0,'theoretical':0,'cups':0})
        matched_weeks.setdefault(key,set()).add(day_weeks.get(r['date']))
        for k in ['quantity','theoretical','cups']:item[k]+=r[k]
    first=min((r['date'] for r in result.get('daily_totals',[])),default='')
    other={}
    if first and not any([company,region,store_id,product]) and product_type in ['', '其他']:
        for u in s['utensils']:
            r={'date':first,'material_id':u['material_id'],'product_id':'','warehouse':u['warehouse'],'company':'','region':''}
            if match(r):other[u['material_id']]=other.get(u['material_id'],0)+utensil_quantity(u['required'],u['available'],s.get('material_rounding')==POLICY)
    totals_by_material={}
    for r in grouped.values():totals_by_material[r['material_id']]=totals_by_material.get(r['material_id'],0)+r['quantity']
    for mid,q in other.items():totals_by_material[mid]=totals_by_material.get(mid,0)+q
    for r in grouped.values():
        total=totals_by_material[r['material_id']];r['share']=r['quantity']/total if total else 0;r['rounding']=r['quantity']-r['theoretical']
        p=products[r['product_id']]
        from .forecast_rules import selected_rule
        try:
            rule=selected_rule(s,p);r['sales_formula']=rule['sales'];r['stock_formula']=rule['stock']
        except ValueError:r['sales_formula']=r['stock_formula']='—'
        if s.get('forecast_adoption') and r['forecast_origin'] in ['bottom_up','missing_zero']:
            r['rule']='—';r['sales_formula']='底层填报销售杯数';r['stock_formula']='明确备货覆盖或销售杯数乘安全系数'
        r['manual_adjustments']=[]
        scope_stores={x['id'] for x in s['stores'] if x['active'] and (not store_id or x['id']==store_id) and (not warehouse or x['warehouse']==warehouse) and (not company or x['company']==company) and (not region or x['region']==region)}
        scope_weeks=matched_weeks[(r['material_id'],r['product_id'],r['forecast_origin'])]
        for key,value in ({} if s.get('forecast_adoption') and r['forecast_origin'] in ['bottom_up','missing_zero'] else s.get('total_overrides',{})).items():
            week,pid=key.split('|')
            if pid==r['product_id'] and week in scope_weeks:r['manual_adjustments'].append({'coordinate':key,'scope':'产品总量','values':value})
        for key,value in ({} if s.get('forecast_adoption') and r['forecast_origin'] in ['bottom_up','missing_zero'] else s.get('overrides',{})).items():
            week,pid,sid=key.split('|')
            if pid==r['product_id'] and week in scope_weeks and sid in scope_stores:r['manual_adjustments'].append({'coordinate':key,'scope':'门店调整','values':value})
        t=unit_totals.setdefault(r['unit'],{'unit':r['unit'],'new':0,'regular':0,'other':0,'total':0})
        t['new' if r['product_type']=='新品' else 'regular']+=r['quantity'];t['total']+=r['quantity']
        details=[]
        recipes={b['id']:b for b in s['recipes'] if b['enabled'] and b['product_id']==r['product_id']}
        for b in s['bom']:
            if b['recipe_id'] not in recipes or b['material_id']!=r['material_id']:continue
            recipe=recipes[b['recipe_id']];factor=unit_factor(b['unit'],r['unit'])
            if factor is None or b['cr']<=0:continue
            recipe_cups=r['cups']*recipe['ratio'];theory=recipe_cups*b['usage']*factor/b['cr']
            details.append({'id':b['id'],'recipe':recipe['name'],'ratio':recipe['ratio'],'cups':r['cups'],'recipe_cups':recipe_cups,'usage':b['usage'],'unit':b['unit'],'factor':factor,'cr':b['cr'],'theoretical':theory})
        r['recipes']=details
    for mid,q in other.items():
        unit=materials[mid]['unit'];t=unit_totals.setdefault(unit,{'unit':unit,'new':0,'regular':0,'other':0,'total':0});t['other']+=q;t['total']+=q
    return {'result_document':result_id,'calculated_at':result.get('calculated_at'),'revision':result.get('revision'),'summary':list(unit_totals.values()),'rows':sorted(grouped.values(),key=lambda r:(r['material_id'],-r['quantity'],r['product_id'])),'other':[{'material':materials[mid]['name'],'unit':materials[mid]['unit'],'quantity':q,'source':'循环器具配置'} for mid,q in other.items()]}
