import React,{useEffect,useRef,useState} from 'react';
import {api,EMPTY_DISPLAY,isBlankValue,localMinute} from './domain';
import {AnnouncementDialog as ContactDialog,supplierContactRoles} from './Communications';
import {Btn,ErrorText,Field,Panel,SearchTable,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';
import {validSupplierEmail,validSupplierPhone} from './supplierFormValidation';

const other='其他联系人';
const roleTitle=role=>role==='公司负责人'?'环保部门负责人':role;
const mailDefault=role=>!role||role===other||role==='环保负责人';
const headings={seq:'序号',name:'姓名',gender:'性别',phone:'电话',email:'邮箱',job:'职务',
  remark:'备注',responsible:'是否负责人',push:'邮件推送'};
const listColumns=['seq','name','phone','email','job','remark'];
const detailFields=Object.keys(headings).filter(key=>key!=='seq');

export default function SupplierContacts({contacts,confirmation,onboarding}){
  const {data,refresh}=useApp(),t=useSupplierText(),supplier=data.user.supplier;
  const [dialog,setDialog]=useState(null),[draft,setDraft]=useState(null),[busy,setBusy]=useState(false);
  const [error,setError]=useState(''),[notice,setNotice]=useState('');
  const [checked,check]=useState({});
  const phoneIssue=draft&&!validSupplierPhone(draft.phone),emailIssue=draft&&!validSupplierEmail(draft.email);
  const roleRecords=(data.role_contacts||[]).filter(r=>r.supplier===supplier);
  const ordered=supplierContactRoles.flatMap(role=>roleRecords.filter(r=>r.role===role));
  const rows=[...ordered,...contacts].map((r,i)=>({...r,seq:i+1,job:r.role?t(roleTitle(r.role)):r.job,
    mail_enabled:Boolean(r.mail_enabled??mailDefault(r.role)),
    responsible:r.role?'是':'否',push:(r.mail_enabled??mailDefault(r.role))?'已开启':'已关闭'}));
  const sameMailbox=rows.filter(r=>draft?.email?.trim()&&
    (r.email||'').trim().toLowerCase()===draft.email.trim().toLowerCase()&&
    (r.role?r.role!==draft.type:r.id!==dialog?.row?.id));
  const duplicate=draft?.type===other&&sameMailbox.find(r=>!r.role&&draft.name.trim()&&draft.phone.trim()&&
    (r.name||'').trim()===draft.name.trim()&&(r.phone||'').trim()===draft.phone.trim());
  const missing=confirmation.missing_roles||(onboarding?supplierContactRoles:[]);
  const readyToConfirm=Array.isArray(confirmation.missing_roles)&&missing.length===0;
  const guide=useRef(null),confirmButton=useRef(null),focusConfirm=useRef(false);
  useEffect(()=>{
    if(focusConfirm.current&&onboarding&&readyToConfirm&&!dialog&&!busy){
      focusConfirm.current=false;
      confirmButton.current?.focus({preventScroll:true});
      confirmButton.current?.scrollIntoView({block:'center'});
    }
  },[onboarding,readyToConfirm,dialog,busy]);
  const vacant=supplierContactRoles.filter(role=>!roleRecords.some(r=>r.role===role));
  function edit(row,role){
    const type=row?.role||(row?other:role||vacant[0]||other);
    check(row?{phone:true,email:true}:{});
    setDraft({type,name:row?.name||'',email:row?.email||'',phone:row?.phone||'',job:row?.job||'',
      gender:row?.gender||'',remark:row?.remark||'',mail_enabled:Boolean(row?.mail_enabled??mailDefault(type))});
    setDialog({mode:row?'edit':'add',row});setError('');setNotice('');
  }
  function show(mode,row){setDialog({mode,row});setError('');setNotice('');}
  function close(){if(!busy){setDialog(null);setError('');}}
  function change(key,value){setError('');setDraft(prev=>({...prev,[key]:value}));}
  async function update(path,payload,message){
    if(busy)return;
    setBusy(true);setError('');setNotice('');
    try{
      await api(path,payload);
      const latest=await refresh();
      if(onboarding&&path==='/api/supplier/contact-confirmation'){
        if(latest.contact_confirmation?.first_required!==false)throw Error('联系方式确认尚未完成，请重试。');
        onboarding.complete();return;
      }
      if(onboarding&&path==='/api/supplier/role-contact'&&missing.length>0&&latest.contact_confirmation?.missing_roles?.length===0){
        focusConfirm.current=true;
      }
      setDialog(null);setDraft(null);setNotice(message);
    }catch(e){setError(e.message);}finally{setBusy(false);}
  }
  function save(event){
    event.preventDefault();
    if(duplicate)return;
    if(phoneIssue||emailIssue){
      check({phone:true,email:true});
      event.currentTarget.querySelector(phoneIssue?'input[type=tel]':'input[type=email]')?.focus();
      return;
    }
    const {type,job,...person}=draft;
    if(type===other)return update('/api/action/contact',{...person,supplier,job,id:dialog.row?.id},'联系人已保存。');
    return update('/api/supplier/role-contact',{...person,role:type},'联系人已保存。');
  }
  const formOpen=dialog?.mode==='add'||dialog?.mode==='edit';
  const title=dialog?.mode==='view'?'联系人详情':dialog?.mode==='delete'?'删除联系人':dialog?.mode==='edit'?'修改联系人':'新增联系人';
  const confirm=()=>update('/api/supplier/contact-confirmation',{},'已确认联系方式。');
  function closePrompt(){
    if(busy)return;
    onboarding.closePrompt();setError('');
    requestAnimationFrame(()=>{guide.current?.focus({preventScroll:true});guide.current?.scrollIntoView({block:'start'});});
  }
  function editMissing(){
    const role=missing[0];
    if(!role)return;
    onboarding.closePrompt();edit(rows.find(row=>row.role===role),role);
  }
  return <div id="supplier-role-contacts">
    {onboarding&&<section ref={guide} id="supplier-first-contact-guide" tabIndex={-1}
      className="first-contact-guide" aria-labelledby="first-contact-heading">
      <h2 id="first-contact-heading">{t('首次使用，请确认联系方式')}</h2>
      <h3>{t('第 1 步 · 填写三组负责人')} <small className="first-contact-progress" aria-live="polite">{supplierContactRoles.length-missing.length}/{supplierContactRoles.length}</small></h3>
      <p>{t('每组需填写姓名、电话和邮箱。')}</p>
      <ul className="first-contact-roles">{supplierContactRoles.map(role=><li key={role}>
        <strong>{t(roleTitle(role))}</strong>
        <span>{t(missing.includes(role)?'待完善':'已填写')}</span>
        <button type="button" className="link" disabled={busy}
          aria-label={t(vacant.includes(role)?'填写':'修改')+' '+t(roleTitle(role))}
          onClick={()=>edit(rows.find(row=>row.role===role),role)}>{t(vacant.includes(role)?'填写':'修改')}</button>
      </li>)}</ul>
      <h3>{t('第 2 步 · 确认并解锁业务功能')}</h3>
      <p role="status">{t(readyToConfirm?'三组资料已齐，请确认当前联系方式。':'三组负责人资料填写完整后，即可确认。')}</p>
      <button id="first-contact-confirm" ref={confirmButton} type="button" disabled={busy||!readyToConfirm} onClick={confirm}>
        {t('确认当前联系方式')}</button>
      {!dialog&&!onboarding.prompt&&<ErrorText error={error}/>}
    </section>}
    {onboarding?.prompt&&<ContactDialog title={t('请先确认联系方式')} onClose={closePrompt}>
      <p>{t(readyToConfirm?'三组资料已齐，确认后即可前往所选页面。':'进入所选页面前，请先补齐以下负责人资料，再确认联系方式。')}</p>
      {!readyToConfirm&&<ul>{missing.map(role=><li key={role}>{t(roleTitle(role))}</li>)}</ul>}
      <ErrorText error={error}/><div className="actions">
        <button type="button" disabled={busy||(!readyToConfirm&&!missing.length)} onClick={readyToConfirm?confirm:editMissing}>
          {t(readyToConfirm?'确认当前联系方式':'去填写')}</button>
        <Btn quiet disabled={busy} onClick={closePrompt}>关闭</Btn>
      </div>
    </ContactDialog>}
    <Panel title="联系方式"><div className="supplier-contact-list">
      {!dialog&&<>{!onboarding&&<ErrorText error={error}/>} {notice&&<p className="good" role="status">{t(notice)}</p>}</>}
      <SearchTable rows={rows} cols={listColumns} columnLabels={headings} initialPageSize={10} mobileColumns={['name','job','phone','email']}
        searchPlaceholder="搜索姓名、电话、邮箱或职务" searchColumns={['name','phone','email','job','remark']}
        toolbarActions={()=><Btn disabled={busy} onClick={()=>edit(null)}>新增联系人</Btn>}
        empty="尚未登记联系人。"
        actions={row=><div className="contact-row-actions"><Btn link disabled={busy} onClick={()=>show('view',row)}>查看</Btn>
          <Btn link disabled={busy} onClick={()=>edit(row)}>修改</Btn>
          <Btn link disabled={busy} onClick={()=>update('/api/supplier/contact-preference',
            row.role?{role:row.role,mail_enabled:!row.mail_enabled}:{id:row.id,mail_enabled:!row.mail_enabled},
            row.mail_enabled?'已关闭该联系人邮件推送。':'已开启该联系人邮件推送。')}>
            {row.mail_enabled?'关闭推送':'开启推送'}</Btn>
          {!row.role&&<Btn link disabled={busy} onClick={()=>show('delete',row)}>删除</Btn>}</div>}/>
    </div></Panel>
    {!onboarding&&<Panel title="联系方式确认">
      <dl className="supplier-facts">
        <div><dt>{t('上次确认时间')}</dt><dd title={confirmation.last_confirmed_at?undefined:t('尚未确认')}>{localMinute(confirmation.last_confirmed_at)||EMPTY_DISPLAY}</dd></div>
        <div><dt>{t(confirmation.last_confirmed_at?'下次确认日期':'首次确认日期')}</dt><dd title={confirmation.next_due_on?undefined:t('确认日期待核实')}>{localMinute(confirmation.next_due_on)||EMPTY_DISPLAY}</dd></div>
      </dl>
      {confirmation.actor&&<p>{t('确认人')} {confirmation.actor} · IP {isBlankValue(confirmation.peer)?EMPTY_DISPLAY:confirmation.peer}</p>}
      {missing.length>0&&<div id="missing-role-contacts" className="actions">
        {missing.map(role=><Btn quiet disabled={busy} key={role} onClick={()=>edit(rows.find(r=>r.role===role),role)}>{t(vacant.includes(role)?'填写':'修改')+' '+t(roleTitle(role))}</Btn>)}
      </div>}
      <Btn disabled={busy||!readyToConfirm} onClick={confirm}>确认当前联系方式</Btn>
    </Panel>}
    {dialog&&<ContactDialog title={t(title)} onClose={close}>
      {formOpen&&<form className="contact-editor" onSubmit={save}><fieldset disabled={busy}><div className="grid">
        <Field label="联系人类型" disabled={!!dialog.row} value={draft.type}
          options={[...new Set([draft.type,...vacant,other])].map(role=>[role,roleTitle(role)])}
          onChange={type=>setDraft(prev=>({...prev,type,mail_enabled:mailDefault(type)}))}/>
        <Field label="姓名" required maxLength={120} value={draft.name} onChange={v=>change('name',v)}/>
        <div><Field label="电话" required type="tel" maxLength={60} value={draft.phone} onChange={v=>change('phone',v)}
          placeholder="13800000000 / 0755-12345678 转 123" onBlur={()=>check(c=>({...c,phone:true}))}
          aria-invalid={!!(checked.phone&&phoneIssue)} aria-describedby={checked.phone&&phoneIssue?'contact-phone-error':undefined}/>
          {checked.phone&&phoneIssue&&<small className="error-msg" id="contact-phone-error" role="alert">{t('请填写有效的手机号或座机号码，国际号码请加国家区号。')}</small>}</div>
        <div><Field label="邮箱" required type="email" maxLength={254} value={draft.email} onChange={v=>change('email',v)}
          placeholder="name@example.com" onBlur={()=>check(c=>({...c,email:true}))} onInvalid={()=>check(c=>({...c,email:true}))}
          aria-invalid={!!(checked.email&&emailIssue)} aria-describedby={checked.email&&emailIssue?'contact-email-error':undefined}/>
          {checked.email&&emailIssue&&<small className="error-msg" id="contact-email-error" role="alert">{t('邮箱格式无效')}</small>}</div>
        {draft.type===other&&<Field label="职务" required maxLength={120} value={draft.job} onChange={v=>change('job',v)}/>}
        <Field label="性别" value={draft.gender} options={[[ '', '未填写'],'男','女']} onChange={v=>change('gender',v)}/>
        <label className="wide">{t('备注')}<textarea rows={2} maxLength={500} value={draft.remark} onChange={e=>change('remark',e.target.value)}/></label>
        <label className="wide contact-mail-check"><input type="checkbox" checked={draft.mail_enabled} onChange={e=>change('mail_enabled',e.target.checked)}/>{t('邮件推送')}</label>
      </div>
      {duplicate?<div role="alert" className="error-msg">
        {t('已有姓名、电话和邮箱完全相同的其他联系人，请直接修改已有记录。')}{' '}
        <Btn link type="button" onClick={()=>edit(duplicate)}>{t('修改已有联系人')}</Btn>
      </div>:sameMailbox.length>0&&<p role="status" className="muted">{t('多人可共用邮箱。只要有一人开启邮件推送，同一任务的同一次通知就会向此邮箱发送一份。')}</p>}
      <ErrorText error={error}/><div className="actions"><button disabled={busy||!!duplicate}>{t(busy?'保存中…':'保存')}</button>
        <Btn quiet disabled={busy} onClick={close}>取消</Btn></div></fieldset></form>}
      {dialog.mode==='view'&&<dl className="contact-details">{detailFields.map(k=><div key={k}><dt>{t(headings[k])}</dt>
        <dd>{isBlankValue(dialog.row[k])?EMPTY_DISPLAY:['gender','push','responsible'].includes(k)?t(dialog.row[k]):dialog.row[k]}</dd></div>)}</dl>}
      {dialog.mode==='delete'&&(()=>{
        const contactLabel=dialog.row.name||dialog.row.email||EMPTY_DISPLAY;
        return <><p>{t('确认删除联系人「{name}」？').replace('{name}',contactLabel)}</p>
        <ErrorText error={error}/><div className="actions"><Btn disabled={busy} onClick={()=>update('/api/action/remove_contact',{supplier,id:dialog.row.id},'联系人已删除。')}>{t('确认删除')}</Btn>
          <Btn quiet disabled={busy} onClick={close}>{t('取消')}</Btn></div></>;
      })()}
    </ContactDialog>}
  </div>;
}
