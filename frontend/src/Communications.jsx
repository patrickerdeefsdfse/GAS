import React, {useContext,useId,useLayoutEffect,useRef,useState} from 'react';
import {api} from './domain';
import {ErrorText, Field, Panel, useApp} from './ui';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import './contacts.css';

export const supplierContactRoles = ['环保负责人','业务负责人','公司负责人'];

function ContactForm({contact={},save,label,phoneRequired=true,onCancel,firstInputId,onEdit}) {
  const t=useSupplierText();
  const [draft,setDraft]=useState({name:contact.name||'',email:contact.email||'',phone:contact.phone||''});
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
  function field(key,value) {
    const updated={...draft,[key]:value};
    setDraft(updated);onEdit?.(updated);setMessage('');
  }
  return <form className="admin-form contact-form" onSubmit={async event=>{
    event.preventDefault();
    if(busy)return;
    setBusy(true);setError('');setMessage('');
    try {await save(draft);setMessage('已保存。');}
    catch(e){setError(e.message);}
    finally{setBusy(false);}
  }}>
    <fieldset disabled={busy}><legend>{t(label)}</legend>
      <div className="admin-inline-fields">
        <Field label="姓名" id={firstInputId} required maxLength={120} value={draft.name} onChange={v=>field('name',v)}/>
        <Field label="邮箱" id={firstInputId&&firstInputId+'-email'} required type="email" maxLength={254} value={draft.email} onChange={v=>field('email',v)}/>
        <Field label={phoneRequired?'电话':'电话（选填）'} id={firstInputId&&firstInputId+'-phone'} required={phoneRequired} type="tel" maxLength={60} value={draft.phone} onChange={v=>field('phone',v)}/>
        <button id={firstInputId&&firstInputId+'-save'} disabled={busy}>{t(busy?'保存中…':(contact?.name?'更新':'创建')+label)}</button>
        {onCancel&&<button type="button" className="quiet" disabled={busy} onClick={onCancel}>{t('取消')}</button>}
      </div>
      <ErrorText error={error}/>{message&&<p role="status" className="good">{t(message)}</p>}
    </fieldset>
  </form>;
}

export function CompanyContact({editable=false}) {
  const t=useSupplierText();
  const {data,refresh}=useApp();
  const contacts=data.company_contacts??(data.company_contact?[data.company_contact]:[]);
  const [edit,setEdit]=useState(null),[removing,setRemoving]=useState(null),[busy,setBusy]=useState(false);
  const [notice,setNotice]=useState(''),[error,setError]=useState('');
  async function remove() {
    if(busy)return;
    setBusy(true);setError('');
    try {
      await api('/api/admin/company_contact',{operation:'remove',id:removing.id});
      await refresh();setNotice('已移除'+removing.name);setRemoving(null);
    } catch(err) {setError(err.message);}
    finally {setBusy(false);}
  }
  return <Panel title="麦米环保联系人">
    {contacts.length?<ul className="company-directory">{contacts.map(contact=><li key={contact.id??contact.email}>
      <strong>{contact.name}</strong>
      <a href={'mailto:'+contact.email}>{contact.email}</a>
      {contact.phone&&<a href={'tel:'+contact.phone}>{contact.phone}</a>}
      {editable&&<div className="actions">
        <button type="button" className="link" aria-label={'编辑'+contact.name} disabled={Boolean(edit||removing)}
          onClick={()=>{setEdit(contact);setNotice('');setError('');}}>编辑</button>
        <button type="button" className="link" aria-label={'移除'+contact.name} disabled={Boolean(edit||removing)}
          onClick={()=>{setRemoving(contact);setNotice('');setError('');}}>移除</button>
      </div>}
    </li>)}</ul>:<p className="hint">{t('麦米环保部门尚未发布联系方式。')}</p>}
    {editable&&!edit&&!removing&&<button type="button" className="quiet" onClick={()=>{setEdit({});setNotice('');}}>添加环保联系人</button>}
    {editable&&edit&&<ContactForm key={edit.id??'new'} label="对外联系方式" phoneRequired={false} contact={edit}
      onCancel={()=>setEdit(null)} save={async fields=>{
        await api('/api/admin/company_contact',{...fields,id:edit.id,operation:edit.id?'update':'add'});
        await refresh();setEdit(null);setNotice('已保存'+fields.name+'的联系方式');
      }}/>}
    {editable&&removing&&<div className="actions"><span>确认移除{removing.name}的联系方式？</span>
      <button type="button" disabled={busy} onClick={remove}>确认移除</button>
      <button type="button" className="quiet" disabled={busy} onClick={()=>{setRemoving(null);setError('');}}>取消</button></div>}
    <ErrorText error={error}/>{notice&&<p role="status" className="good">{notice}</p>}
  </Panel>;
}

