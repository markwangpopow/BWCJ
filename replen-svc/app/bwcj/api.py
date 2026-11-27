from __future__ import annotations
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
import copy,csv,io,json,os,secrets,threading,time
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
import bcrypt,jwt
from fastapi import FastAPI,Depends,HTTPException,Request,Response,UploadFile,File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel,Field
from . import config
from .store import get_store,Conflict,now,TZ
from .olap import olap,OlapError
from .engine import compute,validate,allocation,daily_totals,coefficients,period_key,finite
from .materialize import publish
from .planning_runtime import PlanningArtifacts,JobProgress,Superseded,CALCULATION_SCHEMA,job_payload
from .contracts import check_record,check_purchase,check_references
from .engine import cup_summary,aggregate_supply
from .integer_cups import POLICY,ceil_cups,week_plans

pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='bwcj-planning')
attempts={}
ENTITY_FIELDS={
    'weeks':{'stores','days','adu','date'}, 'products':{'name','category','safety','strategy','launch_date','enabled','shares','product_type','forecast_source','forecast_rule','forecast_params','input_fallback'},
    'recipes':{'product_id','name','size','temperature','sugar','variant','ratio','enabled'},
    'bom':{'recipe_id','material_id','usage','unit','cr'},
    'materials':{'name','category','unit','purchase_unit','factor','spec','consumption','policy','enabled','safety'},
    'stores':{'name','history','company','warehouse','region','active'},
    'warehouses':{'name','enabled'},
    'suppliers':{'name','material_id','warehouse','enabled','approved','share','price','lead_days','moq','multiple','capacity','priority'},
    'inventory':{'warehouse','material_id','available','expiry'},
    'receipts':{'warehouse','material_id','quantity','date'},
    'lanes':{'from','to','days','cost','capacity','enabled','material_id'},
    'utensils':{'warehouse','material_id','required','available'},
}
NUMERIC={'stores','days','adu','safety','ratio','usage','cr','factor','history','share','price','lead_days','moq','multiple','capacity','priority','available','quantity','cost','required'}

def actor(request:Request):
    token=request.cookies.get('bwcj_session')
    if not token:raise HTTPException(401,'请登录')
    try:claims=jwt.decode(token,config.SECRET,algorithms=['HS256'],audience='BWCJ')
    except jwt.PyJWTError:raise HTTPException(401,'登录已过期')
    with get_store().db() as c:u=c.execute('SELECT username,role,grants,active FROM users WHERE username=?',(claims['sub'],)).fetchone()
    if not u or not u['active']:raise HTTPException(401,'账号已停用')
    return {**dict(u),'grants':json.loads(u['grants'])}

def writer(u=Depends(actor)):
    if u['role'] not in ['admin','core','planner','buyer','warehouse']:raise HTTPException(403,'没有修改权限')
    return u

def admin(u=Depends(actor)):
    if u['role']!='admin':raise HTTPException(403,'需要管理员权限')
    return u

def authorize(u,entities):
    if u['role'] in ['admin','core','planner']:return
    allowed={'buyer':{'suppliers','purchase_edits'},'warehouse':{'inventory','inventory_snapshot','receipts','lanes'}}.get(u['role'],set())
    if set(entities)-allowed:raise HTTPException(403,'无权修改此业务数据')

@asynccontextmanager
async def lifespan(app):
    if len(config.SECRET)<32:raise RuntimeError('BWCJ 登录密钥必须单独配置且至少 32 位')
    store=get_store()
    await asyncio.to_thread(store.start_checkpoints)
    from .store_excel_api import recover_imports
    recover_imports(store)
    with store.db() as c:c.execute("UPDATE commands SET status='failed',reason=reason || '（服务重启，事务未提交）' WHERE status='pending'")
    with store.db() as c:c.execute("UPDATE jobs SET status='failed',error='服务重启，请重新计算',finished=? WHERE status IN ('queued','running')",(now(),))
    stop=asyncio.Event()
    async def rollover():
        while not stop.is_set():
            current=datetime.now(TZ)
            if current.hour>0 or current.minute>=5:
                try:await asyncio.to_thread(store.daily_version)
                except Exception as exc:
                    with store.db() as c:
                        marker=current.strftime('rollover-%Y%m%d-%H')
                        c.execute("INSERT INTO commands(id,request_id,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING",(marker,marker,'system','daily_error',str(exc)[:250],'[]','failed',now()))
            try:await asyncio.wait_for(stop.wait(),timeout=30)
            except asyncio.TimeoutError:pass
    task=asyncio.create_task(rollover())
    yield
    stop.set();await task
    if store.checkpoints:store.checkpoints.close()

