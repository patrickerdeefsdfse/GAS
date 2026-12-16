import {useContext,useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {SupplierLanguage,supplierText} from './SupplierLanguage';

export const base='/api/minerals';
export const states={OPEN:['待填报','Awaiting response'],REMEDIATION:['整改中','Corrective action'],SUBMITTED:['待审核','Awaiting review'],COMPLETE:['已完成','Completed']};
export const verdicts={compliant:['合规','Compliant'],noncompliant:['不合规','Non-compliant'],unlisted:['未收录','Not listed'],pending:['待比对','Pending comparison'],not_applicable:['无需比对','Not applicable']};
export const flagged=verdict=>verdict==='unlisted'||verdict==='noncompliant';
export const kinds={CMRT:'CMRT',EMRT:'EMRT',GUIDE:'填写指南',RMAP:'合规冶炼厂清单'};

export function useWords(){
  const lang=useContext(SupplierLanguage);
  return (zh,en)=>lang==='en'?en:zh;
}

function message(error,lang){
  const text=error?.message||String(error);
  if(error?.status===422){
    if(lang!=='en')return text;
    if(/IP-?guard|TSD|加密|解密/i.test(text)){
      return 'The file is still encrypted. Ask IT to check the upload policy for this site.'+
        (error.requestId?' Request ID: '+error.requestId:'');
    }
  }
  if(error?.code==='mineral_unreadable_upload'){
    const ref=error.requestId?(lang==='en'?' Request ID: ':' 问题编号 ')+error.requestId:'';
    return (lang==='en'?'The file does not match its format. Check the file type and confirm that the original opens without a password.':
      '文件内容与格式不符。请核对文件类型，确认原件可以正常打开且未设置打开密码。')+ref;
  }
  if(lang==='en'&&text.includes('旧版 XLS 或设置了打开密码')){
    return 'This may be an old XLS or password-protected Office file. Select an authorized XLSX file without an opening password.';
  }
  if(text.includes('无法识别为')&&text.includes('加密文件')){
    const hint=lang==='en'?'The file could not be read. Check its format. If it is company-encrypted, ask IT to enable authorized uploads for this site.':
      '文件无法读取，请先核对格式。如果是公司加密文件，请联系 IT 确认本平台的上传解密权限。';
    return hint+(error?.requestId?(lang==='en'?' Request ID: ':' 问题编号 ')+error.requestId:'');
  }
  if(/仍为密文|仍是密文|文件已加密|文件仍.*加密|未能.*解密|未解密|加密文件|加密原件/.test(text)){
    const hint=lang==='en'?'The file is still encrypted. Upload it from an authorized device or ask your IT team for an approved readable copy.':
      '系统收到的文件仍处于加密状态。请在有文件访问权限的电脑上重新上传，或请公司 IT 提供获准使用的可读版本。';
    return hint+(error?.requestId?(lang==='en'?' Request ID: ':' 问题编号 ')+error.requestId:'');
  }
  if(lang!=='en')return text;
  if(text.includes('已有同名报告'))return 'A report with this name already exists. Rename the new file or select “Replace this report” next to the original.';
  if(text.includes('冶炼厂清单已变化'))return 'The smelter list has changed. Refresh the page and review the updated entries before saving a plan.';
  if(text.includes('移除计划')||text.includes('未收录'))return 'For each report with unlisted smelters, upload a corrected file or provide a specific removal plan (10–4,000 characters).';
  const fileErrors=[
    ['宏、控件','This workbook contains macros, controls or embedded files. Remove them and save the workbook as a standard XLSX file.'],
    ['网络地址、共享目录','This workbook links to a network location or an unsupported file. In a copy, paste the Smelter List as values, break the links in Data → Workbook Links and save as XLSX.'],
    ['DDE 或嵌入对象','Remove DDE links and embedded objects. Paste the Smelter List as values in a copy and save it as XLSX.'],
    ['不支持的外部引用','This workbook contains unsupported external links. In Excel, paste the Smelter List as values, remove external links and save the file as XLSX.'],
    ['上传栏不一致','The report type does not match the upload section. Check whether the report is CMRT or EMRT.'],
    ['工作簿应包含一张','Use a workbook with one completed Smelter List sheet.'],
    ['Smelter List 缺少','Check that the Smelter List has columns for metal, smelter name and CID. Recalculate and save the workbook in Excel.'],
    ['没有可读取的冶炼厂记录','Complete the Smelter List sheet, recalculate the workbook and save it before uploading.'],
    ['普通 XLSX 工作簿','Save this workbook as a standard XLSX file and upload it again.'],
  ];
  const match=fileErrors.find(([phrase])=>text.includes(phrase));
  if(match)return match[1]+(error?.requestId?' (Request ID: '+error.requestId+')':'');
  if(text.includes('资料与退回时相同'))return 'A selected survey still has the same information as when it was returned. Update the response or enter a correction note.';
  const translated=supplierText('en',text);
  if(translated&&!/[\u3400-\u9fff]/.test(translated))return translated;
  return 'The request could not be completed. Check the file, required fields, or task status and try again.'+
    (error?.requestId?' (Request ID: '+error.requestId+')':'');
}

export function useQuery(path,refresh=0){
  const lang=useContext(SupplierLanguage), [state,setState]=useState({});
  useEffect(()=>{
    if(!path)return;
    const controller=new AbortController();
    setState(previous=>previous.path===path?{...previous,error:''}:{path});
    api(base+path,undefined,controller.signal).then(data=>{
      if(!controller.signal.aborted)setState({path,data,refresh});
    }).catch(err=>{if(!controller.signal.aborted)setState({path,error:message(err,lang),refresh});});
    return ()=>controller.abort();
  },[path,refresh,lang]);
  return state.path===path&&(!path.startsWith('/tasks?')||state.refresh===refresh)?state:{};
}

export function useOperation(scope){
  const lang=useContext(SupplierLanguage), lock=useRef(false), [busy,setBusy]=useState(false), [feedback,setFeedback]=useState(null);
  async function run(work,done){
    if(lock.current||scope?.locked)return;
    lock.current=true;scope?.setSaving(true);setBusy(true);setFeedback(null);
    try{const response=await work();const msg=done?.(response);if(msg)setFeedback({text:msg});}
    catch(err){setFeedback({error:true,text:message(err,lang)});}
    finally{lock.current=false;scope?.setSaving(false);setBusy(false);}
  }
  return {run,busy:busy||!!scope?.locked,working:busy,feedback};
}

export async function post(path,data){
  const file=data instanceof FormData?data.get('file'):null;
  if(file instanceof File&&file.name&&(path==='/suppliers/preview'||path==='/resources')){
    // Staff imports use a single native file part. The shared client adds
    // filename and size. Never replay a failed publication.
    const form=new FormData();
    form.append('file',file);
    const query=path==='/resources'?'?'+new URLSearchParams({kind:data.get('kind'),version:data.get('version')}):'';
    return api(base+path+query,form);
  }
  return api(base+path,data);
}
export function dueDays(date,today){
  const days=(Date.parse(String(date||'').slice(0,10)+'T00:00:00Z')-
              Date.parse(String(today||'').slice(0,10)+'T00:00:00Z'))/86400000;
  return Number.isFinite(days)?Math.round(days):null;
}

export function dateText(value){return value?String(value).slice(2,10):'—';}
