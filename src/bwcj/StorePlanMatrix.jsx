import {usesBottomUp} from './DualShared';
import {formatNumber,inputNumber} from './numberFormat';
import React,{useState,useEffect,useRef} from 'react';
import {api} from './api';
import StorePlanExcel from './StorePlanExcel';

const fmt=formatNumber;
const empty={periods:[],rows:[],totals:{},page_totals:{},total:0,page:1};
export default function StorePlan({ws,vid,tick,notify,confirmChanges,canEdit:baseCanEdit,navigate,busy,Pager,Grain,Warehouse,user,reload,setJob,setBusy,Modal,Field,Table}){
 const [product,setProduct]=useState(ws.state.products[0]?.id||''),[grain,setGrain]=useState('week'),[metric,setMetric]=useState('stock');
 const [company,setCompany]=useState(''),[warehouse,setWarehouse]=useState(''),[region,setRegion]=useState(''),[q,setQ]=useState(''),[page,setPage]=useState(1);
 const canEdit=entity=>baseCanEdit(entity,product);
 const preference=`bwcj:store-page-size:${user.username}`;
 const [size,setSize]=useState(()=>{try{const value=Number(localStorage.getItem(preference));return [10,50,100].includes(value)?value:50}catch{return 50}});
 const draftRevision=useRef(null);
 const [data,setData]=useState(empty),[loading,setLoading]=useState(true),[failed,setFailed]=useState(false),[draft,setDraft]=useState({}),[range,setRange]=useState({from:'',to:''});
 const dirty=Object.keys(draft).length>0;const generation=useRef(0);const grid=useRef();const lastSearch=useRef(q);
 useEffect(()=>{window.bwcjDirty=dirty;const guard=e=>{if(dirty){e.preventDefault();e.returnValue=''}};addEventListener('beforeunload',guard);return()=>{window.bwcjDirty=false;removeEventListener('beforeunload',guard)}},[dirty]);

 useEffect(()=>{
  const id=++generation.current,controller=new AbortController();setLoading(true);setFailed(false);
  const delay=q!==lastSearch.current&&q?120:0;lastSearch.current=q;
  const timer=setTimeout(()=>api(`/versions/${vid}/store-plan-matrix?`+new URLSearchParams({product,grain,company,warehouse,region,q,page,size,from_period:range.from,to_period:range.to}),{signal:controller.signal}).then(result=>{if(id===generation.current){setData(result);if(result.page!==page)setPage(result.page)}}).catch(e=>{if(e.name!=='AbortError'&&id===generation.current){setFailed(true);notify(e.message,true)}}).finally(()=>{if(id===generation.current)setLoading(false)}),delay);
  return()=>{clearTimeout(timer);controller.abort();generation.current++};
 },[vid,tick,product,grain,company,warehouse,region,q,page,size,range.from,range.to]);
 const revisionConflict=dirty&&draftRevision.current!==data.revision;
 const changeFilter=(setter,value)=>{if(dirty&&!confirm('尚有未保存的修改，是否放弃？'))return;setDraft({});setter(value);setPage(1)};
 const changeGrain=value=>{if(dirty&&!confirm('尚有未保存的修改，是否放弃？'))return;setDraft({});setGrain(value);setPage(1);const start=ws.state.weeks[0]?.date;setRange(value==='day'&&start?{from:start,to:new Date(new Date(start+'T00:00:00Z').getTime()+13*86400000).toISOString().slice(0,10)}:{from:'',to:''});if(grid.current)grid.current.scrollLeft=0};
 const periods=data.periods.filter((p,i)=>range.from?p.id>=range.from:true).filter(p=>range.to?p.id<=range.to:true);
 const visible=periods;
 const showInputs=grain==='week'&&metric==='stock'&&canEdit('overrides');
 const editable=showInputs&&!loading&&!failed&&!busy&&!revisionConflict;
 const keyFor=(row,p)=>`${p.week_id}|${product}|${row.id}`;
 const update=(row,p,value)=>{if(!dirty)draftRevision.current=data.revision;const key=keyFor(row,p);setDraft(old=>{const next={...old};if(value!==''&&Number(value)===row.cells[p.id]?.stock)delete next[key];else next[key]={id:key,store:row.id,period:p.id,value};return next})};
 const restore=(row,p)=>{if(!dirty)draftRevision.current=data.revision;setDraft(old=>({...old,[keyFor(row,p)]:{id:keyFor(row,p),store:row.id,period:p.id,delete:true}}))};
 const normalize=(row,p)=>{const key=keyFor(row,p);const item=draft[key];if(item&&!item.delete&&item.value!==''&&Number.isFinite(Number(item.value))&&Number(item.value)>=0)update(row,p,String(Math.ceil(Number(item.value))))};
 const save=()=>{
  const values=Object.values(draft);
  if(values.some(d=>!d.delete&&(d.value===''||!Number.isSafeInteger(Math.ceil(Number(d.value)))||Number(d.value)<0))){notify('备货杯数必须是有效的非负数，清空后请填写数值或取消修改',true);return}
  confirmChanges(values.map(d=>d.delete?{entity:'overrides',id:d.id,delete:true}:{entity:'overrides',id:d.id,values:{value:Math.ceil(Number(d.value))}}),'保存门店分摊',{revision:draftRevision.current,onSaved:()=>setDraft({})});
 };
 const sum=(cells)=>{const values=visible.map(p=>cells[p.id]?.[metric]).filter(v=>v!=null);return values.length?values.reduce((a,b)=>a+b,0):null};
 const pendingPeriod=p=>metric==='stock'&&Object.values(draft).some(d=>d.period===p.id);
 const query={product,grain,metric,company,warehouse,region,q,from_period:range.from,to_period:range.to};
 return <>
  <div className="toolbar matrix-filters">
   <select aria-label="产品" value={product} onChange={e=>changeFilter(setProduct,e.target.value)}>{ws.state.products.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select>
   <Grain value={grain} onChange={changeGrain}/>
   <select aria-label="杯数指标" value={metric} onChange={e=>changeFilter(setMetric,e.target.value)}><option value="stock">备货杯数</option><option value="sales">销售杯数</option></select>
   <select aria-label="子公司" value={company} onChange={e=>changeFilter(setCompany,e.target.value)}><option value="">全部子公司</option>{ws.companies.map(x=><option key={x}>{x}</option>)}</select>
   <Warehouse ws={ws} value={warehouse} onChange={value=>changeFilter(setWarehouse,value)}/>
   <select aria-label="区域" value={region} onChange={e=>changeFilter(setRegion,e.target.value)}><option value="">全部区域</option>{ws.regions.map(x=><option key={x}>{x}</option>)}</select>
   <input aria-label="搜索门店" placeholder="搜索门店" value={q} onChange={e=>changeFilter(setQ,e.target.value)}/>
  </div>
  <div className="toolbar matrix-actions">
   <select aria-label="开始期间" value={range.from} onChange={e=>setRange(r=>({from:e.target.value,to:r.to&&r.to<e.target.value?'':r.to}))}><option value="">起始期间</option>{data.periods.map(p=><option key={p.id} value={p.id}>{p.label}{grain==='week'?' · '+p.start:''}</option>)}</select>
   <select aria-label="结束期间" value={range.to} onChange={e=>setRange(r=>({...r,to:e.target.value}))}><option value="">结束期间</option>{data.periods.filter(p=>!range.from||p.id>=range.from).map(p=><option key={p.id} value={p.id}>{p.label}{grain==='week'?' · '+p.start:''}</option>)}</select>
   <select aria-label="调整方式" disabled={!canEdit('allocation_mode')||busy} value={ws.state.allocation_mode} onChange={e=>{if(dirty&&!confirm('尚有未保存的修改，是否放弃？'))return;setDraft({});confirmChanges([{entity:'allocation_mode',values:{value:e.target.value}}],'更改调整方式')}}><option value="additive">单店调整同步总量</option><option value="fixed">锁定总量重新分摊</option></select>
   <div className="spacer"/>{usesBottomUp(ws.state,product)&&<button onClick={()=>navigate('collection')}>底层填报</button>}{dirty&&<span className="tag amber">未保存 {Object.keys(draft).length} 格</span>}
   <StorePlanExcel {...{vid,user,query,notify,reload,setJob,setBusy,Modal,Field,Table}} disabled={loading||failed||dirty||busy||!data.total} editable={grain==='week'&&metric==='stock'&&canEdit('overrides')} />
   <button disabled={!dirty||busy} onClick={()=>setDraft({})}>取消修改</button>
   <button className="primary" disabled={!dirty||busy||loading||failed||revisionConflict||!canEdit('overrides')} onClick={save}>保存修改</button>
  </div>
  {revisionConflict&&<div className="alert">版本已更新，请取消当前修改后重新维护</div>}
  <div className={'matrix-scroll'+(loading?' matrix-loading':'')} ref={grid} aria-busy={loading}>
   {failed?<div className="empty">数据加载失败，请刷新后重试</div>:<table className="store-matrix" aria-label="门店杯数计划">
    <thead><tr><th className="store-code">门店编码</th><th className="store-name">门店名称</th><th>子公司</th><th>供货仓</th>{visible.map(p=><th key={p.id} className="number" title={`${p.start} 至 ${p.end}`} scope="col">{p.label}{grain==='week'&&<><br/>{p.start.slice(5)}</>}</th>)}<th className="number">合计</th></tr></thead>
    <tbody>{data.rows.map(row=><tr key={row.id}><td className="store-code">{row.id}</td><td className="store-name" title={row.name}>{row.name}</td><td>{row.company}</td><td>{row.warehouse}</td>{visible.map(p=>{const cell=row.cells[p.id],pending=draft[keyFor(row,p)],isPending=!!pending&&metric==='stock';return <td key={p.id} className={'number matrix-cell'+(isPending?' pending':cell?.adjusted&&metric==='stock'?' adjusted':'')}>
     {cell==null?'—':isPending&&pending.delete?<span>待恢复</span>:showInputs?<input aria-label={`${row.id} ${p.label} 备货杯数`} type="number" min="0" step="1" disabled={!editable} value={pending?pending.value:Number.isInteger(cell.stock)?cell.stock:inputNumber(cell.stock)} onChange={e=>update(row,p,e.target.value)} onBlur={()=>normalize(row,p)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();const inputs=Array.from(grid.current.querySelectorAll('input'));inputs[inputs.indexOf(e.currentTarget)+1]?.focus()}}}/>:fmt(cell[metric])}
     {showInputs&&cell?.adjusted&&!pending?.delete&&<button className="cell-restore" disabled={!editable} aria-label={`恢复 ${row.id} ${p.label} 系统分摊`} title="恢复系统分摊" onClick={()=>restore(row,p)}>↶</button>}
    </td>})}<td className="number">{Object.values(draft).some(d=>d.store===row.id)&&metric==='stock'?'待保存':fmt(sum(row.cells))}</td></tr>)}</tbody>
    <tfoot>{[['page_totals','本页合计'],['totals','筛选合计']].map(([key,label])=><tr key={key}><th className="matrix-total-label" colSpan="2">{label}</th><td colSpan="2"/>{visible.map(p=><td className="number" key={p.id}>{pendingPeriod(p)?'待保存':fmt(data[key][p.id]?.[metric])}</td>)}<td className="number">{dirty&&metric==='stock'?'待保存':fmt(sum(data[key]))}</td></tr>)}</tfoot>
   </table>}
   {!loading&&!failed&&!data.rows.length&&<div className="empty">暂无匹配门店</div>}
  </div>
  <Pager total={data.total} page={page} size={size} disabled={loading||busy} onSizeChange={value=>{setSize(value);setPage(1);try{localStorage.setItem(preference,String(value))}catch{}grid.current?.scrollTo({top:0})}} setPage={value=>{setPage(value);grid.current?.scrollTo({top:0})}} unit="家门店"/>
 </>;
}
