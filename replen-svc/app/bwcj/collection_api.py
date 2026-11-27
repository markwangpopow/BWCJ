"""Matrix collection, Excel round trips, immutable adoption and comparison."""
import copy, io, json, secrets
from datetime import date, timedelta
from collections import defaultdict
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from zipfile import ZipFile
from . import api
from .store import Conflict, now
from .dual_forecast import calendar, partition, policy, check_policy, eligible, edit_partition, baseline, planning_rows
from .engine import period_key
from .integer_cups import day_matrix
from .store_excel_api import file_response

router=APIRouter(prefix='/api/v1/bwcj')

def draft_state(st,s):
    with st.db() as c:r=c.execute("SELECT document FROM business_heads WHERE kind='assortment'").fetchone()
    if r:s={**s,'planning_data':{**s.get('planning_data',{}),'assortment':r['document']}}
    return s

def scope_store(u,r):
    if u['role']=='admin': return True
    g=u.get('grants',{})
    return all(not g.get(k) or r[field] in g[k] for k,field in [('stores','id'),('companies','company'),('warehouses','warehouse'),('regions','region')])

def editable(u):
    if u['role'] not in ['admin','core','planner']: raise HTTPException(403,'没有预测填报权限')

def config_editor(u):
    if u['role'] not in ['admin','core']: raise HTTPException(403,'仅核心业务用户或管理员可维护采用规则')

def filtered(s,q,u):
    ps=[p for p in s['products'] if p['enabled'] and (not q.get('product') or p['id']==q['product']) and (not q.get('product_type') or p.get('product_type','新品')==q['product_type'])]
    stores=[r for r in s['stores'] if r['active'] and scope_store(u,r) and all(not q.get(k) or q[k]==r[k] for k in ['company','warehouse','region']) and (not q.get('q') or q['q'].lower() in (r['id']+r['name']).lower())]
    return ps,sorted(stores,key=lambda r:r['id'])

def periods(s,q):
    grain=q.get('grain','week')
    if grain not in ['day','week','month','quarter','year']: raise ValueError('时间粒度无效')
    out={}
    for day,wid in calendar(s).items():
        if q.get('start') and day<q['start'] or q.get('end') and day>q['end']: continue
        key=period_key(day,grain,s['project']['start'])
        item=out.setdefault(key,{'id':key,'label':key,'days':[]})
        item['days'].append(day)
    if grain=='week':
        for r in out.values():
            w=next(w for w in s['weeks'] if w['date']==r['id']); r['label']=w['name']+' '+w['date'][5:]
            r['editable']=len(r['days'])==7
    return list(out.values())

