import React,{useState,useEffect,useRef} from 'react';
import {api,post,requestId} from './api';

async function download(url,name){
 const response=await fetch(url,{credentials:'same-origin'});
 if(!response.ok){const error=await response.json().catch(()=>({}));throw new Error(error.detail||'文件生成失败')}
 const blob=await response.blob(),href=URL.createObjectURL(blob),link=document.createElement('a');
 link.href=href;link.download=name;document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(href),1000);
}

export default function StorePlanExcel({vid,user,query,disabled,editable,notify,reload,setJob,setBusy,Modal,Field,Table}){
 const storageKey=`bwcj:store-import:${user.username}:${vid}`;
 const [open,setOpen]=useState(false),[batch,setBatch]=useState(null),[reading,setReading]=useState(false),[running,setRunning]=useState(false);
 const [downloading,setDownloading]=useState(false),[error,setError]=useState(''),[reason,setReason]=useState(''),[task,setTask]=useState(null);
 const sequence=useRef(0),request=useRef(requestId());
 const writeTask=value=>{try{if(value)localStorage.setItem(storageKey,JSON.stringify(value));else localStorage.removeItem(storageKey)}catch{}};
 useEffect(()=>{try{const value=JSON.parse(localStorage.getItem(storageKey));if(value?.id){request.current=value.requestId;setTask(value.id);setRunning(true)}}catch{}},[storageKey]);
 useEffect(()=>{
  if(!task)return;
  let stopped=false,timer;setBusy(true);setRunning(true);
  const poll=async()=>{
   try{
    const value=await api(`/versions/${vid}/store-imports/${task}`);if(stopped)return;setBatch(value);
    if(value.status==='completed'){
     writeTask(null);setTask(null);setRunning(false);setBusy(false);setOpen(false);
     if(value.result?.job_id)setJob(value.result.job_id);
     try{await reload()}catch{}
     notify(`已导入 ${value.result?.counts?.stores||0} 家门店、${value.result?.counts?.updated||0} 个单元格`);
     if(value.result?.calculation_error)notify(value.result.calculation_error,true);
     return;
    }
    if(['failed','invalid','preview'].includes(value.status)){
     writeTask(null);setTask(null);setRunning(false);setBusy(false);setOpen(true);
     if(value.status==='failed')setError(value.error||'导入失败，请重新上传');return;
    }
   }catch(e){if(stopped)return;setError('暂时无法读取批次状态，正在重试');}
   timer=setTimeout(poll,1500);
  };poll();return()=>{stopped=true;clearTimeout(timer);setBusy(false)};
 },[task,vid]);
 useEffect(()=>()=>{sequence.current++},[]);
 const exportFile=async(template=false)=>{
  setDownloading(true);
  try{await download(`/api/v1/bwcj/versions/${vid}/store-plan/excel?`+new URLSearchParams({...query,template}),`门店预测_${template?'导入模板':query.metric==='stock'?'备货杯数':'销售杯数'}_${vid}_${query.product}.xlsx`)}
  catch(e){notify(e.message,true)}finally{setDownloading(false)}
 };
 const upload=async file=>{
  const current=++sequence.current;setBatch(null);setError('');request.current=requestId();
  if(!file)return;
  if(!/\.xlsx$/i.test(file.name)||file.size>10*1024*1024){setError('请选择不超过 10 MB 的 .xlsx 文件');return}
  setReading(true);
  try{
   const body=new FormData();body.append('file',file);
   const params={...query};delete params.grain;delete params.metric;
   const response=await fetch(`/api/v1/bwcj/versions/${vid}/store-imports/preview?`+new URLSearchParams(params),{method:'POST',credentials:'same-origin',body});
   const value=await response.json();if(!response.ok)throw new Error(value.detail||'文件校验失败');
   if(current===sequence.current)setBatch(value);
  }catch(e){if(current===sequence.current)setError(e.message)}finally{if(current===sequence.current)setReading(false)}
 };
 const commit=async()=>{
  if(!batch||batch.status!=='preview'||!batch.preview.counts.updated)return;
  setRunning(true);setBusy(true);setError('');writeTask({id:batch.id,requestId:request.current});
  try{
   await post(`/versions/${vid}/store-imports/${batch.id}/commit`,{revision:batch.revision,request_id:request.current,reason});
   setTask(batch.id);
  }catch(e){
   setError(e.message);
   if(e.status>=400&&e.status<500){writeTask(null);setRunning(false);setBusy(false);setBatch(old=>({...old,status:'invalid'}))}
   else setTask(batch.id);
  }
 };
 const p=batch?.preview,counts=p?.counts;
 return <>
  <button disabled={disabled||downloading||running||query.grain!=='week'||query.metric!=='stock'} onClick={()=>exportFile(true)}>下载模板</button>
  <button disabled={disabled||running||!editable} onClick={()=>{setBatch(null);setError('');setReason('');setOpen(true)}}>Excel 导入</button>
  <button disabled={disabled||downloading||running} onClick={()=>exportFile(false)}>{downloading?'生成文件中…':'Excel 导出'}</button>
  {running&&<button className="link" onClick={()=>setOpen(true)}>正在入库…</button>}
  {open&&<Modal title="导入门店预测" wide onClose={()=>{if(!reading)setOpen(false)}} onSave={commit} busy={running} saveLabel="确认导入" saveDisabled={reading||batch?.status!=='preview'||!p?.valid||!counts?.updated}>
   <div className="actions import-file-actions"><input type="file" aria-label="选择门店预测文件" accept=".xlsx" disabled={running||reading} onChange={e=>upload(e.target.files?.[0])}/><button disabled={running||downloading} onClick={()=>exportFile(true)}>下载模板</button></div>
   {reading&&<div className="import-status" role="status">正在校验文件…</div>}
   {running&&<div className="import-status" role="status">{batch?.status==='queued'?'等待入库':'正在保存至数据库…'}</div>}
   {error&&<div className="alert" role="alert">{error}</div>}
   {p&&<>
    <div className="import-summary" role="status"><span>文件门店 {counts.rows.toLocaleString()}</span><span>修改门店 {counts.stores.toLocaleString()}</span><span>修改单元格 {counts.updated.toLocaleString()}</span><span>向上取整 {counts.rounded.toLocaleString()}</span><span className={'tag '+(p.valid?'green':'red')}>{p.valid?(counts.updated?'校验通过':'数据无变化'):`校验失败 · ${p.error_count} 项`}</span></div>
    {counts.outside_stores>0&&<div className="alert">锁定总量重新分摊将同时调整筛选范围外的 {counts.outside_stores.toLocaleString()} 家门店</div>}
    {!p.valid&&<><div className="actions"><button onClick={()=>download(`/api/v1/bwcj/versions/${vid}/store-imports/${batch.id}/errors`,'门店预测导入问题.xlsx').catch(e=>notify(e.message,true))}>下载问题清单</button></div><Table columns={[{key:'row',label:'Excel 行号'},{key:'field',label:'期间 / 字段'},{key:'message',label:'问题',wrap:true}]} rows={p.errors} rowKey="error"/></>}
    {!!p.rows.length&&<><h3>修改预览{counts.updated>100?'（前 100 格）':''}</h3><Table columns={[{key:'row',label:'Excel 行号'},{key:'store',label:'门店编码'},{key:'name',label:'门店名称'},{key:'period',label:'期间'},{key:'before',label:'原杯数',number:true},{key:'after',label:'导入杯数',number:true}]} rows={p.rows} rowKey="preview"/></>}
    {!!p.impacts.length&&<><h3>全盘备货杯数</h3><Table columns={[{key:'period',label:'期间'},{key:'before',label:'导入前',number:true},{key:'after',label:'导入后',number:true},{key:'difference',label:'变化量',number:true}]} rows={p.impacts} rowKey="period"/></>}
   </>}
   <div className="reason"><Field label="修改原因（选填）"><textarea value={reason} disabled={running} onChange={e=>setReason(e.target.value)}/></Field></div>
  </Modal>}
 </>;
}
