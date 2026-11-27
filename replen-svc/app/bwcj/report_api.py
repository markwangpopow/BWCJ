import json,secrets
from fastapi import APIRouter,Depends,HTTPException
from . import api
from .store import now,Conflict
from .planning_reports import SCHEMAS,DIMENSIONS,config,cached_report,excel
from .store_excel_api import file_response
from .material_lineage import lineage

router=APIRouter(prefix='/api/v1/bwcj')

def snapshot(vid,kind):
    st=api.get_store();v=st.version(vid)
    if kind=='cups':return st.read_document(v['document'],clone=False),None,v['document'],v
    result=st.read_document(v['result_document'],clone=False) if v['result_document'] else None
    state=st.read_document(result['source_document'],clone=False) if result and result.get('source_document') else st.read_document(v['document'],clone=False)
    return state,result,v['result_document'] or v['document'],v

@router.get('/report-schema')
def schemas(u=Depends(api.actor)):return {'modules':SCHEMAS,'dimensions':DIMENSIONS}

@router.post('/versions/{vid}/reports/{kind}')
def report(vid:str,kind:str,body:dict,u=Depends(api.actor)):
    size=body.get('size',50)
    if size not in [10,50,100]:raise ValueError('每页条数无效')
    s,result,doc,v=snapshot(vid,kind)
    if kind=='materials':
        from .planning_reports import material_store_page
        data=material_store_page(s,result,doc,body,body.get('page',1),size)
        if data is not None:return {**data,'stale':v['revision']!=v['result_revision']}
    data=cached_report(s,result,doc,kind,body)
    page=min(max(1,int(body.get('page',1))),max(1,(len(data['rows'])+size-1)//size))
    return {**data,'rows':data['rows'][(page-1)*size:page*size],'page':page,'size':size,'stale':kind!='cups' and v['revision']!=v['result_revision']}

@router.post('/versions/{vid}/reports/{kind}/excel')
def export(vid:str,kind:str,body:dict,u=Depends(api.actor)):
    s,result,doc,v=snapshot(vid,kind);data=cached_report(s,result,doc,kind,body)
    return file_response(excel(data,kind),'计划视图.xlsx')

@router.get('/versions/{vid}/material-lineage')
def material_detail(vid:str,material:str='',grain:str='week',period:str='',start:str='',end:str='',warehouse:str='',company:str='',region:str='',store_id:str='',product:str='',product_type:str='',category:str='',unit:str='',expected_result:str='',u=Depends(api.actor)):
    s,result,doc,v=snapshot(vid,'materials')
    if not result or not result.get('ready'):raise ValueError('当前版本没有可用的物料计算结果')
    if expected_result and doc!=expected_result:raise Conflict('计算结果已更新，请刷新表格后查看详情')
    if material and material not in {m['id'] for m in s['materials']}:raise ValueError('物料不存在')
    if store_id and store_id not in {r['id'] for r in s['stores']}:raise ValueError('门店不存在')
    return lineage(s,result,doc,material,grain,period,start,end,warehouse,company,region,store_id,product,product_type,category,unit)

@router.get('/report-views/{kind}')
def views(kind:str,u=Depends(api.actor)):
    config(kind,{})
    with api.get_store().db() as c:
        rows=[dict(r) for r in c.execute("SELECT * FROM report_views WHERE kind=? AND (owner=? OR visibility='public') ORDER BY name",(kind,u['username']))]
        default=c.execute('SELECT view_id FROM report_defaults WHERE username=? AND kind=?',(u['username'],kind)).fetchone()
    for r in rows:r['config']=json.loads(r['config'])
    return {'rows':rows,'default':default['view_id'] if default else None}

@router.post('/report-views/{kind}')
def save_view(kind:str,body:dict,u=Depends(api.actor)):
    definition=config(kind,body['config']);name=str(body.get('name','')).strip();visibility=body.get('visibility','private')
    if not name or len(name)>60:raise ValueError('视图名称为 1 至 60 个字符')
    if visibility not in ['private','public']:raise ValueError('视图范围无效')
    if visibility=='public' and u['role'] not in ['admin','core']:raise HTTPException(403,'仅核心业务用户或管理员可维护公共视图')
    st=api.get_store();iid=body.get('id') or secrets.token_hex(12)
    with st.lock,st.db() as c:
        existing=c.execute('SELECT * FROM report_views WHERE id=?',(iid,)).fetchone()
        if existing and (existing['kind']!=kind or existing['owner']!=u['username'] and u['role']!='admin' or existing['visibility']=='public' and u['role'] not in ['admin','core']):raise HTTPException(403,'无权修改此视图')
        c.execute('INSERT INTO report_views(id,owner,kind,name,visibility,config,updated) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,visibility=excluded.visibility,config=excluded.config,updated=excluded.updated',(iid,u['username'],kind,name,visibility,json.dumps(definition,ensure_ascii=False),now()))
        if body.get('default'):c.execute('INSERT INTO report_defaults(username,kind,view_id) VALUES(?,?,?) ON CONFLICT(username,kind) DO UPDATE SET view_id=excluded.view_id',(u['username'],kind,iid))
    return {'id':iid}

@router.post('/report-views/{kind}/{iid}/delete')
def delete_view(kind:str,iid:str,u=Depends(api.actor)):
    st=api.get_store()
    with st.lock,st.db() as c:
        old=c.execute('SELECT * FROM report_views WHERE id=? AND kind=?',(iid,kind)).fetchone()
        if not old:raise KeyError('视图不存在')
        if old['owner']!=u['username'] and u['role']!='admin' or old['visibility']=='public' and u['role'] not in ['admin','core']:raise HTTPException(403,'无权删除此视图')
        c.execute('DELETE FROM report_views WHERE id=?',(iid,));c.execute('DELETE FROM report_defaults WHERE view_id=?',(iid,))
    return {'ok':True}
