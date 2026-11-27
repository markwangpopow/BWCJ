"""Operational facts live in Jedox, with independent audited import revisions."""
import copy,json,secrets
from datetime import date,datetime
from fastapi import APIRouter,Depends,UploadFile,File,HTTPException
from . import api
from .store import now,Conflict
from .integer_cups import ceil_cups
from .collection_api import styled_workbook,read_workbook,create_batch,load_batch,scope_store
from .dual_forecast import read_part
from .store_excel_api import file_response

SCHEMAS={
 'sales':{'title':'实际销售','fields':[('date','销售日期','date'),('store_id','门店编码','stores'),('product_id','产品编码','products'),('quantity','销售杯数','qty'),('complete','数据完整','bool')],'key':['date','store_id','product_id']},
 'store_inventory':{'title':'门店库存','fields':[('date','快照日期','date'),('store_id','门店编码','stores'),('material_id','物料编码','materials'),('batch','批次','text'),('quantity','可用数量','qty'),('expiry','到期日期','optional_date')],'key':['date','store_id','material_id','batch']},
 'orders':{'title':'门店需求','fields':[('id','需求行编号','text'),('store_id','门店编码','stores'),('material_id','物料编码','materials'),('date','要求到货日期','date'),('quantity','需求数量','qty'),('complete','收货记录已核对','bool')],'key':['id']},
 'store_receipts':{'title':'门店到货','fields':[('id','到货行编号','text'),('order_id','关联需求行','optional_text'),('store_id','门店编码','stores'),('material_id','物料编码','materials'),('expected_date','预计到货日期','date'),('received_date','实际收货日期','optional_date'),('quantity','到货数量','qty'),('status','状态','receipt_status')],'key':['id']},
 'delivery_rules':{'title':'仓店配送规则','fields':[('store_id','门店编码','stores'),('warehouse','供货仓编码','warehouses'),('lead_days','到店天数','int'),('weekdays','发货星期','weekdays'),('priority','分配优先级','int')],'key':['store_id']},
 'assortment':{'title':'门店经营范围','fields':[('store_id','门店编码','stores'),('product_id','产品编码','products'),('start','生效日期','date'),('end','结束日期','date'),('active','启用','bool')],'key':['store_id','product_id','start']},
 'confirmed_transfers':{'title':'确认仓间调拨','fields':[('id','调拨行编号','text'),('from','调出仓','warehouses'),('warehouse','调入仓','warehouses'),('material_id','物料编码','materials'),('date','发货日期','date'),('arrival','到货日期','date'),('quantity','调拨数量','qty')],'key':['id']},
 'forecast_history':{'title':'历史预测快照','fields':[('issued_at','预测发布日期','date'),('date','预测目标日期','date'),('store_id','门店编码','stores'),('product_id','产品编码','products'),('source','预测来源','source'),('quantity','销售预测杯数','qty')],'key':['issued_at','date','store_id','product_id','source']},
}
router=APIRouter(prefix='/api/v1/bwcj')

def schema(kind):
    if kind not in SCHEMAS:raise ValueError('业务数据类型无效')
    return SCHEMAS[kind]

def data_snapshot(st):
    with st.db() as c:heads=[dict(r) for r in c.execute('SELECT * FROM business_heads')]
    return {r['kind']:r for r in heads}

def rows_for(heads,kind):
    return read_part(heads[kind]['document'])['rows'] if kind in heads else []

def write_access(u,kind):
    allowed={'admin','core','planner'}
    if kind in ['store_inventory','store_receipts','confirmed_transfers']:allowed.add('warehouse')
    if u['role'] not in allowed:raise HTTPException(403,'没有此业务数据的维护权限')

