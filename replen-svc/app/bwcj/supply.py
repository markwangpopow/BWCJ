"""Time phased netting. All quantities are base units except purchase lines.

Inventory is an opening snapshot. Dated receipts are firm, recommended orders
are simulated receipts. Expiring lots are consumed FEFO. Unknown inventory is
never interpreted as zero. Transfers protect the donor's full planning horizon.
"""
from collections import defaultdict
from datetime import date, timedelta
import math

def supply_plan(s, demands):
    from .engine import round_pack
    empty={'inventory_plan':[], 'transfers':[], 'purchases':[]}
    if not demands:return empty
    mats={m['id']:m for m in s['materials']}
    vendors={v['id']:v for v in s['suppliers']}
    asof=s['inventory_snapshot']['date']
    first=min(r['date'] for r in demands);last=max(r['date'] for r in demands)
    # Include late receipts/orders so every recommended arrival has a ledger row.
    horizon=[last,asof]+[r['date'] for r in s['receipts']]+[e['date'] for e in s.get('purchase_edits',{}).values() if not e.get('deleted') and e.get('date')]
    horizon += [(date.fromisoformat(asof)+timedelta(days=int(v.get('lead_days',0)))).isoformat() for v in s['suppliers'] if v['enabled'] and v.get('approved',True)]
    from .dual_forecast import planning_rows
    horizon += [r['arrival'] for r in planning_rows(s,'confirmed_transfers')]
    last=max(horizon)
    start=min(first,asof)
    days=[(date.fromisoformat(start)+timedelta(days=i)).isoformat() for i in range((date.fromisoformat(last)-date.fromisoformat(start)).days+1)]
    demand=defaultdict(float);receipts=defaultdict(float);events=defaultdict(float);transfer_lots=defaultdict(list)
    initial=defaultdict(list);known=set()
    for r in demands:demand[(r['date'],r['warehouse'],r['material_id'])]+=r['quantity']
    for r in s['inventory']:
        key=(r['warehouse'],r['material_id']);known.add(key)
        initial[key].append({'quantity':float(r['available']),'expiry':r.get('expiry') or '9999-12-31'})
    for r in s['receipts']:
        if r['date']>=asof:receipts[(r['date'],r['warehouse'],r['material_id'])]+=r['quantity']
    keys=sorted(known|{(r['warehouse'],r['material_id']) for r in demands})
    ledger={}

    def simulate(key):
        lots=[];backlog=0.;rows={}
        for day in days:
            if day<asof:
                rows[day]={'status':'早于库存快照','demand':demand[(day,*key)]};continue
            if day==asof:lots=[dict(r) for r in initial[key]]
            opening=sum(r['quantity'] for r in lots)-backlog
            expired=sum(r['quantity'] for r in lots if r['expiry']<day)
            lots=[r for r in lots if r['expiry']>=day]
            incoming=receipts[(day,*key)]+max(0,events[(day,*key)])
            if incoming:
                paid=min(backlog,incoming);backlog-=paid;incoming-=paid
                if incoming:lots.append({'quantity':incoming,'expiry':'9999-12-31'})
            for incoming_lot in transfer_lots[(day,*key)]:
                quantity=incoming_lot['quantity'];paid=min(backlog,quantity);backlog-=paid
                if quantity>paid:lots.append({'quantity':quantity-paid,'expiry':incoming_lot['expiry']})
            consume=demand[(day,*key)]-min(0,events[(day,*key)])
            lots.sort(key=lambda r:r['expiry'])
            for lot in lots:
                q=min(consume,lot['quantity']);lot['quantity']-=q;consume-=q
            backlog+=consume
            rows[day]={'opening':opening,'expired':expired,'closing':sum(r['quantity'] for r in lots)-backlog,'demand':demand[(day,*key)],'lots':[dict(r) for r in lots if r['quantity']>1e-8]}
        ledger[key]=rows
    for key in known:simulate(key)

    def balance(key,day):
        r=ledger[key].get(day)
        if r is not None:return r.get('closing',0)
        return ledger[key][days[-1]].get('closing',0)+sum(q for (d,w,m),q in events.items() if (w,m)==key and days[-1]<d<=day)
    def add_event(key,day,quantity):
        events[(day,*key)]+=quantity;simulate(key)

    purchases=[];transfers=[];purchased=defaultdict(float);tin=defaultdict(float);tout=defaultdict(float)
    capacities=defaultdict(float);lane_usage=defaultdict(float)
    edited=s.get('purchase_edits',{})

    # Confirmed transfers are version-pinned facts; reserve them before recommendations.
    from .dual_forecast import planning_rows
    for tr in planning_rows(s,'confirmed_transfers'):
        mid=tr['material_id'];source=(tr['from'],mid);dest=(tr['warehouse'],mid)
        ship=tr['date'];arrival=tr['arrival'];quantity=tr['quantity']
        if arrival<asof:continue
        if source not in known or dest not in known:raise ValueError('确认调拨的调入、调出仓都需要库存快照')
        if ship<asof:raise ValueError('跨库存快照的在途调拨请维护为确认到货，避免重复扣减')
        transfers.append({**tr,'status':'已确认'});tout[(ship,*source)]+=quantity;tin[(arrival,*dest)]+=quantity
        add_event(source,ship,-quantity)
        transfer_lots[(arrival,*dest)].append({'quantity':quantity,'expiry':tr.get('expiry') or '9999-12-31'})
        simulate(dest)

    def make_line(pid,v,wh,mid,arrival,quantity,price,recommended,status='待确认',manual=False):
        material=mats[mid]
        release=(date.fromisoformat(arrival)-timedelta(days=int(v['lead_days']))).isoformat()
        return {'id':pid,'date':arrival,'order_date':release,'warehouse':wh,'material_id':mid,'supplier_id':v['id'],'supplier_name':v['name'],'recommended':recommended,'quantity':quantity,'unit':material['purchase_unit'],'factor':material['factor'],'price':price,'amount':quantity*price,'status':status,'manual':manual,'excess':0.}

    # User changes are fixed decisions and participate in inventory netting first.
    for pid,edit in sorted(edited.items()):
        if edit.get('deleted'):continue
        v=vendors.get(edit.get('supplier_id'));mid=edit.get('material_id');wh=edit.get('warehouse')
        if not v or mid not in mats:raise ValueError('采购计划引用的供应商或物料不存在')
        arrival=edit['date'];qty=float(edit['quantity']);price=float(edit.get('price',v['price']))
        key=(wh,mid)
        if key not in known:raise ValueError('采购计划收货仓库缺少该物料库存快照')
        if v['material_id']!=mid or v['warehouse'] not in [wh,'ALL'] or not v['enabled'] or not v['approved']:raise ValueError('采购计划不符合供应商供货范围')
        if arrival<asof or (date.fromisoformat(arrival)-timedelta(days=int(v['lead_days']))).isoformat()<asof:raise ValueError('采购到货日不满足库存日期及供应商提前期')
        multiple=v.get('multiple') or 1
        if qty and (qty<v.get('moq',0) or abs(qty/multiple-round(qty/multiple))>1e-7):raise ValueError('采购数量不满足最小采购量或包装倍数')
        cap=v.get('capacity')
        if cap is not None and capacities[(arrival,v['id'])]+qty>cap+1e-7:raise ValueError('采购数量超过供应商当日可供量')
        capacities[(arrival,v['id'])]+=qty
        line=make_line(pid,v,wh,mid,arrival,qty,price,edit.get('recommended',0),edit.get('status','待确认'),edit.get('manual',False))
        purchases.append(line);purchased[(arrival,*key)]+=qty*mats[mid]['factor'];add_event(key,arrival,qty*mats[mid]['factor'])

    # A positive lead time generates an earlier shipment, never same-day arrival.
    for arrival in days:
        if arrival<asof:continue
        for key in keys:
            if key not in known:continue
            wh,mid=key;safety=mats[mid].get('safety',0)
            gap=max(0,safety-balance(key,arrival))
            if gap<=1e-7:continue
            lanes=sorted((l for l in s['lanes'] if l['enabled'] and l['to']==wh and l.get('material_id','ALL') in ['ALL',mid]),key=lambda l:(l['cost'],l['days'],l['id']))
            for lane in lanes:
                ship=(date.fromisoformat(arrival)-timedelta(days=int(lane['days']))).isoformat();source=(lane['from'],mid)
                if ship<asof or source not in known or source==key:continue
                excess=min((balance(source,d)-safety for d in days if d>=ship),default=0)
                # Material must remain usable through delivery.
                unexpired=sum(l['quantity'] for l in ledger[source][ship].get('lots',[]) if l['expiry']>=arrival)
                donor_lots=ledger[source][ship].get('lots',[])
                # Conservative FEFO route eligibility: do not ship a mixed pool
                # containing lots that expire before delivery.
                if any(l['expiry']<arrival for l in donor_lots):continue
                cap=lane.get('capacity');left=float('inf') if cap is None else max(0,cap-lane_usage[(ship,lane['id'],mid)])
                quantity=min(gap,max(0,excess),unexpired,left)
                if quantity<=1e-7:continue
                line={'id':f'TR-{ship}-{lane["id"]}-{mid}','date':ship,'arrival':arrival,'from':source[0],'warehouse':wh,'material_id':mid,'quantity':quantity,'status':'待确认'}
                transfers.append(line);lane_usage[(ship,lane['id'],mid)]+=quantity
                tout[(ship,*source)]+=quantity;tin[(arrival,*key)]+=quantity
                add_event(source,ship,-quantity)
                transfer_lots[(arrival,*key)].append({'quantity':quantity,'expiry':min(l['expiry'] for l in donor_lots)})
                simulate(key)
                gap-=quantity
                if gap<=1e-7:break

    # Supplier capacity applies across all receiving warehouses on the same day.
    for day in days:
        if day<asof:continue
        for key in keys:
            if key not in known:continue
            wh,mid=key;material=mats[mid];safety=material.get('safety',0)
            gap=max(0,safety-balance(key,day))
            if gap<=1e-7:continue
            candidates=sorted((v for v in s['suppliers'] if v['material_id']==mid and v['warehouse'] in [wh,'ALL'] and v['enabled'] and v.get('approved',True)),key=lambda v:(v.get('priority',1),v.get('price',0),v['id']))
            total_share=sum(v.get('share',0) for v in candidates)
            for idx,v in enumerate(candidates):
                earliest=(date.fromisoformat(asof)+timedelta(days=int(v.get('lead_days',0)))).isoformat()
                arrival=max(day,earliest)
                remaining=max(0,safety-balance(key,arrival))
                if remaining<=1e-7:continue
                pid=f'PO-{arrival}-{wh}-{mid}-{v["id"]}'
                if pid in edited:continue
                target=min(remaining,gap*v.get('share',0)/total_share) if total_share and idx<len(candidates)-1 else remaining
                quantity=round_pack(target/material['factor'],v.get('moq',0),v.get('multiple',1))
                cap=v.get('capacity');left=float('inf') if cap is None else max(0,cap-capacities[(arrival,v['id'])])
                multiple=v.get('multiple') or 1
                if quantity>left:quantity=math.floor(left/multiple)*multiple
                if quantity<v.get('moq',0) or quantity<=1e-7:continue
                existing=next((p for p in purchases if p['id']==pid),None)
                if existing:
                    existing['quantity']+=quantity;existing['recommended']+=quantity;existing['amount']=existing['quantity']*existing['price'];existing['excess']+=max(0,quantity*material['factor']-target)
                else:
                    line=make_line(pid,v,wh,mid,arrival,quantity,v.get('price',0),quantity)
                    line['excess']=max(0,quantity*material['factor']-target)
                    if arrival>day:line['status']='交期不足'
                    purchases.append(line)
                capacities[(arrival,v['id'])]+=quantity;purchased[(arrival,*key)]+=quantity*material['factor'];add_event(key,arrival,quantity*material['factor'])

    plan=[]
    for day in days:
        if day<first:continue
        for key in keys:
            wh,mid=key
            row={'date':day,'warehouse':wh,'material_id':mid,'demand':demand[(day,*key)]}
            if key not in known:
                row.update(status='库存缺失',shortage=None)
            elif day<asof:
                row.update(status='早于库存快照',shortage=None)
            else:
                metrics=ledger[key][day];safety=mats[mid].get('safety',0)
                row.update({k:v for k,v in metrics.items() if k!='lots'})
                row.update(receipts=receipts[(day,*key)],transfer_in=tin[(day,*key)],transfer_out=tout[(day,*key)],purchase=purchased[(day,*key)],safety=safety,shortage=max(0,-metrics['closing']),replenishment_gap=max(0,safety-metrics['closing']),status='已平衡' if metrics['closing']>=safety-1e-7 else '待分配')
            plan.append(row)
    return {'inventory_plan':plan,'transfers':transfers,'purchases':purchases}