app=FastAPI(title='霸王茶姬供应链计划',version='1.0.0',lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=['http://localhost:3018','http://127.0.0.1:3018'],allow_credentials=True,allow_methods=['GET','POST','PATCH','DELETE'],allow_headers=['Content-Type'])

@app.exception_handler(Conflict)
async def conflict_handler(request,exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409,content={'detail':str(exc)})

@app.exception_handler(ValueError)
async def value_handler(request,exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=422,content={'detail':str(exc)})

@app.exception_handler(KeyError)
async def missing_handler(request,exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=404,content={'detail':str(exc)})

@app.exception_handler(OlapError)
async def olap_handler(request,exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503,content={'detail':str(exc)})

@app.get('/api/v1/health')
def health():return {'status':'ok','application':'BWCJ','database':'BWCJ','port':8018}

@app.post('/api/v1/bwcj/login')
def login(body:dict,response:Response,request:Request):
    name=str(body.get('username',''));key=(request.client.host,name);current=time.monotonic()
    recent=[t for t in attempts.get(key,[]) if current-t<300]
    if len(recent)>=10:raise HTTPException(429,'尝试次数过多，请稍后再试')
    with get_store().db() as c:u=c.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
    if not u or not u['active'] or not bcrypt.checkpw(str(body.get('password','')).encode(),u['password'].encode()):
        attempts[key]=recent+[current];raise HTTPException(401,'账号或密码错误')
    attempts.pop(key,None)
    token=jwt.encode({'sub':name,'aud':'BWCJ','exp':datetime.now(TZ)+timedelta(hours=8)},config.SECRET,algorithm='HS256')
    response.set_cookie('bwcj_session',token,httponly=True,samesite='strict',max_age=28800,path='/api')
    return {'username':name,'role':u['role']}

@app.post('/api/v1/bwcj/logout')
def logout(response:Response):response.delete_cookie('bwcj_session',path='/api');return {'ok':True}

@app.get('/api/v1/bwcj/me')
def me(u=Depends(actor)):return u

@app.get('/api/v1/bwcj/versions')
def versions(u=Depends(actor)):return get_store().list_versions()

@app.post('/api/v1/bwcj/versions')
def create_version(body:dict,u=Depends(writer)):
    authorize(u,['versions'])
    return get_store().create_version(title=body.get('title'),parent=body.get('parent'),actor=u['username'])

@app.post('/api/v1/bwcj/versions/{vid}/freeze')
def freeze(vid:str,body:dict,u=Depends(writer)):
    authorize(u,['versions']);st=get_store()
    with st.lock,st.db() as c:
        v=st.version(vid)
        if body.get('revision')!=v['revision']:raise Conflict('版本已变化')
        if v['result_revision']!=v['revision']:raise Conflict('请先计算当前版本再冻结')
        if c.execute("SELECT id FROM jobs WHERE version=? AND status IN ('queued','running')",(vid,)).fetchone():raise Conflict('请等待计算完成后冻结')
        c.execute("UPDATE versions SET status='frozen',updated=? WHERE id=?",(now(),vid))
        cid=secrets.token_hex(12)
        c.execute('INSERT INTO commands(id,request_id,version,revision,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?,?,?)',(cid,cid,vid,v['revision'],u['username'],'freeze','冻结版本','{}','committed',now()))
    return st.version(vid)

@app.get('/api/v1/bwcj/versions/{vid}/workspace')
def workspace(vid:str,lite:bool=False,u=Depends(actor)):
    if lite:
        from .workspace_views import small_workspace
        return small_workspace(get_store(),vid)
    st=get_store();s=st.state(vid);v=st.version(vid)
    result=olap.get_document(v['result_document']) if v['result_document'] else None
    source={k:value for k,value in s.items() if k!='stores'}
    return {'version':v,'state':source,'store_count':len(s['stores']),'active_store_count':sum(r['active'] for r in s['stores']),'companies':sorted({r['company'] for r in s['stores']}),'regions':sorted({r['region'] for r in s['stores']}),'issues':validate(s),'totals':compute_summary(s),'result':result,'stale':v['result_revision']!=v['revision']}

def compute_summary(s):return cup_summary(s)

