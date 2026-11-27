"""Bounded, asynchronous report cache; every result carries immutable references."""
import copy,hashlib,json,secrets,threading,time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from fastapi import APIRouter,Depends,HTTPException
from . import api
from .store import now
from .business_data import data_snapshot,rows_for
from .collection_api import styled_workbook
from .store_excel_api import file_response
from .dashboards import dc_report,fulfillment,store_alerts,accuracy

router=APIRouter(prefix='/api/v1/bwcj')
executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='bwcj-reports')
jobs=OrderedDict();lock=threading.RLock()
KINDS={'dc':'DC 仓缺货预警','fulfillment':'门店满足率','store-alerts':'门店缺货告警','accuracy':'销售预测准确率'}
LABELS={'warehouse':'仓库编码','warehouse_name':'仓库','material_id':'物料编码','material':'物料','unit':'单位','period':'期间','demand':'需求数量','closing':'期末可用库存','peak_shortage':'期间最大缺口','first_shortage':'首次缺货日期','first_warning':'首次低于安全库存','status':'状态','order_by':'最迟下单日期','store_id':'门店编码','store':'门店','fulfilled':'按期满足数量','rate':'数量满足率','shortage':'未满足数量','lines':'需求行数','full_lines':'完整满足行数','unknown':'未知行数','products':'影响产品编码','product_id':'产品编码','product':'产品','product_type':'产品分类','forecast':'预测销量','actual':'实际销量','absolute_error':'绝对误差','bias_quantity':'偏差杯数','wape':'WAPE','bias':'偏差率','observations':'有效日明细','source':'来源'}

def historical_lookup(st,heads):
    wanted={(r['date'],r['store_id'],r['product_id']) for r in rows_for(heads,'sales') if r['complete']};documents={};cache=OrderedDict()
    def get(key,cutoff,source):
        if cutoff not in documents:
            with st.db() as c:r=c.execute('SELECT document,at FROM revisions WHERE at<=? ORDER BY at DESC LIMIT 1',(cutoff+'T23:59:59.999+08:00',)).fetchone()
            documents[cutoff]=dict(r) if r else None
        ref=documents[cutoff]
        if not ref:return None
        ck=(ref['document'],source)
        if ck not in cache:
            s=st.read_document(ref['document']);values={};ps={p for d,sid,p in wanted};s={**s,'products':[p for p in s['products'] if p['id'] in ps]}
            if source=='bottom_up':
                from .dual_forecast import partition
                for p in s['products']:
                    for w in s['weeks']:
                        for coord,cell in partition(s,p['id'],w['id'],True).items():
                            sid,d=coord.split('|');k=(d,sid,p['id'])
                            if k in wanted and 'sales' in cell:values[k]=cell['sales']
            else:
                if source=='top_down':
                    s={k:v for k,v in s.items() if k not in ['forecast_adoption','collection']};s['products']=[{**p,'forecast_source':'rule'} for p in s['products']]
                from .engine import allocation,daily_totals
                for r in allocation(s,daily_totals(s)):
                    k=(r['date'],r['store_id'],r['product_id'])
                    if k in wanted:values[k]=r['sales']
            cache[ck]=values
            while len(cache)>2:cache.popitem(last=False)
        value=cache[ck].get(key)
        return {'quantity':value,'issued_at':ref['at'][:10],'document':ref['document']} if value is not None else None
    return get

