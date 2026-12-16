// Offline only. Check that the gateway receives original bytes, even if the
// browser cannot recognize a PDF or workbook before it reaches the gateway.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {api} from './domain';
  import {readAttachmentFiles,readAnnouncementFiles} from './Communications';
  import {IngredientImport} from './MaterialIntake';
  import ReportPdfComparison from './ReportPdfComparison';
  window.send=api;
  window.attach=readAttachmentFiles;
  window.announce=readAnnouncementFiles;
  const noop=()=>{};
  createRoot(document.getElementById('root')).render(
    <Context.Provider value={{alert:e=>{throw e}}}>
      <IngredientImport materials={[]} supplier="QA" remember={noop} append={noop}/>
      <ReportPdfComparison path="/api/evidence/17/authenticity"
        data={{report:{sha:'synthetic'},comparison_version:3}}
        onResult={noop} onBusy={noop} onReload={noop}/>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(5000);
    await page.route('**/*',route=>route.request().url()==='https://offline.invalid/'?
      route.fulfill({contentType:'text/html',body:'<div id="root"></div>'}):route.abort());
    await page.goto('https://offline.invalid/');
    await page.evaluate(()=>{
      window.calls=[];
      window.fetch=async(url,options)=>{
        const data=options.body,files=[];
        const {pathname,searchParams}=new URL(url,location.href);
        for(const file of data.getAll('file'))files.push([file.name,await file.text()]);
        const metadata=data.getAll('file').every((file,i)=>file.name===searchParams.getAll('filename')[i]
          && String(file.size)===searchParams.getAll('size')[i]);
        calls.push({path:pathname,files,metadata,payload:JSON.parse(data.get('payload'))});
        return Response.json({chemicals:[],rows:[]});
      };
    });
    for(const file of files)if(file.path.endsWith('.js'))await page.addScriptTag({content:file.text});
    const attachmentChecks=await page.evaluate(async()=>{
      const files=[new File(['first'],'附件 1.pdf'),new File(['second'],'附件+2.xlsx')];
      const items=await announce(files);
      const same=items.every((item,i)=>item.filename===files[i].name&&item.data===files[i]);
      let limited=false;
      try{await attach([{size:24*1024*1024+1}],'调查')}catch(e){limited=e.message.includes('24 MB')}
      await send('/api/admin/announcement',{new_attachments:items});
      return {same,limited};
    });
    assert.deepEqual(attachmentChecks,{same:true,limited:true});
    await page.locator('.material-bulk summary').click();
    await page.locator('.material-bulk input[type=file]').setInputFiles({
      name:'成分.xlsx',mimeType:'application/octet-stream',buffer:Buffer.from('TSD-workbook')});
    await page.waitForFunction(()=>calls.length===2);
    await page.getByLabel('机构原件 PDF').setInputFiles({
      name:'机构原件.pdf',mimeType:'application/pdf',buffer:Buffer.from('TSD-document')});
    await page.getByLabel('机构原件编号或回执').fill('QA-reference');
    await page.getByRole('checkbox').check();
    await page.getByRole('button',{name:'比对并保存结果'}).click();
    await page.waitForFunction(()=>calls.length===3);
    const first={__gpm_file__:0},second={__gpm_file__:1};
    assert.deepEqual(await page.evaluate(()=>calls),[
      {path:'/api/admin/announcement',files:[['附件 1.pdf','first'],['附件+2.xlsx','second']],metadata:true,
        payload:{new_attachments:[{filename:'附件 1.pdf',data:first},{filename:'附件+2.xlsx',data:second}]}},
      {path:'/api/material-intake/components',files:[['成分.xlsx','TSD-workbook']],metadata:true,payload:{data:first}},
      {path:'/api/evidence/17/authenticity/compare',files:[['机构原件.pdf','TSD-document']],metadata:true,
        payload:{sha:'synthetic',version:3,reference:'QA-reference',official_pdf:first}}
    ]);
    assert.deepEqual(errors,[]);
    console.log('Original file upload checks passed.');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
