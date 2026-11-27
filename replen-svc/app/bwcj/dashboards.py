"""Supply risk and service KPIs. Unknown facts stay unknown; quantities conserve."""
import copy
from collections import defaultdict
from datetime import date,timedelta,datetime
from .engine import period_key
from .integer_cups import apportion,integer_weights
from .dual_forecast import dispatch_day,planning_rows
from .business_data import rows_for
from .collection_api import scope_store

def dates_between(start,end):
    a=date.fromisoformat(start);b=date.fromisoformat(end)
    if (b-a).days>1095:raise ValueError('查询跨度超过三年，请调整日期范围')
    return [(a+timedelta(days=i)).isoformat() for i in range(max(0,(b-a).days+1))]

def ledger(demands,initial,receipts,outgoing,start,end,safety=None):
    """FEFO inventory by entity/material. Backlog is carried, never double-counted."""
    dd=defaultdict(int);ins=defaultdict(int);outs=defaultdict(int);keys=set(initial)
    for r in demands:dd[(r['date'],r['location'],r['material_id'])]+=r['quantity'];keys.add((r['location'],r['material_id']))
    for r in receipts:ins[(r['date'],r['location'],r['material_id'])]+=r['quantity']
    for r in outgoing:outs[(r['date'],r['location'],r['material_id'])]+=r['quantity']
    days=dates_between(start,end);result=[]
    for key in sorted(keys):
        snapshot=initial.get(key);lots=[];backlog=0
        for day in days:
            demand=dd[(day,*key)];received=ins[(day,*key)];sent=outs[(day,*key)]
            row={'date':day,'location':key[0],'material_id':key[1],'demand':demand,'receipts':received,'transfer_out':sent,'safety':(safety or {}).get(key[1],0)}
            if not snapshot or day<snapshot['date']:
                row.update(opening=None,closing=None,shortage=None,available=None,status='数据待补充');result.append(row);continue
            if day==snapshot['date']:lots=copy.deepcopy(snapshot['lots']);backlog=0
            opening=sum(x['quantity'] for x in lots)-backlog
            expired=sum(x['quantity'] for x in lots if x['expiry']<day);lots=[x for x in lots if x['expiry']>=day]
            paid=min(backlog,received);backlog-=paid;received-=paid
            if received:lots.append({'quantity':received,'expiry':'9999-12-31'})
            available=max(0,sum(x['quantity'] for x in lots)-backlog-sent)
            needed=demand+sent
            for lot in sorted(lots,key=lambda x:x['expiry']):
                q=min(lot['quantity'],needed);lot['quantity']-=q;needed-=q
            backlog+=needed;closing=sum(x['quantity'] for x in lots)-backlog
            row.update(opening=opening,expired=expired,closing=closing,shortage=max(0,-closing),available=available,status='缺货' if closing<0 else '低于安全库存' if closing<row['safety'] else '充足')
            result.append(row)
    return result

def warehouse_ledger(s,result,heads,basis='firm'):
    demand=[{**r,'location':r['warehouse']} for r in result.get('warehouse_material',[])];asof=(s.get('inventory_snapshot') or {}).get('date')
    if not demand:return []
    initial={}
    for r in s['inventory']:
        if not asof:continue
        item=initial.setdefault((r['warehouse'],r['material_id']),{'date':asof,'lots':[]})
        item['lots'].append({'quantity':r['available'],'expiry':r.get('expiry') or '9999-12-31'})
    receipts=[{**r,'location':r['warehouse']} for r in s['receipts'] if not asof or r['date']>=asof];outgoing=[]
    confirmed=planning_rows(s,'confirmed_transfers');ids={r['id'] for r in confirmed}
    transfers=list(confirmed)
    if basis=='planned':
        transfers += [r for r in result.get('transfers',[]) if r['id'] not in ids]
        for r in result.get('purchases',[]):
            receipts.append({'date':r['date'],'location':r['warehouse'],'material_id':r['material_id'],'quantity':r['quantity']*r['factor']})
    for r in transfers:
        arrival=r.get('arrival') or r.get('arrival_date') or r['date']
        receipts.append({'date':arrival,'location':r['warehouse'],'material_id':r['material_id'],'quantity':r['quantity']})
        outgoing.append({'date':r['date'],'location':r['from'],'material_id':r['material_id'],'quantity':r['quantity']})
    start=min([r['date'] for r in demand]+([asof] if asof else []));end=max(r['date'] for r in demand)
    return ledger(demand,initial,receipts,outgoing,start,end,{m['id']:m.get('safety',0) for m in s['materials']})

