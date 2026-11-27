from datetime import date,timedelta
from .engine import finite

REQUIRED={
    'products':['name','category','safety','launch_date','enabled','shares'],
    'recipes':['product_id','name','ratio','enabled'],
    'bom':['recipe_id','material_id','usage','unit','cr'],
    'materials':['name','category','unit','purchase_unit','factor','consumption','enabled','safety'],
    'warehouses':['name','enabled'],
    'suppliers':['name','material_id','warehouse','share','price','lead_days','moq','multiple','priority','approved','enabled'],
    'inventory':['warehouse','material_id','available'],
    'receipts':['warehouse','material_id','quantity','date'],
    'lanes':['from','to','days','cost','enabled'],
    'utensils':['warehouse','material_id','required','available'],
}
NUMERIC={'stores','days','adu','safety','ratio','usage','cr','factor','history','share','price','lead_days','moq','multiple','capacity','priority','available','quantity','cost','required'}

def check_record(entity,r,s):
    for k in REQUIRED.get(entity,[]):
        if r.get(k) is None or r.get(k)=='':raise ValueError(f'字段 {k} 不能为空')
    for k,v in r.items():
        if k in NUMERIC and v is not None and not finite(v):raise ValueError(f'{k} 必须是非负数')
        if k in ['enabled','approved','active'] and type(v) is not bool:raise ValueError('状态字段必须为是或否')
        if k in ['date','expiry','launch_date'] and v:
            try:date.fromisoformat(v)
            except (ValueError,TypeError):raise ValueError(f'{k} 日期格式应为 YYYY-MM-DD')
    for key,target in [('material_id','materials'),('recipe_id','recipes'),('product_id','products'),('warehouse','warehouses'),('from','warehouses'),('to','warehouses')]:
        if key in r and not (entity=='suppliers' and key=='warehouse' and r[key]=='ALL') and not (entity=='lanes' and key=='material_id' and r[key]=='ALL'):
            if r[key] not in {x['id'] for x in s[target]}:raise ValueError(f'{key} 引用不存在')
    for key in ['days','stores','lead_days','priority']:
        if r.get(key) is not None and int(r[key])!=r[key]:raise ValueError(f'{key} 必须为整数')
    if entity=='weeks' and r.get('days') is not None and r['days']>7:raise ValueError('每周营业天数不能超过 7 天')
    for key in ['ratio','share','cr']:
        if key in r and (r[key]>1 or (key=='cr' and r[key]<=0)):raise ValueError(f'{key} 超出允许范围')
    for key in ['factor','multiple']:
        if key in r and r[key]<=0:raise ValueError(f'{key} 必须大于零')
    if entity=='products' and r['safety']<1:raise ValueError('安全系数不能小于 1')
    if entity=='products':
        from .forecast_rules import selected_rule,check_parameter
        if r.get('product_type','新品') not in ['新品','常规品']:raise ValueError('产品分类必须是新品或常规品')
        if r.get('forecast_source','rule') not in ['rule','import']:raise ValueError('预测来源无效')
        if r.get('input_fallback','zero') not in ['zero','rule']:raise ValueError('未导入数据处理方式无效')
        rule=selected_rule(s,r)
        params=r.get('forecast_params',{})
        if not isinstance(params,dict) or set(params)-({'default'}|{w['id'] for w in s['weeks']}):raise ValueError('预测参数期间无效')
        definitions={v['key']:v for v in rule['parameters']}
        for period,values in params.items():
            if not isinstance(values,dict) or set(values)-set(definitions):raise ValueError('预测参数名称无效')
            for key,value in values.items():
                if value is not None:check_parameter(definitions[key],value)
    if entity=='lanes' and r['from']==r['to']:raise ValueError('调出与调入仓库不能相同')

def check_purchase(r,s):
    if r.get('deleted'):return
    if not finite(r.get('quantity')) or not finite(r.get('price')):raise ValueError('采购数量及单价必须为非负数')
    try:date.fromisoformat(r['date'])
    except (KeyError,TypeError,ValueError):raise ValueError('采购到货日期无效')
    vendors={v['id']:v for v in s['suppliers']};v=vendors.get(r.get('supplier_id'))
    if not v or v['material_id']!=r.get('material_id') or v['warehouse'] not in [r.get('warehouse'),'ALL'] or not v['enabled'] or not v['approved']:raise ValueError('供应商未准入或不在供货范围内')
    if r.get('warehouse') not in {w['id'] for w in s['warehouses']}:raise ValueError('收货仓库无效')
    if not s.get('inventory_snapshot'):raise ValueError('请先维护库存快照')
    release=(date.fromisoformat(r['date'])-timedelta(days=int(v['lead_days']))).isoformat()
    if release<s['inventory_snapshot']['date']:raise ValueError('到货日期不满足供应商提前期')
    qty=r['quantity'];multiple=v['multiple']
    if qty and (qty<v['moq'] or abs(qty/multiple-round(qty/multiple))>1e-7):raise ValueError('采购数量不满足最小采购量或包装倍数')
    if v.get('capacity') is not None and qty>v['capacity']:raise ValueError('采购数量超过当日可供量')

def check_references(s):
    for b in s['bom']:
        if b['recipe_id'] not in {r['id'] for r in s['recipes']}:raise ValueError('做法已被 BOM 引用，无法删除')
    start=date.fromisoformat(s['weeks'][0]['date'])
    if any(date.fromisoformat(w['date'])!=start+timedelta(days=i*7) for i,w in enumerate(s['weeks'])):raise ValueError('预测周必须连续且间隔七天')
