import React,{useState} from 'react';
import {api,can,decode,exportFields,forms,labels,terms} from './domain';
import {Btn,ErrorText,Field,Group,RowEditor,Table,useApp} from './ui';
import CustomerTemplatePreview from './CustomerTemplatePreview';
import {useSupplierText} from './SupplierLanguage';

export function TemplateDetail({record}) {
  const {data,open}=useApp(), mapping=decode(record.mapping,{}), surveys=decode(record.surveys,[]);
  return <><Table rows={Object.entries(mapping).map(([title,field])=>({title,field_name:exportFields[field]||field}))} cols={['title','field_name']}/>
    <p>所需调查项：{surveys.join('、')||'无'}</p>
    {can(data,'template')&&<Btn onClick={()=>open('action',{action:'template',customer:record.customer,mapping,surveys})}>复制为下一版</Btn>}</>;
}
export function Checks({options,values,onChange}) {
  const t=useSupplierText();
  return options.map(name=><label className="check" key={name}><input type="checkbox" value={name} checked={values.includes(name)}
    onChange={e=>onChange(e.target.checked?[...values,name]:values.filter(v=>v!==name))}/>{t(name)}</label>);
}
const options={kind:['首次认证','变更重认证'],action:['purchase','promise'],active:['是','否'],frozen:['是','否']};
const standards=[['scope','材质（* 为全部）',{}],['path','比对路径',{options:['test','composition']}],
  ['substances','物质 / CAS（多个用逗号）',{}],['op','比较符',{options:['<=','<','>','>=']}],['ppm','限值（ppm）',{type:'number',min:0,max:1000000,step:'any'}]];
const ruleDefault={scope:'*',path:'test',substances:'',op:'<=',ppm:''};
const split=text=>text.split(/[,，\n]/).map(s=>s.trim()).filter(Boolean);