def in_period(r,q):return (not q.get('start') or r['date']>=q['start']) and (not q.get('end') or r['date']<=q['end'])

def dc_report(s,result,heads,q,u):
    mats={m['id']:m for m in s['materials']};whs={w['id']:w['name'] for w in s['warehouses']};groups={};trend=defaultdict(lambda:{'risk':0,'unknown':0})
    allowed={r['warehouse'] for r in s['stores'] if scope_store(u,r) and all(not q.get(k) or q[k]==r[k] for k in ['company','region']) and (not q.get('q') or q['q'].lower() in (r['id']+r['name']).lower())}
    for r in warehouse_ledger(s,result,heads,q.get('basis','firm')):
        wh=r['location'];mid=r['material_id']
        if wh not in allowed or q.get('warehouse') and wh!=q['warehouse'] or q.get('material') and mid!=q['material'] or not in_period(r,q):continue
        period=period_key(r['date'],q.get('grain','week'),s['project']['start']);key=(wh,mid,period)
        item=groups.setdefault(key,{'id':'|'.join(key),'warehouse':wh,'warehouse_name':whs.get(wh,wh),'material_id':mid,'material':mats[mid]['name'],'unit':mats[mid]['unit'],'period':period,'demand':0,'closing':None,'peak_shortage':0,'first_shortage':'','first_warning':'','status':'充足','unknown':False})
        item['demand']+=r['demand'];item['closing']=r['closing']
        if r['shortage'] is None:item['unknown']=True;trend[period]['unknown']+=1
        else:item['peak_shortage']=max(item['peak_shortage'],r['shortage'])
        if r['status']=='缺货':
            item['first_shortage']=item['first_shortage'] or r['date'];item['status']='缺货';trend[period]['risk']+=1
        elif r['status']=='低于安全库存':
            item['first_warning']=item['first_warning'] or r['date']
            if item['status']=='充足':item['status']='低于安全库存'
    for r in groups.values():
        if r['unknown'] and r['status']=='充足':r['status']='数据待补充'
        day=r['first_shortage'] or r['first_warning'];vendors=[v for v in s['suppliers'] if v['material_id']==r['material_id'] and v['warehouse'] in [r['warehouse'],'ALL'] and v['enabled'] and v.get('approved',True)]
        r['order_by']=(date.fromisoformat(day)-timedelta(days=min(int(v['lead_days']) for v in vendors))).isoformat() if day and vendors else ''
        r['action']='inventory';r['target']=r['warehouse']+'|'+r['material_id']
    rows=list(groups.values())
    return {'rows':rows,'summary':{'风险仓库':len({r['warehouse'] for r in rows if r['status'] in ['缺货','低于安全库存']}),'缺货物料':len({r['material_id'] for r in rows if r['status']=='缺货'}),'风险明细':sum(r['status']=='缺货' for r in rows),'待补充明细':sum(r['unknown'] for r in rows)},'trend':[{'period':k,**v} for k,v in sorted(trend.items())]}

def store_demands(s,result,warehouse=''):
    from .material_rounding import material_rows
    ids={r['id'] for r in s['stores'] if r['active'] and (not warehouse or r['warehouse']==warehouse)}
    yield from material_rows(s,result.get('daily_totals'),ids)

