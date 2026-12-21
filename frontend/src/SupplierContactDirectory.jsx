import React,{useState} from 'react';
import {can} from './domain';
import {Btn,Field,Table,useApp} from './ui';
import {useCatalog,CatalogControls} from './Catalog';

export default function SupplierContactDirectory({supplier='',management=false}) {
  const {data,open}=useApp();
  const [query,setQuery]=useState('');
  const catalog=useCatalog('directory-contacts',{supplier,q:query,...(management?{directory:'management'}:{})});
  const filtered=query.trim()||catalog.hasColumns;
  const empty=filtered?'没有符合筛选条件的联系人。':supplier?
    '该厂商暂无可核实的联系方式。请向采购核对后新增联系人，或请供应商登录后登记。':'暂无联系人。';
  return <>
    <Field label="搜索联系人" type="search" placeholder="姓名、职务、邮箱或电话" value={query} onChange={setQuery}/>
    {catalog.rows.some(r=>r.origin?.endsWith('待核实'))&&
      <p className="hint">待核实资料仅供核对，不会用于发信、激活账号或找回密码。未标姓名的电话和邮箱需单独核实归属，再新增联系人。</p>}
    {(!catalog.loading&&!catalog.error||catalog.hasColumns)&&
      <Table {...catalog.tableFilters} rows={catalog.rows} cols={['supplier','name','origin','job','email','phone']}
        columnLabels={{name:'联系人',origin:'资料来源',job:'职务 / 负责人类型'}}
        mobileColumns={['supplier','name','origin','email']}
        empty={catalog.loading?'正在读取…':empty}
        actions={can(data,'contact')?r=>r.id!=null?<><Btn link onClick={()=>open('action',{...r,action:'contact'})}>编辑</Btn>
          <Btn link onClick={()=>open('action',{...r,action:'remove_contact'})}>移除</Btn></>:
          <span className="hint">{r.origin?.endsWith('待核实')?'仅供核对':'供应商维护'}</span>:undefined}/>}
    <CatalogControls catalog={catalog}/>
  </>;
}
