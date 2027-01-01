import React,{useContext,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {api,localMinute} from './domain';
import {SupplierLanguage} from './SupplierLanguage';
import {Btn,Table} from './ui';
import Pager from './Pager';
import SupplierFilePicker from './SupplierFilePicker';
import {openDialog,closeDialog} from './dialogCompat';
import './supplier-suggestions.css';

const categories={platform:'系统使用',environment:'环保管理',other:'其他建议'};
const english={platform:'Platform',environment:'Environmental management',other:'Other'};
const address='/api/admin/suggestions';
const accepted='.jpg,.jpeg,.png,.webp,.pdf,.docx,.xlsx';
const mb=1024*1024;
const sizeText=bytes=>bytes<mb?Math.ceil(bytes/1024)+' KB':(bytes/mb).toFixed(1)+' MB';

function PopUp({title,children,onClose,busy,closeLabel='关闭'}){
  const id=useId(),ref=useRef(null);
  useLayoutEffect(()=>{
    const node=ref.current,trigger=document.activeElement;
    openDialog(node);
    return ()=>{closeDialog(node);if(trigger?.isConnected)trigger.focus({preventScroll:true});};
  },[]);
  return createPortal(<dialog className="suggestion-box" ref={ref} aria-labelledby={id}
    onCancel={e=>{e.preventDefault();if(!busy)onClose();}}>
    <div className="dialog-head"><h2 id={id}>{title}</h2>
      <button className="quiet" type="button" disabled={busy} onClick={onClose}>{closeLabel}</button>
    </div>
    <div className="suggestion-content">{children}</div>
  </dialog>,document.body);
}

function SuggestionForm({close}){
  const en=useContext(SupplierLanguage)==='en';
  const [category,choose]=useState('platform'),[body,setBody]=useState('');
  const [files,setFiles]=useState([]);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[done,setDone]=useState(false);
  const pending=useRef(false),key=useRef(null);
  const count=Array.from(body.trim()).length;
  function addFiles(list){
    if(busy||!list.length)return;
    const next=[...files,...list];
    if(next.length>5||next.reduce((n,file)=>n+file.size,0)>24*mb||next.some(f=>!f.size||f.size>10*mb))
      return setError(en?'Choose up to 5 non-empty files, 10 MB each and 24 MB in total.':'附件不能为空，最多 5 份，每份限 10 MB，合计限 24 MB。');
    if(next.some(file=>!/^.+\.(jpe?g|png|webp|pdf|docx|xlsx)$/i.test(file.name)||Array.from(file.name).length>180))
      return setError(en?'Check the filenames and supported types.':'请检查文件名称及格式，名称最长 180 字。');
    setError('');setFiles(next);
  }
  async function submit(e){
    e.preventDefault();
    if(pending.current||!count||count>1000)return;
    pending.current=true;setBusy(true);setError('');
    try{
      if(!key.current)key.current=Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,'0')).join('');
      const data={category,body:body.trim(),client_id:key.current};
      if(files.length){
        const form=new FormData();
        for(const [field,value] of Object.entries(data))form.append(field,value);
        for(const file of files)form.append('file',file);
        await api('/api/supplier/suggestions',form);
      }else await api('/api/supplier/suggestions',data);
      setDone(true);
    }catch(err){
      const validation=err.message?.split('；问题编号：')[0];
      const message=err.status===400?({
        '请选择建议类别':'Choose a feedback category.',
        '请重新打开建议窗口':'Reopen the feedback form and try again.',
      }[validation]||(files.length?'Check that the files open correctly and match their extensions.':'Enter valid feedback of up to 1,000 characters.')):
        err.status===422?'The server received an encrypted file. Please check your upload authorization.':
        err.status===413?'The attachments are too large. Please reduce their size.':
        err.status===409?'This suggestion was already received. Reopen to send another.':
        err.status===429?'Each supplier can send up to 5 messages per hour and 20 in 24 hours. Please try again later.':
        'Could not confirm receipt. Please retry.';
      setError(en?message+(err.requestId?' (Request ID: '+err.requestId+')':''):err.message);
    }finally{setBusy(false);pending.current=false;}
  }
  return <PopUp title={en?'Feedback':'建议和意见'} closeLabel={en?'Close':'关闭'} onClose={close} busy={busy}>
    {done?<div role="status">
      <h3>{en?'Thank you for your feedback.':'感谢你的建议'}</h3>
      <p>{en?'Your feedback has been sent to the Megmeet team.':'麦格米特团队已收到你的反馈。'}</p>
      <div className="suggestion-end"><button type="button" onClick={close}>{en?'Done':'完成'}</button></div>
    </div>:<form onSubmit={submit} onPaste={event=>{
      if(event.clipboardData.files.length){event.preventDefault();addFiles(event.clipboardData.files);}
    }}>
      <fieldset disabled={busy}><legend>{en?'Category':'建议类别'}</legend>
        <div className="suggestion-choices">{Object.entries(en?english:categories).map(([value,label])=>
          <label key={value}><input type="radio" name="category" checked={category===value} value={value}
            onChange={()=>choose(value)}/>{label}</label>)}</div>
      </fieldset>
      <label>{en?'Your feedback':'建议内容'}
        <textarea required rows={5} disabled={busy} value={body} onChange={e=>setBody(e.target.value)}
          placeholder={en?'What could we improve? Please describe the issue or your idea.':
            category==='environment'?'例如，哪些环保资料要求需要更清楚的示例？':'可以写下使用时遇到的问题，或你希望改进的地方。'}/>
      </label>
      <div className="suggestion-foot"><span>{en?'Please omit passwords, verification codes and confidential data.':'请勿填写密码、验证码或保密资料。'}</span>
        <span className={count>1000?'error-msg':''}>{count} / 1000</span></div>
      <fieldset className="suggestion-attachments" disabled={busy}>
        <legend>{en?'Screenshots and files (optional)':'截图或文件（选填）'}</legend>
        <div className="suggestion-file-controls">
          <SupplierFilePicker multiple accept={accepted} aria-label={en?'Add files':'添加附件'}
            buttonLabel={en?'Add files':'添加附件'} onChange={e=>{addFiles(e.currentTarget.files);e.currentTarget.value='';}}/>
          <span>{en?'You can also paste screenshots.':'也可在输入框直接粘贴截图。'}</span>
        </div>
        <small>{en?'JPG, PNG, WebP, PDF, DOCX or XLSX. Up to 5 files, 10 MB each, 24 MB total.':
          '支持 JPG、PNG、WebP、PDF、DOCX、XLSX。最多 5 份，每份限 10 MB，合计限 24 MB。'}</small>
        {files.map((file,index)=><div key={index} className="suggestion-file">
          <span>{file.name} · {sizeText(file.size)}</span>
          <button type="button" className="link" aria-label={(en?'Remove ':'移除 ')+file.name}
            onClick={()=>{setFiles(files.filter((_,i)=>i!==index));setError('');}}>{en?'Remove':'移除'}</button>
        </div>)}
      </fieldset>
      {error&&<p role="alert" className="error-msg">{error}</p>}
      <div className="suggestion-end">
        <button type="button" className="quiet" disabled={busy} onClick={close}>{en?'Cancel':'取消'}</button>
        <button type="submit" disabled={busy||!count||count>1000}>{busy?(en?'Sending…':'提交中…'):(en?'Send feedback':'提交建议')}</button>
      </div>
    </form>}
  </PopUp>;
}

