"""Revision-keyed store matrices. Filtering never changes allocation weights."""
from collections import OrderedDict
from datetime import date,timedelta
from threading import RLock
from concurrent.futures import Future
from .engine import allocation,daily_totals,period_key
from .integer_cups import POLICY,week_plans,day_matrix

class IndexedMatrix(dict):
    """A revision-local matrix with bounded filter and aggregate reuse."""
    def __init__(self,value):
        super().__init__(value)
        self.search=[(r['id']+r['name']).casefold() for r in self['rows']]
        self.selections=OrderedDict();self.selection_lock=RLock()

    def filtered(self,company,warehouse,region,q,periods):
        q=q.strip().casefold();key=(company,warehouse,region,q,tuple(p['id'] for p in periods))
        with self.selection_lock:
            if key in self.selections:
                self.selections.move_to_end(key);return self.selections[key]
        rows=[r for r,search in zip(self['rows'],self.search) if
              (not q or q in search) and (not company or r['company']==company) and
              (not warehouse or r['warehouse']==warehouse) and (not region or r['region']==region)]
        data=(rows,sum_rows(rows,periods))
        with self.selection_lock:
            self.selections[key]=data
            while len(self.selections)>32:self.selections.popitem(last=False)
        return data


class MatrixCache:
    def __init__(self,max_cells=1000000,max_entries=12):
        self.lock=RLock();self.entries=OrderedDict();self.cells=0
        self.pending={};self.generation=0;self.max_cells=max_cells;self.max_entries=max_entries
    def get(self,key,build):
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key);return self.entries[key][0]
            future=self.pending.get(key);owner=future is None
            if owner:future=Future();self.pending[key]=future
            generation=self.generation
        if not owner:return future.result()
        try:
            value=IndexedMatrix(build());cost=sum(len(r['cells']) for r in value['rows'])
            with self.lock:
                if cost<=self.max_cells and generation==self.generation:
                    while self.entries and (self.cells+cost>self.max_cells or len(self.entries)>=self.max_entries):
                        _,(_,old)=self.entries.popitem(last=False);self.cells-=old
                    self.entries[key]=(value,cost);self.cells+=cost
                self.pending.pop(key,None);future.set_result(value)
            return value
        except BaseException as exc:
            with self.lock:self.pending.pop(key,None);future.set_exception(exc)
            raise
    def clear(self):
        with self.lock:self.entries.clear();self.cells=0;self.generation+=1

matrix_cache=MatrixCache()

def calendar(s,grain):
    if grain not in ['day','week','month','quarter','year']:raise ValueError('时间粒度无效')
    periods={}
    for week in s['weeks']:
        for offset in range(7):
            day=(date.fromisoformat(week['date'])+timedelta(days=offset)).isoformat()
            key=period_key(day,grain,s['project']['start'])
            periods.setdefault(key,{'id':key,'label':week['name'] if grain=='week' else key,'start':day,'end':day,'week_id':week['id'] if grain=='week' else None,'available':False})['end']=day
    return list(periods.values())

def visible_periods(periods,from_period='',to_period=''):
    ids={p['id'] for p in periods}
    if from_period and from_period not in ids or to_period and to_period not in ids:raise ValueError('期间不属于当前计划')
    if from_period and to_period and from_period>to_period:raise ValueError('开始期间不能晚于结束期间')
    return [p for p in periods if (not from_period or p['id']>=from_period) and (not to_period or p['id']<=to_period)]