def normalize(kind,row,s,u):
    out={};spec=schema(kind)
    for key,label,typ in spec['fields']:
        v=row.get(key)
        if isinstance(v,str) and v.startswith('='):raise ValueError(label+'不允许 Excel 公式')
        if typ.startswith('optional_') and (v is None or v==''):out[key]='';continue
        if typ in ['date','optional_date']:
            if isinstance(v,datetime):v=v.date().isoformat()
            elif isinstance(v,date):v=v.isoformat()
            date.fromisoformat(str(v));out[key]=str(v)
        elif typ in ['qty','int']:
            if v is None or v=='':raise ValueError(label+'必填')
            out[key]=ceil_cups(v)
            if out[key]>10**12:raise ValueError(label+'超过允许范围')
            if typ=='int' and float(v)!=out[key]:raise ValueError(label+'必须为非负整数')
            if key=='lead_days' and out[key]>365:raise ValueError('到店天数不得超过 365')
        elif typ=='bool':
            if v in [True,1,'1','是','true']:out[key]=True
            elif v in [False,0,'0','否','false']:out[key]=False
            else:raise ValueError(label+'只能为是或否')
        else:
            v=str(v or '').strip()
            if not v:raise ValueError(label+'必填')
            if len(v)>150 or any(x in v for x in ['\n','\r','|']):raise ValueError(label+'格式无效')
            if typ in ['stores','products','materials','warehouses'] and v not in {r['id'] for r in s[typ]}:raise ValueError(label+'不存在')
            if typ=='source' and v not in ['top_down','bottom_up','adopted']:raise ValueError('预测来源只能为 top_down、bottom_up、adopted')
            if typ=='receipt_status' and v not in ['已确认','已收货']:raise ValueError('到货状态只能为已确认或已收货')
            if typ=='weekdays':
                try:days={int(n) for n in v.replace('，',',').split(',')}
                except ValueError:raise ValueError('发货星期请填写 1 至 7，以逗号分隔')
                if not days or not days<=set(range(1,8)):raise ValueError('发货星期超出 1 至 7')
                v=','.join(map(str,sorted(days)))
            out[key]=v
    if 'store_id' in out:
        store=next(r for r in s['stores'] if r['id']==out['store_id'])
        if not scope_store(u,store):raise HTTPException(403,'门店超出授权范围')
        if kind=='delivery_rules' and out['warehouse']!=store['warehouse']:raise ValueError('配送规则必须匹配门店当前供货仓')
    if kind=='assortment' and out['start']>out['end']:raise ValueError('经营范围日期无效')
    if kind=='confirmed_transfers' and (out['from']==out['warehouse'] or out['arrival']<out['date']):raise ValueError('调拨仓库或时间无效')
    if kind=='store_inventory' and out['expiry'] and out['expiry']<out['date']:raise ValueError('库存批次在快照日期已过期')
    if kind=='forecast_history' and out['issued_at']>out['date']:raise ValueError('预测发布日期不能晚于预测目标日期')
    if kind=='store_receipts' and ((out['status']=='已收货')!=bool(out['received_date'])):raise ValueError('已收货必须填写实际日期；未收货不能填写实际日期')
    out['id']='|'.join(str(out[k]) for k in spec['key'])
    return out

def validate_all(kind,rows,heads):
    if kind=='assortment':
        groups={}
        for r in sorted(rows,key=lambda r:r['start']):
            key=(r['store_id'],r['product_id'])
            if key in groups and r['start']<=groups[key]:raise ValueError('同一门店产品的经营范围日期重叠')
            groups[key]=r['end']
    if kind in ['orders','store_receipts']:
        orders={r['id']:r for r in (rows if kind=='orders' else rows_for(heads,'orders'))}
        receipts=rows if kind=='store_receipts' else rows_for(heads,'store_receipts')
        for r in receipts:
            if not r['order_id']:continue
            o=orders.get(r['order_id'])
            if not o or o['store_id']!=r['store_id'] or o['material_id']!=r['material_id']:raise ValueError('到货关联需求行不存在或门店、物料不匹配')

@router.get('/business-schema')
def schemas(u=Depends(api.actor)):return SCHEMAS

