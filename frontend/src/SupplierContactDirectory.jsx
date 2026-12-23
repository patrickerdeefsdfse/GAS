import React,{useState} from 'react';
import {can} from './domain';
import {Btn,Field,Table,useApp} from './ui';
import {useCatalog,CatalogControls} from './Catalog';

export default function SupplierContactDirectory({supplier='',supplierName='',management=false}) {
  const {data,open}=useApp();
  const [query,setQuery]=useState('');
  const [term,setTerm]=useState(supplier);
  const [selected,setSelected]=useState(supplier?{code:supplier,name:supplierName}:null);
  const keyword=management&&!selected?term.trim():'';
  const catalog=useCatalog('directory-contacts',{supplier:management?selected?.code||'':supplier,q:query,
    ...(management?{directory:'management'}:{}),...(keyword?{target_q:keyword}:{})});
  const matches=catalog.supplierChoices;
  const target=selected||(matches.length===1?matches[0]:null);
  const filtered=query.trim()||catalog.hasColumns||keyword&&!target;
  const empty=filtered?'没有符合筛选条件的联系人。':target?
    '该厂商暂无可核实的联系方式。请向采购核对后新增联系人，或请供应商登录后登记。':'暂无联系人。';
  function changeSupplier(text,choice=null){
    setTerm(text);setSelected(choice);catalog.setPage(1);
  }
  function clearFilters(){
    changeSupplier('');setQuery('');catalog.tableFilters.onColumnFiltersChange({});
  }
  const contactSearch=<Field label="搜索联系人" type="search" placeholder="姓名、职务、邮箱或电话" value={query}
    onChange={value=>{setQuery(value);catalog.setPage(1)}}/>;
  return <>
    {management?<div className="admin-inline-fields">
      <Field label="厂商代码或名称" type="search" maxLength={200} placeholder="全部供应商，支持部分匹配"
        value={term} onChange={changeSupplier}/>
      {matches.length>1&&<Field label="选择厂商" value="" options={[[ '',catalog.moreSupplierChoices?'全部匹配（仅列前 10 家，可继续输入）':'全部匹配厂商'],
        ...matches.map(s=>[s.code,s.code+' · '+s.name])]} onChange={code=>changeSupplier(code,matches.find(s=>s.code===code))}/>}
      {target&&<span className="hint">{target.code} · {target.name}</span>}
      {contactSearch}
      {can(data,'contact')&&<Btn disabled={!!keyword&&!target}
        onClick={()=>open('action',{action:'contact',supplier:target?.code||''})}>新增联系人</Btn>}
      {(term||query||catalog.hasColumns)&&<Btn quiet onClick={clearFilters}>清除筛选</Btn>}
    </div>:contactSearch}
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