def build_matrix(s,product,grain='week',from_period='',to_period=''):
    if product not in {p['id'] for p in s['products']}:raise ValueError('产品不存在')
    periods=calendar(s,grain);visible={p['id'] for p in visible_periods(periods,from_period,to_period)}
    by_period={p['id']:p for p in periods}
    active=sorted((r for r in s['stores'] if r['active']),key=lambda r:r['id'])
    rows={r['id']:{k:r[k] for k in ['id','name','company','warehouse','region']}|{'cells':{}} for r in active}
    if s.get('cup_rounding')==POLICY:
        selected={**s,'products':[p for p in s['products'] if p['id']==product]}
        for plan in week_plans(selected):
            for day in plan['dates']:by_period[period_key(day,grain,s['project']['start'])]['available']=True
            if not plan['allocatable']:continue
            if grain=='week':
                key=period_key(plan['dates'][0],grain,s['project']['start'])
                if key not in visible:continue
                for i,store in enumerate(plan['stores']):
                    rows[store['id']]['cells'][key]={'sales':plan['store_sales'][i],'stock':plan['store_stock'][i],'adjusted':i in plan['locked']}
            else:
                dates=[(i,period_key(day,grain,s['project']['start'])) for i,day in enumerate(plan['dates']) if period_key(day,grain,s['project']['start']) in visible]
                if not dates:continue
                if len(dates)==plan['days'] and len({key for _,key in dates})==1:
                    # A whole week inside one month/quarter/year has exact existing
                    # store totals. Do not create daily cells only to sum them back.
                    key=dates[0][1]
                    for i,store in enumerate(plan['stores']):
                        cell=rows[store['id']]['cells'].setdefault(key,{'sales':0,'stock':0,'adjusted':False})
                        cell['sales']+=plan['store_sales'][i];cell['stock']+=plan['store_stock'][i];cell['adjusted']|=i in plan['locked']
                    continue
                sales=plan.get('daily_sales') or day_matrix(plan['store_sales'],plan['days']);stock=plan.get('daily_stock') or day_matrix(plan['store_stock'],plan['days'])
                for i,store in enumerate(plan['stores']):
                    for d,key in dates:
                        cell=rows[store['id']]['cells'].setdefault(key,{'sales':0,'stock':0,'adjusted':False})
                        cell['sales']+=sales[i][d];cell['stock']+=stock[i][d];cell['adjusted']|=i in plan['locked']
    else:
        daily=[r for r in daily_totals(s) if r['product_id']==product]
        for item in daily:by_period[period_key(item['date'],grain,s['project']['start'])]['available']=True
        for item in allocation(s,daily):
            key=period_key(item['date'],grain,s['project']['start'])
            if key not in visible:continue
            cell=rows[item['store_id']]['cells'].setdefault(key,{'sales':0,'stock':0,'adjusted':False})
            for metric in ['sales','stock']:cell[metric]+=item[metric]
            cell['adjusted']|=item['adjusted']
    return {'periods':periods,'rows':list(rows.values())}

def matches(row,company='',warehouse='',region='',q=''):
    return (not q.strip() or q.strip().casefold() in (row['id']+row['name']).casefold()) and (not company or row['company']==company) and (not warehouse or row['warehouse']==warehouse) and (not region or row['region']==region)

def sum_rows(rows,periods):
    totals={p['id']:{'sales':0,'stock':0} for p in periods if p['available']}
    for row in rows:
        for key,cell in row['cells'].items():
            if key in totals:
                totals[key]['sales']+=cell['sales'];totals[key]['stock']+=cell['stock']
    return totals

def select_matrix(model,company='',warehouse='',region='',q='',page=1,size=50,from_period='',to_period=''):
    visible=visible_periods(model['periods'],from_period,to_period)
    if isinstance(model,IndexedMatrix):filtered,totals=model.filtered(company,warehouse,region,q,visible)
    else:
        filtered=[r for r in model['rows'] if matches(r,company,warehouse,region,q)]
        totals=sum_rows(filtered,visible)
    if size is None:page=1;selected=filtered
    else:
        size=min(max(size,1),200);pages=max(1,(len(filtered)+size-1)//size);page=min(max(1,page),pages)
        selected=filtered[(page-1)*size:page*size]
    if from_period or to_period:
        ids={p['id'] for p in visible}
        selected=[{**r,'cells':{k:v for k,v in r['cells'].items() if k in ids}} for r in selected]
    return {'periods':model['periods'],'rows':selected,'totals':totals,'page_totals':sum_rows(selected,visible),'total':len(filtered),'page':page,'size':size}

def store_matrix(s,product,grain='week',company='',warehouse='',region='',q='',page=1,size=50,from_period='',to_period=''):
    return select_matrix(build_matrix(s,product,grain,from_period,to_period),company,warehouse,region,q,page,size,from_period,to_period)

def query_matrix(st,vid,product,grain='week',company='',warehouse='',region='',q='',page=1,size=50,from_period='',to_period=''):
    version=st.version(vid)
    key=(id(st),version['document'],product,grain)
    model=matrix_cache.get(key,lambda:build_matrix(st.read_document(version['document'],clone=False),product,grain))
    return {**select_matrix(model,company,warehouse,region,q,page,size,from_period,to_period),'revision':version['revision']}