def normalize_change(state,change,input_index=None):
    entity=change.get('entity');rid=change.get('id');values=change.get('values',{})
    if not isinstance(values,dict):raise ValueError('修改内容格式不正确')
    values=copy.deepcopy(values)
    if entity in ['overrides','total_overrides'] and not change.get('delete'):
        from .dual_forecast import ensure_top_down_adjustment
        ensure_top_down_adjustment(state,rid)
    if entity=='forecast_inputs':
        from .forecast_inputs import validate_cell
        state.setdefault(entity,{})
        before=copy.deepcopy(state[entity].get(rid))
        if change.get('delete'):state[entity].pop(rid,None)
        else:state[entity][rid]=validate_cell(state,rid,values,input_index)
        return {'entity':entity,'id':rid,'before':before,'after':state[entity].get(rid)}
    if state.get('cup_rounding')==POLICY:
        if entity=='overrides' and 'value' in values:values['value']=ceil_cups(values['value'])
        if entity=='total_overrides':values={k:ceil_cups(v) for k,v in values.items()}
    if entity=='inventory_snapshot':
        from datetime import date
        date.fromisoformat(values.get('date',''))
        before=state.get(entity);state[entity]={'date':values['date'],'imported_at':now()}
        return {'entity':entity,'before':before,'after':state[entity]}
    if entity=='project':
        if set(values)-{'name','apply_launch','calendar_confirmed','roster_confirmed','history_confirmed','allow_roster_scale'}:raise ValueError('非法项目字段')
        before=copy.deepcopy(state['project']);state['project'].update(values);return {'entity':entity,'before':before,'after':state['project']}
    if entity=='allocation_mode':
        if values.get('value') not in ['fixed','additive']:raise ValueError('非法分摊方式')
        before=state[entity];state[entity]=values['value'];return {'entity':entity,'before':before,'after':state[entity]}
    if entity in ['overrides','total_overrides','purchase_edits']:
        if not rid:raise ValueError('缺少修改坐标')
        before=copy.deepcopy(state[entity].get(rid))
        if change.get('delete'):state[entity].pop(rid,None)
        else:
            if entity=='overrides':
                parts=rid.split('|')
                if len(parts)!=3 or parts[0] not in {x['id'] for x in state['weeks']} or parts[1] not in {x['id'] for x in state['products']} or parts[2] not in {x['id'] for x in state['stores']}:raise ValueError('门店修改坐标无效')
                if not finite(values.get('value')):raise ValueError('杯数必须是非负数')
            elif entity=='total_overrides':
                parts=rid.split('|')
                if len(parts)!=2 or parts[0] not in {x['id'] for x in state['weeks']} or parts[1] not in {x['id'] for x in state['products']}:raise ValueError('总量修改坐标无效')
                if set(values)-{'sales','stock'} or any(not finite(v) for v in values.values()):raise ValueError('总量必须是非负数')
            elif any(k in values and not finite(values[k]) for k in ['quantity','price']):raise ValueError('采购量及单价必须是非负数')
            state[entity][rid]={**state[entity].get(rid,{}),**values}
            if entity=='purchase_edits':check_purchase(state[entity][rid],state)
        return {'entity':entity,'id':rid,'before':before,'after':state[entity].get(rid)}
    if entity not in ENTITY_FIELDS:raise ValueError('非法业务实体')
    if set(values)-ENTITY_FIELDS[entity]:raise ValueError('存在不允许修改的字段')
    for k,v in values.items():
        if k in NUMERIC and v is not None and not finite(v):raise ValueError(f'{k} 必须是非负数')
        if k=='shares' and (not isinstance(v,list) or len(v)!=len(state['weeks']) or any(x is not None and (not finite(x) or x>1) for x in v)):raise ValueError('杯占比必须在 0 至 100% 之间')
    records=state[entity];index=next((i for i,r in enumerate(records) if r.get('id')==rid),None)
    before=copy.deepcopy(records[index]) if index is not None else None
    if change.get('delete'):
        if entity in ['weeks','products','materials','stores','warehouses']:raise ValueError('基础对象请使用停用状态')
        if index is None:raise ValueError('记录不存在')
        records.pop(index);after=None
    else:
        if index is None:
            if entity=='weeks':raise ValueError('该对象必须通过导入创建')
            if entity=='stores' and not rid:raise ValueError('导入新门店必须提供唯一编码')
            if entity=='products':values.setdefault('shares',[None]*len(state['weeks']))
            rid=rid or f'{entity[:3].upper()}{secrets.token_hex(4)}'
            if any(ch in rid for ch in ',;:\n|'):raise ValueError('编码包含非法字符')
            after={'id':rid,**values};records.append(after)
        else:
            records[index].update(values);after=records[index]
    if after is not None:check_record(entity,after,state)
    return {'entity':entity,'id':rid,'before':before,'after':copy.deepcopy(after)}

