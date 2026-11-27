// Presentation only. Never use these helpers in planning or persistence payloads.
const numberFormatter=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2});
export function formatNumber(value){
  if(value===null||value===undefined||value==='')return '—';
  const numeric=Number(value);
  if(!Number.isFinite(numeric))return '—';
  const formatted=numberFormatter.format(numeric);
  return /^-0(?:\.0+)?$/.test(formatted)?'0':formatted;
}
export const formatPercent=value=>value===null||value===undefined||value===''?'—':formatNumber(Number(value)*100)+'%';
export const inputNumber=value=>{const formatted=formatNumber(value);return formatted==='—'?'':Number(formatted.replaceAll(',',''));};
export const numericCell=value=>typeof value==='number'?formatNumber(value):value;
export const auditValue=value=>typeof value==='number'?formatNumber(value):value&&typeof value==='object'?JSON.stringify(value,(_,v)=>typeof v==='number'?inputNumber(v):v):String(value??'—');