@router.get('/business-data/{kind}')
def query(kind:str,q:str='',page:int=1,size:int=50,u=Depends(api.actor)):
    schema(kind);st=api.get_store();heads=data_snapshot(st);rows=rows_for(heads,kind);v=st.list_versions()[0];s=st.state(v['id']);stores={r['id']:r for r in s['stores']}
    rows=[r for r in rows if (not r.get('store_id') or scope_store(u,stores[r['store_id']])) and (not q or q.lower() in json.dumps(r,ensure_ascii=False).lower())]
    size=min(100,max(1,size));page=max(1,page)
    return {'rows':rows[(page-1)*size:page*size],'total':len(rows),'revision':heads.get(kind,{}).get('revision',0),'updated':heads.get(kind,{}).get('updated'),'head':heads.get(kind,{}).get('document')}

def commit(st,kind,body,u):
    write_access(u,kind);schema(kind)
    with st.lock:
        with st.db() as c:prior=c.execute('SELECT * FROM commands WHERE request_id=?',(body['request_id'],)).fetchone()
        if prior:
            if prior['actor']!=u['username'] or prior['action']!='business_'+kind:raise Conflict('请求编号已被使用')
            return {'replayed':True,'command_id':prior['id']}
        heads=data_snapshot(st);rev=heads.get(kind,{}).get('revision',0)
        if body['revision']!=rev:raise Conflict('业务数据已变化，请刷新后重试')
        s=st.state(body['version']);current={r['id']:r for r in rows_for(heads,kind)};seen=set();audit=[]
        for raw in body.get('rows',[]):
            r=normalize(kind,raw,s,u)
            if r['id'] in seen:raise ValueError('存在重复业务坐标')
            seen.add(r['id']);old=current.get(r['id']);current[r['id']]=r
            if old!=r:audit.append({'entity':kind,'id':r['id'],'before':old,'after':r})
        for rid in body.get('delete',[]):
            old=current.get(rid)
            if not old:raise ValueError('待删除记录不存在')
            if old.get('store_id') and not scope_store(u,next(r for r in s['stores'] if r['id']==old['store_id'])):raise HTTPException(403,'门店超出授权范围')
            audit.append({'entity':kind,'id':rid,'before':old,'after':None});current.pop(rid)
        validate_all(kind,list(current.values()),heads)
        if not audit:return {'unchanged':True,'revision':rev}
        cid=secrets.token_hex(16);ref='business/'+kind+'/'+cid;before=heads.get(kind,{}).get('document')
        st.write_document(ref,{'rows':list(current.values()),'revision':rev+1,'created':now(),'actor':u['username']})
        if not st.checkpoints:api.olap.save()
        with st.db() as c:
            c.execute('INSERT INTO business_heads(kind,revision,document,updated) VALUES(?,?,?,?) ON CONFLICT(kind) DO UPDATE SET revision=excluded.revision,document=excluded.document,updated=excluded.updated',(kind,rev+1,ref,now()))
            c.execute('INSERT INTO business_history(id,kind,revision,before_document,after_document,actor,created) VALUES(?,?,?,?,?,?,?)',(cid,kind,rev+1,before,ref,u['username'],now()))
            c.execute('INSERT INTO commands(id,request_id,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?)',(cid,body['request_id'],u['username'],'business_'+kind,api.optional_reason(body),json.dumps(audit,ensure_ascii=False),'committed',now()))
        if st.checkpoints:st.checkpoints.schedule()
        return {'revision':rev+1,'command_id':cid,'count':len(audit)}

@router.post('/business-data/{kind}')
def save(kind:str,body:dict,u=Depends(api.writer)):return commit(api.get_store(),kind,body,u)