export function SuggestionButton({beforeOpen}){
  const [open,setOpen]=useState(false),en=useContext(SupplierLanguage)==='en';
  return <>
    <button type="button" className="suggestion-nav" aria-haspopup="dialog" onClick={()=>{beforeOpen?.();setOpen(true);}}>
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
        <path d="M5 2.5h10a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H9l-5 3.4v-3.6a3 3 0 0 1-2-2.8v-6a3 3 0 0 1 3-3Z"/><path d="M6 7h8M6 10h5"/>
      </svg>{en?'Feedback':'建议和意见'}
    </button>
    {open&&<SuggestionForm close={()=>setOpen(false)}/>}
  </>;
}

export function SuggestionInbox(){
  const [query,setQuery]=useState({page:1,q:'',category:'',state:''}),[search,setSearch]=useState('');
  const [data,setData]=useState(null),[error,setError]=useState(''),[detail,show]=useState(null);
  const [marking,mark]=useState(false),[markError,setMarkError]=useState('');
  function filter(part){
    setData(null);setQuery(current=>({...current,page:1,...part}));
  }
  useEffect(()=>{
    const request=new AbortController();
    setError('');
    api(address+'?'+new URLSearchParams(query),undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setData(result);})
      .catch(err=>{if(!request.signal.aborted)setError(err.message);});
    return ()=>request.abort();
  },[query]);
  async function read(){
    mark(true);setMarkError('');
    try{
      await api(address+'/'+detail.id+'/read',{});
      show(null);filter({page:data.page});
    }catch(err){setMarkError(err.message);}finally{mark(false);}
  }
  return <section className="panel suggestion-inbox" aria-label="供应商建议汇总">
    <form className="toolbar" onSubmit={e=>{e.preventDefault();filter({q:search.trim()});}}>
      <input type="search" maxLength={100} value={search} aria-label="搜索供应商或建议内容" placeholder="供应商编码、名称或建议内容"
        onChange={e=>setSearch(e.target.value)}/>
      <select aria-label="建议类别" value={query.category} onChange={e=>filter({category:e.target.value,q:search.trim()})}>
        <option value="">全部类别</option>{Object.entries(categories).map(([value,label])=><option key={value} value={value}>{label}</option>)}
      </select>
      <button type="submit">查询</button>
      <Btn quiet onClick={()=>{setSearch('');filter({q:'',category:'',state:''});}}>重置</Btn>
    </form>
    {error?<div role="alert">{error} <Btn link onClick={()=>filter({page:query.page})}>重试</Btn></div>:
     !data?<p role="status">正在读取建议…</p>:<>
      <div className="suggestion-filter" role="group" aria-label="阅读状态">
        {[['','全部'],['unread','未读'],['read','已读']].map(([key,name])=>
          <button type="button" key={key} aria-pressed={query.state===key} onClick={()=>filter({state:key})}>
            {name} <strong>{data.counts[key||'all']}</strong></button>)}
      </div>
      <Table rows={data.items} cols={['created_at','supplier','category','body','attachment_count','seen']} label="供应商建议"
        columnLabels={{created_at:'提交时间',supplier:'供应商',category:'建议类别',body:'建议内容',attachment_count:'附件',seen:'阅读状态'}}
        headerFilters={false} empty="暂无符合条件的建议"
        renderCell={(field,row)=>({created_at:localMinute(row.created_at),category:categories[row.category],
          body:<span className="suggestion-excerpt" title={row.body}>{row.body}</span>,
          attachment_count:row.attachments?.length?row.attachments.length+' 份':'—',
          seen:row.read_at?'已读':<strong className="suggestion-new">未读</strong>})[field]}
        actions={row=><Btn link onClick={()=>{show(row);setMarkError('');}}>查看详情</Btn>}/>
      <Pager label="供应商建议分页" page={data.page} pages={Math.ceil(data.total/data.page_size)}
        onChange={page=>filter({page})}/>
    </>}
    {detail&&<PopUp title={categories[detail.category]} busy={marking} onClose={()=>show(null)}>
      <strong>{detail.supplier_name} · {detail.supplier}</strong>
      <p className="hint">提交于 {localMinute(detail.created_at)}{detail.read_at?'　已读于 '+localMinute(detail.read_at):''}</p>
      <p className="suggestion-body">{detail.body}</p>
      {!!detail.attachments?.length&&<section className="suggestion-attachments">
        <h3>附件（{detail.attachments.length}）</h3>
        {detail.attachments.map(file=>{
          const href=address+'/'+detail.id+'/attachments/'+file.position;
          return <div key={file.position}>
            <div className="suggestion-file"><span>{file.filename} · {sizeText(file.size)}</span>
              <a href={href} download={file.filename}>下载原件</a>
            </div>
            {file.mime.startsWith('image/')&&<a href={href+'?preview=1'} target="_blank" rel="noopener noreferrer">
              <img loading="lazy" src={href+'?preview=1'} alt={'查看大图 · '+file.filename}/>
            </a>}
          </div>;
        })}
      </section>}
      {markError&&<p role="alert" className="error-msg">{markError}</p>}
      {!detail.read_at&&<div className="suggestion-end"><button type="button" disabled={marking} onClick={read}>标为已读</button></div>}
    </PopUp>}
  </section>;
}
