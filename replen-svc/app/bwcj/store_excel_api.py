"""Persisted import batches; business writes use the existing Jedox commit protocol."""
import copy
import json
import secrets
import asyncio
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from fastapi import APIRouter, Depends, UploadFile, File, Response, HTTPException
from . import api
from .store import Conflict, now, TZ
from .store_matrix import query_matrix, matrix_cache, build_matrix
from .store_excel import workbook_bytes, parse_preview, errors_workbook, MAX_BYTES

router=APIRouter(prefix='/api/v1/bwcj/versions/{vid}')
import_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='bwcj-store-import')

def file_response(data,name):
    return Response(data,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name),'Cache-Control':'no-store'})

def load_batch(st,vid,iid,u):
    api.authorize(u,['overrides'])
    with st.db() as c:r=c.execute('SELECT * FROM store_imports WHERE id=? AND version=?',(iid,vid)).fetchone()
    if not r:raise KeyError('导入批次不存在')
    r=dict(r)
    if r['actor']!=u['username'] and u['role']!='admin':raise HTTPException(403,'无权访问此导入批次')
    return r

def public_batch(row):
    summary=json.loads(row['summary']);errors=summary.get('errors',[])
    return {k:row[k] for k in ['id','version','revision','filename','status','created','updated','error']}|{
        'preview':{**summary,'errors':errors[:200],'error_count':len(errors)},
        'result':json.loads(row['result']) if row.get('result') else None}

@router.get('/store-plan/excel')
def export_store_plan(vid:str,product:str,grain:str='week',metric:str='stock',company:str='',warehouse:str='',region:str='',q:str='',from_period:str='',to_period:str='',template:bool=False,u=Depends(api.actor)):
    st=api.get_store();version=st.version(vid);state=st.read_document(version['document'])
    key=(id(st),version['document'],product,grain)
    model=matrix_cache.get(key,lambda:build_matrix(state,product,grain))
    content=workbook_bytes(state,version,product,grain,metric,company,warehouse,region,q,from_period,to_period,template,model)
    return file_response(content,f'门店预测_{"模板" if template else "备货杯数" if metric=="stock" else "销售杯数"}_{vid}_{product}.xlsx')

@router.post('/store-imports/preview')
async def preview_store_plan(vid:str,product:str,company:str='',warehouse:str='',region:str='',q:str='',from_period:str='',to_period:str='',file:UploadFile=File(...),u=Depends(api.writer)):
    api.authorize(u,['overrides']);st=api.get_store()
    try:content=await file.read(MAX_BYTES+1)
    finally:await file.close()
    def preview():
        version=st.version(vid)
        if version['status']=='frozen':raise Conflict('此版本已冻结，请新建版本后导入')
        state=st.read_document(version['document'])
        result=parse_preview(state,version,content,file.filename or '',product,company,warehouse,region,q,from_period,to_period)
        changes=result.pop('changes');iid=secrets.token_hex(16);stamp=now()
        with st.db() as c:
            c.execute('INSERT INTO store_imports(id,version,revision,actor,filename,status,payload,summary,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',
                      (iid,vid,version['revision'],u['username'],(file.filename or '')[:200],'preview' if result['valid'] else 'invalid',json.dumps(changes,ensure_ascii=False),json.dumps(result,ensure_ascii=False),stamp,stamp))
        return public_batch(load_batch(st,vid,iid,u))
    return await asyncio.to_thread(preview)

@router.get('/store-imports/{iid}')
def import_status(vid:str,iid:str,u=Depends(api.actor)):
    return public_batch(load_batch(api.get_store(),vid,iid,u))

@router.get('/store-imports/{iid}/errors')
def import_errors(vid:str,iid:str,u=Depends(api.actor)):
    row=load_batch(api.get_store(),vid,iid,u)
    return file_response(errors_workbook(json.loads(row['summary']).get('errors',[])),'门店预测导入问题.xlsx')

