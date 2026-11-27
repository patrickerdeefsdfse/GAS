import React,{useContext,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {api} from './domain';
import {ErrorText} from './ui';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import './help-window.css';

const screenshotTypes=['image/png','image/jpeg','image/webp'];
const maximumImage=5*1024*1024;
const maximumQuestion=600;
const maximumHistoryTurns=3;
const historyLifetimeMs=60*60*1000;
const historyStorageKey='workbench.help-history.v1';
const roles={employee:'员工操作手册',supplier:'供应商操作手册'};
const manualPath='/api/help/manual';
const validAnchor=value=>typeof value==='string' && /^s[1-9][0-9]{0,2}$/.test(value);
const fullFrame={left:0,top:0,right:0,bottom:0};
const cropSides={left:'左侧',right:'右侧',top:'上侧',bottom:'下侧'};
const oppositeSide={left:'right',right:'left',top:'bottom',bottom:'top'};
const isCropped=crop=>Object.values(crop).some(Boolean);

function currentHistory(history,now=Date.now()) {
  const kept=history.filter(item=>Number.isFinite(item?.createdAt)&&item.createdAt<=now&&
    now-item.createdAt<historyLifetimeMs&&typeof item.question==='string'&&typeof item.result?.answer==='string');
  return kept.length===history.length?history:kept;
}

export function clearHelpHistory() {
  try{sessionStorage.removeItem(historyStorageKey);}catch{}
}

function readHistory(scope) {
  try{
    const data=JSON.parse(sessionStorage.getItem(historyStorageKey));
    if(scope&&data?.scope===scope&&Array.isArray(data.items))return currentHistory(data.items);
  }catch{}
  clearHelpHistory();
  return [];
}

export default function HelpSession({scope,open,onClose}) {
  const [history,setHistory]=useState(()=>readHistory(scope));
  useEffect(()=>{
    const textItems=currentHistory(history).filter(item=>!item.hasScreenshot);
    if(!scope||!textItems.length)clearHelpHistory();
    else try{sessionStorage.setItem(historyStorageKey,JSON.stringify({scope,items:textItems}));}catch{}
    if(!history.length)return;
    const prune=()=>setHistory(currentHistory);
    const next=Math.min(...history.map(item=>item.createdAt+historyLifetimeMs));
    const timer=window.setTimeout(prune,Math.max(0,next-Date.now()));
    window.addEventListener('focus',prune);
    return ()=>{window.clearTimeout(timer);window.removeEventListener('focus',prune);};
  },[scope,history]);
  return open?<HelpWindow onClose={onClose} history={currentHistory(history)} setHistory={setHistory}/>:null;
}

function recentMessages(history) {
  const clip=content=>Array.from(content.replace(/https?:\/\/[^\s<>"'，。；！？]+/gi,'').trim()).slice(0,maximumQuestion).join('');
  return history.filter(item=>!item.hasScreenshot&&item.question&&item.result?.answer)
    .slice(-maximumHistoryTurns).flatMap(item=>{
      const question=clip(item.question),answer=clip(item.result.answer);
      const created_at=Math.floor(item.createdAt/1000);
      return question&&answer?[{role:'user',content:question,created_at},{role:'assistant',content:answer,created_at}]:[];
    });
}

function drawScreenshot(canvas,bitmap,crop,maxWidth,maxHeight) {
  const x=Math.floor(bitmap.width*crop.left/100);
  const y=Math.floor(bitmap.height*crop.top/100);
  const width=Math.max(1,bitmap.width-x-Math.floor(bitmap.width*crop.right/100));
  const height=Math.max(1,bitmap.height-y-Math.floor(bitmap.height*crop.bottom/100));
  const scale=Math.min(1,maxWidth/width,maxHeight/height);
  canvas.width=Math.max(1,Math.round(width*scale));
  canvas.height=Math.max(1,Math.round(height*scale));
  canvas.getContext('2d').drawImage(bitmap,x,y,width,height,0,0,canvas.width,canvas.height);
}

function readScreenshot(file,signal) {
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    function cancel(){
      reader.abort();reject(new DOMException('读取已取消','AbortError'));
    }
    reader.onload=()=>resolve(reader.result);
    reader.onerror=()=>reject(Error('截图读取失败，请重新选择图片。'));
    reader.onloadend=()=>signal.removeEventListener('abort',cancel);
    signal.addEventListener('abort',cancel,{once:true});
    if(signal.aborted){cancel();return;}
    reader.readAsDataURL(file);
  });
}

async function encodeScreenshot(file,crop,signal) {
  if(!isCropped(crop))return readScreenshot(file,signal);
  const bitmap=await createImageBitmap(file);
  const canvas=document.createElement('canvas');
  try {
    drawScreenshot(canvas,bitmap,crop,2000,2000);
  } finally {
    bitmap.close();
  }
  const cropped=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
  if(!cropped||cropped.size>maximumImage)throw Error('裁剪后的图片过大，请缩小截图范围。');
  return readScreenshot(cropped,signal);
}

function ScreenshotPreview({file,crop,onReady}) {
  const t=useSupplierText();
  const canvas=useRef(null);
  const [bitmap,setBitmap]=useState(null);
  useEffect(()=>{
    if(!window.createImageBitmap){
      onReady(false);
      return;
    }
    let active=true;
    let decoded;
    createImageBitmap(file).then(image=>{
      if(!active){image.close();return;}
      decoded=image;
      setBitmap(image);
    }).catch(()=>{if(active)onReady(false);});
    return ()=>{active=false;decoded?.close();};
  },[file]);
  useLayoutEffect(()=>{
    if(bitmap){
      drawScreenshot(canvas.current,bitmap,crop,560,240);
      onReady(true);
    }
  },[bitmap,crop]);
  return <canvas ref={canvas} hidden={!bitmap} role="img" aria-label={t('待发送的截图预览')}/>;
}

function ScreenshotStatus({screenshot}) {
  const t=useSupplierText();
  if(screenshot?.status==='recognized'&&screenshot.matched?.length){
    return <p className="help-evidence">{t('截图中识别到')} {screenshot.matched.join(', ')}</p>;
  }
  if(screenshot?.status==='no_match'){
    return <p className="help-evidence">{t('截图没有匹配到手册中的页面。可以把窗口标题或按钮名称写进问题。')}</p>;
  }
  if(screenshot?.status==='unavailable'){
    return <p className="help-evidence">{t('暂时无法识别截图。可以输入窗口标题或按钮名称查询。')}</p>;
  }
  return null;
}

function Exchange({item}) {
  const t=useSupplierText(),lang=useContext(SupplierLanguage);
  const result=item.result;
  return <article className="help-exchange">
    <div className="help-question-card">
      <strong className="help-speaker">{t('你的问题')}</strong>
      {item.question&&<p>{item.question}</p>}
      {item.hasScreenshot&&<small>{t('附带截图')}</small>}
    </div>
    {result&&<div className="help-answer-card">
      <strong className="help-speaker">{t(result.references?.length?(result.mode==='local'?'手册摘录':'AI 操作回答'):'AI 回答')}</strong>
      <ScreenshotStatus screenshot={result.screenshot}/>
      <p className="help-answer">{result.answer}</p>
      {result.references?.length>0&&<div className="help-references">
        <strong>{t('参考手册章节')}</strong>
        <ul>{result.references.map((reference,index)=><li key={index}>
          {validAnchor(reference.anchor)?<a href={manualPath+'?section='+reference.anchor+(lang==='en'?'&lang=en':'')}
            target="_blank" rel="noopener noreferrer">{reference.title}</a>:reference.title}
        </li>)}</ul>
      </div>}
    </div>}
    {!result&&<p className="help-loading" role="status">{t('正在回答…')}</p>}
  </article>;
}

function HelpWindow({onClose,history,setHistory}) {
  const t=useSupplierText(),lang=useContext(SupplierLanguage),query=lang==='en'?'?lang=en':'';
  const dialog=useRef(null),transcript=useRef(null),fileInput=useRef(null),questionInput=useRef(null);
  const activeRequest=useRef(null);
  const [manual,setManual]=useState(null),[loadError,setLoadError]=useState(''),[reload,setReload]=useState(0);
  const [question,setQuestion]=useState(''),[screenshot,setScreenshot]=useState(null);
  const [imageReviewed,setImageReviewed]=useState(false),[previewReady,setPreviewReady]=useState(false);
  const [crop,setCrop]=useState(fullFrame);
  const [attachmentVersion,setAttachmentVersion]=useState(0);
  const [attachmentError,setAttachmentError]=useState(''),[askError,setAskError]=useState('');
  const [pending,setPending]=useState(null);
  const heading=useId(),questionId=useId(),screenshotId=useId();
  const submittedLength=Array.from(question).length;
  const busy=pending!==null;
  const canSendImage=!screenshot||(previewReady&&imageReviewed);

  useLayoutEffect(()=>{
    const node=dialog.current;
    node.showModal();
    return ()=>node.close();
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    setLoadError('');
    setManual(null);
    api('/api/help'+query,undefined,controller.signal).then(setManual).catch(error=>{
      if(!controller.signal.aborted)setLoadError(error.message);
    });
    return ()=>controller.abort();
  },[reload,query]);
  useEffect(()=>()=>activeRequest.current?.abort(),[]);
  useEffect(()=>{
    if(history.length||pending){
      const node=transcript.current;
      node.scrollTop=node.scrollHeight;
    }
  },[history,pending]);

  function attach(file) {
    setAttachmentError('');setAskError('');setScreenshot(null);
    setPreviewReady(false);setImageReviewed(false);setCrop(fullFrame);
    if(!file)return;
    if(!screenshotTypes.includes(file.type)||!file.size||file.size>maximumImage){
      setAttachmentError('请选择一张 5 MB 以内的 PNG、JPG 或 WebP 截图。');
      fileInput.current.value='';
      return;
    }
    setScreenshot(file);
    setAttachmentVersion(value=>value+1);
  }
  function removeScreenshot(){
    setScreenshot(null);setAttachmentError('');
    setPreviewReady(false);setImageReviewed(false);setCrop(fullFrame);
    fileInput.current.value='';
  }
  function previewStatus(ready){
    setPreviewReady(ready);
    if(!ready)setAttachmentError('无法预览这张截图，请重新选择图片。');
  }
  function changeCrop(nextCrop){
    setCrop(nextCrop);
    setImageReviewed(false);
  }
  function pasteScreenshot(event) {
    if(busy)return;
    const image=Array.from(event.clipboardData?.files||[]).find(file=>file.type.startsWith('image/'));
    if(image){event.preventDefault();fileInput.current.value='';attach(image);}
  }
  function chooseStarter(text){
    setQuestion(text);setAskError('');questionInput.current.focus();
  }
  function clearQuestions(){
    clearHelpHistory();setHistory([]);setQuestion('');setAskError('');
    removeScreenshot();
    questionInput.current?.focus();
  }
  async function ask(event) {
    event.preventDefault();
    const prompt=question.trim();
    if(activeRequest.current||!manual||!canSendImage||submittedLength>maximumQuestion||(!prompt&&!screenshot))return;
    const request=new AbortController();
    activeRequest.current=request;
    const exchange={question:prompt,hasScreenshot:Boolean(screenshot)};
    setAskError('');setPending(exchange);
    try{
      const payload={question:prompt};
      if(screenshot){
        payload.image=await encodeScreenshot(screenshot,crop,request.signal);
        payload.image_reviewed=true;
      }
      const available=currentHistory(history);
      const context=available.at(-1)?.result.references?.[0]?.anchor;
      if(validAnchor(context))payload.context=context;
      const earlier=recentMessages(available);
      if(earlier.length)payload.history=earlier;
      const result=await api('/api/help/ask'+query,payload,request.signal);
      if(request.signal.aborted)return;
      setHistory(previous=>[...currentHistory(previous),{...exchange,result,createdAt:Date.now()}]);
      setQuestion('');removeScreenshot();
    }catch(error){
      if(!request.signal.aborted)setAskError(error.message);
    }finally{
      if(!request.signal.aborted){
        setPending(null);activeRequest.current=null;
        requestAnimationFrame(()=>questionInput.current?.focus());
      }
    }
  }

  const manualUrl=manual?.manual_url===manualPath+query?manualPath+query:null;
  return <dialog className="help-dialog" ref={dialog} aria-labelledby={heading}
    onCancel={event=>{event.preventDefault();onClose();}}>
    <header className="help-header">
      <h2 id={heading}>{t('AI 操作问答')}</h2>
      <div>
        {manualUrl&&<a href={manualUrl} download>{t(roles[manual.role]||'下载操作手册')}</a>}
        <button type="button" className="quiet" onClick={onClose}>{t('关闭问答')}</button>
      </div>
    </header>
    <section className="help-transcript" ref={transcript} role="log" aria-label={t('问答记录')} aria-live="polite" tabIndex={0}>
      {!history.length&&!pending&&<div className="help-intro">
        <h3>{t('你好，有什么可以帮你？')}</h3>
        <p>{t('可以直接打招呼、提问，或粘贴页面截图。涉及系统操作时，回答会参考你的操作手册。')}</p>
        {manual?.starters?.length>0&&<ul className="help-starters" aria-label={t('常见问题')}>
          {manual.starters.map(text=><li key={text}><button type="button" className="quiet"
            onClick={()=>chooseStarter(text)}>{text}</button></li>)}
        </ul>}
        {!manual&&!loadError&&<p role="status">{t('正在读取操作手册…')}</p>}
      </div>}
      {history.map((exchange,index)=><Exchange key={index} item={exchange}/>)}
      {pending&&<Exchange item={pending}/>}
      {loadError&&<div className="help-retry"><ErrorText error={loadError}/>
        <button type="button" className="quiet" onClick={()=>setReload(value=>value+1)}>{t('重新读取手册')}</button>
      </div>}
    </section>
    <form className={'help-composer'+(screenshot?' help-composer-with-image':'')} onSubmit={ask} onPaste={pasteScreenshot}>
      <label htmlFor={questionId}>{t('操作问题')}</label>
      <textarea id={questionId} ref={questionInput} value={question} disabled={busy} rows={2}
        placeholder={t('例如「你好」或「这个页面怎么操作？」')} maxLength={1200}
        onChange={event=>{setQuestion(event.target.value);setAskError('');}}/>
      {screenshot&&<div className="help-attachment">
        <div className="help-attachment-header">
          <span>{screenshot.name||t('已粘贴截图')}</span>
          <button type="button" className="link" disabled={busy} onClick={removeScreenshot}>{t('移除截图')}</button>
        </div>
        <ScreenshotPreview key={attachmentVersion} file={screenshot} crop={crop} onReady={previewStatus}/>
        {previewReady&&<details className="help-crop">
          <summary>{t('裁剪截图（可选）')}</summary>
          <p>{t('调整四边裁掉的比例，发送范围以预览为准。')}</p>
          <div className="help-crop-controls">
            {Object.entries(cropSides).map(([side,label])=><label key={side}>
              {t(label)} {crop[side]}%
              <input type="range" min="0" max={90-crop[oppositeSide[side]]} value={crop[side]} disabled={busy} aria-label={t('裁掉'+label)}
                onChange={event=>changeCrop({...crop,[side]:Number(event.target.value)})}/>
            </label>)}
          </div>
          {isCropped(crop)&&<button type="button" className="link" disabled={busy}
            onClick={()=>changeCrop(fullFrame)}>{t('恢复整张截图')}</button>}
        </details>}
        <label className="help-image-review">
          <input type="checkbox" checked={imageReviewed} disabled={!previewReady||busy}
            onChange={event=>setImageReviewed(event.target.checked)}/>
          <span>{t('我已确认发送范围仅包含操作界面，且已去除报告正文、检测数据和个人信息。同意将预览中的截图发送到模型服务。')}</span>
        </label>
      </div>}
      <ErrorText error={attachmentError||askError||(submittedLength>maximumQuestion?'问题最多 600 字。':'')}/>
      <div className="help-actions">
        <label htmlFor={screenshotId} className={'help-upload'+(busy?' help-upload-disabled':'')}>
          {t('添加截图')}<input id={screenshotId} ref={fileInput} type="file" disabled={busy}
            accept="image/png,image/jpeg,image/webp" onChange={event=>attach(event.target.files[0])}/>
        </label>
        {history.length>0&&<button type="button" className="link" disabled={busy}
          onClick={clearQuestions}>{t('清空问答')}</button>}
        <button type="submit" disabled={busy||!manual||!canSendImage||submittedLength>maximumQuestion||(!question.trim()&&!screenshot)}>
          {t(busy?'正在回答…':askError?'重试提问':'发送问题')}
        </button>
      </div>
      <p className="help-policy">{t('每条问答保留 1 小时。请省略账号、个人信息及报告检测数据。')}</p>
    </form>
  </dialog>;
}
