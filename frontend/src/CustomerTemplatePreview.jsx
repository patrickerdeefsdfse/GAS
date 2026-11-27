import React,{useEffect,useRef,useState} from 'react';
import {api,exportFields} from './domain';
import {readAnnouncementFiles} from './Communications';
import {ErrorText} from './ui';

export default function CustomerTemplatePreview({apply,replaceDefaults,onPending}) {
  const [file,setFile]=useState(null),[sheet,setSheet]=useState(''),[row,setRow]=useState('');
  const [view,setView]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const current=useRef(null);
  useEffect(()=>()=>current.current?.abort(),[]);
  function clear(){
    current.current?.abort();setFile(null);setView(null);setBusy(false);setError('');setRow('');setSheet('');onPending(false);
  }
  async function read(source,tab='',number=''){
    current.current?.abort();const request=new AbortController();current.current=request;
    setView(null);setError('');setNotice('');setBusy(true);onPending(true);
    try{
      if(source.size>4*1024*1024||!source.name.toLowerCase().endsWith('.xlsx'))throw Error('请选择不超过 4 MB 的 .xlsx 文件。');
      const [upload]=await readAnnouncementFiles([source]);
      if(request.signal.aborted)return;
      const next=await api('/api/templates/preview-headers',{...upload,sheet:tab,row:number?Number(number):null},request.signal);
      if(!request.signal.aborted){setView(next);setSheet(next.sheet);setRow(String(next.row||''));}
    }catch(e){if(!request.signal.aborted)setError(e.message);}
    finally{if(!request.signal.aborted)setBusy(false);}
  }
  const pending=(view?.columns||[]).filter(col=>!col.field).length;
  const selected=(view?.columns||[]).filter(col=>col.field&&col.field!=='skip');
  const duplicate=new Set(selected.map(col=>col.title.trim())).size!==selected.length;
  function update(index,field,value){setView(v=>({...v,columns:v.columns.map((c,i)=>i===index?{...c,[field]:value}:c)}));}
  function adopt(){
    const count=apply(selected.map(col=>({title:col.title.trim(),field:col.field})));
    clear();setNotice(count?'已填入 '+count+' 列，可在下方修改并确认发布。':'同名客户列已存在，保留了原映射。');
  }
  return <section className="template-preview">
    <label>读取客户 Excel 样表<input type="file" accept=".xlsx" onChange={e=>{
      const pick=e.target.files?.[0];e.target.value='';
      if(pick){setFile(pick);setSheet('');setRow('');read(pick);}
    }}/></label>
    <p className="hint">系统在内网读取 .xlsx 的前 40 行、前 120 列。只采用文字表头，公式和数据不参与字段映射。</p>
    {file&&<div><small>{file.name}</small> <button type="button" className="link" onClick={()=>{clear();setNotice('已取消导入。');}}>取消导入</button></div>}
    {busy&&<p role="status">正在读取表头…</p>}<ErrorText error={error}/>
    {view&&<><div className="row-fields">
      <label>样表工作表<select value={sheet} onChange={e=>{setSheet(e.target.value);setRow('');read(file,e.target.value);}}>
        {view.sheets.map(s=><option key={s}>{s}</option>)}</select></label>
      <label>表头行号<input type="number" min="1" max="40" value={row}
        onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();if(Number(row)>=1&&Number(row)<=40)read(file,sheet,row);}}}
        onChange={e=>setRow(e.target.value)}/></label>
      <button type="button" className="quiet" disabled={!Number.isInteger(Number(row))||Number(row)<1||Number(row)>40}
        onClick={()=>read(file,sheet,row)}>读取该行</button></div>
      {!view.columns.length?<p className="hint">未识别到可用表头，请选择工作表和行号，或取消导入后手动填写。</p>:<>
        <p className="hint">第 {view.row} 行共 {view.columns.length} 个文字表头。{replaceDefaults?'采用后替换初始示例列。':'采用后只补充新列，同名映射保留。'}</p>
        <div className="template-columns">{view.columns.map((col,i)=><div key={col.column} className="row-fields">
          <label>{col.column} 列表头<input value={col.title} onChange={e=>update(i,'title',e.target.value)}/></label>
          <label>{col.column} 列业务字段<select value={col.field} onChange={e=>update(i,'field',e.target.value)}>
            <option value="">待选择</option><option value="skip">跳过此列</option>
            {Object.entries(exportFields).map(([k,v])=><option key={k} value={k}>{v}</option>)}
          </select></label>
        </div>)}</div>
        {pending>0&&<small>还有 {pending} 列须指定字段或选择跳过。</small>}
        {duplicate&&<small>选用的表头重名，请改名或跳过重复列。</small>}
        <div className="actions"><button type="button" className="quiet"
          disabled={!!pending||duplicate||!selected.length||Number(row)!==view.row||selected.some(c=>!c.title.trim())}
          onClick={adopt}>采用选中列</button></div>
      </>}
    </>}
    {notice&&<p className="hint" role="status">{notice}</p>}
  </section>;
}