def optional_reason(body):
    reason=body.get('reason')
    if reason is None:return ''
    if not isinstance(reason,str):raise ValueError('修改原因必须为文本')
    return reason.strip()


@app.get('/api/v1/bwcj/versions/{vid}/master/{entity}/excel')
def master_excel_export(vid:str,entity:str,template:bool=False,q:str='',u=Depends(actor)):
    from urllib.parse import quote
    from .master_excel import workbook_bytes,schema
    title=schema(entity)[0];st=get_store()
    with st.lock:state=st.state(vid)
    data=workbook_bytes(entity,state,template,q)
    filename=quote(f'{title}{"导入模板" if template else "主数据"}_{vid}.xlsx')
    return Response(content=data,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':f"attachment; filename*=UTF-8''{filename}",'Cache-Control':'no-store'})

@app.post('/api/v1/bwcj/versions/{vid}/master/{entity}/preview')
async def master_excel_preview(vid:str,entity:str,file:UploadFile=File(...),u=Depends(writer)):
    from .master_excel import preview_import,schema,MAX_BYTES
    schema(entity);authorize(u,[entity]);st=get_store()
    try:data=await file.read(MAX_BYTES+1)
    finally:await file.close()
    def preview():
        with st.lock:
            version=st.version(vid)
            if version['status']=='frozen':raise Conflict('此版本已冻结，请新建版本后修改')
            state=st.state(vid)
        return {**preview_import(entity,state,data,file.filename or ''),'revision':version['revision']}
    return await asyncio.to_thread(preview)

@app.post('/api/v1/bwcj/versions/{vid}/changes')
def changes(vid:str,body:dict,u=Depends(writer)):
    st=get_store();batch=body.get('changes',[])
    if not batch or len(batch)>10000:raise ValueError('修改数量必须在 1 至 10000 之间')
    reason=optional_reason(body)
    authorize(u,[c.get('entity') for c in batch])
    with st.lock:
        state=st.state(vid)
        inventory_before=None
        if body.get('replace_inventory'):
            authorize(u,['inventory']);inventory_before=copy.deepcopy(state['inventory']);state['inventory']=[]
        for change in batch:
            if change.get('entity')=='purchase_edits' and not change.get('delete') and change.get('id') not in state['purchase_edits'] and not str(change.get('id','')).startswith('MANUAL-'):
                version=st.version(vid)
                if version['result_revision']!=version['revision']:raise Conflict('请先计算当前版本后修改采购计划')
                result=olap.get_document(version['result_document']) if version['result_document'] else {}
                line=next((r for r in result.get('purchases',[]) if r['id']==change['id']),None)
                if not line:raise ValueError('采购计划不存在')
                state['purchase_edits'][change['id']]=line
        from .forecast_inputs import input_index
        forecast_index=input_index(state) if any(c.get('entity')=='forecast_inputs' for c in batch) else None
        audit=[normalize_change(state,c,forecast_index) for c in batch]
        if inventory_before is not None:audit.insert(0,{'entity':'inventory','before':f'{len(inventory_before)} 条库存记录','after':f'{len(state["inventory"])} 条库存记录'})
        check_references(state)
        if state.get('cup_rounding')==POLICY and state['allocation_mode']=='fixed':list(week_plans(state))
        if any(x.get('entity')=='weeks' and 'date' in x.get('values',{}) for x in batch):state['project'].update(start=state['weeks'][0]['date'],calendar_confirmed=False)
        if body.get('inventory_snapshot'):
            authorize(u,['inventory']);from datetime import date;date.fromisoformat(body['inventory_snapshot']['date']);state['inventory_snapshot']=body['inventory_snapshot']
        result=st.replace_state(vid,state,u['username'],'edit',reason,body['request_id'],body['revision'],audit)
        if any(c.get('entity')=='purchase_edits' for c in batch):result.update(calculate(vid,{'revision':result['version']['revision']},u))
        return result

@app.post('/api/v1/bwcj/versions/{vid}/reconcile-stores')
def reconcile(vid:str,body:dict,u=Depends(writer)):
    authorize(u,['stores']);st=get_store()
    with st.lock:
        s=st.state(vid);n=sum(r['active'] for r in s['stores']);before=[w['stores'] for w in s['weeks']]
        for w in s['weeks']:
            if w['stores'] is not None:w['stores']=n
        return st.replace_state(vid,s,u['username'],'reconcile_stores',optional_reason(body),body['request_id'],body['revision'],[{'entity':'weeks','before':before,'after':n}])

@app.post('/api/v1/bwcj/versions/{vid}/undo/{cid}')
def undo(vid:str,cid:str,body:dict,u=Depends(writer)):
    authorize(u,['versions'])
    st=get_store()
    with st.db() as c:command=c.execute('SELECT action FROM commands WHERE id=? AND version=?',(cid,vid)).fetchone()
    protected=bool(command and (command['action'].startswith('rule_') or command['action']=='forecast_adopt'))
    if command and command['action']=='undo':
        with st.db() as c:
            current=c.execute('SELECT action,undone_of FROM commands WHERE id=?',(cid,)).fetchone()
            for _ in range(100):
                if not current or not current['undone_of']:break
                current=c.execute('SELECT action,undone_of FROM commands WHERE id=?',(current['undone_of'],)).fetchone()
                if current and (current['action'].startswith('rule_') or current['action']=='forecast_adopt'):protected=True;break
    if protected:
        from .planning_api import rule_editor
        rule_editor(u)
    saved=st.undo(vid,cid,u['username'],body['revision'],body['request_id'],optional_reason(body))
    if command and command['action'] in ['store_import','forecast_import']:
        try:saved.update(calculate(vid,{'revision':saved['version']['revision']},u))
        except Exception as exc:saved['calculation_error']='撤回已保存，请重新计算下游计划：'+str(exc)[:180]
    return saved

def run_calculation(job_id,vid,revision,state,username='system'):
    st=get_store();progress=JobProgress(st,job_id,vid,revision);started=time.perf_counter()
    try:
        progress.check()
        with st.db() as c:c.execute("UPDATE jobs SET status='running' WHERE id=?",(job_id,))
        with PlanningArtifacts() as artifacts:
            stage=time.perf_counter();result=compute(state,artifacts=artifacts,progress=progress)
            progress.metrics['compute_seconds']=round(time.perf_counter()-stage,3)
            with st.db() as c:result['source_document']=c.execute('SELECT document FROM revisions WHERE version=? AND revision=?',(vid,revision)).fetchone()['document']
            result['run_id']=job_id;result['revision']=revision;result['calculated_at']=now()
            result['calculation_key']=f'{vid}_R{revision:05d}_{job_id[:8]}'
            result['calculation_schema']=CALCULATION_SCHEMA
            stage=time.perf_counter()
            publish(result['calculation_key'],state,result,artifacts=artifacts,progress=progress,save=False)
            progress.metrics['publish_seconds']=round(time.perf_counter()-stage,3)
        progress('snapshot','保存结果快照',force=True)
        document=f'result/{job_id}';stage=time.perf_counter();olap.put_document(document,result)
        progress.metrics['snapshot_seconds']=round(time.perf_counter()-stage,3)
        progress('save','确认数据库保存',force=True)
        stage=time.perf_counter();olap.save();progress.metrics['save_seconds']=round(time.perf_counter()-stage,3)
        from . import document_cache
        document_cache.save(document,result)
        with st.cache_lock:st.cache[document]=result
        with st.lock,st.db() as c:
            progress.check()
            cursor=c.execute("UPDATE versions SET result_document=?,result_revision=? WHERE id=? AND revision=? AND status='draft'",(document,revision,vid,revision))
            if cursor.rowcount!=1:raise Superseded('数据已更新，请重新计算最新数据')
            c.execute("UPDATE jobs SET status='completed',finished=?,result_document=? WHERE id=?",(now(),document,job_id))
            c.execute('INSERT INTO commands(id,request_id,version,revision,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?,?,?)',(job_id,job_id,vid,revision,username,'calculate','计算计划','[]','committed',now()))
        progress.metrics['total_seconds']=round(time.perf_counter()-started,3)
        progress.finish('completed','计算完成' if result['ready'] else '数据校验未通过')
    except Superseded as exc:
        with st.db() as c:c.execute("UPDATE jobs SET status='superseded',finished=?,error=? WHERE id=?",(now(),str(exc),job_id))
        progress.metrics['total_seconds']=round(time.perf_counter()-started,3)
        progress.finish('superseded','数据已更新，请重新计算')
    except Exception as exc:
        message=str(exc) if isinstance(exc,(ValueError,OlapError)) else f'计算失败：{type(exc).__name__}'
        with st.db() as c:c.execute("UPDATE jobs SET status='failed',finished=?,error=? WHERE id=?",(now(),message,job_id))
        progress.metrics['total_seconds']=round(time.perf_counter()-started,3)
        progress.finish('failed','计算失败')

@app.post('/api/v1/bwcj/versions/{vid}/calculate')
def calculate(vid:str,body:dict,u=Depends(writer)):
    st=get_store()
    with st.lock,st.db() as c:
        v=st.version(vid)
        if v['status']=='frozen':raise Conflict('冻结版本不能重新计算')
        if v['revision']!=body['revision']:raise Conflict('版本已更新')
        existing=c.execute("SELECT id FROM jobs WHERE version=? AND revision=? AND status IN ('queued','running')",(vid,v['revision'])).fetchone()
        if existing:return {'job_id':existing['id']}
        if v['result_document'] and v['result_revision']==v['revision']:
            previous=st.read_document(v['result_document'])
            if previous.get('ready') and previous.get('source_document')==v['document'] and previous.get('calculation_schema')==CALCULATION_SCHEMA:
                return {'reused':True,'result_document':v['result_document'],'revision':v['revision']}
        jid=secrets.token_hex(16);state=st.state(vid)
        c.execute('INSERT INTO jobs(id,version,revision,status,created) VALUES(?,?,?,?,?)',(jid,vid,v['revision'],'queued',now()))
    pool.submit(run_calculation,jid,vid,v['revision'],state,u['username'])
    return {'job_id':jid}

@app.get('/api/v1/bwcj/jobs/{jid}')
def job(jid:str,u=Depends(actor)):
    with get_store().db() as c:r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    if not r:raise KeyError('任务不存在')
    return job_payload(get_store(),r)

@app.get('/api/v1/bwcj/audit')
def audit(version:str|None=None,u=Depends(actor)):
    if u['role'] not in ['admin','core','planner']:raise HTTPException(403,'没有审计查看权限')
    return get_store().audit(version,compact=True)

@app.get('/api/v1/bwcj/versions/{vid}/stores')
def stores(vid:str,q:str='',company:str='',warehouse:str='',region:str='',page:int=1,size:int=50,u=Depends(actor)):
    s=get_store().state(vid)
    filtered=[r for r in s['stores'] if (not q or q.lower() in (r['id']+r['name']).lower()) and (not company or r['company']==company) and (not warehouse or r['warehouse']==warehouse) and (not region or r['region']==region)]
    size=min(max(size,1),200);page=max(1,page)
    return {'rows':filtered[(page-1)*size:page*size],'total':len(filtered),'page':page,'size':size}

@app.get('/api/v1/bwcj/versions/{vid}/store-plan')
def store_plan(vid:str,week:str='W01',product:str='P001',grain:str='week',company:str='',warehouse:str='',region:str='',q:str='',page:int=1,size:int=50,u=Depends(actor)):
    s=get_store().state(vid)
    active=[r for r in s['stores'] if r['active']]
    filtered=[r for r in active if (not q or q.lower() in (r['id']+r['name']).lower()) and (not company or r['company']==company) and (not warehouse or r['warehouse']==warehouse) and (not region or r['region']==region)]
    size=min(max(size,1),200);page=max(1,page);selected={r['id']:r for r in filtered[(page-1)*size:page*size]}
    totals=daily_totals(s);totals=[r for r in totals if r['product_id']==product and (not week or r['week']==week)]
    values=defaultdict(lambda:{'sales':0,'stock':0,'adjusted':False})
    for r in allocation(s,totals):
        if r['store_id'] not in selected:continue
        period=period_key(r['date'],grain,s['project']['start'])
        key=(r['store_id'],period);values[key]['sales']+=r['sales'];values[key]['stock']+=r['stock'];values[key]['adjusted']|=r['adjusted']
    rows=[{**selected[store],'period':period,**metrics,'product_id':product,'week':week} for (store,period),metrics in values.items()]
    return {'rows':rows,'total':len(filtered),'page':page,'size':size}

@app.get('/api/v1/bwcj/versions/{vid}/store-plan-matrix')
def store_plan_matrix(vid:str,product:str,grain:str='week',company:str='',warehouse:str='',region:str='',q:str='',page:int=1,size:int=50,from_period:str='',to_period:str='',u=Depends(actor)):
    from .store_matrix import query_matrix
    from fastapi.responses import JSONResponse
    return JSONResponse(query_matrix(get_store(),vid,product,grain,company,warehouse,region,q,page,size,from_period,to_period),headers={'Cache-Control':'no-store'})


def published_plan(vid):
    st=get_store()
    version=st.version(vid)
    result=st.read_document(version['result_document'],clone=False) if version['result_document'] else None
    state=st.read_document(result['source_document'] if result and result.get('source_document') else version['document'],clone=False)
    return state,result,{'stale':version['result_revision']!=version['revision'],'revision':version['result_revision'],'blocked':bool(result and not result.get('ready')),'result_document':version['result_document']}

@app.get('/api/v1/bwcj/versions/{vid}/material-matrix')
def material_matrix_view(vid:str,grain:str='week',group:str='material',warehouse:str='',material:str='',category:str='',company:str='',region:str='',store_id:str='',page:int=1,size:int=50,u=Depends(actor)):
    from .material_views import material_matrix
    state,result,meta=published_plan(vid)
    return {**material_matrix(state,result,grain,group,warehouse,material,category,company,region,store_id,page,size),**meta}

@app.get('/api/v1/bwcj/versions/{vid}/inventory-matrix')
def inventory_matrix_view(vid:str,grain:str='week',warehouse:str='',material:str='',u=Depends(actor)):
    from .material_views import inventory_matrix
    state,result,meta=published_plan(vid)
    return {**inventory_matrix(state,result,grain,warehouse,material),**meta}

@app.get('/api/v1/bwcj/versions/{vid}/material-plan')
def material_plan(vid:str,grain:str='week',warehouse:str='',material:str='',category:str='',store_id:str='',company:str='',region:str='',u=Depends(actor)):
    from .material_views import material_matrix
    state,result,meta=published_plan(vid)
    first=material_matrix(state,result,grain,'warehouse',warehouse,material,category,company,region,store_id,size=200)
    rows=first['rows']
    for page in range(2,(first['total']+199)//200+1):
        rows.extend(material_matrix(state,result,grain,'warehouse',warehouse,material,category,company,region,store_id,page=page,size=200)['rows'])
    return {'rows':[{**{k:v for k,v in row.items() if k!='cells'},'period':period,'quantity':quantity} for row in rows for period,quantity in row['cells'].items()],**meta}

@app.get('/api/v1/bwcj/compare')
def compare(left:str,right:str,kind:str='cups',u=Depends(actor)):
    if kind not in ['cups','materials','purchases']:raise ValueError('对比类型无效')
    if kind=='cups':
        a=cup_summary(get_store().state(left),True);b=cup_summary(get_store().state(right),True)
    else:
        def summary(vid):
            v=get_store().version(vid)
            if not v['result_document'] or v['result_revision']!=v['revision']:raise ValueError('请先计算两个版本后比较')
            result=olap.get_document(v['result_document'])
            if not result['ready']:raise ValueError('对比版本尚未通过数据校验')
            groups={}
            for r in result['warehouse_material' if kind=='materials' else 'purchases']:
                key='|'.join([r['date'],r['warehouse'],r['material_id']]+([r['supplier_id']] if kind=='purchases' else []))
                item=groups.setdefault(key,{'sales':0.,'stock':0.});item['stock']+=r['quantity']
            return groups
        a=summary(left);b=summary(right)
    return [{'key':k,'left_sales':a.get(k,{}).get('sales',0),'right_sales':b.get(k,{}).get('sales',0),'left_stock':a.get(k,{}).get('stock',0),'right_stock':b.get(k,{}).get('stock',0),'difference':b.get(k,{}).get('stock',0)-a.get(k,{}).get('stock',0)} for k in sorted(a.keys()|b.keys())]

@app.get('/api/v1/bwcj/users')
def users(u=Depends(admin)):
    with get_store().db() as c:return [dict(r) for r in c.execute('SELECT username,role,active FROM users ORDER BY username')]

@app.post('/api/v1/bwcj/users')
def create_user(body:dict,u=Depends(admin)):
    if body.get('role') not in ['admin','core','planner','buyer','warehouse','viewer']:raise ValueError('角色无效')
    if not str(body.get('username','')).strip():raise ValueError('账号不能为空')
    if not 10<=len(body.get('password','').encode())<=72:raise ValueError('密码长度应为 10 至 72 字节')
    with get_store().db() as c:c.execute('INSERT INTO users(username,password,role) VALUES(?,?,?)',(body['username'],bcrypt.hashpw(body['password'].encode(),bcrypt.gensalt()).decode(),body['role']))
    return {'ok':True}

@app.get('/api/v1/bwcj/versions/{vid}/supply-plan')
def supply_view(vid:str,kind:str='inventory',grain:str='day',warehouse:str='',supplier:str='',material:str='',u=Depends(actor)):
    if kind not in ['inventory','transfer','purchase']:raise ValueError('计划类型无效')
    s,result,meta=published_plan(vid)
    if not result or not result.get('ready'):return {'rows':[],**meta}
    rows=result[{'inventory':'inventory_plan','transfer':'transfers','purchase':'purchases'}[kind]]
    rows=[r for r in rows if (not warehouse or r['warehouse']==warehouse) and (not supplier or r.get('supplier_id')==supplier) and (not material or r['material_id']==material)]
    mats={m['id']:m for m in s['materials']}
    records=aggregate_supply(rows,kind,grain,s['project']['start'])
    return {'rows':[{**r,'name':mats[r['material_id']]['name'],'base_unit':mats[r['material_id']]['unit'],'unit':r.get('unit') or mats[r['material_id']]['unit']} for r in records],**meta}

@app.patch('/api/v1/bwcj/users/{name}')
def update_user(name:str,body:dict,u=Depends(admin)):
    if name==u['username'] and (body.get('active') is False or body.get('role','admin')!='admin'):raise ValueError('不能停用或降级当前管理员')
    fields={k:v for k,v in body.items() if k in ['role','active','password']}
    if 'role' in fields and fields['role'] not in ['admin','core','planner','buyer','warehouse','viewer']:raise ValueError('角色无效')
    if 'password' in fields:
        if not 10<=len(fields['password'].encode())<=72:raise ValueError('密码长度应为 10 至 72 字节')
        fields['password']=bcrypt.hashpw(fields['password'].encode(),bcrypt.gensalt()).decode()
    if 'active' in fields:fields['active']=int(bool(fields['active']))
    if not fields:raise ValueError('没有修改内容')
    with get_store().db() as c:
        c.execute('UPDATE users SET '+','.join(k+'=?' for k in fields)+' WHERE username=?',tuple(fields.values())+(name,))
        cid=secrets.token_hex(16)
        c.execute('INSERT INTO commands(id,request_id,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?)',(cid,cid,u['username'],'user_update','更新账号 '+name,'[]','committed',now()))
    return {'ok':True}

@app.get('/api/v1/bwcj/erp')
def erp_status(u=Depends(actor)):return {'configured':bool(os.getenv('BWCJ_ERP_INVENTORY_URL'))}

@app.post('/api/v1/bwcj/versions/{vid}/erp-sync')
def erp_sync(vid:str,body:dict,u=Depends(writer)):
    authorize(u,['inventory'])
    url=os.getenv('BWCJ_ERP_INVENTORY_URL')
    if not url:raise ValueError('ERP 库存接口尚未配置')
    import httpx
    headers={'Authorization':'Bearer '+os.getenv('BWCJ_ERP_TOKEN','')} if os.getenv('BWCJ_ERP_TOKEN') else {}
    try:
        response=httpx.get(url,headers=headers,timeout=30,follow_redirects=False);response.raise_for_status();data=response.json()
    except Exception:raise ValueError('ERP 库存抽取失败，请检查接口配置') from None
    if not isinstance(data,dict) or not isinstance(data.get('inventory'),list):raise ValueError('ERP 库存响应格式不正确')
    payload={**body,'replace_inventory':True,'inventory_snapshot':{'date':data['date'],'source':'ERP','imported_at':now()},'changes':[{'entity':'inventory','id':r.get('id'),'values':{k:v for k,v in r.items() if k in ENTITY_FIELDS['inventory']}} for r in data['inventory']]}
    return changes(vid,payload,u)


@app.get('/api/v1/bwcj/audit/{cid}/details')
def audit_details(cid:str,page:int=1,size:int=100,u=Depends(actor)):
    if u['role'] not in ['admin','core','planner']:raise HTTPException(403,'没有审计查看权限')
    with get_store().db() as c:row=c.execute('SELECT changes FROM commands WHERE id=?',(cid,)).fetchone()
    if not row:raise KeyError('操作记录不存在')
    changes=json.loads(row['changes']);changes=changes if isinstance(changes,list) else []
    size=min(200,max(1,size));page=max(1,page)
    return {'rows':changes[(page-1)*size:page*size],'total':len(changes),'page':page,'size':size}

from .store_excel_api import router as store_excel_router
app.include_router(store_excel_router)
from .planning_api import router as planning_router
app.include_router(planning_router)
from .report_api import router as report_router
app.include_router(report_router)
from .collection_api import router as collection_router
app.include_router(collection_router)
from .business_data import router as business_router
app.include_router(business_router)
from .dashboard_api import router as dashboard_router
app.include_router(dashboard_router)
