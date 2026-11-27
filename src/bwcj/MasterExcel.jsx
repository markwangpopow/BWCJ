import {formatNumber,formatPercent} from './numberFormat';
import React, {useEffect, useRef, useState} from 'react';
import {schemas} from './schema';

export const excelEntities = ['products','recipes','bom','materials','warehouses','stores','suppliers'];

async function responseError(response) {
  const data = await response.json().catch(() => ({}));
  throw new Error(typeof data.detail === 'string' ? data.detail : '文件处理失败，请重试');
}

export async function downloadMasterExcel(vid, entity, template = false, q = '') {
  const response = await fetch(`/api/v1/bwcj/versions/${vid}/master/${entity}/excel?` + new URLSearchParams({template, q}), {credentials:'same-origin'});
  if (!response.ok) await responseError(response);
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `${schemas[entity].title}${template ? '导入模板' : '主数据'}_${vid}.xlsx`;
  document.body.appendChild(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function MasterExcelActions({vid, entity, q, canEdit, setModal, notify}) {
  const [downloading, setDownloading] = useState(false);
  const download = async template => {
    setDownloading(true);
    try {await downloadMasterExcel(vid, entity, template, q)}
    catch (error) {notify(error.message, true)}
    finally {setDownloading(false)}
  };
  return <>
    <button disabled={downloading} onClick={() => download(true)}>下载模板</button>
    <button disabled={!canEdit(entity)} onClick={() => setModal({kind:'master-import',entity})}>Excel 导入</button>
    <button disabled={downloading} onClick={() => download(false)}>{downloading ? '生成文件中…' : 'Excel 导出'}</button>
  </>;
}

export function MasterExcelImport({modal, vid, submit, setModal, notify, busy, Modal, Field, Table}) {
  const [preview, setPreview] = useState(null), [reading, setReading] = useState(false);
  const [error, setError] = useState(''), [reason, setReason] = useState('');
  const [fileName, setFileName] = useState('');
  const sequence = useRef(0);
  useEffect(() => () => {sequence.current += 1}, []);
  const entity = modal.entity;
  const upload = async file => {
    const current = ++sequence.current;
    setPreview(null); setError(''); setFileName(file?.name || '');
    if (!file) {setReading(false); return}
    if (!/\.(xlsx|csv)$/i.test(file.name) || file.size > 10 * 1024 * 1024) {
      setReading(false); setError('请选择不超过 10 MB 的 .xlsx 或 .csv 文件'); return;
    }
    setReading(true);
    try {
      const data = new FormData(); data.append('file', file);
      const response = await fetch(`/api/v1/bwcj/versions/${vid}/master/${entity}/preview`, {method:'POST',credentials:'same-origin',body:data});
      if (!response.ok) await responseError(response);
      const result = await response.json();
      if (sequence.current === current) setPreview(result);
    } catch (error) {if (sequence.current === current) setError(error.message)}
    finally {if (sequence.current === current) setReading(false)}
  };
  const save = async () => {
    if (reading || busy || !preview?.valid || !preview.changes.length) return;
    try {await submit(preview.changes, reason, {revision:preview.revision})}
    catch (error) {setError(error.message); if (/版本|刷新|冻结/.test(error.message)) setPreview(null)}
  };
  return <Modal title={`导入${schemas[entity].title}`} wide onClose={() => {if (!busy) setModal(null)}}
    onSave={save} busy={busy} saveDisabled={reading || !preview?.valid || !preview?.changes.length} saveLabel="确认导入">
    <div className="actions" style={{marginBottom:20}}>
      <input type="file" aria-label="选择导入文件" accept=".xlsx,.csv" disabled={busy} onChange={e => upload(e.target.files?.[0])}/>
      <button onClick={() => downloadMasterExcel(vid,entity,true).catch(e => notify(e.message,true))}>下载模板</button>
    </div>
    {reading && <div role="status">正在校验 {fileName}…</div>}
    {error && <div className="tag red" role="alert" style={{marginBottom:16,whiteSpace:'normal'}}>{error}</div>}
    {preview && <>
      <div className="actions" role="status" style={{marginBottom:20,flexWrap:'wrap'}}>
        <span>共 {preview.total.toLocaleString()} 条</span><span>新增 {preview.new.toLocaleString()} 条</span>
        <span>更新 {preview.updated.toLocaleString()} 条</span><span>无变化 {preview.unchanged.toLocaleString()} 条</span>
        <span className={'tag '+(preview.valid ? 'green' : 'red')}>{preview.valid ? (preview.changes.length ? '校验通过' : '数据与当前版本一致') : `校验失败 · ${preview.errors.length} 项`}</span>
      </div>
      {!preview.valid && <Table columns={[{key:'row',label:'Excel 行号'},{key:'field',label:'字段'},{key:'message',label:'问题',wrap:true}]} rows={preview.errors} rowKey="error"/>}
      <h3 style={{marginTop:24}}>数据预览{preview.total > 20 ? '（前 20 条）' : ''}</h3>
      <Table columns={[{key:'row',label:'Excel 行号'},{key:'action',label:'处理方式'},{key:'id',label:'编码'},...schemas[entity].fields.map(field => ({key:field.key,label:field.label,render:row => {
        const value = row.values?.[field.key];
        if (value === null || value === undefined || value === '') return '—';
        if (field.type === 'bool' && typeof value === 'boolean') return value ? '是' : '否';
        if (field.type === 'percent' && typeof value === 'number') return formatPercent(value);
        return typeof value === 'number' ? formatNumber(value) : String(value);
      }}))]} rows={preview.rows} rowKey="row"/>
    </>}
    <div style={{marginTop:24}}><Field label="修改原因（选填）"><textarea value={reason} disabled={busy} onChange={e => setReason(e.target.value)}/></Field></div>
  </Modal>;
}