export function AttachmentLinks({files=[],downloadButtons=false}) {
  const t=useSupplierText();
  if(!files.length)return null;
  if(downloadButtons)return <ul className="survey-file-list">{files.map(file=><li key={[file.round,file.url].join('|')}>
    <span>{file.filename}{file.round!=null&&<small>{t(file.current?'本次提交':'历史提交')} · {file.submitted_at_local||file.submitted_at}</small>}</span>
    <a className="supplier-download" href={file.url} download={file.filename}
      aria-label={t('下载')+' '+file.filename}>{t('下载')}</a></li>)}</ul>;
  return <ul>{files.map(file=><li key={file.url}><a href={file.url} download={file.filename}>{file.filename}</a></li>)}</ul>;
}

export function latestAnnouncements(notes) {
  return [...notes].sort((a,b)=>{
    if(Boolean(a.published_at)!==Boolean(b.published_at))return a.published_at?-1:1;
    const aDate=Date.parse(a.published_at||a.updated_at||a.created_at)||0;
    const bDate=Date.parse(b.published_at||b.updated_at||b.created_at)||0;
    return bDate-aDate||b.id-a.id;
  });
}

export function AnnouncementDialog({title,onClose,children,footer}) {
  const t=useSupplierText(),headingId=useId(),dialog=useRef(null);
  useLayoutEffect(()=>{
    const node=dialog.current;
    node.showModal();
    return ()=>node.close();
  },[]);
  return <dialog className="announcement-dialog" ref={dialog} aria-labelledby={headingId}
    onCancel={event=>{event.preventDefault();onClose();}}>
    <div className="dialog-head"><h2 id={headingId}>{title}</h2>
      <button type="button" className="quiet" onClick={onClose} aria-label={t('关闭')}>×</button></div>
    <div className="announcement-dialog-body">{children}</div>
    {footer&&<div className="announcement-dialog-footer">{footer}</div>}
  </dialog>;
}

export function AnnouncementContent({note,children}) {
  const t=useSupplierText();
  const language=useContext(SupplierLanguage);
  const date=note.published_at||note.updated_at||note.created_at;
  return <div className="announcement-content">
    {!note.published_at&&<span>{t('草稿更新时间')} · </span>}
    {date&&<time dateTime={date}>{new Date(date).toLocaleDateString(language,{timeZone:'Asia/Shanghai'})}</time>}
    <p>{note.content}</p><AttachmentLinks files={note.attachments} downloadButtons/>
    {children}
  </div>;
}

