import React,{useEffect,useState} from 'react';
import {api,exportFields} from './domain';
import CustomerTemplatePreview from './CustomerTemplatePreview';
import {readAttachmentFiles} from './Communications';
import {Btn,ErrorText,Field,Group,RowEditor,Table,useApp} from './ui';

export default function TemplateDesigner({customer:initialCustomer='',mapping:initialMapping,surveys:initialSurveys,preset:initialPreset='客户专用'}){
  const {data,refresh,open}=useApp();
  const [options,setOptions]=useState({}),[preset,setPreset]=useState(initialPreset);
  const [customer,setCustomer]=useState(initialCustomer),[version,setVersion]=useState('');
  const [rows,setRows]=useState([]),[surveys,setSurveys]=useState([]),[trial,setTrial]=useState(null);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[pending,setPending]=useState(false);
  const [original,setOriginal]=useState(null),[confirmed,setConfirmed]=useState(false);
  function chooseOriginal(file){
    setOriginal(file);setConfirmed(false);setError('');
  }
  const entries=m=>Object.entries(m).map(([title,field])=>({title,field}));
  useEffect(()=>{
    const controller=new AbortController();
    api('/api/templates/presets',undefined,controller.signal).then(result=>{
      const presets={...result.presets,...result.layouts};
      setOptions(presets);setRows(entries(initialMapping||presets[initialPreset].mapping));setSurveys(initialSurveys||presets[initialPreset].surveys);
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>controller.abort();
  },[]);
  function changePreset(key){chooseOriginal(null);setPreset(key);if(options[key].customer)setCustomer(options[key].customer);
    setRows(entries(options[key].mapping));setSurveys(options[key].surveys);setTrial(null);}
  const payload={customer:customer.trim(),version:version.trim(),preset,mapping:Object.fromEntries(rows.map(r=>[(r.title||'').trim(),r.field])),surveys};
  const fingerprint=JSON.stringify(payload);
  const missing=Object.values(options[preset]?.mapping||{}).filter(f=>!rows.some(r=>r.field===f));
  const valid=!!customer.trim()&&!!version.trim()&&!!rows.length&&rows.every(r=>r.title?.trim()&&r.field)
    &&new Set(rows.map(r=>r.title.trim())).size===rows.length&&!missing.length;
  async function save(publish){
    if(!valid||busy||pending)return;
    setBusy(true);setError('');
    try{if(publish){
      if(original&&!confirmed)throw Error('请确认所选文件适合用作空白模板。');
      const [file]=original?await readAttachmentFiles([original],'客户空白模板'):[];
      await api('/api/action/template',file?{...payload,blank_original:{...file,confirmed_blank:true}}:payload);
      await refresh();open('result',{title:'客户模板已发布',result:{saved:true}})}
      else {const sample=await api('/api/templates/trial',payload);setTrial({...sample,fingerprint});}}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  return <fieldset disabled={busy} className="admin-form"><legend>客户模板与字段映射</legend>
    <div className="grid"><Field label="基础模板" value={preset} options={Object.entries(options).map(([k,v])=>[k,v.title])} onChange={changePreset}/>
      <Field label="交付客户" value={customer} readOnly={!!options[preset]?.customer} onChange={value=>{chooseOriginal(null);setCustomer(value)}}/><Field label="模板版本" value={version} onChange={setVersion}/></div>
    <Group title="供员工下载的空白原件（选填）">
      <label>选择客户空白 Excel<input type="file" accept=".xls,.xlsx" onChange={e=>{
        const file=e.target.files?.[0];e.target.value='';if(!file)return;
        if(!/\.xlsx?$/i.test(file.name)||file.size===0||file.size>4*1024*1024){
          setError('请选择不超过 4 MB 的 .xls 或 .xlsx 工作簿。');return;
        }
        chooseOriginal(file);
      }}/></label>
      <p className="hint">上传无宏的 .xls 或 .xlsx 空白工作簿，员工可按版本原样下载。下方“读取客户 Excel 样表”只用来设置列映射。</p>
      {original&&<><p>{original.name} <Btn link onClick={()=>chooseOriginal(null)}>移除原件</Btn></p>
        <label className="check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>已核对工作簿，可作为空白模板分发</label></>}
    </Group>
    {options[preset]?.sheets&&<p>客户样表包含 {options[preset].sheets.join('、')}。下方映射用于随附资料清单，客户样表保留已核对的栏目。</p>}
    <CustomerTemplatePreview apply={items=>{setRows(items);return items.length}} replaceDefaults onPending={setPending}/>
    <Group title="字段映射"><RowEditor specs={[[ 'title','客户列名',{}],['field','系统字段',{options:Object.entries(exportFields)}]]}
      rows={rows} change={setRows} defaults={{title:'',field:'item'}}/></Group>
    <Group title="所需调查">{(data.surveys||[]).map(s=><label className="check" key={s}><input type="checkbox" checked={surveys.includes(s)}
      disabled={options[preset]?.surveys.includes(s)} onChange={e=>setSurveys(e.target.checked?[...surveys,s]:surveys.filter(v=>v!==s))}/>{s}</label>)}</Group>
    <p role="status">{missing.length?'仍需映射：'+missing.map(f=>exportFields[f]).join('、'):'所需字段已覆盖'}。客户、版本和各列名称均须填写，列名须唯一。</p>
    <Btn quiet disabled={!valid||busy||pending} onClick={()=>save(false)}>试生成资料清单</Btn><ErrorText error={error}/>
    {trial?.fingerprint===fingerprint&&!pending&&<><p>必填字段覆盖率 {trial.coverage}% · 以下为示例数据</p>
      <Table rows={[Object.fromEntries(trial.columns.map((k,i)=>[k,trial.sample[i]]))]} cols={trial.columns}/>
      <a href={'/api/templates/trial-file?'+new URLSearchParams({customer:payload.customer,version:payload.version})}>下载试生成 Excel</a>
      {preset==='老板'&&<a href={'/api/templates/trial-file?'+new URLSearchParams({customer:payload.customer,version:payload.version,format:'docx'})}>下载未签署的 Word 声明示例</a>}
      <Btn disabled={busy||Boolean(original&&!confirmed)} onClick={()=>save(true)}>确认并发布客户模板</Btn></>}
  </fieldset>;
}