def distributed(s,result,heads,q):
    """Allocate each DC/date/material pool once, independent of store UI filters."""
    balances={(r['date'],r['location'],r['material_id']):r for r in warehouse_ledger(s,result,heads,q.get('basis','firm'))}
    stores={r['id']:r for r in s['stores']};rules={r['store_id']:r for r in planning_rows(s,'delivery_rules')};groups=defaultdict(list)
    def flush(groups):
      for key,items in groups.items():
        balance=balances.get(key,{});available=balance.get('available');assigned={}
        if available is not None:
            left=max(0,int(available))
            priorities=sorted({int(rules.get(r['store_id'],{}).get('priority',100)) for r in items})
            for priority in priorities:
                bucket=[(i,r) for i,r in enumerate(items) if int(rules.get(r['store_id'],{}).get('priority',100))==priority]
                demand=sum(r['quantity'] for i,r in bucket);target=min(left,demand)
                quantities=apportion(target,[r['quantity'] for i,r in bucket],[r['store_id']+'|'+r['date'] for i,r in bucket]);left-=target
                for (i,r),n in zip(bucket,quantities):assigned[i]=n
        for i,r in enumerate(items):
            yield {**r,'ship_date':key[0],'fulfilled':assigned.get(i),'status':'数据待补充' if available is None else '已满足' if assigned.get(i)==r['quantity'] else '供货风险'}
    # A DC has one independent supply pool. Keep its complete shipping horizon
    # together so priorities also hold when different delivery lead times overlap.
    warehouses=[q['warehouse']] if q.get('warehouse') else sorted({r['warehouse'] for r in s['stores'] if r['active']})
    for warehouse in warehouses:
        groups=defaultdict(list)
        for r in store_demands(s,result,warehouse):
            if q.get('material') and r['material_id']!=q['material']:continue
            ship=dispatch_day(s,stores[r['store_id']],r['date'])
            groups[(ship,r['warehouse'],r['material_id'])].append(r)
        yield from flush(groups)

def store_match(r,smap,q,u):
    store=smap[r['store_id']]
    return scope_store(u,store) and all(not q.get(k) or q[k]==store[k] for k in ['company','warehouse','region']) and (not q.get('q') or q['q'].lower() in (store['id']+store['name']).lower()) and (not q.get('material') or q['material']==r['material_id']) and in_period(r,q)

def fulfillment(s,result,heads,q,u):
    stores={r['id']:r for r in s['stores']};mats={r['id']:r for r in s['materials']};groups={};mode=q.get('mode','plan')
    if mode=='actual':
        receipts=defaultdict(list)
        for r in rows_for(heads,'store_receipts'):
            if r['status']=='已收货' and r['order_id']:receipts[r['order_id']].append(r)
        raw=[]
        for o in rows_for(heads,'orders'):
            # Future or unclosed demand is not counted as an actual service failure.
            if o['date']>q.get('asof',date.today().isoformat()):continue
            fulfilled=min(o['quantity'],sum(r['quantity'] for r in receipts[o['id']] if r['received_date']<=o['date'])) if o.get('complete') else None
            raw.append({**o,'fulfilled':fulfilled,'status':'数据待补充' if fulfilled is None else '已满足' if fulfilled==o['quantity'] else '未按期满足'})
    else:raw=distributed(s,result,heads,q)
    for r in raw:
        if r['store_id'] not in stores or not store_match(r,stores,q,u):continue
        period=period_key(r['date'],q.get('grain','week'),s['project']['start']);key=(r['store_id'],r['material_id'],period);store=stores[r['store_id']];mat=mats[r['material_id']]
        item=groups.setdefault(key,{'id':'|'.join(key),'store_id':r['store_id'],'store':store['name'],'warehouse':store['warehouse'],'company':store['company'],'region':store['region'],'material_id':mat['id'],'material':mat['name'],'unit':mat['unit'],'period':period,'demand':0,'fulfilled':0,'lines':0,'full_lines':0,'unknown':0})
        item['demand']+=r['quantity'];item['fulfilled']+=r['fulfilled'] or 0
        if r['quantity']>0:
            item['lines']+=1;item['full_lines']+=int(r['fulfilled'] is not None and r['fulfilled']>=r['quantity']);item['unknown']+=int(r['fulfilled'] is None)
    rows=list(groups.values());den=sum(r['lines']-r['unknown'] for r in rows);trend={}
    for r in rows:
        r['rate']=r['fulfilled']/r['demand'] if r['demand'] and not r['unknown'] else None;r['shortage']=max(0,r['demand']-r['fulfilled']) if not r['unknown'] else None;r['status']='数据待补充' if r['unknown'] else '已满足' if r['shortage']==0 else '未满足';r['action']='business-data' if mode=='actual' else 'inventory'
        t=trend.setdefault(r['period'],{'period':r['period'],'full':0,'lines':0});t['full']+=r['full_lines'];t['lines']+=r['lines']-r['unknown']
    return {'rows':rows,'summary':{'门店数':len({r['store_id'] for r in rows}),'完整满足率':sum(r['full_lines'] for r in rows)/den if den else None,'有效需求行':den,'数据待补充':sum(r['unknown'] for r in rows)},'trend':[{**t,'rate':t['full']/t['lines'] if t['lines'] else None} for t in trend.values()]}

