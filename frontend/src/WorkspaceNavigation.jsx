import React,{useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {useSupplierText} from './SupplierLanguage';
import {pageTitle,terms} from './domain';

export const employeeSections=[
  ['认证流程',[terms.taskList,terms.history,'环保调查','变更']],
  ['材料与产品',[terms.materialLibrary,'产品管理','物质库','麦米环保标准']],
  ['供应与接入',['供应商管理','ERP 联调','MCP 插件平台']],
  ['系统运维',['培训与知识库','系统管理','系统设置','监控日志']],
];
export const supplierSections=[
  ['认证流程',[terms.taskList,terms.history]],
  ['材料填报',['创建均质',terms.materialLibrary]],
  ['厂商资料',['账户信息','培训与知识库']],
];

export function Brand() {
  const t=useSupplierText();
  return <div className="brand"><span className="brand-mark" aria-hidden="true"><i/><i/><i/></span>{t('物料环保认证')}</div>;
}

function GroupMenu({name,items,index,current,navigate,compact}) {
  const t=useSupplierText();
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
        className={'page-link'+(item===current?' current':'')} onClick={()=>navigate(item)}>{t(pageTitle(item))}</button>)}
    </div>
  </section>;
}

export function Navigation({sections,allowed,current,navigate,openHelp,supplier=false,compact=false}) {
  const t=useSupplierText();
  return <nav className="workbench-nav" aria-label={t(compact?'移动业务导航':'业务导航')}>
    {allowed.includes('工作台')&&<button type="button" aria-current={current==='工作台'?'page':undefined}
      className={'home-link'+(current==='工作台'?' current':'')} onClick={()=>navigate('工作台')}>
      <span aria-hidden="true" className="menu-symbol home-symbol"/>{t(pageTitle('工作台',supplier))}</button>}
    {sections.map(([name,group],index)=>{
      const items=group.filter(item=>allowed.includes(item));
      return items.length>0&&<GroupMenu key={name} name={name} index={index} items={items}
        current={current} navigate={navigate} compact={compact}/>;
    })}
    {openHelp&&<button type="button" className="help-nav-link" aria-haspopup="dialog"
      onClick={event=>openHelp(event.currentTarget)}>
      <span className="menu-symbol help-symbol" aria-hidden="true"/>{t('AI 操作问答')}
    </button>}
  </nav>;
}

export function MobileMenu({sections,allowed,current,navigate,identity,openHelp,supplier}) {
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
      <Navigation sections={sections} current={current} allowed={allowed} compact supplier={supplier} openHelp={openHelp?()=>{
        setVisible(false);openHelp(opener.current);
      }:undefined} navigate={name=>{
        setVisible(false);navigate(name);
      }}/>
    </dialog>
  </div>;
}
