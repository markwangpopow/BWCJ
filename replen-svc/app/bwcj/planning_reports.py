"""Dimension views over supported business grains, with unit-safe aggregates."""
import io,json
from collections import OrderedDict,defaultdict
from threading import RLock
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill
from .engine import allocation,daily_totals,period_key,aggregate_supply
from .material_views import calendar
from .material_lineage import cached_sources
from .material_rounding import material_rows,utensil_quantity,POLICY

DIMENSIONS={'forecast_origin':'预测来源','product':'产品','product_type':'产品分类','product_category':'产品品类','store':'门店','company':'子公司','region':'区域','warehouse':'仓库','material':'物料','category':'物料类别','supplier':'供应商','from':'调出仓库'}
SCHEMAS={
 'cups':{'dims':['product','product_type','product_category','store','company','region','warehouse'],'metrics':{'sales':'销售杯数','stock':'备货杯数'},'default':['store']},
 'materials':{'dims':['material','category','warehouse','company','region','store','product_type','product','forecast_origin'],'metrics':{'quantity':'备货用量'},'default':['material']},
 'inventory':{'dims':['material','category','warehouse'],'metrics':{'opening':'期初库存','demand':'备货用量','receipts':'确认到货','expired':'到期损耗','transfer_in':'调入量','transfer_out':'调出量','purchase':'采购到货用量','closing':'期末库存','shortage':'期末缺口'},'default':['warehouse','material']},
 'transfer':{'dims':['material','category','from','warehouse'],'metrics':{'quantity':'调拨用量'},'default':['from','warehouse','material']},
 'purchase':{'dims':['supplier','warehouse','material','category'],'metrics':{'quantity':'采购数量','amount':'采购金额'},'default':['supplier','material']},
}
cache=OrderedDict();lock=RLock()

def config(kind,c):
    if kind not in SCHEMAS:raise ValueError('视图模块无效')
    schema=SCHEMAS[kind];dims=c.get('dims',schema['default']);metric=c.get('metric',next(iter(schema['metrics'])))
    if not isinstance(dims,list) or len(dims)!=len(set(dims)) or set(dims)-set(schema['dims']):raise ValueError('行维度无效或重复')
    if metric not in schema['metrics']:raise ValueError('指标无效')
    grain=c.get('grain','week')
    if grain not in ['day','week','month','quarter','year']:raise ValueError('时间粒度无效')
    filters=c.get('filters',{})
    if c.get('start') and c.get('end') and c['start']>c['end']:raise ValueError('开始期间不能晚于结束期间')
    if not isinstance(filters,dict) or set(filters)-set(schema['dims'])-{'q'} or any(not isinstance(v,str) for v in filters.values()):raise ValueError('筛选条件无效')
    return {'dims':dims,'metric':metric,'grain':grain,'filters':filters,'start':str(c.get('start','')),'end':str(c.get('end',''))}

def facts(s,result,result_id,kind,c):
    if kind=='cups':
        from .integer_cups import POLICY as CUP_POLICY,week_plans,day_matrix
        if s.get('cup_rounding')!=CUP_POLICY:yield from allocation(s,daily_totals(s));return
        for plan in week_plans(s):
            periods={}
            for d,day in enumerate(plan['dates']):
                pid=period_key(day,c['grain'],s['project']['start'])
                if c['start'] and pid<c['start'] or c['end'] and pid>c['end']:continue
                periods.setdefault(pid,[]).append(d)
            if not periods or not plan['allocatable']:continue
            whole=len(periods)==1 and len(next(iter(periods.values())))==plan['days']
            if not whole:
                sales=plan.get('daily_sales') or day_matrix(plan['store_sales'],plan['days']);stock=plan.get('daily_stock') or day_matrix(plan['store_stock'],plan['days'])
            for i,store in enumerate(plan['stores']):
                f=c['filters'];p=next(p for p in s['products'] if p['id']==plan['product_id'])
                if f.get('store') and f['store']!=store['id'] or any(f.get(k) and f[k]!=store[k] for k in ['company','region','warehouse']) or f.get('product') and f['product']!=p['id'] or f.get('product_type') and f['product_type']!=p.get('product_type','新品'):continue
                for pid,indices in periods.items():
                    yield {'date':plan['dates'][indices[0]],'product_id':plan['product_id'],'store_id':store['id'],'warehouse':store['warehouse'],'company':store['company'],'region':store['region'],'sales':plan['store_sales'][i] if whole else sum(sales[i][d] for d in indices),'stock':plan['store_stock'][i] if whole else sum(stock[i][d] for d in indices)}
        return
    if not result or not result.get('ready'):return
    if kind=='materials':
        use_store='store' in c['dims'] or bool(c['filters'].get('store'))
        if use_store:
            ids={c['filters']['store']} if c['filters'].get('store') else s.get('_report_store_ids')
            detail=bool(c['filters'].get('q')) or any(k in c['dims'] or c['filters'].get(k) for k in ['product','product_type','forecast_origin'])
            for r in material_rows(s,result['daily_totals'],ids,source_detail=detail):
                if 'sources' not in r:yield r
                else:
                    for part in r['sources']:yield {k:v for k,v in r.items() if k!='sources'}|part
        else:yield from cached_sources(s,result,result_id)
        if not any(c['filters'].get(k) for k in ['store','company','region','product','product_type']):
            first=min((r['date'] for r in result['daily_totals']),default=None)
            if first:
                for u in s['utensils']:yield {**u,'date':first,'quantity':utensil_quantity(u['required'],u['available'],s.get('material_rounding')==POLICY),'product_id':'','company':'','region':'','store_id':''}
        return
    source=result[{'inventory':'inventory_plan','transfer':'transfers','purchase':'purchases'}[kind]]
    yield from source