@router.post('/business-data/{kind}/excel')
def export(kind:str,body:dict,u=Depends(api.actor)):
    spec=schema(kind);st=api.get_store();heads=data_snapshot(st);s=st.state(body['version']);stores={r['id']:r for r in s['stores']}
    rows=[] if body.get('template') else [r for r in rows_for(heads,kind) if (not r.get('store_id') or scope_store(u,stores[r['store_id']])) and (not body.get('q') or body['q'].lower() in json.dumps(r,ensure_ascii=False).lower())]
    values=[['是' if r[k] is True else '否' if r[k] is False else r.get(k,'') for k,_,_ in spec['fields']] for r in rows]
    return file_response(styled_workbook([label for _,label,_ in spec['fields']],values,{'kind':kind,'revision':heads.get(kind,{}).get('revision',0)}),spec['title']+'.xlsx')

@router.post('/business-data/{kind}/preview')
async def preview(kind:str,version:str,file:UploadFile=File(...),u=Depends(api.writer)):
    write_access(u,kind);spec=schema(kind);st=api.get_store();s=st.state(version);heads=data_snapshot(st);rev=heads.get(kind,{}).get('revision',0);content=await file.read(15*1024*1024+1);await file.close();wb=read_workbook(content);rows=[];errors=[];seen=set()
    try:
        if '文件信息' in wb:
            meta={k:json.loads(v) for k,v in wb['文件信息'].values}
            if meta.get('kind')!=kind or meta.get('revision')!=rev:raise Conflict('导入文件类型或修订号不匹配')
        it=iter(wb['数据'].values);headers=list(next(it,[]))
        if headers!=[l for _,l,_ in spec['fields']]:raise ValueError('列名不匹配，请使用模板')
        for no,values in enumerate(it,2):
            if no>100001:raise ValueError('单文件最多 100000 行')
            if not any(v is not None for v in values):continue
            try:
                r=normalize(kind,dict(zip([k for k,_,_ in spec['fields']],values)),s,u)
                if r['id'] in seen:raise ValueError('业务坐标重复')
                seen.add(r['id']);rows.append(r)
            except (ValueError,HTTPException) as exc:errors.append({'row':no,'message':str(getattr(exc,'detail',exc))})
        current={r['id']:r for r in rows_for(heads,kind)};current.update({r['id']:r for r in rows})
        try:validate_all(kind,list(current.values()),heads)
        except ValueError as exc:errors.append({'row':0,'message':str(exc)})
    finally:wb.close()
    return create_batch(st,'business_'+kind,version,rev,u,rows,{'valid':not errors,'count':len(rows),'errors':errors[:200]})

@router.post('/business-data/{kind}/import/{iid}')
def import_commit(kind:str,iid:str,body:dict,u=Depends(api.writer)):
    st=api.get_store();b=load_batch(st,iid,u,'business_'+kind)
    if not json.loads(b['summary'])['valid']:raise ValueError('预览未通过校验')
    return commit(st,kind,{**body,'version':b['version'],'revision':b['revision'],'rows':json.loads(b['payload'])},u)

@router.get('/business-data/{kind}/history')
def history(kind:str,u=Depends(api.actor)):
    schema(kind);st=api.get_store()
    with st.db() as c:return [dict(r) for r in c.execute('SELECT * FROM business_history WHERE kind=? ORDER BY created DESC LIMIT 100',(kind,))]

@router.post('/business-data/{kind}/undo/{cid}')
def undo(kind:str,cid:str,body:dict,u=Depends(api.writer)):
    write_access(u,kind);st=api.get_store()
    if u['role'] not in ['admin','core']:raise HTTPException(403,'仅核心业务用户或管理员可撤回业务数据批次')
    with st.lock:
        heads=data_snapshot(st)
        with st.db() as c:r=c.execute('SELECT * FROM business_history WHERE id=? AND kind=?',(cid,kind)).fetchone()
        if not r or r['after_document']!=heads.get(kind,{}).get('document'):raise Conflict('只能撤回当前最新业务批次')
        restored=read_part(r['before_document'])['rows'] if r['before_document'] else []
        # Restore through the same validated atomic write path, keeping all audit history.
        old=rows_for(heads,kind);ids={x['id'] for x in restored}
        return commit(st,kind,{**body,'revision':heads[kind]['revision'],'rows':restored,'delete':[x['id'] for x in old if x['id'] not in ids]},u)
