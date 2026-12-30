import React,{useContext,useEffect,useState} from 'react';
import {api} from './domain';
import {stagePdf} from './MaterialIntake';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import {noCodeResult} from './IssuerCheckResult';

const endpoint='/api/supplier/issuer-check';
const englishLabels={'自动验真中':'Checking…','等待自动重试':'Waiting to retry','与机构原件完全一致':'Matches the issuer’s original',
  '机构在线预览一致':'Issuer preview matches','在线预览有差异，需人工核对':'Issuer preview differs. Manual review required.',
  '原件存在差异，需人工核对':'Differences found. Manual review required.','需人工核验':'Manual verification required.'};

function englishNote(result){
  if(!result?.note)return '';
  if(result.status!=='COMPLETE')return 'You can continue filling in the form while the check is pending.';
  switch(result.reason_code){
    case 'PREVIEW_MATCH':return 'All pages matched the issuer’s online preview.';
    case 'PREVIEW_DIFFERENT':return 'Please have a reviewer check the report and version.';
    case 'MANUAL':return 'The original could not be retrieved automatically. A reviewer can verify it with the issuer.';
    case 'UNSUPPORTED':return 'This QR code does not lead to a supported issuer verification page.';
    case 'MULTIPLE':return 'Several QR codes were found. A reviewer must confirm which one belongs to this report.';
    case 'UNAVAILABLE':return 'The automated check is unavailable. A reviewer can check the report later.';
    case 'OFFICIAL_PDF':return 'The uploaded file was compared with the issuer’s PDF.';
    default:return '';
  }
}

export default function SupplierIssuerCheck({file}){
  const en=useContext(SupplierLanguage)==='en';
  const t=useSupplierText();
  const [state,setState]=useState(null);
  useEffect(()=>{
    if(!file){setState(null);return;}
    const controller=new AbortController(),signal=controller.signal;
    let timer;
    const update=value=>{if(!signal.aborted)setState({file,...value});};
    const failedCheck=error=>update(error?.status===429?{busy:true}:{failed:true});
    update({});
    async function check(){
      try{
        // Draft saves share this upload, so only cancel requests specific to the QR check.
        const {sha,filename}=await stagePdf(file);
        if(signal.aborted)return;
        if(!sha)throw Error('Missing PDF reference');
        const poll=async attempt=>{
          const result=attempt===0
            ?await api(endpoint,{sha,filename:filename||file.name},signal)
            :await api(endpoint+'?sha='+encodeURIComponent(sha),undefined,signal);
          if(signal.aborted)return;
          if(result.status==='COMPLETE'){update({result});return;}
          if(!['QUEUED','RUNNING'].includes(result.status))throw Error('Unexpected QR check state');
          update({result,delayed:attempt>=10});
          if(attempt<10)timer=setTimeout(()=>poll(attempt+1).catch(failedCheck),15000);
        };
        await poll(0).catch(failedCheck);
      }catch{update({failed:true});}
    }
    check();
    return ()=>{clearTimeout(timer);controller.abort();};
  },[file]);
  const {result,failed,delayed,busy}=state&&state.file===file?state:{};
  const missing=noCodeResult(result,en);
  const label=missing?.label||(en?englishLabels[result?.label]||
    (result?.status==='COMPLETE'?'Check complete.':'Checking…'):result?.label);
  const note=missing?.note||(en?englishNote(result):result?.note);
  return <div className="hint">
    <p>{en?'Only supported issuers’ QR codes are checked. The PDF is never sent to the issuer. A check does not grant automatic approval.':
      '仅查询受支持检测机构的二维码，不向机构发送 PDF。核验结果不代表自动审核通过。'}</p>
    {file&&<p role="status"><strong>{en?'QR check · ':'二维码核验 · '}</strong>
      {busy?t('预览核验繁忙，请稍后重试。可继续填报，提交后仍会自动核验。'):
        failed?(en?'Check unavailable. You can continue and a reviewer can check the report later.':'暂时无法核验，可继续填报，由员工复核。'):
        delayed?(en?'Still pending. Continue filling in the form.':'仍在等待核验结果，可继续填报。'):
        label||(en?'Checking…':'核验中…')}
      {note&&!delayed&&<>　{note}</>}
    </p>}
  </div>;
}
