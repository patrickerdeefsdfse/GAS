import React,{lazy,Suspense,useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
// Keep the cascade identical when staff and supplier modules arrive in either order.
import './contacts.css';
import './supplier-file-picker.css';
import './supplier-draft.css';
import './material-form.css';
import './a17-review.css';
import './mcp-platform.css';
import './admin-portal.css';
import './supplier-portal.css';
import './help-window.css';
import {createRoot} from 'react-dom/client';
import {api,fmt,forms,localMinute,navigationPages,pages,pageTitle,terms,taskFlowNumber} from './domain';
import {Btn,Context,ErrorText,Field,Result,useApp} from './ui';
import ActionForm,{TemplateDetail} from './ActionForm';
import MaterialPacket from './MaterialPacket';
import {Archive,ItemDetail,TaskMaterials} from './Archive';
import {LinkForm,PickLinkMaterial} from './Association';
import {UnreadAnnouncementGate} from './Communications';
import {Brand,employeeSections,supplierSections,Navigation,MobileMenu,platformName,platformNameEnglish} from './WorkspaceNavigation';
import ManualReader from './HelpWindow';
import {SupplierLanguage,rememberSupplierLanguage,savedSupplierLanguage,supplierText,useSupplierText} from './SupplierLanguage';
import './style.css';
import './studio.css';
import './role-readability.css';
import './workspace-spacing.css';
import {openDialog,closeDialog} from './dialogCompat';
import {PasswordInput,RecoveryForm,readSupplierInvitation,hasSupplierFragment,clearSupplierFragment,ContinueInvitation,supplierEntry} from './SupplierAccess';

const endedSessionKey='gpcm-ended-session';
const Pages=lazy(()=>import('./Pages'));
const SupplierPortal=lazy(()=>import('./SupplierPortal'));
const supplierNavigation=['工作台',...supplierSections.flatMap(([,items])=>items)];

class PageContent extends React.Component {
  state={failed:false};
  static getDerivedStateFromError(){return {failed:true};}
  render(){
    const en=this.props.language==='en';
    if(this.state.failed)return <div role="alert">
      <p>{en?'The page could not be displayed. Reload it or try the latest Edge or Chrome. If this continues, tell support your account, page and time.':'页面暂时无法显示。请重新加载，或用新版 Edge、Chrome 打开。若仍有问题，请将账号、页面名称和时间反馈给平台管理员。'}</p>
      <button type="button" onClick={()=>location.reload()}>{en?'Reload page':'重新加载页面'}</button></div>;
    return <Suspense fallback={<p role="status">{en?'Loading page…':'正在加载页面…'}</p>}>{this.props.children}</Suspense>;
  }
}
function WorkspaceClock() {
  const [now,setNow]=useState(()=>new Date());
  useEffect(()=>{
    let timer;
    function sync(){
      window.clearTimeout(timer);
      const current=new Date();
      setNow(current);
      timer=window.setTimeout(sync,60000-current.getTime()%60000);
    }
    sync();
    document.addEventListener('visibilitychange',sync);
    return ()=>{
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange',sync);
    };
  },[]);
  return <time dateTime={now.toISOString()}>{localMinute(now)}</time>;
}

const iamErrors={
  state_expired:'IAM 登录已过期，请重新发起登录。',
  state_invalid:'IAM 登录校验失败，请重新发起登录。',
  invalid_state:'IAM 登录校验失败，请重新发起登录。',
  access_denied:'公司 IAM 未授予当前账号访问权限，请联系系统管理员。',
  iam_not_configured:'公司 IAM 接入待配置，请联系系统管理员。',
  iam_invalid_state:'IAM 登录校验已失效，请重新发起登录。',
  iam_login_denied:'公司 IAM 未完成授权，请重新登录或联系系统管理员。',
  iam_missing_code:'IAM 登录未完成，请重新发起登录。',
  iam_unavailable:'公司 IAM 暂时不可用，请稍后重试。',
  iam_invalid_profile:'公司 IAM 返回的身份资料不完整，请联系系统管理员。',
  iam_account_disabled:'当前公司账号已停用，请联系系统管理员。',
  iam_account_role:'当前公司账号尚未获准访问本系统，请联系系统管理员。',
  iam_token_expired:'IAM 登录凭据已失效，请重新发起登录。',
  account_disabled:'当前账号已停用，请联系系统管理员。',
};
function callbackMessage() {
  const params=new URLSearchParams(location.search);
  const code=params.get('iam_error') || params.get('auth_error');
  const containsCallback=params.has('code') || params.has('state') || Boolean(code);
  if(!containsCallback) return '';
  for(const key of ['iam_error','auth_error','code','state','error','error_description']) params.delete(key);
  const remaining=params.toString();
  history.replaceState(null,'',location.pathname+(remaining?'?'+remaining:'')+location.hash);
  return iamErrors[code] || '公司 IAM 登录未完成，请重新发起登录。';
}
function LanguageSwitch({language,onToggle}) {
  const target=language==='en'?'zh-CN':'en';
  return <button type="button" className="quiet supplier-language-switch" lang={target} onClick={onToggle}>{target==='en'?'English':'中文'}</button>;
}
function Login({refresh,initialError,access,notice,language,onToggle,invitation,clearInvitation}) {
  const t=useSupplierText();
  const [rotate,setRotate]=useState(false);
  const [settingPassword,setSettingPassword]=useState(false);
  const [error,setError]=useState(''),[busy,working]=useState(false);
  const separated=access?.mode==='iam_supplier';
  async function login(e) {
    e.preventDefault();if(busy)return;working(true);setError('');
    try {
      const credentials=Object.fromEntries(new FormData(e.target));
      if(typeof credentials.name==='string')credentials.name=credentials.name.trim();
      if(rotate&&credentials.new_password!==credentials.confirm)throw Error('两次新密码不一致。');
      delete credentials.confirm;
      if(separated) credentials.entry='supplier';
      await api('/api/login',credentials);clearInvitation();await refresh();
    }
    catch(err){if(err.status===428)setRotate(true);setError(err.message)}finally{working(false)}
  }
  const portal=access?.portal_mode;
  return <main id="login"><section className={'signin'+(separated?' signin-separated':'')+(portal?' signin-single':'')}>
    <div className="signin-heading"><Brand heading/><LanguageSwitch language={language} onToggle={onToggle}/></div>
    {!access?<><ErrorText error={initialError || '暂时无法读取登录配置，请重新打开页面。'}/>
      <button type="button" onClick={()=>location.reload()}>{t('重新读取登录配置')}</button></>:<>
    {portal==='employee'&&invitation&&<ContinueInvitation invitation={invitation}/>}
    <div className={separated?'signin-options':undefined}>
    {separated&&portal!=='supplier'&&<section className="login-entry"><h2>{t('公司员工')}</h2><p className="hint">{t('使用公司统一身份认证进入工作台。')}</p>
        {access.iam_configured?<a className="login-iam" href="/api/iam/login">{t('IAM 登录')}</a>:
          <><button type="button" disabled>{t('IAM 登录（待配置）')}</button><p className="hint" role="status">{t('公司 IAM 接入待配置，请联系系统管理员。')}</p></>}
      </section>}
      {portal!=='employee'&&<section className={separated?'login-entry supplier-entry':undefined}>
        {separated&&<h2>{t('供应商')}</h2>}
        {(!separated||(!invitation&&!settingPassword))&&<>
        {separated&&<p className="hint">{t('使用本厂的厂商代码和已开通的密码。')}</p>}<form id="loginForm" onSubmit={login}>
          <label>{t(separated?'厂商代码':'账号')}<input name="name" required autoComplete="username"/></label>
          <PasswordInput name="password" label="密码" autoComplete="current-password"/>
          {rotate&&<><PasswordInput name="new_password" minimum={12} label="新密码（至少 12 位）"/><PasswordInput name="confirm" minimum={12} label="确认新密码"/></>}
          <button disabled={busy}>{t(busy?'正在登录…':separated?'供应商登录':'登录')}</button>
        </form></>}
        {separated&&<RecoveryForm mailConfigured={access.supplier_verification_mail_configured} invitation={invitation} clearInvitation={clearInvitation}
          signingIn={busy} onActiveChange={active=>{setSettingPassword(active);setRotate(false);setError('');}}/>}
      </section>}</div><ErrorText error={error||initialError}/>
    {portal==='employee'&&!invitation&&<p className="hint"><a href={supplierEntry} rel="noreferrer">{t('供应商登录')}</a></p>}
    {notice&&!error&&!initialError&&<p className="good" role="status">{t(notice)}</p>}
    </>}
  </section></main>;
}
const pageHelp={
  待办任务:['仅显示由你负责和暂无负责人的待办。查看全部流程请到「流程查询」。',''],
  均质库:['按报告状态和流程状态查看均质材料。','查看本厂的材料与历史报告，办理到期更新。'],
  创建均质:['','填写材料和成分，并上传对应的报告原件。'],
  产品管理:['查询物料或 BOM，核对供货来源后导出客户资料。'],
  物质库:['查找 CAS 资料，追溯物质涉及的均质、料号和供应商。'],
  环保调查:['选择供应商下发调查，查看并审核反馈。'],
  'ERP 联调':['核对 ERP 推送回执、主数据及订单触发结果。'],
  'MCP 插件平台':['将环保流程查询工具接入公司 DSH，使用当前员工身份查询业务。'],
  系统设置:['维护流程和报告提醒规则，管理员工账号。'],
  研发配置表:['按物料分类指定审核负责人。修改后对新送审的流程生效。'],
};

function pageFromUrl(){
  const page=new URL(location.href).searchParams.get('page')||pages[0];
  return page===terms.newMaterial?'创建均质':page;
}
function writePageUrl(name,replace=false,task=null,intent) {
  const url=new URL(location.href);
  if(name!=='冲突矿产调查')url.searchParams.delete('mineral');
  if(name!=='变更')url.searchParams.delete('mes');
  if(name===terms.materialLibrary&&intent?.reportUpdates)url.searchParams.set('reportUpdates','1');
  else url.searchParams.delete('reportUpdates');
  if(name!=='麦米环保标准'&&url.searchParams.has('clause')){
    url.searchParams.delete('clause');
    url.searchParams.delete('substance');
  }
  if(name===pages[0])url.searchParams.delete('page');else url.searchParams.set('page',name);
  if(url.hash==='#workspace-title')url.hash='';
  const entry=name==='冲突矿产调查'&&intent?.mineralReview?{mineralReview:true}:task==null?null:{task};
  if(url.href!==location.href||(history.state?.task??null)!==task)history[replace?'replaceState':'pushState'](entry,'',url);
}
function Dialog({view,openHelp}) {
  const {open,close}=useApp(),dialog=useRef(null),[loaded,setLoaded]=useState(null),[error,setError]=useState('');
  const t=useSupplierText();
  const {kind,props}=view;
  const item=kind==='item'?props.item:null, material=props.material&&['material','link','packet'].includes(kind)?props.material:null;
  const query=item?'/api/item?item='+encodeURIComponent(item):material?'/api/material?material='+encodeURIComponent(material):null;
  const detail=props.detail||loaded;
  useLayoutEffect(()=>{const node=dialog.current;openDialog(node);return ()=>closeDialog(node)},[]);
  useEffect(()=>{
    if(!query||props.detail) return;
    const controller=new AbortController();
    api(query,undefined,controller.signal).then(setLoaded).catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>controller.abort();
  },[query,props.detail]);
  const titles={action:t(forms[props.action]?.[0]),template:props.record?.customer+' · 模板 '+props.record?.version,
    task:t(terms.workflow)+' · '+taskFlowNumber(props.task),link:t(terms.linkSection),
    item:props.item+' · '+t(terms.itemBreakdown),material:props.historyRevision?
      (props.historyName||props.material)+' · '+(t('历史版本 {n}').replace('{n}',props.historyRevision)):
      (detail?.material?.name||props.material)+' · '+t(terms.materialArchive),
    packet:detail?.material?detail.material.name+' · '+t('编辑均质材料'):t(terms.newMaterial),result:props.title||t('操作结果')};
  let content;
  if(error) content=<ErrorText error={error}/>;
  else if(query&&!detail) content=<p className="hint" role="status">{t('正在读取档案…')}</p>;
  else switch(kind) {
    case 'action':content=props.action==='template'?<TemplateDesigner {...props}/>:<ActionForm {...props}/>;break;
    case 'template':content=<TemplateDetail {...props}/>;break;
    case 'packet':content=<MaterialPacket {...props} detail={detail||{}}/>;break;
    case 'material':content=<Archive {...props} detail={detail}/>;break;
    case 'item':content=<ItemDetail detail={detail}/>;break;
    case 'task':content=<TaskMaterials {...props}/>;break;
    case 'link':content=material?<LinkForm {...props} detail={detail}/>:<PickLinkMaterial {...props}/>;break;
    case 'result':content=<><Result result={props.result}/><div className="modal-actions">
      {props.task&&<Btn onClick={()=>open('task',{task:props.task})}>继续填写材料</Btn>}
      {props.material&&<Btn quiet onClick={()=>open('material',{material:props.material})}>返回均质材料档案</Btn>}
      <Btn quiet onClick={close}>完成</Btn></div></>;break;
  }
  return <dialog id="modal" ref={dialog} data-workspace-view={kind} aria-labelledby="modalTitle" onCancel={event=>{
    // Dismissing a native file picker also sends a cancel event from its input.
    if(event.target!==event.currentTarget)return;
    event.preventDefault();
    close();
  }}>
    <div className="dialog-head"><h2 id="modalTitle">{titles[kind]}</h2>
      <div className="dialog-head-actions">
        {openHelp&&<button type="button" className="quiet" aria-haspopup="dialog" onClick={event=>openHelp(event.currentTarget)}>{t('操作手册')}</button>}
        <button type="button" id="dismiss" className="quiet" onClick={close}>{t('关闭')}</button>
      </div>
    </div>
    <section id="dialogBody">{content}<ErrorText error={view.error}/></section></dialog>;
}
function clearLegacyHelpHistory() {
  try { sessionStorage.removeItem('workbench.help-history.v1'); } catch {}
}
function App() {
  const [invitation,setInvitation]=useState(readSupplierInvitation);
  const [mangledInvitation,setMangledInvitation]=useState(()=>!readSupplierInvitation()&&hasSupplierFragment());
  const openedInvitation=useRef(Boolean(invitation));
  const clearInvitationState=useCallback(()=>{
    clearSupplierFragment();
    setInvitation(null);
    setMangledInvitation(false);
  },[]);
  const [data,setData]=useState(null),[ready,setReady]=useState(false),[error,setError]=useState(''),[page,setPage]=useState(pageFromUrl);
  const [access,setAccess]=useState(null);
  const [loginNotice,setLoginNotice]=useState('');
  const [logoutPending,setLogoutPending]=useState(false),[logoutError,setLogoutError]=useState('');
  const [helpOpen,setHelpOpen]=useState(false),helpTrigger=useRef(null);
  const [view,setView]=useState(null),serial=useRef(0);
  const activeSession=useRef(null),authEpoch=useRef(0);
  const heading=useRef(null),focusNext=useRef(false);
  const [initialTask,setInitialTask]=useState(()=>history.state?.task??null);
  const contactIntent=useRef(null),completedFirstContacts=useRef(false);
  const [contactPrompt,setContactPrompt]=useState(false),[contactsUnlocked,setContactsUnlocked]=useState(false);
  const [language,setLanguage]=useState(savedSupplierLanguage);
  const refresh=useCallback(async()=>{
    const epoch=authEpoch.current;
    const next=await api('/api/overview?slim=1');
    if(epoch!==authEpoch.current) throw Error('会话已结束，请重新登录。');
    activeSession.current=next.user.help_history_scope||true;
    setData(next);setReady(true);setError('');setLoginNotice('');return next;
  },[]);
  function signedOut(event) {
    const unauthorized=event?.type==='workbench-unauthorized';
    const expired=unauthorized&&activeSession.current;
    if(!event&&typeof activeSession.current==='string'){
      // This opaque identifier lets other tabs discard only the session that just ended.
      try{localStorage.setItem(endedSessionKey,activeSession.current);localStorage.removeItem(endedSessionKey);}catch{}
    }
    authEpoch.current+=1;
    activeSession.current=null;
    contactIntent.current=null;completedFirstContacts.current=false;setContactPrompt(false);setContactsUnlocked(false);
    clearLegacyHelpHistory();
    setData(null);setView(null);setReady(true);setLogoutError('');setHelpOpen(false);
    if(expired||!unauthorized){setPage(pages[0]);setInitialTask(null);writePageUrl(pages[0],true);}
    if(expired){setLoginNotice('');setError('登录状态已失效，请重新登录并检查刚才办理的资料。');}
    else if(!unauthorized)setError('');
  }
  async function logout() {
    if(logoutPending)return;
    const epoch=authEpoch.current;
    setLogoutError('');
    setLogoutPending(true);
    try {
      await api('/api/logout',{});
      if(authEpoch.current===epoch)signedOut();
    } catch (error) {
      if(authEpoch.current===epoch)setLogoutError('退出登录未完成。'+error.message);
    } finally {
      setLogoutPending(false);
    }
  }
  useEffect(()=>{
    clearLegacyHelpHistory();
    function otherTabSignedOut(event){
      if(event.key===endedSessionKey&&event.newValue&&event.newValue===activeSession.current)signedOut(event);
    }
    function resumeDocument(event){
      if(event.persisted&&activeSession.current)window.location.reload();
    }
    function onHashChange(){
      const next=readSupplierInvitation();
      if(next){
        openedInvitation.current=true;
        setInvitation(next);
        setMangledInvitation(false);
      }else if(hasSupplierFragment()){
        setMangledInvitation(true);
      }
    }
    window.addEventListener('storage',otherTabSignedOut);
    window.addEventListener('pageshow',resumeDocument);
    window.addEventListener('workbench-unauthorized',signedOut);
    window.addEventListener('hashchange',onHashChange);
    (async()=>{
      const callbackError=callbackMessage();
      try {
        let options;
        try {options=await api('/api/auth/options');}
        catch(err){if(err.status===404)options={mode:'accounts'};else throw err;}
        setAccess(options);
        if(openedInvitation.current&&options.mode==='iam_supplier'){setReady(true);return;}
        const ticket=new URLSearchParams(location.hash.slice(1)).get('ticket');
        if(ticket){
          history.replaceState(null,'',location.pathname);
          if(options.mode!=='iam_supplier')await api('/api/login',{ticket});
        }
        await refresh();
        if(callbackError)setError(callbackError);
      }catch(err){setReady(true);if(callbackError)setError(callbackError);else if(err.message!=='请登录')setError(err.message)}
    })();
    return ()=>{
      window.removeEventListener('storage',otherTabSignedOut);
      window.removeEventListener('pageshow',resumeDocument);
      window.removeEventListener('workbench-unauthorized',signedOut);
      window.removeEventListener('hashchange',onHashChange);
    };
  },[refresh]);
  const open=(kind,props={})=>{setError('');setView({kind,props,key:++serial.current});};
  const close=()=>setView(null);
  const openHelp=data?.user.help_enabled===true?trigger=>{
    helpTrigger.current=trigger;setHelpOpen(true);
  }:undefined;
  function closeHelp(){
    setHelpOpen(false);
    requestAnimationFrame(()=>{if(helpTrigger.current?.isConnected)helpTrigger.current.focus();});
  }
  const alert=err=>{const message=err?.message||String(err);if(view)setView(v=>v&&({...v,error:message}));else setError(message);};
  const supplier=data?.user.role==='supplier';
  const locale=!data||supplier?language:'zh';
  useEffect(()=>locale==='en'?enableEnglishValidation():undefined,[locale]);
  const t=value=>supplierText(locale,value);
  const allowed=supplier?supplierNavigation:navigationPages(data?.user.role,data?.user.mcp_platform)
    .filter(p=>data?.user.can_manage_accounts!==false||!['系统管理','系统设置'].includes(p));
  const firstContacts=Boolean(supplier&&data.contact_confirmation?.first_required);
  const currentPage=firstContacts?'账户信息':allowed.includes(page)?page:allowed[0];
  const sections=supplier?supplierSections:employeeSections;
  const section=sections.find(([,items])=>items.includes(currentPage))?.[0];
  const employeeName=!supplier&&data?.user.role!=='integration'&&data?.user.display_name?.trim();
  const accountLabel=employeeName||data?.user.name;
  const identity=supplier?t('供应商工作台')+' · '+data.user.supplier:data?.user.role==='integration'?'接口工作台':'员工工作台';
  const description=pageHelp[currentPage]?.[supplier?1:0];
  function rememberContactIntent(name,task=null){
    contactIntent.current={supplier:data.user.supplier,page:name,task};
    history.replaceState({...history.state,contactIntent:contactIntent.current},'',location.href);
  }
  function finishContactSetup(){
    const intent=contactIntent.current;
    const destination=allowed.includes(intent?.page)&&intent.supplier===data.user.supplier?intent.page:'工作台';
    contactIntent.current=null;completedFirstContacts.current=true;setContactPrompt(false);setContactsUnlocked(true);
    focusNext.current=true;writePageUrl(destination,true,intent?.task??null);
    setInitialTask(intent?.task??null);setPage(destination);setError('');
  }
  const navigate=(name,entry)=>{
    if(!allowed.includes(name))return;
    const task=name===terms.taskList||name===terms.history?entry?.task??null:null;
    if(firstContacts&&name!=='账户信息'){
      rememberContactIntent(name,task);setContactPrompt(true);return;
    }
    if(name!==currentPage){
      setContactsUnlocked(false);
      focusNext.current=true;writePageUrl(name,false,task,entry);setInitialTask(task);setPage(name);setError('');
    }
  };
  function clearInitialTask(){if(initialTask!=null){setInitialTask(null);writePageUrl(currentPage,true);}}
  useEffect(()=>{
    function restore(){focusNext.current=true;setView(null);setHelpOpen(false);setError('');setInitialTask(history.state?.task??null);setPage(pageFromUrl());}
    window.addEventListener('popstate',restore);return ()=>window.removeEventListener('popstate',restore);
  },[]);
  useEffect(()=>{
    if(firstContacts){
      const saved=history.state?.contactIntent;
      if(!contactIntent.current&&saved?.supplier===data.user.supplier&&allowed.includes(saved.page))contactIntent.current=saved;
      if(currentPage!==page){
        const target=allowed.includes(page)?page:'工作台',task=initialTask;
        writePageUrl(currentPage,true);rememberContactIntent(target,task);
        setPage(currentPage);setInitialTask(null);
      }
    }else if(data&&currentPage!==page){writePageUrl(currentPage,true);setPage(currentPage);}
  },[data,currentPage,page,firstContacts,initialTask]);
  useEffect(()=>{
    if(focusNext.current){focusNext.current=false;window.scrollTo(0,0);heading.current?.focus({preventScroll:true});}
  },[currentPage]);
  useEffect(()=>{
    document.documentElement.lang=locale==='en'?'en':'zh-CN';
    document.title=locale==='en'?platformNameEnglish:platformName;
  },[locale]);
  function changeLanguage(){
    const next=language==='en'?'zh':'en';
    setLanguage(next);
    rememberSupplierLanguage(next);
  }
  const displayPage=t(pageTitle(currentPage,supplier));
  function passwordChanged() {
    signedOut();setLoginNotice('密码已修改，请使用新密码重新登录。');
  }
  const loginError=error||(mangledInvitation?'激活链接不完整或格式有误，请重新复制邮件中的完整链接，或点击下方「首次激活 / 忘记密码」改用邮箱验证码。':'');
  return <SupplierLanguage.Provider value={locale}><PageContent language={locale}><Context.Provider value={{data,refresh,passwordChanged,open,close,alert,navigate,initialTask,clearInitialTask}}>
    {!ready?<p role="status" className="signin">{t('正在进入工作台…')}</p>:!data?<Login refresh={refresh} initialError={loginError} access={access} notice={loginNotice} language={language} onToggle={changeLanguage} invitation={invitation} clearInvitation={clearInvitationState}/>:<div id="shell">
      <a href="#workspace-title" className="skip-link">{t('跳到页面内容')}</a>
      <aside><Brand/><Navigation sections={sections} allowed={allowed} current={currentPage} navigate={navigate} openHelp={openHelp} supplier={supplier} firstContacts={firstContacts}/>
        <footer><i className="identity-monogram" aria-hidden="true">{Array.from(accountLabel)[0]}</i><div><strong title={employeeName?data.user.name.replace(/^iam:/,''):undefined}>{accountLabel}</strong><span>{data.user.role==='reviewer'&&data.user.can_manage_accounts===false?'普通员工':t(fmt(data.user.role))}</span></div></footer></aside>
      <main><header className="workspace-header">
        <div className="workspace-header-main">
          <MobileMenu sections={sections} allowed={allowed} current={currentPage} navigate={navigate} identity={employeeName?identity+' · '+employeeName:identity} openHelp={openHelp} supplier={supplier} firstContacts={firstContacts}/>
          <div className="workspace-trail"><span className="workspace-identity">{identity}</span>
            {section&&<><span className="trail-slash" aria-hidden="true">/</span><span>{t(section)}</span></>}</div>
          <div className="workspace-session"><WorkspaceClock/>
            {supplier&&<LanguageSwitch language={language} onToggle={changeLanguage}/>}
            <Btn quiet disabled={logoutPending} onClick={logout}>{logoutPending?'正在退出…':'退出登录'}</Btn></div>
        </div>
      </header>
        <section className="page"><ErrorText error={logoutError}/><div className="workspace-page-heading">
          <h1 id="workspace-title" ref={heading} tabIndex={-1}>{displayPage}</h1>
          {description&&<p>{t(description)}</p>}
        </div>
          {supplier&&contactsUnlocked&&<div className="good"><span role="status">{t('联系方式已确认，业务功能已解锁。')}</span>
            {data.announcements?.some(note=>note.unread)&&<Btn link onClick={()=>setContactsUnlocked(false)}>查看未读公告</Btn>}
          </div>}
          <div id="content" data-page={currentPage}><PageContent key={currentPage} language={locale}>
            {supplier?<SupplierPortal page={currentPage} navigate={navigate} contactPrompt={contactPrompt}
              closeContactPrompt={()=>setContactPrompt(false)} finishContactSetup={finishContactSetup}
              completedFirstContacts={completedFirstContacts.current}/>:<Pages page={currentPage}/>}
          </PageContent></div><ErrorText error={error}/></section></main>
      {view&&<Dialog key={view.key} view={view} openHelp={openHelp}/>}
      {supplier&&!firstContacts&&!contactsUnlocked&&<UnreadAnnouncementGate key={'announcements:'+ (data.user.help_history_scope??data.user.name)}
        announcements={data.announcements||[]} scope={data.user.help_history_scope}/>}
      {openHelp&&helpOpen&&<ManualReader key={locale+data.user.help_history_scope}
        onClose={closeHelp}/>}</div>}
  </Context.Provider></PageContent></SupplierLanguage.Provider>;
}
const evidencePath=location.pathname.match(/^\/api\/evidence\/(\d+)$/);
const preview=evidencePath&&new URLSearchParams(location.search).get('inline')==='1';
const EvidencePreview=lazy(()=>import('./EvidencePreview'));
createRoot(document.getElementById('root')).render(preview?
  <PageContent language={savedSupplierLanguage()}>
    <EvidencePreview id={evidencePath[1]} language={savedSupplierLanguage()}/>
  </PageContent>:<App/>);
import TemplateDesigner from './TemplateDesigner';
import {enableEnglishValidation} from './supplierFormValidation';
