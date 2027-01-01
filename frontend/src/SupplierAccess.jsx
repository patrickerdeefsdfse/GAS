import React,{useEffect,useId,useState} from 'react';
import {api,localMinute} from './domain';
import {ErrorText,Panel,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';

export function PasswordInput({label,name,value,onChange,required=true,autoComplete='new-password',minimum,maxLength=1024}) {
  const t=useSupplierText();
  const [visible,setVisible]=useState(false);
  const id=useId();
  return <div className="password-control"><label htmlFor={id}>{t(label)}</label><div className="admin-inline-fields">
    <input id={id} name={name} type={visible?'text':'password'} {...(value===undefined?{}:{value,onChange:e=>onChange(e.target.value)})}
      required={required} minLength={minimum} maxLength={maxLength} autoComplete={autoComplete}/>
    <button type="button" className="quiet" aria-controls={id} aria-label={t(visible?'隐藏密码':'显示密码')} aria-pressed={visible} onClick={()=>setVisible(!visible)}>
      <svg aria-hidden="true" width="17" height="15" viewBox="0 0 24 20" fill="none" stroke="currentColor" strokeWidth="1.8">
        <path d="M1 10s4-7 11-7 11 7 11 7-4 7-11 7S1 10 1 10Z"/><circle cx="12" cy="10" r="3"/>{visible&&<path d="M2 1l20 18"/>}
      </svg></button>
  </div></div>;
}

export function PasswordHelp({mailConfigured=true}) {
  const t=useSupplierText();
  const context=useApp();
  const contacts=context?.data?.company_contacts||[];
  return <details className="password-help"><summary>{t('密码错误或收不到验证码')}</summary>
    <ol><li>{t('核对采购订单上的厂商代码和密码大小写；已达到次数上限时按登录提示等待。')}</li>
      {mailConfigured&&<li>{t('收到首次激活邮件后，请在 30 天内打开链接直接设置密码，无需申请验证码。')}</li>}
      {mailConfigured&&<li>{t('未激活时，验证码发往已确认的激活邮箱。已激活后找回密码，验证码发往登记的找回邮箱。请同时查看垃圾邮件。')}</li>}
      <li>{t('仍无法登录时，回复最近一封麦米采购订单或任务邀请邮件，请对接采购转环保专员核对登记邮箱。提供厂商代码和页面错误提示即可。')}</li></ol>
    {contacts.length>0&&<ul aria-label={t('麦米环保联系人')}>{contacts.map(c=><li key={c.id??c.email}>
      <a href={'mailto:'+c.email}>{c.name} · {c.email}</a></li>)}</ul>}
  </details>;
}

export function readSupplierInvitation(){
  const params=new URLSearchParams(location.hash.slice(1));
  if(!params.has('challenge')&&!params.has('link_token'))return null;
  if(['account','challenge','purpose','link_token','code'].some(k=>params.getAll(k).length>1))return null;
  const name=params.get('account'),challenge=params.get('challenge'),purpose=params.get('purpose');
  const token=params.get('link_token'),code=params.get('code');
  if(!name?.trim()||name.length>200||/[\u0000-\u001f\u007f]/u.test(name)||!/^[A-Za-z0-9_-]{32}$/.test(challenge||'')
    ||!['activate','recover'].includes(purpose)||params.has('link_token')&&params.has('code'))return null;
  if(token&&/^[A-Za-z0-9_-]{43}$/.test(token))return {name,challenge,purpose,credential:{link_token:token}};
  if(!token&&/^\d{6}$/.test(code||''))return {name,challenge,purpose,credential:{code}};
  return null;
}

export const supplierEntry='https://gpm.megmeet.com:7442/';

export function ContinueInvitation({invitation}){
  const t=useSupplierText();
  function proceed(){
    // Only validated invitation fields may cross the port boundary. Never
    // put a credential in the rendered DOM, query string or web storage.
    const {name,challenge,purpose,credential}=invitation;
    const link=document.createElement('a');
    link.rel='noreferrer noopener';
    link.href=supplierEntry+'#'+new URLSearchParams({account:name,challenge,purpose,...credential});
    link.click();
  }
  return <section className="login-entry">
    <p role="status">{t('这是员工登录页。请转到供应商入口，继续激活账号或重置密码。')}</p>
    <button type="button" onClick={proceed}>{t('转到供应商入口继续设密')}</button>
  </section>;
}

export function hasSupplierFragment(){
  const params=new URLSearchParams(location.hash.slice(1));
  return ['challenge','link_token','account'].some(k=>params.has(k));
}

export function clearSupplierFragment(){
  const params=new URLSearchParams(location.hash.slice(1));
  if(!params.has('challenge')&&!params.has('link_token'))return;
  for(const key of ['account','challenge','purpose','link_token','code'])params.delete(key);
  const rest=params.toString();
  history.replaceState(history.state,'',location.pathname+location.search+(rest?'#'+rest:''));
}

export function RecoveryForm({mailConfigured=true,invitation,clearInvitation,signingIn,onActiveChange}) {
  const t=useSupplierText();
  const [method,setMethod]=useState(''),[codeChallenge,setChallenge]=useState(''),
    [name,setName]=useState(invitation?.name||'');
  const mode=invitation?.purpose||method,challenge=invitation?.challenge||codeChallenge;
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
  function select(next) {
    if(!next||next!==mode)setName('');
    clearInvitation();onActiveChange(Boolean(next));setMethod(next);setChallenge('');setError('');setMessage('');
  }
  async function submit(event) {
    event.preventDefault();if(busy)return;
    const fields=Object.fromEntries(new FormData(event.currentTarget));
    setBusy(true);setError('');setMessage('');
    try{
      if(challenge) {
        if(fields.password!==fields.confirmPassword)throw new Error('两次新密码不一致。');
        const credential=invitation?.credential||{code:fields.code};
        await api('/api/supplier-access/verify',{name,challenge,...credential,password:fields.password});
        select('');setMessage('密码设置成功，请使用厂商代码和新密码登录。');
      }else{
        const result=await api('/api/supplier-access/request-code',{name:name.trim(),purpose:mode});
        setName(name.trim());setChallenge(result.challenge);
      }
    }catch(err){setError(err.message)}finally{setBusy(false)}
  }
  if(!mailConfigured&&!challenge) return <><p className="hint" role="status">{t(message||'首次激活或找回密码请联系对接的麦米采购或环保专员，并提供厂商代码。邮箱验证码服务暂未开通。')}</p><PasswordHelp mailConfigured={false}/></>;
  return <>{!invitation&&<div className="actions"><button className="link" type="button" disabled={busy||signingIn||mode==='recover'} onClick={()=>select('recover')}>{t('忘记密码')}</button>
    <button className="link" type="button" disabled={busy||signingIn||mode==='activate'} onClick={()=>select('activate')}>{t('首次激活')}</button></div>}
    {mode&&<form key={mode+(invitation?'link':challenge?'code':'request')} onSubmit={submit} className="admin-form"><h3>{t(mode==='activate'?'首次激活':'找回密码')}</h3>
      {invitation?<p className="hint">{t(mode==='activate'&&invitation.credential.link_token?
        '首次激活链接有效期为 30 天。请直接设置新密码，无需申请验证码。':'请直接设置新密码，无需申请验证码。')}</p>:
      <div className="hint" role="status">
        {mode==='activate'&&!challenge&&<p>{t('收到首次激活邮件后，请在 30 天内打开链接直接设置密码，无需申请验证码。')}</p>}
        <p>{t('未激活时，验证码发往已确认的激活邮箱。已激活后找回密码，验证码发往登记的找回邮箱。请同时查看垃圾邮件。')}</p>
        <p>{t('请使用最新一次申请的验证码，10 分钟内有效。申请验证码不会使首次激活链接失效。')}</p>
      </div>}
      <label>{t('厂商代码')}<input required autoComplete="username" maxLength={200} value={name} readOnly={busy||Boolean(challenge)} onChange={e=>{setError('');setName(e.target.value);}}/></label>
      {challenge&&<>{!invitation&&<label>{t('邮箱验证码')}<input name="code" required pattern="[0-9]{6}" autoComplete="one-time-code" inputMode="numeric" maxLength={6}/></label>}
        <PasswordInput name="password" label="新密码（至少 12 位）" minimum={12}/><PasswordInput name="confirmPassword" label="确认新密码" minimum={12}/></>}
      <div className="actions"><button disabled={busy||!name.trim()}>{t(challenge?'确认设置密码':'发送邮箱验证码')}</button>
      {challenge&&mailConfigured&&<button type="button" className="link" disabled={busy} onClick={()=>select(mode)}>{t(invitation?'改用邮箱验证码':'重新获取验证码')}</button>}
      <button type="button" className="link" disabled={busy} onClick={()=>select('')}>{t('取消')}</button></div>
    </form>}<ErrorText error={error}/>{message&&<p role="status">{t(message)}</p>}<PasswordHelp mailConfigured={mailConfigured}/></>;
}

export function AccountSecurity() {
  const t=useSupplierText();
  const {passwordChanged}=useApp();
  const [devices,setDevices]=useState([]),[busy,setBusy]=useState(false),[error,setError]=useState('');
  useEffect(()=>{let active=true;api('/api/supplier/login-devices').then(r=>{if(active)setDevices(r.records)}).catch(err=>{if(active)setError(err.message)});return()=>{active=false}},[]);
  return <Panel title="账号安全" collapsible><details><summary>{t('修改密码')}</summary><form className="admin-form" onSubmit={async e=>{
    e.preventDefault();if(busy)return;const values=Object.fromEntries(new FormData(e.currentTarget));setError('');
    if(values.password!==values.confirmPassword){setError('两次新密码不一致。');return}
    setBusy(true);try{await api('/api/supplier/change-password',{current:values.current,password:values.password});passwordChanged()}
    catch(err){setError(err.message)}finally{setBusy(false)}
  }}><PasswordInput name="current" label="当前密码" autoComplete="current-password"/>
      <PasswordInput name="password" label="新密码（至少 12 位）" minimum={12}/><PasswordInput name="confirmPassword" label="确认新密码" minimum={12}/>
      <button disabled={busy}>{t('保存新密码并重新登录')}</button></form></details>
    <details><summary>{t('最近登录设备（最多 30 次）')}</summary><ul>{devices.map((d,i)=><li key={i}>
      <time>{localMinute(d.at_time)}</time> · {d.peer} · {d.device||t('未知设备')}
    </li>)}</ul>{!devices.length&&<p>{t('暂无设备记录。')}</p>}</details><ErrorText error={error}/></Panel>;
}
