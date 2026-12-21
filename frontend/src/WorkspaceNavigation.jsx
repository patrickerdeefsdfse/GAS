import React,{useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {useSupplierText} from './SupplierLanguage';
import {pageTitle,supplierPendingCount,terms} from './domain';
import {useApp} from './ui';
import {SuggestionButton} from './SupplierSuggestions';

export const employeeSections=[
  ['认证流程',[terms.taskList,terms.history,'环保调查','冲突矿产调查','变更']],
  ['材料与产品',[terms.materialLibrary,'产品管理','历史报告','物质库','麦米环保标准']],
  ['供应与接入',['供应商管理','供应商建议','ERP 联调','MCP 插件平台']],
  ['系统运维',['运营看板','培训与知识库','系统管理','研发配置表','系统设置','监控日志']],
];
export const supplierSections=[
  ['认证流程',[terms.taskList,terms.history,'冲突矿产调查']],
  ['材料填报',['创建均质',terms.materialLibrary]],
  ['厂商资料',['账户信息','培训与知识库']],
];

export const platformName='麦格米特绿色产品GPM管理平台';
export const platformNameEnglish='Megmeet Green Product (GPM) Management Platform';

export function Brand({heading=false}) {
  const t=useSupplierText();
  const Tag=heading?'h1':'div';
  const name=t(platformName);
  return <Tag className="brand"><span className="brand-mark" aria-hidden="true">GPM</span>
    <span>{!heading&&name===platformName?<><span className="brand-company">麦格米特绿色产品</span>GPM管理平台</>:name}</span>
  </Tag>;
}

function GroupMenu({name,items,index,current,navigate,compact,firstContacts}) {
  const t=useSupplierText();
  const data=useApp()?.data;
  const showPending=data?.user?.role==='supplier'&&!firstContacts&&items.includes(terms.taskList);
  const totalPending=showPending?supplierPendingCount(data):0;
  const mineralPending=data?.user?.role==='supplier'&&!firstContacts&&data.mineral_pending_count;
  const [expanded,setExpanded]=useState(!compact||items.includes(current));
  const active=items.includes(current);
  const id=useId();
  useEffect(()=>{if(active) setExpanded(true);},[active,current]);
  return <section className={'section-menu'+(active?' has-current':'')}>
    <button type="button" className="section-toggle" aria-expanded={expanded} aria-controls={id}
      onClick={()=>setExpanded(!expanded)}>
      <span className={'menu-symbol symbol-'+index} aria-hidden="true"/>{t(name)}<i className="menu-chevron" aria-hidden="true"/>
    </button>
    <div className="section-children" id={id} hidden={!expanded}>
      {items.map(item=><button key={item} type="button" aria-current={item===current?'page':undefined}
        className={'page-link'+(item===current?' current':'')} onClick={()=>navigate(item)}>{t(pageTitle(item))}
        {item===terms.taskList&&totalPending>0&&<small className="task-nav-count">{totalPending}</small>}
        {item==='冲突矿产调查'&&mineralPending>0&&<small className="mineral-nav-count">{mineralPending}</small>}
        {firstContacts&&item!=='账户信息'&&<small className="first-contact-locked">{t('待解锁')}</small>}</button>)}
    </div>
  </section>;
}

export function Navigation({sections,allowed,current,navigate,openHelp,supplier=false,compact=false,firstContacts=false,closeDrawer}) {
  const t=useSupplierText();
  return <nav className="workbench-nav" aria-label={t(compact?'移动业务导航':'业务导航')}>
    {allowed.includes('工作台')&&<button type="button" aria-current={current==='工作台'?'page':undefined}
      className={'home-link'+(current==='工作台'?' current':'')} onClick={()=>navigate('工作台')}>
      <span aria-hidden="true" className="menu-symbol home-symbol"/>{t(pageTitle('工作台',supplier))}
      {firstContacts&&<small className="first-contact-locked">{t('待解锁')}</small>}</button>}
    {sections.map(([name,group],index)=>{
      const items=group.filter(item=>allowed.includes(item));
      return items.length>0&&<GroupMenu key={name} name={name} index={index} items={items}
        current={current} navigate={navigate} compact={compact} firstContacts={firstContacts}/>;
    })}
    {supplier&&!firstContacts&&<SuggestionButton beforeOpen={closeDrawer}/>}
    {!supplier&&typeof window!=='undefined'&&window.location?.origin==='https://gpm.megmeet.com:7443'&&
      <a className="internal-upload-link" href={'https://gpm.megmeet.com/?page='+encodeURIComponent(current)}
        target="_blank" rel="noopener noreferrer"
        title="仅限公司内网。在新标签页打开当前菜单，再选择文件上传。未保存的表单不会带入。">
        <span aria-hidden="true">↗</span>内网文件上传 · 443
      </a>}
    {openHelp&&<button type="button" className="help-nav-link" aria-haspopup="dialog"
      onClick={event=>openHelp(event.currentTarget)}>
      <span className="menu-symbol help-symbol" aria-hidden="true"/>{t('操作手册')}
    </button>}
  </nav>;
}

export function MobileMenu({sections,allowed,current,navigate,identity,openHelp,supplier,firstContacts}) {
  const t=useSupplierText();
  const [visible,setVisible]=useState(false),dialog=useRef(null),opener=useRef(null);
  const id=useId(),title=useId();
  useLayoutEffect(()=>{
    const node=dialog.current;
    if(!visible)return;
    node.showModal();
    const viewport=window.matchMedia('(min-width:921px)');
    const onResize=()=>{if(viewport.matches)setVisible(false);};
    viewport.addEventListener('change',onResize);
    return ()=>{viewport.removeEventListener('change',onResize);node.close();};
  },[visible]);
  return <div className="mobile-menu">
    <button type="button" ref={opener} className="menu-opener" aria-label={t('功能菜单')} aria-haspopup="dialog" aria-expanded={visible}
      aria-controls={id} onClick={()=>setVisible(true)}><span aria-hidden="true" className="menu-lines"/>{t('菜单')}</button>
    <dialog className="mobile-menu-drawer" ref={dialog} id={id} aria-labelledby={title}
      onCancel={event=>{event.preventDefault();setVisible(false);}}
      onClick={event=>{if(event.target===dialog.current){const rect=dialog.current.getBoundingClientRect();
        if(event.clientX>rect.right||event.clientY>rect.bottom)setVisible(false);}}}>
      <div className="drawer-heading"><h2 id={title}>{t('功能菜单')}</h2>
        <button type="button" className="quiet" onClick={()=>setVisible(false)}>{t('关闭')}</button></div>
      <p className="drawer-identity">{identity}</p>
      <Navigation sections={sections} current={current} allowed={allowed} compact supplier={supplier} firstContacts={firstContacts} closeDrawer={()=>setVisible(false)} openHelp={openHelp?()=>{
        setVisible(false);openHelp(opener.current);
      }:undefined} navigate={name=>{
        setVisible(false);navigate(name);
      }}/>
    </dialog>
  </div>;
}