def matrix(s,q,u,all_rows=False):
    s={**s,'_assortment':planning_rows(s,'assortment')}; ps,ss=filtered(s,q,u); times=periods(s,q); cal=calendar(s)
    pairs=[(p,r) for p in ps for r in ss if any(eligible(s,p,r,d) for t in times for d in t['days'])]
    size=int(q.get('size',50)); page=max(1,int(q.get('page',1)))
    if size not in [10,50,100]: raise ValueError('每页条数无效')
    total=len(pairs); page=min(page,max(1,(total+size-1)//size)); selected=pairs if all_rows else pairs[(page-1)*size:page*size]
    metric=q.get('metric','sales')
    if metric not in ['sales','stock']: raise ValueError('指标无效')
    selected_products={p['id']:p for p,r in selected}
    parts={(p['id'],wid):partition(s,p['id'],wid) for p in selected_products.values() for wid in set(cal[d] for t in times for d in t['days'])}
    rows=[]
    for p,r in selected:
        cells={}
        for t in times:
            ds=[d for d in t['days'] if eligible(s,p,r,d)]; raw=[parts[(p['id'],cal[d])].get(r['id']+'|'+d,{}) for d in ds]
            filled=[c for c in raw if metric in c]
            cells[t['id']]={'value':sum(c[metric] for c in filled) if filled else None,'filled':len(filled),'expected':len(ds),'locked':sum(bool(c.get('locked')) for c in raw)}
        rows.append({'id':p['id']+'|'+r['id'],'product_id':p['id'],'product':p['name'],'product_type':p.get('product_type','新品'),'store_id':r['id'],'store':r['name'],'company':r['company'],'warehouse':r['warehouse'],'region':r['region'],'cells':cells})
    return {'rows':rows,'periods':times,'total':total,'page':page,'size':size,'metric':metric,'grain':q.get('grain','week')}

def check_revision(st,vid,body,u):
    prior=st.db()
    with prior as c: row=c.execute('SELECT id,status,version,actor FROM commands WHERE request_id=?',(body['request_id'],)).fetchone()
    if row:
        if row['version']!=vid or row['actor']!=u['username']: raise Conflict('请求编号已被使用')
        if row['status']=='committed': return {'version':st.version(vid),'command_id':row['id'],'replayed':True}
        raise Conflict('请求尚未完成，请刷新操作记录')
    v=st.version(vid)
    if v['status']=='frozen': raise Conflict('此版本已冻结')
    if v['revision']!=body['revision']: raise Conflict('版本已变化，请刷新后重试')
    return None

def changes_for(s,changes,u):
    if not isinstance(changes,list) or len(changes)>300000: raise ValueError('单批最多 300000 个单元格')
    s={**s,'_assortment':planning_rows(s,'assortment')}; cal=calendar(s); ps={p['id']:p for p in s['products']}; stores={r['id']:r for r in s['stores']}; groups=defaultdict(list)
    for r in changes:
        if r.get('product_id') not in ps or r.get('store_id') not in stores: raise ValueError('产品或门店编码无效')
        if not scope_store(u,stores[r['store_id']]): raise HTTPException(403,'存在超出授权范围的门店')
        if r.get('period') not in cal: raise ValueError('日期不在计划范围内')
        groups[(r['product_id'],cal[r['period']])].append(r)
    output={}
    for (pid,wid),items in groups.items():
        w=next(w for w in s['weeks'] if w['id']==wid)
        original=partition(s,pid,wid); changed=edit_partition(s,ps[pid],w,original,items)
        if changed!=original: output[pid+'|'+wid]=changed
    return output

def commit_collection(st,vid,body,u,action='collection_save'):
    editable(u)
    with st.lock:
        replay=check_revision(st,vid,body,u)
        if replay: return replay
        s=st.state(vid); updates=changes_for(draft_state(st,s),body.get('changes',[]),u)
        if not updates: return {'version':st.version(vid),'unchanged':True}
        refs=s.setdefault('collection',{}).setdefault('draft',{}); audit=[]
        for key,data in updates.items():
            ref='collection/'+secrets.token_hex(16)+'/'+key.replace('|','/')
            st.write_document(ref,data); audit.append({'entity':'collection','id':key,'before':refs.get(key),'after':ref}); refs[key]=ref
        return st.replace_state(vid,s,u['username'],action,api.optional_reason(body),body['request_id'],body['revision'],audit)

@router.post('/versions/{vid}/collection/query')
def query(vid:str,body:dict,u=Depends(api.actor)):
    st=api.get_store();v=st.version(vid);return {**matrix(draft_state(st,st.read_document(v['document'],clone=False)),body,u),'revision':v['revision']}

@router.post('/versions/{vid}/collection/save')
def save(vid:str,body:dict,u=Depends(api.writer)): return commit_collection(api.get_store(),vid,body,u)

def styled_workbook(headers,rows,meta=None):
    wb=Workbook();sh=wb.active;sh.title='数据';sh.append(headers)
    for row in rows: sh.append(row)
    sh.freeze_panes='C2';sh.auto_filter.ref=sh.dimensions
    for cell in sh[1]:cell.font=Font(color='FFFFFF',bold=True);cell.fill=PatternFill('solid',fgColor='8F2634')
    for row in sh:
        for cell in row:
            if isinstance(cell.value,str):cell.data_type='s'
            elif isinstance(cell.value,(int,float)):cell.number_format='#,##0.##'
    from openpyxl.utils import get_column_letter
    for i in range(1,len(headers)+1):sh.column_dimensions[get_column_letter(i)].width=22
    if meta:
        m=wb.create_sheet('文件信息')
        for k,v in meta.items():m.append([k,json.dumps(v,ensure_ascii=False)])
    out=io.BytesIO();wb.save(out);return out.getvalue()

def read_workbook(content):
    if len(content)>15*1024*1024:raise ValueError('文件不得超过 15 MB')
    try:
        with ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist())>120*1024*1024:raise ValueError('文件解压后过大')
        return load_workbook(io.BytesIO(content),read_only=True,data_only=False)
    except ValueError:raise
    except Exception:raise ValueError('请选择有效的 .xlsx 文件') from None

def create_batch(st,kind,vid,revision,u,payload,summary):
    iid=secrets.token_hex(16)
    with st.db() as c:c.execute('INSERT INTO planning_batches(id,kind,version,revision,actor,payload,summary,status,created) VALUES(?,?,?,?,?,?,?,?,?)',(iid,kind,vid,revision,u['username'],json.dumps(payload,ensure_ascii=False),json.dumps(summary,ensure_ascii=False),'preview',now()))
    return {'id':iid,'revision':revision,**summary}

def load_batch(st,iid,u,kind):
    with st.db() as c:r=c.execute('SELECT * FROM planning_batches WHERE id=?',(iid,)).fetchone()
    if not r or r['actor']!=u['username'] or r['kind']!=kind:raise ValueError('导入预览不存在或不属于当前用户')
    from datetime import datetime
    if datetime.fromisoformat(now())-datetime.fromisoformat(r['created'])>timedelta(hours=24):raise Conflict('导入预览已过期')
    return dict(r)

@router.post('/versions/{vid}/collection/excel')
def export(vid:str,body:dict,u=Depends(api.actor)):
    st=api.get_store();v=st.version(vid);data=matrix(draft_state(st,st.read_document(v['document'])),body,u,True)
    if data['total']*len(data['periods'])>1000000:raise ValueError('导出超过 100 万格，请缩小筛选范围')
    headers=['产品编码','产品名称','门店编码','门店名称']+[p['id'] for p in data['periods']]
    rows=[[r['product_id'],r['product'],r['store_id'],r['store']]+[None if body.get('template') else r['cells'][p['id']]['value'] for p in data['periods']] for r in data['rows']]
    return file_response(styled_workbook(headers,rows,{'version':vid,'revision':v['revision'],'grain':data['grain'],'metric':data['metric'],'filters':body}),'底层填报.xlsx')

@router.post('/versions/{vid}/collection/preview')
async def preview(vid:str,file:UploadFile=File(...),u=Depends(api.writer)):
    editable(u);st=api.get_store();v=st.version(vid);s=draft_state(st,st.read_document(v['document']))
    content=await file.read(15*1024*1024+1);await file.close();wb=read_workbook(content);changes=[];errors=[]
    try:
        if '文件信息' not in wb:raise ValueError('请使用当前版本导出的填报模板')
        meta={k:json.loads(value) for k,value in wb['文件信息'].values}
        if meta['version']!=vid or meta['revision']!=v['revision']:raise Conflict('文件版本或修订号已过期')
        if meta['grain'] not in ['day','week']:raise ValueError('只有日、周文件允许导入')
        expected=matrix(s,meta['filters'],u,True);pairs={r['id'] for r in expected['rows']};times={p['id']:p for p in expected['periods']}
        it=iter(wb['数据'].values);headers=list(next(it,[]))
        if headers!=['产品编码','产品名称','门店编码','门店名称']+list(times):raise ValueError('列名或期间已更改，请重新导出模板')
        seen=set()
        for no,row in enumerate(it,2):
            if no>100001:raise ValueError('单文件最多 100000 行')
            if not any(v is not None for v in row):continue
            pid,_,sid,_=row[:4];key=str(pid)+'|'+str(sid)
            if key not in pairs or key in seen:errors.append({'row':no,'message':'门店、SKU超出导出范围或重复'});continue
            seen.add(key)
            for t,value in zip(list(times),row[4:]):
                if value is None or value=='':continue
                if times[t].get('editable') is False:errors.append({'row':no,'message':'不能修改被日期筛选截断的周'});continue
                if isinstance(value,str) and value.startswith('='):errors.append({'row':no,'message':'公式请转换为数值后导入'});continue
                changes.append({'product_id':str(pid),'store_id':str(sid),'period':t,'grain':meta['grain'],'metric':meta['metric'],'value':value})
        if not errors:
            try:changes_for(s,changes,u)
            except (ValueError,HTTPException) as exc:errors.append({'row':0,'message':str(getattr(exc,'detail',exc))})
    finally:wb.close()
    return create_batch(st,'collection',vid,v['revision'],u,changes,{'valid':not errors,'count':len(changes),'errors':errors[:200]})

@router.post('/versions/{vid}/collection/import/{iid}')
def commit_import(vid:str,iid:str,body:dict,u=Depends(api.writer)):
    st=api.get_store();b=load_batch(st,iid,u,'collection')
    if b['version']!=vid or not json.loads(b['summary'])['valid']:raise ValueError('导入预览无效')
    return commit_collection(st,vid,{**body,'revision':b['revision'],'changes':json.loads(b['payload'])},u,'collection_import')

def comparison(s,query,u,submitted=False):
    ps,ss=filtered(s,query,u);active=sorted([r for r in s['stores'] if r['active']],key=lambda r:r['id']);indices={r['id']:i for i,r in enumerate(active)};out=[]
    s={**s,'_assortment':planning_rows(s,'assortment')}
    for wi,w in enumerate(s['weeks']):
        ds=[(date.fromisoformat(w['date'])+timedelta(days=j)).isoformat() for j in range(7)]
        ds=[d for d in ds if (not query.get('start') or d>=query['start']) and (not query.get('end') or d<=query['end'])]
        if not ds:continue
        for p in ps:
            td=baseline(s,p,wi,active);ts={}
            if td:
                sm=td.get('daily_sales') or day_matrix(td['store_sales'],td['days']);ts={d:[r[j] for r in sm] for j,d in enumerate(td['dates'])}
            legacy=baseline(s,p,wi,active,False) if any(policy(s,p,d)['source']=='legacy' for d in ds) else None;ls={}
            if legacy:
                lm=legacy.get('daily_sales') or day_matrix(legacy['store_sales'],legacy['days']);ls={d:[r[j] for r in lm] for j,d in enumerate(legacy['dates'])}
            parts=partition(s,p['id'],w['id'],submitted);expected=filled=bottom=top=fallback=missing=selected=0
            sources=set()
            for r in ss:
                for d in ds:
                    if not eligible(s,p,r,d):continue
                    expected+=1;cell=parts.get(r['id']+'|'+d,{});q=ts[d][indices[r['id']]] if d in ts else 0;top+=q
                    pol=policy(s,p,d);sources.add(SOURCE_LABELS.get(pol['source'],pol['source']))
                    if 'sales' in cell:filled+=1;bottom+=cell['sales']
                    if pol['source']=='legacy':selected+=ls[d][indices[r['id']]] if d in ls else 0
                    elif pol['source']=='top_down':selected+=q
                    elif 'sales' in cell:selected+=cell['sales']
                    elif pol['missing']=='top_down':selected+=q
                    if 'sales' not in cell and pol['source']=='bottom_up':
                        missing+=1
                        if pol['missing']=='top_down':fallback+=q
            out.append({'id':p['id']+'|'+w['id'],'product_id':p['id'],'product':p['name'],'product_type':p.get('product_type','新品'),'week':w['name'],'date':w['date'],'top_down':top,'bottom_up':bottom,'selected_sales':selected,'difference':bottom-top,'expected':expected,'filled':filled,'coverage':filled/expected if expected else None,'missing':missing,'fallback':fallback,'source':' / '.join(sorted(sources))})
    return out

SOURCE_LABELS={'legacy':'原有计划','top_down':'Top-down','bottom_up':'Bottom-up'}

@router.post('/versions/{vid}/adoption/query')
def adoption_query(vid:str,body:dict,u=Depends(api.actor)):
    st=api.get_store();v=st.version(vid);s=st.read_document(v['document'])
    if not body.get('submitted'):s=draft_state(st,s)
    if body.get('config'):s['forecast_adoption']=check_policy(s,body['config'])
    return {'rows':comparison(s,body,u,body.get('submitted',False)),'config':s.get('forecast_adoption') or {'defaults':{k:{'source':'legacy','missing':'strict'} for k in ['新品','常规品']},'exceptions':[]},'submitted_at':s.get('collection',{}).get('submitted_at'),'revision':v['revision']}

@router.post('/versions/{vid}/adoption')
def adopt(vid:str,body:dict,u=Depends(api.writer)):
    editable(u);st=api.get_store()
    with st.lock:
        replay=check_revision(st,vid,body,u)
        if replay:return replay
        s=st.state(vid);old=copy.deepcopy(s.get('forecast_adoption'))
        cfg=check_policy(s,body['config'])
        if cfg!=old:config_editor(u)
        if u.get('grants') and u['role']!='admin':raise HTTPException(403,'限定门店的填报人员不能提交全盘采用，请由核心业务用户统一采用')
        s['forecast_adoption']=cfg;col=s.setdefault('collection',{});before=copy.deepcopy(col.get('submitted',{}));col['submitted']=copy.deepcopy(col.get('draft',{}));col['submitted_at']=now()
        with st.db() as c:
            heads=[dict(r) for r in c.execute("SELECT kind,document FROM business_heads WHERE kind IN ('assortment','delivery_rules','confirmed_transfers')")]
        s['planning_data']={r['kind']:r['document'] for r in heads}
        from .dual_forecast import plans
        # Validate the complete scope, including missing fallback, before any pointer changes.
        for _ in plans(s):pass
        audit=[{'entity':'forecast_adoption','before':old,'after':cfg},{'entity':'collection_submitted','before':before,'after':col['submitted']}]
        saved=st.replace_state(vid,s,u['username'],'forecast_adopt',api.optional_reason(body),body['request_id'],body['revision'],audit)
    if body.get('calculate',True):
        try:saved.update(api.calculate(vid,{'revision':saved['version']['revision']},u))
        except Exception as exc:saved['calculation_error']='采用已保存，计算未启动：'+str(exc)[:160]
    return saved

@router.post('/versions/{vid}/collection/copy')
def copy_reference(vid:str,body:dict,u=Depends(api.writer)):
    editable(u);st=api.get_store();s=draft_state(st,st.state(vid));q=body.get('filters',{});ps,ss=filtered(s,q,u);selected={r['id'] for r in ss};changes=[]
    active=sorted([r for r in s['stores'] if r['active']],key=lambda r:r['id'])
    for wi,w in enumerate(s['weeks']):
        for p in ps:
            td=baseline(s,p,wi,active)
            if not td:continue
            values=td.get('daily_sales') or day_matrix(td['store_sales'],td['days']);existing=partition(s,p['id'],w['id'])
            for i,r in enumerate(active):
                if r['id'] not in selected:continue
                for j,d in enumerate(td['dates']):
                    if not eligible(s,p,r,d):continue
                    if q.get('start') and d<q['start'] or q.get('end') and d>q['end']:continue
                    if 'sales' in existing.get(r['id']+'|'+d,{}):continue
                    changes.append({'product_id':p['id'],'store_id':r['id'],'period':d,'grain':'day','value':values[i][j]})
                    if len(changes)>300000:raise ValueError('复制范围过大，请按产品、仓库或期间分批复制')
    return commit_collection(st,vid,{**body,'changes':changes},u,'collection_copy')
