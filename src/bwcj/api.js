import {inputNumber} from './numberFormat';
export async function api(path, options={}) {
  const response=await fetch('/api/v1/bwcj'+path,{credentials:'same-origin',...options,headers:{'Content-Type':'application/json',...(options.headers||{})},body:options.body===undefined?undefined:JSON.stringify(options.body)});
  const data=await response.json().catch(()=>({detail:'服务返回格式异常'}));
  if(!response.ok){const e=new Error(typeof data.detail==='string'?data.detail:'输入内容不合法');e.status=response.status;throw e;}
  return data;
}
export const post=(path,body,options={})=>api(path,{...options,method:'POST',body});
export const requestId=()=>crypto.randomUUID();
export function exportCsv(name,columns,rows){
  const safe=value=>{let s=String(typeof value==='number'?inputNumber(value):value??'');if(/^[=+@\-]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};
  const text='\ufeff'+[columns.map(c=>safe(c.label)),...rows.map(r=>columns.map(c=>safe(c.export?c.export(r):r[c.key])))].map(r=>r.join(',')).join('\r\n');
  const url=URL.createObjectURL(new Blob([text],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=name+'.csv';a.click();URL.revokeObjectURL(url);
}
