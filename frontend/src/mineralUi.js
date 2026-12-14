import {useContext,useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {SupplierLanguage,supplierText} from './SupplierLanguage';

export const base='/api/minerals';
export const states={OPEN:['待填报','Awaiting response'],REMEDIATION:['整改中','Corrective action'],SUBMITTED:['待审核','Awaiting review'],COMPLETE:['已完成','Completed']};
export const verdicts={compliant:['合规','Compliant'],noncompliant:['不合规','Non-compliant'],unlisted:['未收录','Not listed'],pending:['待比对','Pending comparison'],not_applicable:['无需比对','Not applicable']};
export const kinds={CMRT:'CMRT',EMRT:'EMRT',GUIDE:'填写指南',RMAP:'合规冶炼厂清单'};

export function useWords(){
  const lang=useContext(SupplierLanguage);
  return (zh,en)=>lang==='en'?en:zh;
}

function message(error,lang){
  const text=error?.message||String(error);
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

export function post(path,data){
  // Retain the original browser File so the managed upload channel can read it.
  const file=data instanceof FormData?data.get('file'):null;
  if(file instanceof File&&file.name){
    const query=new URLSearchParams({filename:file.name,size:String(file.size)});
    path+=(path.includes('?')?'&':'?')+query;
  }
  return api(base+path,data);
}
export function dueDays(date,today){
  const days=(Date.parse(String(date||'').slice(0,10)+'T00:00:00Z')-
              Date.parse(String(today||'').slice(0,10)+'T00:00:00Z'))/86400000;
  return Number.isFinite(days)?Math.round(days):null;
}

export function dateText(value){return value?String(value).slice(2,10):'—';}
