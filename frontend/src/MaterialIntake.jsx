import SupplierFilePicker from './SupplierFilePicker';
import {useSupplierText} from './SupplierLanguage';
import React,{useEffect,useRef,useState} from 'react';
import {api,percentFromPpm} from './domain';
import {Btn,ErrorText,Field} from './ui';

export async function uploadPdf(url,file,metadata,signal) {
  const issue=pdfIssue(file);
  if(issue)throw Error(issue);
  const query=new URLSearchParams({filename:file.name,size:String(file.size)});
  const form=new FormData();
  form.append('file',file,file.name);
  if(metadata)form.append('metadata',JSON.stringify(metadata));
  return api(url+'?'+query,form,signal);
}

const staged=new WeakMap();
export function stagePdf(file) {
  if(!staged.has(file)) {
    const result=uploadPdf('/api/material-intake/pdf',file);
    staged.set(file,result);
    result.catch(()=>staged.delete(file));
  }
  return staged.get(file);
}

export function pdfIssue(file) {
  if(!file?.size||!file.name.toLowerCase().endsWith('.pdf'))return '请上传有效的 PDF 文件。';
  if(file.size>20*1024*1024)return file.name+' 超过单件 20 MB，请重新选择。';
  return '';
}

let storePromise;
function scratchStore(){
  if(!storePromise) storePromise=new Promise((resolve,reject)=>{
    const req=indexedDB.open('gpcm-material-drafts',1);
    req.onupgradeneeded=()=>req.result.createObjectStore('forms');
    req.onsuccess=()=>resolve(req.result);
    req.onerror=()=>{storePromise=null;reject(req.error);};
  });
  return storePromise;
}
async function scratch(key,action,value) {
  const db=await scratchStore();
  return new Promise((resolve,reject)=>{
    const tx=db.transaction('forms',action==='get'?'readonly':'readwrite'),store=tx.objectStore('forms');
    const req=action==='put'?store.put(value,key):store[action](key);
    tx.oncomplete=()=>resolve(req.result);
    tx.onabort=()=>reject(tx.error);
    tx.onerror=()=>reject(tx.error);
  });
}
export async function clearLegacySupplierDrafts(name,supplier) {
  if(!name||!supplier)return;
  try {
    const db=await scratchStore();
    const prefix=JSON.stringify([name,supplier]).slice(0,-1)+',';
    const tx=db.transaction('forms','readwrite');
    tx.objectStore('forms').delete(IDBKeyRange.bound(prefix,prefix+'\uffff'));
    await new Promise((resolve,reject)=>{
      tx.oncomplete=resolve;tx.onabort=()=>reject(tx.error);
    });
  }catch{/* Supplier forms do not use this database, including when storage is unavailable. */}
}
export function useAutoDraft(key,snapshot,restore) {
  const [loaded,setLoaded]=useState(false),[message,setMessage]=useState(''),saved=useRef(false);
  const snapshotRef=useRef(snapshot),callback=useRef(restore),last=useRef(null);
  snapshotRef.current=snapshot;callback.current=restore;
  useEffect(()=>{
    if(key===null)return;
    let active=true;
    setLoaded(false);saved.current=false;
    scratch(key,'get').then(value=>{
      if(!active)return;
      if(value){callback.current(value);setMessage('已恢复上次在此浏览器暂存的填写内容。');}
      last.current=snapshotRef.current;
    }).catch(()=>{if(active)setMessage('此浏览器无法自动暂存，请使用保存草稿。');})
      .finally(()=>{if(active)setLoaded(true);});
    return ()=>{active=false;};
  },[key]);
  useEffect(()=>{
    if(key===null||!loaded||saved.current||snapshot===last.current)return;
    last.current=snapshot;
    let active=true;
    scratch(key,'put',snapshot).then(()=>{if(active)setMessage('已在此浏览器自动暂存，离开后可继续。');})
      .catch(()=>{if(active)setMessage('浏览器暂存失败，请点击保存草稿。');});
    return ()=>{active=false;};
  },[loaded,key,snapshot]);
  return {loaded:key===null||loaded,message:key===null?'':message,clear:async()=>{
    if(key===null)return;
    saved.current=true;try{await scratch(key,'delete');}catch{/* Server save succeeded. */}
  }};
}