export default function ActionForm({action,onSaved,...initial}) {
  const {data,refresh,open}=useApp();
  const t=useSupplierText();
  const [defaultTitle,spec]=forms[action], keys=spec.split(' ').filter(Boolean).map(s=>s.replace('?',''));
  const title=action==='contact'?(initial.id?'更新联系人':'创建联系人'):defaultTitle;
  const deadlineDays=kind=>String(data.sla?.find(r=>r.kind===kind)?.days??30);
  const [state,set]=useState(()=>{
    const defaults={customer:'公司',days:'',source:'EIP',...Object.fromEntries(Object.entries(options).map(([k,v])=>[k,v[0]])),...initial};
    if(action==='sla'&&initial.days==null)defaults.days=deadlineDays(defaults.kind);
    if(data.user.role==='supplier') defaults.supplier=data.user.supplier;
    return {...defaults,mapping:Object.entries(initial.mapping || {'物料编码':'item','环保结论':'verdict'}).map(([title,field])=>({title,field})),
      surveys:initial.surveys||[],rules:[ruleDefault],before:[{}],after:[{}]};
  });
  const [error,showError]=useState(''),[busy,working]=useState(false);
  const [templatePending,setTemplatePending]=useState(false),[defaultMapping,setDefaultMapping]=useState(!initial.mapping);
  function change(key,value){
    if(key==='mapping')setDefaultMapping(false);
    if(action==='sla'&&key==='kind')return set(s=>({...s,kind:value,days:deadlineDays(value)}));
    set(s=>({...s,[key]:value}));
  }
  function importMapping(rows){
    const previous=defaultMapping?[]:state.mapping;
    const used=new Set(previous.map(r=>(r.title||'').trim()));
    const additions=rows.filter(r=>!used.has(r.title));
    change('mapping',[...previous,...additions]);return additions.length;
  }
  async function submit(e) {
    e.preventDefault();if(busy||templatePending)return;working(true);showError('');
    try {
      const payload={};
      for(const key of keys) {
        const value=state[key];
        if(key==='mapping') {
          if(!value.length) throw Error('请至少保留一个客户列。');
          const mapping=Object.create(null);
          for(const [index,row] of value.entries()) {
            const name=(row.title||'').trim();
            if(!name) throw Error('第 '+(index+1)+' 行客户列名为空，请填写后再发布。');
            if(Object.prototype.hasOwnProperty.call(mapping,name)) throw Error('客户列名「'+name+'」重复，请修改后再发布。');
            mapping[name]=row.field;
          }
          payload.mapping=mapping;
        } else if(key==='rules') payload[key]=value.map(r=>({scope:r.scope,path:r.path,substances:split(r.substances),op:r.op,ppm:r.ppm}));
        else if(['before','after'].includes(key)) {
          const pairs=value.filter(r=>r.key||r.value);
          const entries=pairs.map(r=>{
            if(!r.key?.trim()||r.value==null) throw Error('请补全变更属性和值。');
            return [r.key.trim(),r.value.trim()];
          });
          if(new Set(entries.map(e=>e[0])).size!==entries.length) throw Error('变更属性重复。');
          payload[key]=Object.fromEntries(entries);
        }
        else if(['old_items','new_items'].includes(key)) payload[key]=split(value||'');
        else if(['frozen','active'].includes(key)) payload[key]=value==='是';
        else payload[key]=typeof value==='string'?value.trim():value;
      }
      if(['revise','approve','reject'].includes(action)) payload.revision=initial.revision;
      if(action==='revise'&&initial.next_revision!=null)payload.next_revision=initial.next_revision;
      if(['approve','reject'].includes(action)&&initial.review_token) payload.review_token=initial.review_token;
      if(['approve','reject'].includes(action)&&initial.expected_round!==undefined)payload.expected_round=initial.expected_round;
      if(action==='reject')payload.material_return_note_only=true;
      if(action==='bom_change') {
        Object.assign(payload,{type:'bom',before:payload.old_items,after:payload.new_items});
        delete payload.old_items;delete payload.new_items;
      }
      const result=await api('/api/action/'+(action==='bom_change'?'change':action),payload);
      const updated=await refresh();
      onSaved?.();
      open('result',{title:action==='chemical'?'已新增 CAS '+result.cas:t(title)+' · '+t('结果'),result,material:initial.material,
        task:action==='receive'?updated.tasks.find(r=>r.id===Number(payload.task)):null});
    }catch(err){showError(err.message)}finally{working(false)}
  }
  if(!can(data,action)) return <p>{t('当前账号没有此操作权限。')}</p>;
  return <form onSubmit={submit}>
    {action==='sla'&&<p className="hint">{t('首次认证和变更重认证默认均为 30 天。请选择任务类型，填入 1 至 365 的整数。启用提醒后，截止日未提交会提醒一次，逾期后每周一提醒，提交后停止。')}</p>}
    {action==='reject'&&initial.draftSource&&<p className="hint">{initial.draftSource} · {t('请对照报告原件修改意见，确认后再退回给供应商。')}</p>}
    {action==='revise'&&<p className="hint">{t('发起后将为关联料号重开认证任务，原版报告保留在档案中。')}</p>}
    {action==='standard'&&<p className="hint">{t('发布后按此版本判定。请填写签批文件、版本和条款。')}</p>}
    {action==='chemical'&&<p className="hint">{t('请按资料原文填写 CAS 号、物质名称及来源。新条目标记为员工录入。同一 CAS 继续使用已登记的条目。')}</p>}
    <div className="grid">{keys.map(k=>{
      if(k==='id' && action==='contact' && !initial.id) return null;
      if(action==='reject'&&k==='material')return null;
      if(action==='reject'&&k==='reason')return <label className="wide" key={k}>驳回意见
        <textarea required maxLength={1000} rows={7} value={state.reason||''} onChange={event=>change('reason',event.target.value)}/></label>;
      if(['rules','mapping','surveys','before','after'].includes(k)) {
        const props={rows:state[k],change:v=>change(k,v)};
        return <div className="wide" key={k}><Group title={labels[k]}>{k==='surveys'?<Checks options={data.surveys} values={state.surveys} onChange={v=>change(k,v)}/>:
          k==='rules'?<><RowEditor {...props} specs={standards} defaults={ruleDefault}/><small>上限用 ≤ 或 &lt;，申报触发线用 &gt; 或 ≥。组合物质按含量合计。</small></>:
          k==='mapping'?<><CustomerTemplatePreview apply={importMapping} replaceDefaults={defaultMapping} onPending={setTemplatePending}/>
            <RowEditor {...props} specs={[[ 'title','客户列名',{}],['field','业务字段',{options:Object.entries(exportFields)}]]} defaults={{title:'',field:'item'}}/></>:
          <RowEditor {...props} specs={[[ 'key','属性',{}],['value','属性值',{}]]}/>}</Group></div>;
      }
      const chemicalFields={cas:'CAS 号',name:'物质名称',source_ref:'资料来源或出处（选填）'};
      const name=(action==='reject'&&k==='reason'?terms.flowNote:null)||(action==='chemical'?chemicalFields[k]:null)||({old_items:'变更前料号清单（逗号分隔）',new_items:'变更后料号清单（逗号分隔）'})[k]||
        (action==='supplier_sync'?({code:'供应商编码',name:'供应商名称',source:'来源系统'})[k]:null)||labels[k]||k;
      const numeric=['id','task','days'].includes(k);
      const reference=action==='chemical'&&k==='cas'?{placeholder:'例如 58-08-2',maxLength:12,autoComplete:'off'}:{};
      return <Field key={k} label={name} value={state[k]} onChange={v=>change(k,v)} options={options[k]} type={numeric?'number':k==='until'?'date':k==='email'?'email':'text'}
        min={numeric?1:undefined} max={action==='sla'&&k==='days'?365:undefined} readOnly={k==='supplier'&&data.user.role==='supplier'||['material','task','id'].includes(k)&&initial[k]!=null}
        required={!spec.split(' ').includes(k+'?')&&!['new_items','old_items'].includes(k)} {...reference}/>;
    })}</div><ErrorText error={error}/><div className="modal-actions"><button disabled={busy||templatePending}>{t(busy?'正在保存…':action==='reject'?'确认驳回':title)}</button></div>
  </form>;
}
