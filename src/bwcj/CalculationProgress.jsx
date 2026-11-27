import React,{useEffect,useState} from 'react';

export default function CalculationProgress({job,info,revision}){
 const [clock,setClock]=useState(Date.now());
 useEffect(()=>{const timer=setInterval(()=>setClock(Date.now()),1000);return()=>clearInterval(timer)},[]);
 if(!job)return null;
 const current=info?.id===job?info:null,p=current?.progress;
 const seconds=Math.max(0,Math.floor((clock-Date.parse(current?.created||p?.started||new Date(clock).toISOString()))/1000));
 const elapsed=seconds>=60?`${Math.floor(seconds/60)} 分 ${seconds%60} 秒`:`${seconds} 秒`;
 const changed=current?.input_changed||(current?.revision!=null&&current.revision!==revision);
 const total=p?.total,done=p?.done||0;
 return <div className="calculation-progress" role="status" aria-live="polite">
  <div className="calculation-progress-heading"><strong>{p?.label||(current?.status==='queued'?'等待计算':'正在读取计算进度')}</strong><span>已用时 {elapsed}</span></div>
  {p&&total>0&&<progress aria-label="当前阶段进度" max={total} value={Math.min(done,total)}/>}
  <div className="calculation-progress-detail"><span>{current?.revision!=null?`计算修订 ${current.revision}`:'计算任务已提交'}</span>{p&&(total>0||done>0)&&<span>{done.toLocaleString('zh-CN')}{total>0?` / ${total.toLocaleString('zh-CN')}`:''} {p.unit}</span>}</div>
  {changed&&<div className="calculation-progress-warning">计划已更新至修订 {revision}，旧任务结束后请重新计算。</div>}
 </div>;
}