export function IngredientImport({materials,supplier,remember,append}) {
  const t=useSupplierText();
  const [paste,setPaste]=useState(''),[source,setSource]=useState(''),[err,setErr]=useState(''),[busy,setBusy]=useState(false);
  const run=async fn=>{setErr('');setBusy(true);try{await fn();}catch(e){setErr(e.message);}finally{setBusy(false);}};
  async function apply(input) {
    const result=await api('/api/material-intake/components',input);
    remember(result.chemicals);append(result.rows);
  }
  async function upload(file){
    if(!file||!file.name.toLowerCase().endsWith('.xlsx')||file.size>4*1024*1024)throw Error('请选择不超过 4 MB 的 .xlsx 成分模板。');
    const bytes=new Uint8Array(await file.arrayBuffer());
    const chunks=[];for(let i=0;i<bytes.length;i+=8190)chunks.push(btoa(String.fromCharCode(...bytes.subarray(i,i+8190))));
    await apply({data:chunks.join('')});
  }
  async function copy(){
    const detail=await api('/api/material?'+new URLSearchParams({material:source}));
    const formula=detail.composition.filter(c=>c.revision===detail.material.revision);
    if(!formula.length)throw Error('这份材料没有已保存的成分。');
    remember(formula);append(formula.map(c=>({cas:c.cas,percent:String(percentFromPpm(c.ppm)),remark:c.remark||'',
      ...(c.cas==='/'&&c.other_name?{name:c.other_name}:{})})));
  }
  return <details className="material-bulk"><summary>{t('批量添加成分')}</summary>
    <label>{t('按列粘贴：CAS 号、质量百分比、其他成分备注、其他成分名称（选填）')}<textarea rows={3} value={paste} onChange={e=>setPaste(e.target.value)}/></label>
    <div className="actions"><Btn quiet disabled={busy||!paste.trim()} onClick={()=>run(async()=>{
      const rows=paste.trim().split(/\r?\n/).filter(s=>s.trim()&&!/^CAS(?:\s+No\.|号)?\t/i.test(s)).map(line=>{
        const cells=line.split('\t');if(cells.length<2||cells.length>4)throw Error('每行请粘贴两至四列，以 Tab 分隔。');
        return {cas:cells[0].trim(),percent:cells[1].trim().replace(/[%％]$/,''),remark:(cells[2]||'').trim(),
          ...(cells[3]?.trim()?{name:cells[3].trim()}:{})};
      });await apply({rows});setPaste('');
    })}>添加粘贴的成分</Btn><a href="/api/material-intake/component-template">{t('下载 Excel 模板')}</a></div>
    <label>{t('导入填写好的模板')}<SupplierFilePicker disabled={busy} accept=".xlsx" onChange={e=>{const file=e.target.files[0];e.target.value='';if(file)run(()=>upload(file));}}/></label>
    <Field label="从历史材料复制成分" value={source} onChange={setSource} options={[[ '', '选择本厂材料'],...materials.filter(m=>m.supplier===supplier).map(m=>[m.id,m.name+' · '+m.id])]}/>
    <Btn quiet disabled={busy||!source} onClick={()=>run(copy)}>复制到本次成分表</Btn><ErrorText error={err}/>
  </details>;
}

export function currentSupplements(kind,history,changes) {
  const latest=new Map();
  for(const row of history.filter(r=>r.kind===kind&&r.slot!=='primary'))if(!latest.has(row.slot))latest.set(row.slot,row);
  for(const change of changes.filter(c=>c.kind===kind))latest.set(change.slot,{...latest.get(change.slot),...change});
  return [...latest.values()].filter(row=>!row.remove&&(row.file||row.sha));
}
export function AdditionalFiles({kind,history,changes,update,id}) {
  const t=useSupplierText();
  const [error,setError]=useState('');
  const visible=currentSupplements(kind,history,changes);
  function choose(files,slot) {
    const problem=files.map(pdfIssue).find(Boolean);setError(problem||'');
    if(problem)return;
    const existing=slot&&visible.find(row=>row.slot===slot);
    const entries=files.map(file=>({kind,slot:slot||id(),version:existing?.version||0,file}));
    update(old=>[...old.filter(c=>!entries.some(e=>e.slot===c.slot&&c.kind===kind)),...entries]);
  }
  function remove(row){
    update(old=>[...old.filter(c=>c.slot!==row.slot||c.kind!==kind),...(row.version?[{kind,slot:row.slot,version:row.version,remove:true}]:[])]);
  }
  return <div className="material-additional"><label>{t('补充件（可上传多份，包括其他语言版本）')}<SupplierFilePicker accept="application/pdf,.pdf" multiple onChange={e=>{
    choose(Array.from(e.target.files));e.target.value='';
  }}/></label><p className="hint">{t('主件和每份补充件均为 PDF，每件不超过 20 MB。')}</p>
    {visible.map(row=><div key={row.slot} className="actions">
      <span>{row.file?.name||row.filename} · {row.file?t('待保存'):t('第 '+row.version+' 版')}</span>
      <label className="material-replace">{t('替换')}<SupplierFilePicker accept=".pdf" onChange={e=>{if(e.target.files[0])choose([e.target.files[0]],row.slot);e.target.value='';}}/></label>
      <Btn quiet onClick={()=>remove(row)}>移除</Btn></div>)}<ErrorText error={error}/></div>;
}
