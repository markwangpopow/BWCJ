"""Round once at store/date/material after combining all BOM contributions."""
from collections import defaultdict
from fractions import Fraction
from math import lcm,ceil

POLICY='store_material_day_ceil_v1'

def exact_coefficients(s):
    from .engine import unit_factor
    recipes={r['id']:r for r in s['recipes'] if r['enabled']}
    mats={m['id']:m for m in s['materials'] if m['enabled']}
    result=defaultdict(lambda:defaultdict(Fraction))
    for b in s['bom']:
        r=recipes.get(b['recipe_id']);m=mats.get(b['material_id'])
        if not r or not m or m['consumption']=='循环使用':continue
        factor=unit_factor(b['unit'],m['unit'])
        if factor is None or b['cr']<=0:continue
        result[r['product_id']][m['id']]+=Fraction(str(r['ratio']))*Fraction(str(b['usage']))*Fraction(str(factor))/Fraction(str(b['cr']))
    return result

def material_rows(s,daily=None,store_ids=None,sources=None,source_detail=False):
    from .engine import allocation,coefficients,daily_totals
    if daily is None:daily=daily_totals(s)
    if s.get('material_rounding')!=POLICY:
        coeff=coefficients(s)
        for r in allocation(s,daily,store_ids=store_ids):
            if store_ids is not None and r['store_id'] not in store_ids:continue
            for mid,factor in coeff.get(r['product_id'],{}).items():
                yield {**r,'material_id':mid,'quantity':r['stock']*factor}
        return
    # Integer numerators avoid binary floating point turning 1.0000000000000002
    # into 2. Memory is bounded to one planning week; all stores keep global weights.
    exact=exact_coefficients(s);denominators=defaultdict(lambda:1)
    for mm in exact.values():
        for mid,factor in mm.items():denominators[mid]=lcm(denominators[mid],factor.denominator)
    scaled={pid:{mid:factor.numerator*(denominators[mid]//factor.denominator) for mid,factor in mm.items()} for pid,mm in exact.items()}
    stores={r['id']:r for r in s['stores']}
    weeks=defaultdict(list)
    for r in daily:weeks[r['week']].append(r)
    for week,days in weeks.items():
        values=defaultdict(int);parts=defaultdict(dict) if sources is not None or source_detail else None
        for r in allocation(s,days,store_ids=store_ids):
            if store_ids is not None and r['store_id'] not in store_ids:continue
            cups=r['stock'] if isinstance(r['stock'],int) else Fraction(str(r['stock']))
            for mid,numerator in scaled.get(r['product_id'],{}).items():
                values[(r['date'],r['store_id'],mid)]+=cups*numerator
                if parts is not None:
                    item=parts[(r['date'],r['store_id'],mid)].setdefault((r['product_id'],r.get('forecast_origin','top_down')),[0,0])
                    item[0]+=cups*numerator;item[1]+=cups
        for (day,sid,mid),numerator in sorted(values.items()):
            store=stores[sid];denominator=denominators[mid]
            quantity=-(-numerator//denominator)
            detail=[]
            if parts is not None:
                pp=parts[(day,sid,mid)];pids=list(pp)
                if len(pids)==1:attributed=[int(quantity)]
                elif not numerator:attributed=[0]*len(pids)
                else:
                    pairs=[divmod(quantity*pp[pid][0],numerator) for pid in pids]
                    attributed=[q for q,r in pairs]
                    for i in sorted(range(len(pids)),key=lambda i:(-pairs[i][1],pids[i]))[:int(quantity-sum(attributed))]:attributed[i]+=1
                for source_key,amount in zip(pids,attributed):
                    pid,origin=source_key
                    if source_detail:detail.append({'product_id':pid,'quantity':amount,'theoretical':float(pp[source_key][0]/denominator),'cups':pp[source_key][1],'forecast_origin':origin})
                    if sources is None:continue
                    key=(day,store['warehouse'],store['company'],store['region'],mid,pid,origin)
                    item=sources.get(key)
                    if item is None:
                        item={'date':day,'warehouse':store['warehouse'],'company':store['company'],'region':store['region'],'material_id':mid,'product_id':pid,'forecast_origin':origin,'quantity':0,'theoretical':0,'cups':0};sources[key]=item
                    item['quantity']+=amount;item['theoretical']+=float(pp[source_key][0]/denominator);item['cups']+=pp[source_key][1]
            yield {'date':day,'store_id':sid,'material_id':mid,'warehouse':store['warehouse'],'company':store['company'],'region':store['region'],'quantity':int(quantity),**({'sources':detail} if source_detail else {})}

def utensil_quantity(required,available,rounded):
    if rounded:return max(0,ceil(Fraction(str(required))-Fraction(str(available))))
    return max(0,float(required)-float(available))