def run(jid,st,v,heads,kind,q,u):
    with lock:jobs[jid]['status']='running'
    started=time.perf_counter()
    try:
        result=st.read_document(v['result_document']) if v['result_document'] else None
        s=st.read_document(result['source_document']) if result and result.get('source_document') and kind!='accuracy' else st.read_document(v['document'])
        if kind!='accuracy' and (not result or not result.get('ready')):raise ValueError('请先完成当前版本的计划计算')
        if kind=='dc':data=dc_report(s,result,heads,q,u)
        elif kind=='fulfillment':data=fulfillment(s,result,heads,q,u)
        elif kind=='store-alerts':data=store_alerts(s,result,heads,q,u)
        else:data=accuracy(s,heads,q,u,historical_lookup(st,heads))
        if len(data['rows'])>500000:raise ValueError('明细超过 50 万行，请按仓库、物料或期间缩小范围')
        priority={'缺货':0,'预计缺货':0,'供货风险':1,'未满足':1,'低于安全库存':2,'数据待补充':3,'库存待补充':3,'已满足':4,'充足':4}
        data['rows'].sort(key=lambda r:(priority.get(r.get('status'),5),r.get('period',''),r.get('id','')))
        data.update(kind=kind,title=KINDS[kind],total=len(data['rows']),result_document=v['result_document'],source_document=result.get('source_document') if result else None,calculated_at=result.get('calculated_at') if result else None,business_revisions={k:r['revision'] for k,r in heads.items()},stale=v['revision']!=v['result_revision'],filters=q,generated_at=now(),duration=round(time.perf_counter()-started,2))
        with lock:jobs[jid].update(status='completed',data=data)
    except Exception as exc:
        with lock:jobs[jid].update(status='failed',error=str(exc) if isinstance(exc,ValueError) else '报表计算失败：'+type(exc).__name__)

@router.post('/versions/{vid}/dashboards/{kind}')
def start(vid:str,kind:str,body:dict,u=Depends(api.actor)):
    if kind not in KINDS:raise ValueError('报表类型无效')
    allowed={'grain','basis','mode','start','end','warehouse','material','product','product_type','company','region','q','source','lag','asof'}
    if set(body)-allowed:raise ValueError('报表查询字段无效')
    if body.get('grain','week') not in ['day','week','month','quarter','year'] or body.get('basis','firm') not in ['firm','planned'] or body.get('mode','plan') not in ['plan','actual']:raise ValueError('报表口径无效')
    if body.get('start') and body.get('end') and body['start']>body['end']:raise ValueError('开始日期不能晚于结束日期')
    # Client cannot make future actuals look closed; business timezone is explicit.
    body={**body,'asof':min(str(body.get('asof') or now()[:10]),now()[:10])}
    st=api.get_store();v=st.version(vid);heads=data_snapshot(st)
    key=hashlib.sha256(json.dumps([v['document'],v['result_document'],heads,kind,body,u],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    with lock:
        for jid,j in jobs.items():
            if j['key']==key and j['status']!='failed':return {'job_id':jid,'status':j['status']}
        if sum(j['status'] in ['queued','running'] for j in jobs.values())>=4:raise HTTPException(429,'报表任务较多，请等待当前任务完成')
        while len(jobs)>=6:
            old=next((k for k,j in jobs.items() if j['status'] in ['completed','failed']),None)
            if not old:break
            jobs.pop(old)
        jid=secrets.token_hex(16);jobs[jid]={'key':key,'owner':u['username'],'status':'queued','created':now()}
    executor.submit(run,jid,st,v,heads,kind,body,u)
    return {'job_id':jid,'status':'queued'}

def owned(jid,u):
    with lock:j=jobs.get(jid)
    if not j:raise HTTPException(404,'报表缓存已过期，请重新查询')
    if j['owner']!=u['username']:raise HTTPException(403,'无权读取此报表任务')
    return j

@router.get('/dashboard-jobs/{jid}')
def poll(jid:str,page:int=1,size:int=50,u=Depends(api.actor)):
    j=owned(jid,u);out={k:j.get(k) for k in ['status','created','error']}
    if j['status']=='completed':
        d=j['data'];size=min(100,max(1,size));page=min(max(1,page),max(1,(len(d['rows'])+size-1)//size))
        out['data']={**d,'rows':d['rows'][(page-1)*size:page*size],'page':page,'size':size}
    return out

@router.get('/dashboard-jobs/{jid}/excel')
def export(jid:str,u=Depends(api.actor)):
    j=owned(jid,u)
    if j['status']!='completed':raise ValueError('请等待报表计算完成')
    data=j['data'];keys=[k for k in LABELS if any(k in r for r in data['rows'])]
    return file_response(styled_workbook([LABELS[k] for k in keys],[[r.get(k) for k in keys] for r in data['rows']],{'filters':data['filters'],'result_document':data['result_document'],'business_revisions':data['business_revisions']}),data['title']+'.xlsx')
