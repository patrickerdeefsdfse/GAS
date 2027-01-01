import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {api,fmt} from './domain';
import {ErrorText,Field,SearchTable} from './ui';
import {openDialog,closeDialog} from './dialogCompat';
import './rd-config.css';

const base='/api/admin/rd-config';
const categoryLabels={select:'选择',code:'分类代码',category:'分类名称',display_name:'负责人',owner:'负责人工号',status:'分派状态'};
const ownerLabels={display_name:'负责人',employee:'工号',count:'负责类别数',status:'账号状态'};
const titles={save_category:'修改类别',save_owner:'修改负责人',assign:'批量调整负责人',delete_category:'删除类别',
  delete_owner:'移除负责人',import:'导入分工表',match:'按料号试查'};
const nameOf=p=>p.display_name+' · '+p.employee;
const option=p=>[p.employee,nameOf(p)+(p.available?'':'（未启用）')];

function categoriesOf(data){
  const owners=new Map(data.owners.map(p=>[p.employee,p]));
  const groups=new Map();
  for(const r of data.categories){
    if(!groups.has(r.code))groups.set(r.code,new Set());
    groups.get(r.code).add(r.owner);
  }
  const sharedCodes=new Set([...groups].filter(([,group])=>group.size>1).map(([code])=>code));
  const rows=data.categories.map(r=>{
    const person=owners.get(r.owner);
    const status=!r.owner?'待分配':!person?.available?'账号未启用':sharedCodes.has(r.code)?'需匹配名称':'可分派';
    return {...r,display_name:person?.display_name,status};
  });
  return {rows,shared:sharedCodes.size};
}

function CategoryList({data,edit,focusOwner,clearOwner}){
  const [checked,setChecked]=useState(new Set());
  const {rows,shared}=categoriesOf(data);
  useEffect(()=>setChecked(new Set()),[data.revision,focusOwner]);
  function toggle(id){
    const next=new Set(checked);
    if(next.has(id))next.delete(id);else next.add(id);
    setChecked(next);
  }
  function cell(key,r){
    if(key==='select')return <input type="checkbox" aria-label={'选择 '+r.code+' '+r.category}
      checked={checked.has(r.id)} onChange={()=>toggle(r.id)}/>;
    if(key==='status')return <span className={'rd-status '+(r.status==='可分派'?'ready':r.status==='需匹配名称'?'shared':'pending')}>{r.status}</span>;
  }
  function bulk(matches){
    const selection=matches.filter(r=>checked.has(r.id));
    const all=matches.length>0&&selection.length===matches.length;
    return <>
      <button type="button" className="quiet" disabled={!matches.length}
        onClick={()=>setChecked(new Set(all?[]:matches.map(r=>r.id)))}>{all?'取消全选':'全选筛选结果'}</button>
      <button type="button" className={selection.length?'':'quiet'} disabled={!selection.length}
        onClick={()=>edit('assign',{selection})}>批量调整负责人{selection.length?'（'+selection.length+'）':''}</button>
      {checked.size>0&&!all&&<button type="button" className="link" onClick={()=>setChecked(new Set())}>清空勾选</button>}
    </>;
  }
  return <>
    <div className="rd-tools">
      <button type="button" onClick={()=>edit('save_category')}>新增类别</button>
      <button type="button" className="quiet" onClick={()=>edit('match')}>按料号试查</button>
      <button type="button" className="quiet" onClick={()=>edit('import')}>导入分工表</button>
      <a href={base+'/export.xlsx'} download>导出 Excel</a>
    </div>
    <p className="hint">先按 ERP 分类匹配，缺少分类代码时再用料号匹配。{shared>0&&'有 '+shared+' 个代码需结合分类名称判断。'}未匹配到唯一负责人的物料认证，由可办理的负责人轮流分担。无人可办理时保留在公共待办。</p>
    <p className="hint">均质材料跟随关联物料的审核人。未关联的均质材料只参考同一家供应商已关联物料的负责人。有多人时随机选一人，已开始审核的保留原办理人。暂无参考时，新提交的均质材料先进入公共待办，建立关联后再匹配。</p>
    {focusOwner&&<div className="rd-scope">正在查看 {nameOf(focusOwner)} 负责的类别
      <button className="link" type="button" onClick={clearOwner}>查看全部类别</button></div>}
    <SearchTable key={focusOwner?.employee} rows={focusOwner?rows.filter(r=>r.owner===focusOwner.employee):rows}
      cols={Object.keys(categoryLabels)} columnLabels={categoryLabels}
      mobileColumns={['select','code','category','display_name','status']} searchLabel="查找类别分工"
      searchPlaceholder="分类代码、名称、负责人或工号" searchColumns={['code','category','display_name','owner']}
      filters={{status:['可分派','需匹配名称','待分配','账号未启用']}} renderCell={cell} toolbarActions={bulk}
      empty={focusOwner?'该负责人目前没有分配的类别。':'暂无类别，请新增类别或导入分工表。'} actions={r=><>
        <button className="link" type="button" onClick={()=>edit('save_category',r)}>编辑</button>
        <button className="link rd-remove" type="button" onClick={()=>edit('delete_category',r)}>删除</button></>}/>
  </>;
}

