"""Time matrices over one published calculation snapshot; never mix revisions."""
from collections import defaultdict
from datetime import date, timedelta
from .engine import allocation, coefficients, daily_totals, period_key, aggregate_supply


def calendar(s, grain, available=()):
    periods = {}
    days = set(available)
    for week in s['weeks']:
        days.update((date.fromisoformat(week['date']) + timedelta(days=i)).isoformat() for i in range(7))
    names = {w['date']: w['name'] for w in s['weeks']}
    for day in sorted(days):
        key = period_key(day, grain, s['project']['start'])
        p = periods.setdefault(key, {'id': key, 'label': names.get(key, key) if grain == 'week' else key, 'start': day, 'end': day})
        p['end'] = day
    return list(periods.values())


def material_matrix(s, result, grain='week', group='material', warehouse='', material='', category='', company='', region='', store_id='', page=1, size=50):
    if group not in ['material', 'warehouse']: raise ValueError('查看维度无效')
    periods = calendar(s, grain)
    if not result or not result.get('ready'):
        return {'periods': periods, 'rows': [], 'total': 0, 'page': 1, 'size': size, 'totals': []}
    mats = {m['id']: m for m in s['materials']}
    whs = {w['id']: w['name'] for w in s['warehouses']}
    scoped = bool(store_id or company or region)
    if scoped and not store_id and result.get('material_sources') is not None:
        source=(r for r in result['material_sources'] if (not company or r['company']==company) and (not region or r['region']==region))
    elif scoped:
        ids = {r['id'] for r in s['stores'] if r['active'] and (not store_id or r['id'] == store_id) and (not company or r['company'] == company) and (not region or r['region'] == region) and (not warehouse or r['warehouse'] == warehouse)}
        from .material_rounding import material_rows
        source = material_rows(s,result['daily_totals'],ids)
    else:
        source = iter(result['warehouse_material'])
    available = {period_key(r['date'], grain, s['project']['start']) for r in result['daily_totals']}
    groups = {}
    for r in source:
        m = mats[r['material_id']]
        if warehouse and r['warehouse'] != warehouse or material and m['id'] != material or category and m['category'] != category: continue
        wh = r['warehouse'] if group == 'warehouse' else warehouse
        key = (wh, m['id'])
        row = groups.setdefault(key, {'id': '|'.join(key), 'material_id': m['id'], 'name': m['name'], 'category': m['category'], 'unit': m['unit'], 'warehouse': wh, 'warehouse_name': whs.get(wh, '全部仓库'), 'cells': {p: 0 for p in available}})
        period = period_key(r['date'], grain, s['project']['start'])
        row['cells'][period] = row['cells'].get(period, 0) + r['quantity']
    rows = [groups[key] for key in sorted(groups, key=lambda k: (k[1], k[0]))]
    totals = {}
    for r in rows:
        total = totals.setdefault(r['unit'], {'unit': r['unit'], 'cells': {}})
        for p, value in r['cells'].items(): total['cells'][p] = total['cells'].get(p, 0) + value
    size = min(max(size, 1), 200); page = min(max(page, 1), max(1, (len(rows) + size - 1) // size))
    return {'periods': periods, 'rows': rows[(page-1)*size:page*size], 'total': len(rows), 'page': page, 'size': size, 'totals': list(totals.values()), 'consumption_only': scoped}


FLOW_METRICS = [('opening', '期初可用库存', 'opening'), ('receipts', '确认到货', 'sum'), ('demand', '备货用量', 'sum'), ('expired', '到期损耗', 'sum'), ('transfer_in', '调入量', 'sum'), ('transfer_out', '调出量', 'sum'), ('safety', '安全库存', 'closing'), ('net_requirement', '采购前净缺口', 'net'), ('purchase', '采购到货用量', 'sum'), ('purchase_quantity', '采购到货数量', 'sum'), ('closing', '期末可用库存', 'closing'), ('shortage', '期末未满足需求', 'closing'), ('peak_shortage', '期间最大缺口', 'max')]


def inventory_matrix(s, result, grain='week', warehouse='', material=''):
    m = next((m for m in s['materials'] if m['id'] == material), None)
    if not m: raise ValueError('请选择物料')
    if warehouse not in {w['id'] for w in s['warehouses']}: raise ValueError('请选择仓库')
    source = [r for r in (result or {}).get('inventory_plan', []) if r['warehouse'] == warehouse and r['material_id'] == material]
    periods = calendar(s, grain, [r['date'] for r in source])
    grouped = aggregate_supply(source, 'inventory', grain, s['project']['start'])
    cells = {r['date']: r for r in grouped}
    output = []
    for key, label, rollup in FLOW_METRICS:
        values = {}
        for period, r in cells.items():
            if r.get('opening') is None:
                value = r.get('demand') if key == 'demand' else None
            elif key == 'purchase_quantity': value = r.get('purchase', 0) / m['factor']
            elif key == 'net_requirement': value = max(0, r.get('safety', 0) + r.get('demand', 0) + r.get('expired', 0) + r.get('transfer_out', 0) - r['opening'] - r.get('receipts', 0) - r.get('transfer_in', 0))
            elif key == 'peak_shortage': value = r.get('peak_shortage', r.get('shortage'))
            else: value = r.get(key)
            values[period] = value
        output.append({'id': key, 'name': label, 'unit': m['purchase_unit'] if key == 'purchase_quantity' else m['unit'], 'rollup': rollup, 'cells': values})
    return {'periods': periods, 'rows': output, 'statuses': {p:r['status'] for p,r in cells.items()}, 'factor': m['factor'], 'unit': m['unit'], 'purchase_unit': m['purchase_unit'], 'snapshot': s.get('inventory_snapshot'), 'has_data': bool(source)}