@router.post('/store-imports/{iid}/commit')
def commit_import(vid:str,iid:str,body:dict,u=Depends(api.writer)):
    st=api.get_store();reason=api.optional_reason(body);rid=body.get('request_id')
    if not isinstance(rid,str) or not 1<=len(rid)<=128:raise ValueError('缺少有效请求编号')
    with st.lock:
        row=load_batch(st,vid,iid,u)
        if row['request_id']:
            if row['request_id']!=rid:raise Conflict('此批次已提交，请查看处理结果')
            return public_batch(row)
        if row['status']!='preview':raise ValueError('导入批次未通过校验')
        if not json.loads(row['payload']):raise ValueError('文件与当前数据一致，无需导入')
        if datetime.fromisoformat(row['created'])<datetime.now(TZ)-timedelta(hours=24):raise Conflict('预览已过期，请重新上传')
        v=st.version(vid)
        if v['status']=='frozen':raise Conflict('此版本已冻结，请新建版本后导入')
        if v['revision']!=row['revision'] or body.get('revision')!=row['revision']:raise Conflict('版本已变化，请重新导出并上传')
        with st.db() as c:
            if c.execute('SELECT id FROM store_imports WHERE request_id=?',(rid,)).fetchone() or c.execute('SELECT id FROM commands WHERE request_id=?',(rid,)).fetchone():raise Conflict('请求编号已被使用')
            if c.execute("SELECT id FROM store_imports WHERE version=? AND status IN ('queued','running')",(vid,)).fetchone():raise Conflict('当前版本正在导入，请等待完成')
            c.execute("UPDATE store_imports SET status='queued',request_id=?,reason=?,updated=? WHERE id=?",(rid,reason,now(),iid))
    import_pool.submit(run_import,iid,vid,dict(u))
    return public_batch(load_batch(st,vid,iid,u))

def run_import(iid,vid,u):
    st=api.get_store();saved=None
    try:
        row=load_batch(st,vid,iid,u)
        with st.db() as c:c.execute("UPDATE store_imports SET status='running',updated=? WHERE id=?",(now(),iid))
        version=st.version(vid)
        if version['revision']!=row['revision'] or version['status']=='frozen':raise Conflict('版本已变化，请重新导出并上传')
        state=st.read_document(version['document']);changes=json.loads(row['payload']);audit=[]
        is_forecast=json.loads(row['summary']).get('kind')=='forecast_inputs'
        from .forecast_inputs import input_index
        forecast_index=input_index(state) if is_forecast else None
        for change in changes:
            from .dual_forecast import ensure_top_down_adjustment
            if not is_forecast:ensure_top_down_adjustment(state,change['id'])
            if is_forecast:audit.append(api.normalize_change(state,change,forecast_index))
            else:
                key=change['id'];before=copy.deepcopy(state['overrides'].get(key));after=change['values']
                state['overrides'][key]=after
                audit.append({'entity':'overrides','id':key,'before':before,'after':after})
        api.check_references(state)
        if is_forecast:list(api.week_plans(state))
        saved=st.replace_state(vid,state,u['username'],'forecast_import' if is_forecast else 'store_import',row['reason'],row['request_id'],row['revision'],audit)
        try:saved.update(api.calculate(vid,{'revision':saved['version']['revision']},u))
        except Exception as exc:saved['calculation_error']='数据已保存，下游计算未启动，请点击计算计划重试：'+str(exc)[:180]
        saved['counts']=json.loads(row['summary'])['counts']
        with st.db() as c:c.execute("UPDATE store_imports SET status='completed',result=?,updated=?,payload='[]' WHERE id=?",(json.dumps(saved,ensure_ascii=False),now(),iid))
    except Exception as exc:
        message=str(exc) if isinstance(exc,(ValueError,api.OlapError)) else '导入处理失败，请查看批次状态后重试'
        with st.db() as c:
            if saved is not None:
                saved['calculation_error']='导入已保存，下游计划请重新计算'
                c.execute("UPDATE store_imports SET status='completed',result=?,error=NULL,updated=?,payload='[]' WHERE id=?",(json.dumps(saved,ensure_ascii=False),now(),iid))
            else:c.execute("UPDATE store_imports SET status='failed',error=?,updated=? WHERE id=?",(message,now(),iid))

def recover_imports(st):
    """On restart, an acknowledged business commit stays successful."""
    with st.db() as c:
        pending=[dict(r) for r in c.execute("SELECT * FROM store_imports WHERE status IN ('queued','running')")]
        for row in pending:
            command=c.execute("SELECT id,revision FROM commands WHERE request_id=? AND version=? AND status='committed'",(row['request_id'],row['version'])).fetchone()
            if command:
                version=dict(c.execute('SELECT * FROM versions WHERE id=?',(row['version'],)).fetchone())
                result={'version':version,'command_id':command['id'],'counts':json.loads(row['summary'])['counts'],'calculation_error':'导入已保存，服务重启后请重新计算下游计划'}
                c.execute("UPDATE store_imports SET status='completed',result=?,payload='[]',updated=? WHERE id=?",(json.dumps(result,ensure_ascii=False),now(),row['id']))
            else:c.execute("UPDATE store_imports SET status='failed',error='服务重启，导入未提交，请重新上传',updated=? WHERE id=?",(now(),row['id']))