def store_alerts(s,result,heads,q,u):
    if not q.get('warehouse'):
        rows=[];trend=defaultdict(int)
        for warehouse in sorted({r['warehouse'] for r in s['stores'] if r['active'] and scope_store(u,r)}):
            part=store_alerts(s,result,heads,{**q,'warehouse':warehouse},u);rows.extend(part['rows'])
            if len(rows)>500000:raise ValueError('明细超过 50 万行，请按仓库、物料或期间缩小范围')
            for r in part['trend']:trend[r['period']]+=r['risk']
        return {'rows':rows,'summary':{'预计缺货门店':len({r['store_id'] for r in rows if r['status']=='预计缺货'}),'供货风险门店':len({r['store_id'] for r in rows if r['status']=='供货风险'}),'库存待补充':sum(r['status']=='库存待补充' for r in rows)},'trend':[{'period':k,'risk':v} for k,v in sorted(trend.items())]}
    stores={r['id']:r for r in s['stores']};mats={r['id']:r for r in s['materials']}
    demands=[{**r,'location':r['store_id']} for r in store_demands(s,result,q.get('warehouse','')) if not q.get('material') or q['material']==r['material_id']]
    if not demands:return {'rows':[],'summary':{},'trend':[]}
    first=min(r['date'] for r in demands);last=max(r['date'] for r in demands);anchor=q.get('start') or first;initial={}
    for r in sorted(rows_for(heads,'store_inventory'),key=lambda r:r['date']):
        if r['date']>anchor:continue
        key=(r['store_id'],r['material_id'])
        if key not in initial or initial[key]['date']<r['date']:initial[key]={'date':r['date'],'lots':[]}
        initial[key]['lots'].append({'quantity':r['quantity'],'expiry':r['expiry'] or '9999-12-31'})
    incoming=[]
    for r in rows_for(heads,'store_receipts'):
        incoming.append({'location':r['store_id'],'material_id':r['material_id'],'quantity':r['quantity'],'date':r['received_date'] or r['expected_date']})
    start=min([first]+[r['date'] for r in initial.values()]);groups={};affected=defaultdict(set)
    for r in s['recipes']:
        if r['enabled']:
            for b in s['bom']:
                if b['recipe_id']==r['id']:affected[b['material_id']].add(r['product_id'])
    supply_risk=set()
    for r in distributed(s,result,heads,q):
        if r['status']=='供货风险':supply_risk.add((r['store_id'],r['material_id'],r['date']))
    for r in ledger(demands,initial,incoming,[],start,last):
        sid=r['location'];r['store_id']=sid
        if sid not in stores or not store_match(r,stores,q,u):continue
        if r['closing'] is not None and r['closing']>=0:continue
        mid=r['material_id'];period=period_key(r['date'],q.get('grain','week'),s['project']['start']);key=(sid,mid,period);unknown=r['closing'] is None;status=('供货风险' if (sid,mid,r['date']) in supply_risk else '库存待补充') if unknown else '预计缺货'
        item=groups.setdefault(key,{'id':'|'.join(key),'store_id':sid,'store':stores[sid]['name'],'warehouse':stores[sid]['warehouse'],'material_id':mid,'material':mats[mid]['name'],'unit':mats[mid]['unit'],'period':period,'first_shortage':r['date'],'peak_shortage':None if unknown else 0,'status':status,'products':','.join(sorted(affected[mid])),'action':'business-data' if unknown else 'inventory'})
        if status=='供货风险':item['status']=status
        if r['shortage'] is not None:item['peak_shortage']=max(item['peak_shortage'] or 0,r['shortage'])
    rows=list(groups.values());trend=defaultdict(int)
    for r in rows:
        if r['status']!='库存待补充':trend[r['period']]+=1
    return {'rows':rows,'summary':{'预计缺货门店':len({r['store_id'] for r in rows if r['status']=='预计缺货'}),'供货风险门店':len({r['store_id'] for r in rows if r['status']=='供货风险'}),'库存待补充':sum(r['status']=='库存待补充' for r in rows)},'trend':[{'period':k,'risk':v} for k,v in sorted(trend.items())]}

