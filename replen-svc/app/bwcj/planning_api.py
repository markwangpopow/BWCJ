"""Rules and forecast inputs persist through the existing versioned commit path."""
import asyncio,copy,json,secrets
from fastapi import APIRouter,Depends,HTTPException,UploadFile,File
from . import api
from .store import Conflict,now
from .forecast_rules import catalog,check_definition,run_rule
from .store_excel_api import file_response,public_batch,load_batch

router=APIRouter(prefix='/api/v1/bwcj')

def rule_editor(u):
    if u['role'] not in ['admin','core']:raise HTTPException(403,'仅核心业务用户或管理员可维护预测公式')

@router.get('/versions/{vid}/forecast-rules')
def rules(vid:str,u=Depends(api.actor)):
    return catalog(api.get_store().state(vid))

@router.post('/versions/{vid}/forecast-rules/trial')
def trial(vid:str,body:dict,u=Depends(api.actor)):
    rule_editor(u);rule=check_definition(body['rule']);s=api.get_store().state(vid)
    p=copy.deepcopy(next((p for p in s['products'] if p['id']==body.get('product')),None))
    if not p:raise ValueError('请选择产品')
    if 'parameters' in body:p['forecast_params']=body['parameters']
    result=[]
    for wi,w in enumerate(s['weeks']):
        if body.get('week') and body['week']!=w['id']:continue
        item={'week':w['id'],'name':w['name']}
        try:
            sales,stock=run_rule(s,p,w,wi,int(w.get('days') or 0),rule)
            item.update(sales=sales,stock=stock)
            try:old_sales,old_stock=run_rule(s,p,w,wi,int(w.get('days') or 0));item.update(old_sales=old_sales,old_stock=old_stock,difference=stock-old_stock)
            except ValueError:pass
        except ValueError as exc:item['error']=str(exc)
        result.append(item)
    return {'rows':result}

@router.post('/versions/{vid}/forecast-rules')
def save_rule(vid:str,body:dict,u=Depends(api.writer)):
    rule_editor(u);st=api.get_store()
    with st.lock:
        s=st.state(vid);rules=s.setdefault('forecast_rules',[]);action=body.get('action','draft')
        if action not in ['draft','publish','disable']:raise ValueError('规则操作无效')
        original=next((r for r in rules if r['id']==body.get('id')),None)
        if action in ['publish','disable']:
            if not original:raise ValueError('规则不存在')
            if action=='publish' and original['status']!='draft':raise ValueError('只能发布草稿')
            if action=='disable' and any(p.get('forecast_rule')==original['id'] and p['enabled'] for p in s['products']):raise ValueError('仍有启用产品绑定此规则，请先调整产品预测规则')
            before=copy.deepcopy(original);check_definition(original);original['status']='published' if action=='publish' else 'disabled';original['published_by']=u['username'];original['published_at']=now();after=copy.deepcopy(original)
        else:
            definition={k:copy.deepcopy(body['rule'].get(k)) for k in ['name','sales','stock','parameters']};check_definition(definition)
            if original and original['status']=='draft':
                before=copy.deepcopy(original);original.update(definition);after=copy.deepcopy(original)
            else:
                family=original['family'] if original else body.get('family') or secrets.token_hex(6)
                rev=max([r['revision'] for r in catalog(s) if r['family']==family] or [0])+1
                after={**definition,'id':family+'@'+str(rev),'family':family,'revision':rev,'status':'draft','created_by':u['username'],'created_at':now()};rules.append(after);before=None
        audit=[{'entity':'forecast_rules','id':after['id'],'before':before,'after':after}]
        return st.replace_state(vid,s,u['username'],'rule_'+action,api.optional_reason(body),body['request_id'],body['revision'],audit)

@router.get('/versions/{vid}/forecast-inputs')
def inputs(vid:str,product:str='',store:str='',start:str='',end:str='',page:int=1,size:int=50,u=Depends(api.actor)):
    s=api.get_store().state(vid);rows=[]
    names={p['id']:p['name'] for p in s['products']};stores={r['id']:r['name'] for r in s['stores']}
    for key,v in sorted(s.get('forecast_inputs',{}).items()):
        day,pid,sid=key.split('|')
        if product and pid!=product or store and store not in sid+stores.get(sid,'') or start and day<start or end and day>end:continue
        rows.append({'id':key,'date':day,'product_id':pid,'product':names.get(pid,pid),'store_id':sid,'store':stores.get(sid,sid),**v})
    size=min(100,max(1,size));page=max(1,page)
    return {'rows':rows[(page-1)*size:page*size],'total':len(rows)}

@router.get('/versions/{vid}/forecast-inputs/excel')
def inputs_excel(vid:str,template:bool=False,product:str='',store:str='',start:str='',end:str='',u=Depends(api.actor)):
    from .forecast_inputs import workbook
    st=api.get_store();v=st.version(vid);s=st.read_document(v['document'])
    return file_response(workbook(s,v,template,product,store,start,end),'预测明细'+('模板' if template else '')+'.xlsx')

@router.post('/versions/{vid}/forecast-inputs/preview')
async def preview_inputs(vid:str,fallback:str='zero',file:UploadFile=File(...),u=Depends(api.writer)):
    from .forecast_inputs import preview,MAX_BYTES
    api.authorize(u,['forecast_inputs']);st=api.get_store()
    try:content=await file.read(MAX_BYTES+1)
    finally:await file.close()
    def work():
        v=st.version(vid)
        if v['status']=='frozen':raise Conflict('此版本已冻结')
        summary=preview(st.read_document(v['document']),v,content,file.filename or '',fallback)
        changes=summary.pop('changes');iid=secrets.token_hex(16);stamp=now()
        with st.db() as c:c.execute('INSERT INTO store_imports(id,version,revision,actor,filename,status,payload,summary,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',(iid,vid,v['revision'],u['username'],(file.filename or '')[:200],'preview' if summary['valid'] else 'invalid',json.dumps(changes,ensure_ascii=False),json.dumps(summary,ensure_ascii=False),stamp,stamp))
        return public_batch(load_batch(st,vid,iid,u))
    return await asyncio.to_thread(work)