function OwnerList({data,edit,showCategories}){
  const rows=data.owners.map(p=>({...p,count:data.categories.filter(r=>r.owner===p.employee).length,
    status:p.available?'已启用':'未启用'}));
  return <>
    <p className="hint">在这里维护负责人名单。更改负责的类别，请到「类别分工」勾选后批量调整。移除负责人不会删除员工账号。</p>
    <SearchTable rows={rows} cols={Object.keys(ownerLabels)} columnLabels={ownerLabels}
      searchLabel="查找负责人" searchPlaceholder="姓名或工号" searchColumns={['employee','display_name']}
      toolbarActions={()=><button type="button" onClick={()=>edit('save_owner')}>新增负责人</button>}
      renderCell={(key,r)=>{
        if(key==='status')return <span className={'rd-status '+(r.available?'ready':'pending')}>{r.status}</span>;
        if(key==='count'&&r.count)return <button className="link" type="button" onClick={()=>showCategories(r)}
          aria-label={'查看'+r.display_name+'的 '+r.count+' 个类别'}>{r.count} 个类别</button>;
      }}
      empty="暂无负责人，请先新增负责人。" actions={r=><>
        <button className="link" type="button" onClick={()=>edit('save_owner',r)}>编辑</button>
        <button className="link rd-remove" type="button" onClick={()=>edit('delete_owner',r)}>移除</button></>}/>
  </>;
}

function EmployeeFields({data,employee,setEmployee,name,setName,editing}){
  const found=data.employees.find(p=>p.employee===employee);
  const available=data.employees.filter(p=>!data.owners.some(o=>o.employee===p.employee));
  return <>
    {!editing&&available.length>0&&<Field label="从员工名录选择" value={found?.employee||''}
      options={[[ '', '选择员工，也可在下方手动登记' ],...available.map(option)]}
      onChange={v=>{setEmployee(v);setName('');}}/>}
    <Field label="工号" required readOnly={editing} value={employee} autoComplete="off"
      onChange={v=>{setEmployee(v.trim().toUpperCase());setName('');}}/>
    <Field label="姓名" required value={found?.display_name||name} readOnly={!!found?.display_name} onChange={setName}/>
    {found?.display_name&&<small>姓名取自员工名录。</small>}
    {employee&&!found?.available&&<p className="gap-note">此工号尚未启用。可以先登记分工，启用后再自动分派。</p>}
  </>;
}