def build_report(s,result,result_id,kind,conf):
    c=config(kind,conf);dims=c['dims'];metric=c['metric'];grain=c['grain'];filters=c['filters']
    products={p['id']:p for p in s['products']};mats={m['id']:m for m in s['materials']};stores={r['id']:r['name'] for r in s['stores']};whs={r['id']:r['name'] for r in s['warehouses']};suppliers={r['id']:r['name'] for r in s['suppliers']}
    groups={};available=set();inventory=defaultdict(list);periods_by_day={}
    def describe(r):
        p=products.get(r.get('product_id'),{});m=mats.get(r.get('material_id'),{})
        return {'forecast_origin':r.get('forecast_origin','bottom_up' if p.get('forecast_source')=='import' else 'top_down'),'product':r.get('product_id',''),'product_type':p.get('product_type','新品') if p else '其他','product_category':p.get('category',''),'store':r.get('store_id',''),'company':r.get('company',''),'region':r.get('region',''),'warehouse':r.get('warehouse',''),'material':r.get('material_id',''),'category':m.get('category',''),'supplier':r.get('supplier_id',''),'from':r.get('from','')}
    def names(d):return {k:({'product':products,'material':mats}.get(k,{}).get(v,{}).get('name',v) if k in ['product','material'] else {'store':stores,'warehouse':whs,'from':whs,'supplier':suppliers,'forecast_origin':{'top_down':'Top-down','bottom_up':'Bottom-up','top_down_fallback':'Top-down 补齐','missing_zero':'缺失按零','legacy':'原有计划'}}.get(k,{}).get(v,v)) or '—' for k,v in d.items()}
    total_unset=object()
    def add(r,pid,value,total_value=total_unset):
        d=describe(r)
        if any(v and d.get(k)!=v for k,v in filters.items() if k!='q'):return
        if filters.get('q') and filters['q'].casefold() not in '|'.join(list(d.values())+list(names(d).values())).casefold():return
        m=mats.get(r.get('material_id'),{})
        unit='杯' if kind=='cups' else '元' if metric=='amount' else m.get('purchase_unit','') if kind=='purchase' else m.get('unit','')
        key=tuple(d[k] for k in dims)+(unit,)
        row=groups.get(key)
        if row is None:
            labels=names(d)
            row={'id':json.dumps(key,ensure_ascii=False),'dimensions':{k:labels[k] for k in dims},'codes':{k:d[k] for k in dims},'unit':unit,'cells':{},'total':0,'_missing':set(),'_unknown_total':False};groups[key]=row
        if total_value is total_unset:
            if value is not None:row['cells'][pid]=row['cells'].get(pid,0)+value
            elif kind=='inventory':row['_missing'].add(pid)
            if value is not None and kind!='inventory':row['total']+=value
        elif total_value is None:row['_unknown_total']=True
        else:row['total']+=total_value
    for r in facts(s,result,result_id,kind,c):
        day=r['date']
        if day not in periods_by_day:periods_by_day[day]=period_key(day,grain,s['project']['start'])
        pid=periods_by_day[day]
        if c['start'] and pid<c['start'] or c['end'] and pid>c['end']:continue
        available.add(r['date'])
        if kind=='inventory':inventory[(r['warehouse'],r['material_id'])].append(r)
        else:add(r,pid,r.get(metric,0))
    if kind=='inventory':
        for leaf in inventory.values():
            for r in aggregate_supply(leaf,'inventory',grain,s['project']['start']):add(r,r['date'],r.get(metric))
            # Aggregate across the entire selected range, preserving first/last stock.
            ordered=sorted(leaf,key=lambda r:r['date']);value=None
            if metric=='opening':value=ordered[0].get(metric)
            elif metric in ['closing','shortage']:value=ordered[-1].get(metric)
            else:
                vals=[r[metric] for r in leaf if r.get(metric) is not None];value=sum(vals) if vals else None
            add(ordered[0],period_key(ordered[0]['date'],grain,s['project']['start']),None,value)
    all_periods=calendar(s,grain,available)
    periods=[p for p in all_periods if (not c['start'] or p['id']>=c['start']) and (not c['end'] or p['id']<=c['end'])]
    rows=[groups[k] for k in sorted(groups)];totals={}
    for row in rows:
        for pid in row.pop('_missing'):row['cells'][pid]=None
        if row.pop('_unknown_total'):row['total']=None
        t=totals.setdefault(row['unit'],{'unit':row['unit'],'cells':{},'total':0})
        t['total']=None if t['total'] is None or row['total'] is None else t['total']+row['total']
        for pid,v in row['cells'].items():t['cells'][pid]=None if v is None or pid in t['cells'] and t['cells'][pid] is None else t['cells'].get(pid,0)+v
    return {'config':c,'periods':periods,'all_periods':all_periods,'rows':rows,'total':len(rows),'totals':list(totals.values()),'result_document':result_id,'revision':result.get('revision') if result else None}