def accuracy(s,heads,q,u,system_forecasts=None):
    products={p['id']:p for p in s['products']};stores={r['id']:r for r in s['stores']};source=q.get('source','adopted');lag=int(q.get('lag',7))
    if source not in ['top_down','bottom_up','adopted'] or lag not in [1,7,28]:raise ValueError('预测来源或提前期无效')
    history=defaultdict(list)
    for r in rows_for(heads,'forecast_history'):
        if r['source']==source:history[(r['date'],r['store_id'],r['product_id'])].append(r)
    groups={};expected=matched=0
    for a in rows_for(heads,'sales'):
        if not a['complete'] or a['date']>q.get('asof',date.today().isoformat()) or not in_period(a,q):continue
        store=stores.get(a['store_id']);p=products.get(a['product_id'])
        if not store or not p or not scope_store(u,store) or any(q.get(k) and q[k]!=store[k] for k in ['warehouse','company','region']):continue
        if q.get('product') and q['product']!=p['id'] or q.get('product_type') and q['product_type']!=p.get('product_type','新品'):continue
        if q.get('q') and q['q'].lower() not in (store['id']+store['name']).lower():continue
        expected+=1;key=(a['date'],a['store_id'],a['product_id']);cutoff=(date.fromisoformat(a['date'])-timedelta(days=lag)).isoformat()
        candidates=[r for r in history[key] if r['issued_at']<=cutoff];forecast=max(candidates,key=lambda r:r['issued_at']) if candidates else None
        if not forecast and system_forecasts:forecast=system_forecasts(key,cutoff,source)
        if forecast is None:continue
        matched+=1;f=forecast['quantity'];actual=a['quantity'];period=period_key(a['date'],q.get('grain','week'),s['project']['start']);g=(period,p['id'],store['id'])
        r=groups.setdefault(g,{'id':'|'.join(g),'period':period,'product_id':p['id'],'product':p['name'],'product_type':p.get('product_type','新品'),'store_id':store['id'],'store':store['name'],'forecast':0,'actual':0,'absolute_error':0,'bias_quantity':0,'observations':0,'source':source})
        r['forecast']+=f;r['actual']+=actual;r['absolute_error']+=abs(f-actual);r['bias_quantity']+=f-actual;r['observations']+=1
    rows=list(groups.values());trend={}
    for r in rows:
        r['wape']=r['absolute_error']/r['actual'] if r['actual'] else None;r['bias']=r['bias_quantity']/r['actual'] if r['actual'] else None
        t=trend.setdefault(r['period'],{'period':r['period'],'forecast':0,'actual':0,'absolute_error':0})
        for k in ['forecast','actual','absolute_error']:t[k]+=r[k]
    total=sum(r['actual'] for r in rows)
    return {'rows':rows,'summary':{'WAPE':sum(r['absolute_error'] for r in rows)/total if total else None,'偏差率':sum(r['bias_quantity'] for r in rows)/total if total else None,'评价覆盖率':matched/expected if expected else None,'有效日明细':matched,'缺少历史预测':expected-matched},'trend':list(trend.values())}