function Editor({action,row,data,close,saved}){
  const dialog=useRef(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(null);
  const needsChoice=action==='assign'||action==='delete_owner'&&row.count>0;
  const [owner,setOwner]=useState(needsChoice?'':row.owner||''),[code,setCode]=useState(row.code||''),[category,setCategory]=useState(row.category||'');
  const [employee,setEmployee]=useState(row.employee||''),[name,setName]=useState(row.display_name||'');
  const [file,setFile]=useState(null),[preview,setPreview]=useState(null);
  const [item,setItem]=useState(''),[match,setMatch]=useState(null);
  useLayoutEffect(()=>{
    const el=dialog.current;
    openDialog(el);
    return ()=>closeDialog(el);
  },[]);
  const title=action==='save_owner'&&!row.employee?'新增负责人':action==='save_category'&&!row.id?'新增类别':titles[action];
  const removing=action==='delete_owner'||action==='delete_category';
  const text=removing?title:action==='match'?'查询':action==='import'?(preview?'确认导入':'预览导入'):'保存';
  const canImport=file&&(!preview||preview.added+preview.updated+preview.owners_added>0);
  const choices=data.owners.filter(p=>p.employee!==row.employee).map(option);
  async function submit(event){
    event.preventDefault();
    if(busy)return;
    setBusy(true);setError(null);
    try{
      if(action==='match'){
        setMatch(await api(base+'/match?'+new URLSearchParams({item:item.trim()})));
      }else if(action==='import'){
        const body=new FormData();
        body.set('file',file);body.set('revision',data.revision);body.set('apply',preview?'1':'0');
        const result=await api(base+'/import?'+new URLSearchParams({filename:file.name,size:file.size}),body);
        if(preview)saved(result,'已导入分工表。');else setPreview(result);
      }else{
        const fields={
          save_category:{id:row.id??'',code:code.trim(),category:category.trim(),owner},
          assign:{ids:row.selection?.map(r=>r.id),owner:owner==='-'?'':owner},
          delete_category:{id:row.id},
          save_owner:{employee,display_name:data.employees.find(p=>p.employee===employee)?.display_name||name.trim()},
          delete_owner:{employee,transfer_to:owner==='-'?'':owner},
        }[action];
        const result=await api(base,{action,revision:data.revision,...fields});
        saved(result,action==='assign'?'已更新 '+row.selection.length+' 个类别的负责人。':title+'成功。');
      }
    }catch(e){setError(e);}
    finally{setBusy(false);}
  }
  return <dialog className="rd-dialog" aria-labelledby="rd-editor-title" ref={dialog}
    onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <div className="dialog-head"><h2 id="rd-editor-title">{title}</h2>
      <button type="button" className="quiet" disabled={busy} onClick={close}>关闭</button></div>
    <form onSubmit={submit}>
      <fieldset className="rd-fields" disabled={busy}>
        {action==='save_category'&&<>
          <Field label="分类代码" value={code} onChange={setCode} inputMode="numeric" pattern="[0-9]{4,5}" required
            title="请填写 4 或 5 位数字" placeholder="4 或 5 位数字，保留开头的 0"/>
          <Field label="分类名称" value={category} onChange={setCategory} required/>
        </>}
        {action==='save_owner'&&<EmployeeFields data={data} employee={employee} setEmployee={setEmployee}
          name={name} setName={setName} editing={!!row.employee}/>}
        {action==='assign'&&<details><summary>已选 {row.selection.length} 个类别</summary>
          <ul className="rd-selection">{row.selection.map(r=><li key={r.id}>{r.code} · {r.category}　{r.display_name||'待分配'}</li>)}</ul></details>}
        {action==='delete_owner'&&<p>确认将「{nameOf(row)}」移出负责人名单？{row.count>0&&'该员工负责 '+row.count+' 个类别，可一并交接。'}</p>}
        {action==='delete_category'&&<p>确认删除「{row.code} · {row.category}」？删除后不再按这条配置分派。</p>}
        {(action==='save_category'||action==='assign'||action==='delete_owner'&&row.count>0)&&<>
          <Field label={action==='delete_owner'?'交接给':'负责人'} value={owner} required={needsChoice} onChange={setOwner}
            options={[...(needsChoice?[['','请选择处理方式']]:[]),[needsChoice?'-':'','暂不分配'],...choices]}/>
          {(owner==='-'||(!owner&&!needsChoice))&&<small>类别将保留，暂时没有负责人。</small>}
          {owner&&owner!=='-'&&!data.owners.find(p=>p.employee===owner)?.available&&<p className="gap-note">此负责人未启用。新任务会在可办理的负责人中轮流分配。</p>}
        </>}
        {action==='import'&&<>
          <p><a href={base+'/export.xlsx'} download>下载当前分工表作为模板</a></p>
          <p>分类代码和名称均相同时更新负责人，其他行作为新类别导入。未列在文件中的类别会保留。</p>
          <label>选择 Excel 文件<input type="file" accept=".xlsx" required
            onChange={e=>{setPreview(null);setError(null);setFile(e.target.files[0]||null);}}/></label>
          {preview&&<div role="status" className="rd-result">
            <strong>导入预览</strong>
            <p>新增 {preview.added} 个类别，更新 {preview.updated} 个类别，新增 {preview.owners_added} 位负责人，{preview.unchanged} 条未变化。</p>
            {!canImport&&<small>文件内容与现有配置一致，无需导入。</small>}
          </div>}
        </>}
        {action==='match'&&<>
          <Field label="物料编码" value={item} required onChange={v=>{setItem(v);setMatch(null);setError(null);}}/>
          <small>仅查看当前分派结果，不会创建或转交任务。</small>
          {match&&<div role="status" className="rd-result">
            <strong>{match.assigned?match.display_name+' · '+match.owner:
              data.owners.some(p=>p.available)?'送审时轮流分配':'公共待办'}</strong>
            <p>分类代码　{fmt(match.code)}　分类名称　{fmt(match.category)}</p>
            <p>{[match.source,match.message].filter(Boolean).join(' · ')}</p>
          </div>}
        </>}
        <ErrorText error={error}/>
      </fieldset>
      <div className="rd-footer">
        <button type="button" className="quiet" disabled={busy} onClick={close}>取消</button>
        <button type="submit" className={removing?'rd-danger':''} disabled={busy||needsChoice&&!owner||action==='import'&&!canImport}>
          {busy?'处理中…':text}</button>
      </div>
    </form>
  </dialog>;
}

export default function RdConfig(){
  const [data,setData]=useState(null),[failure,setFailure]=useState(null),[attempt,retry]=useState(0);
  const [tab,setTab]=useState('categories'),[dialog,setDialog]=useState(null),[notice,setNotice]=useState('');
  const [focusOwner,focus]=useState(null);
  useEffect(()=>{
    const controller=new AbortController();
    setFailure(null);
    api(base,undefined,controller.signal).then(result=>{if(!controller.signal.aborted)setData(result);})
      .catch(error=>{if(!controller.signal.aborted)setFailure(error);});
    return ()=>controller.abort();
  },[attempt]);
  function edit(action,row){setDialog({action,row:row||(action==='save_category'&&focusOwner?{owner:focusOwner.employee}:{})});setNotice('');}
  function saved(result,message){setData(result);setDialog(null);setNotice(message);}
  if(failure)return <><ErrorText error={failure}/><button type="button" onClick={()=>retry(n=>n+1)}>重新读取</button></>;
  if(!data)return <p role="status">正在读取研发配置表…</p>;
  return <section className="rd-config panel" aria-label="研发配置表">
    <div className="rd-header">
      <div className="workbench-tabs" role="group" aria-label="研发配置">
        {Object.entries({categories:'类别分工',owners:'负责人'}).map(([key,title])=>
          <button key={key} type="button" aria-pressed={tab===key} onClick={()=>{setTab(key);setNotice('');focus(null);}}>
            {title} <span>{data[key].length}</span></button>)}
      </div>
      <button type="button" className="link" onClick={()=>{setData(null);retry(n=>n+1);setNotice('');focus(null);}}>刷新配置</button>
    </div>
    {notice&&<p role="status" className="good">{notice}</p>}
    {tab==='categories'?<CategoryList data={data} edit={edit} focusOwner={focusOwner} clearOwner={()=>focus(null)}/>:
      <OwnerList data={data} edit={edit} showCategories={r=>{focus(r);setTab('categories');setNotice('');}}/>}
    {dialog&&<Editor {...dialog} data={data} close={()=>setDialog(null)} saved={saved}/>}
  </section>;
}