def cached_report(s,result,doc,kind,c):
    normalized=config(kind,c);key=(doc,kind,json.dumps(normalized,sort_keys=True,ensure_ascii=False))
    with lock:
        if key in cache:cache.move_to_end(key);return cache[key]
    data=build_report(s,result,doc,kind,normalized)
    with lock:
        if sum(len(r['cells']) for r in data['rows'])<400000:
            cache[key]=data
            while len(cache)>4:cache.popitem(last=False)
    return data


def material_store_page(s,result,doc,conf,page,size):
    """Aggregate first, expand row keys, calculate only this page's store leaves.

    Filters never change global allocation weights. Page totals come from the
    exact published source sums, not from the visible stores. Exports retain the
    full build path. Unsupported legacy snapshots use that same path unchanged.
    """
    c=config('materials',conf)
    if ('store' not in c['dims'] or c['filters'].get('store') or c['filters'].get('q')
        or not result or result.get('material_sources') is None or s.get('material_rounding')!=POLICY
        or any(r['active'] and not r['company'] and not r['region'] for r in s['stores'])):return None
    org=['company','region','warehouse'];dims=c['dims']
    model=cached_report(s,result,doc,'materials',{**c,'dims':list(dict.fromkeys(org+[d for d in dims if d!='store']))})
    by_org=defaultdict(list);keys=set()
    def candidate(row,store=None):
        key=tuple((store['id'] if store else '') if d=='store' else row['codes'][d] for d in dims)+(row['unit'],)
        keys.add(key)
    for row in model['rows']:
        k=tuple(row['codes'][d] for d in org)
        if not k[0] and not k[1]:candidate(row)  # warehouse-only utensils
        else:by_org[k].append(row)
    for store in s['stores']:
        if not store['active']:continue
        for row in by_org.get(tuple(store[d] for d in org),[]):candidate(row,store)
    ordered=sorted(keys);total=len(ordered);page=min(max(1,int(page)),max(1,(total+size-1)//size))
    selected=ordered[(page-1)*size:page*size];store_col=dims.index('store');ids={k[store_col] for k in selected if k[store_col]}
    identity=doc+'|store-page:'+json.dumps(sorted(ids),separators=(',',':'))
    detail=cached_report({**s,'_report_store_ids':ids},result,identity,'materials',c)
    rows={r['id']:r for r in detail['rows']}
    return {**model,'config':c,'rows':[rows[json.dumps(k,ensure_ascii=False)] for k in selected],
            'total':total,'page':page,'size':size,'result_document':doc}

def excel(data,kind):
    wb=Workbook();ws=wb.active;ws.title='计划视图';c=data['config'];dims=c['dims'];periods=data['periods']
    ws.append([DIMENSIONS[d] for d in dims]+['单位']+[p['label']+' '+p['start'] if c['grain']=='week' else p['label'] for p in periods]+['期间汇总'])
    for r in data['rows']:ws.append([r['dimensions'][d]+(' · '+r['codes'][d] if d in ['store','product','material','supplier'] and r['codes'][d] else '') for d in dims]+[r['unit']]+[r['cells'].get(p['id']) for p in periods]+[r['total']])
    for row in ws:
        for cell in row:
            if isinstance(cell.value,str):cell.data_type='s'
            elif isinstance(cell.value,(int,float)) and not isinstance(cell.value,bool):cell.number_format='#,##0' if cell.value % 1 == 0 else '#,##0.00'
    for cell in ws[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='8F2634')
    ws.freeze_panes=ws.cell(2,len(dims)+2).coordinate;ws.auto_filter.ref=ws.dimensions
    for col in ws.columns:ws.column_dimensions[col[0].column_letter].width=24
    meta=wb.create_sheet('视图条件');meta.append(['模块',kind]);meta.append(['指标',SCHEMAS[kind]['metrics'][c['metric']]]);meta.append(['筛选',json.dumps(c['filters'],ensure_ascii=False)]);meta.append(['计算修订',data.get('revision')]);meta.append(['结果快照',data.get('result_document')])
    out=io.BytesIO();wb.save(out);return out.getvalue()