export function AnnouncementList({announcements=[],supplierReceipts=false}) {
  const pageSize=8;
  const language=useContext(SupplierLanguage);
  const {refresh}=useApp(),t=useSupplierText();
  const [selectedId,select]=useState(null),[all,setAll]=useState(false),[page,setPage]=useState(1);
  const [read,setRead]=useState({}),[error,setError]=useState('');
  const sorted=latestAnnouncements(announcements);
  const selected=sorted.find(note=>note.id===selectedId);
  const pages=Math.ceil(sorted.length/pageSize),currentPage=Math.min(page,pages);
  const showing=Boolean(selected||all&&pages);
  function close(){select(null);setAll(false);setPage(1);setError('');}
  async function open(note){
    select(note.id);setError('');
    if(!supplierReceipts||!note.unread||read[note.id]===note.updated_at)return;
    try{
      await api('/api/announcements/read',{id:note.id,revision:note.updated_at});
      setRead(previous=>({...previous,[note.id]:note.updated_at}));
      await refresh();
    }catch(e){setError(e.message);}
  }
  function entries(first){
    return <ol className="announcement-list numbered-announcements" start={first+1}>
      {sorted.slice(first,first+pageSize).map((note,i)=><li key={note.id} className="announcement-entry">
        <button type="button" className="announcement-row" aria-haspopup="dialog" onClick={()=>open(note)}>
          <span aria-hidden="true" className="announcement-number">{first+i+1}.</span>
          <span>{note.title}{supplierReceipts&&note.unread&&read[note.id]!==note.updated_at&&<small className="announcement-unread">{t('未读')}</small>}</span>
          <time dateTime={note.published_at}>{new Date(note.published_at).toLocaleDateString(language,{timeZone:'Asia/Shanghai'})}</time>
        </button>
      </li>)}
    </ol>;
  }
  if(!pages)return <p className="empty">{t('暂无已发布公告。')}</p>;
  return <>{entries(0)}
    {pages>1&&<button type="button" className="quiet" aria-haspopup="dialog" onClick={()=>{select(null);setPage(1);setAll(true);}}>{t('更多公告')}</button>}
    {showing&&<AnnouncementDialog title={selected?selected.title:t('更多公告')} onClose={close}
      footer={selected?all&&<button type="button" className="quiet" onClick={()=>{select(null);setError('');}}>{t('返回公告列表')}</button>:
        <nav className="announcement-pages" aria-label={t('公告分页')}>
          <button type="button" className="quiet" disabled={currentPage===1} onClick={()=>setPage(currentPage-1)}>{t('上一页')}</button>
          <select aria-label={t('页码')} value={currentPage} onChange={e=>setPage(Number(e.target.value))}>
            {Array.from({length:pages},(_,i)=><option key={i+1} value={i+1}>{i+1} / {pages}</option>)}
          </select>
          <button type="button" className="quiet" disabled={currentPage===pages} onClick={()=>setPage(currentPage+1)}>{t('下一页')}</button>
        </nav>}>
      {selected?<AnnouncementContent note={selected}><ErrorText error={error}/></AnnouncementContent>:entries((currentPage-1)*pageSize)}
    </AnnouncementDialog>}
  </>;
}
export function SupplierAnnouncements({announcements=[]}) {
  return <Panel title="系统公告"><AnnouncementList announcements={announcements} supplierReceipts/></Panel>;
}

export function UnreadAnnouncementGate({announcements,scope}) {
  const t=useSupplierText(),dialog=useRef(null);
  const storageKey='gpcm-announcement-popup:'+scope;
  const [notes]=useState(()=>{
    try {if(scope&&sessionStorage.getItem(storageKey)==='closed')return [];}
    catch { /* The current screen can still dismiss the dialog. */ }
    return announcements.filter(note=>note.unread);
  });
  const [closed,close]=useState(false);
  useLayoutEffect(()=>{
    if(!dialog.current)return;
    const node=dialog.current;
    node.showModal();
    return ()=>node.close();
  },[]);
  if(closed||!notes.length)return null;
  return <dialog className="announcement-dialog" ref={dialog} aria-labelledby="new-announcements-title"
    onCancel={event=>event.preventDefault()}>
    <div className="dialog-head"><h2 id="new-announcements-title">{t('未读公告')}</h2>
      <button type="button" className="quiet" aria-label={t('关闭公告并进入系统')} onClick={()=>{
        try {if(scope)sessionStorage.setItem(storageKey,'closed');}catch { /* Dismiss the current dialog anyway. */ }
        close(true);
      }}>×</button>
    </div>
    <div className="announcement-dialog-body"><AnnouncementList announcements={notes} supplierReceipts/></div>
  </dialog>;
}

export async function readAttachmentFiles(files,subject) {
  if(files.reduce((sum,file)=>sum+file.size,0)>24*1024*1024)throw Error(subject+'每次上传附件合计最多 24 MB。');
  return Promise.all(files.map(file=>new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve({filename:file.name,data:reader.result.split(',')[1]});
    reader.onerror=()=>reject(Error('无法读取附件 '+file.name));
    reader.readAsDataURL(file);
  })));
}

export function readAnnouncementFiles(files) {
  return readAttachmentFiles(files,'公告');
}
