// Offline only. No real QR URLs, reports, external services or credentials.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const contents=`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import MaterialPacket from './MaterialPacket';
  import {Archive} from './Archive';
  import {SupplierLanguage} from './SupplierLanguage';
  const root=createRoot(document.getElementById('root'));
  window.show=(role,lang='zh',pending=false)=>{
    const data={user:{role,name:'offline',supplier:role==='supplier'?'TEST-01':''},today:'2026-12-17',
      tasks:[],materials:[],chemicals:[]};
    const test={kind:'TEST',issuer:'Example Lab',values_json:'{}'};
    const detail={
      material:{id:'M-01',revision:2,state:'PUBLISHED',name:'Example',supplier:'TEST-01',supplier_name:'Test supplier'},
      review_events:[],links:[],composition:[],additional_files:[],
      reports:[{...test,id:2,revision:2,sha:'c'.repeat(64),filename:'new.pdf',number:'R2',
        issuer_check:{status:'COMPLETE',label:'与机构原件完全一致',note:'已核对机构记录'}},
        {...test,id:1,revision:1,sha:'b'.repeat(64),filename:'old.pdf',number:'R1'}]};
    if(pending){
      detail.material.state='REVIEW';
      detail.automatic_review_hint={status:'MANUAL',revision:2,issues:[
        {reason:'胶粘剂须核实固化状态',next_step:'查看原胶使用形态。'},
        {reason:'多样品检查',next_step:'核对样品序号。'}]};
      detail.reports[0].issuer_check=pending==='qr'?
        {status:'UNVERIFIABLE',reason_code:'MANUAL',label:'在线预览待核验',can_open:true}:
        {status:'UNVERIFIABLE',reason_code:'NO_CODE',label:'尚未取得机构原件'};
    }
    root.render(<SupplierLanguage.Provider value={lang}><Context.Provider key={role+lang+pending} value={{data,open:()=>{},refresh:async()=>{}}}>
      {role==='supplier'?<MaterialPacket detail={{draft_fields:{}}}/>:<Archive detail={detail}/>}
    </Context.Provider></SupplierLanguage.Provider>);
  };
`;
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents},
  bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],staged=[],reads=[],comparisons=[];
    const sha=name=>name[0].repeat(64);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname,name=url.searchParams.get('filename');
      if(url.origin!=='https://offline.invalid'){errors.push(url.origin);return route.abort();}
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(p==='/api/report-review/2'){
        comparisons.push(p);
        return route.fulfill({status:503,json:{error:'offline'}});
      }
      if(p==='/api/supplier/report-draft'){
        const read=req.postDataJSON();
        reads.push(read);
        return route.fulfill({json:{source_sha:read.staged_pdf.sha,records:[],fields:{}}});
      }
      if(p==='/api/material-intake/pdf'){
        staged.push({name,type:req.headers()['content-type'],size:url.searchParams.get('size')});
        return route.fulfill({json:{filename:name,sha:sha(name)}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('https://offline.invalid/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    await page.evaluate(()=>window.show('supplier'));
    const buffer=Buffer.from('%PDF-1.4\n');
    const upload=name=>page.locator('[data-entry="TEST-file"]').setInputFiles({name,mimeType:'application/pdf',buffer});
    const readUpload=async name=>{
      const done=page.waitForResponse('**/api/supplier/report-draft');
      await upload(name);
      await done;
    };
    const noCheck=async()=>assert.doesNotMatch(await page.locator('body').innerText(),
      /二维码|真伪核验|人工核验|未核验|机构原件|扫码页|机构记录|在线预览待核验|QR check|No QR code|verify it with the issuer/i);
    await noCheck();
    for(const filename of ['a.pdf','b.pdf'])await readUpload(filename);
    await page.locator('[data-entry="TEST-number"]').fill('CAN-EDIT');
    await noCheck();
    assert.equal(staged.length,2);
    assert.deepEqual(reads,['a.pdf','b.pdf'].map(filename=>({kind:'TEST',mode:'full',staged_pdf:{sha:sha(filename),filename}})));
    assert.ok(staged.every(r=>r.type.startsWith('multipart/form-data; boundary=')&&r.size===String(buffer.length)));
    await page.evaluate(()=>window.show('reviewer'));
    const row=filename=>page.locator('tr').filter({hasText:filename}).first();
    await row('old.pdf').waitFor();
    await row('new.pdf').waitFor();
    await noCheck();
    await page.evaluate(()=>window.show('reviewer','zh',true));
    await page.getByText('A18 自动审核 · 需人工复核').waitFor();
    await page.getByText(/自动核对未完成，请对照 RoHS 原件查看读数/).waitFor();
    await page.getByText('胶粘剂须核实固化状态').waitFor();
    await page.getByText('另有 1 项待核对').click();
    await page.getByText('多样品检查').waitFor();
    await noCheck();
    assert.deepEqual(comparisons,['/api/report-review/2'],'Hints must not cause an extra PDF review');
    const original=page.getByRole('link',{name:'打开 RoHS 原件'});
    assert.equal(await original.getAttribute('href'),'/api/evidence/2?inline=1');
    assert.equal(await original.getAttribute('target'),'_blank');
    for(const role of ['reviewer','reader']){
      await page.evaluate(role=>window.show(role,'zh','qr'),role);
      await page.getByText('A18 自动审核 · 需人工复核').waitFor();
      await noCheck();
    }
    await page.evaluate(()=>window.show('supplier','en'));
    await readUpload('f.pdf');
    await noCheck();
    assert.ok(comparisons.every(path=>path==='/api/report-review/2'));
    assert.deepEqual(errors,[]);
    console.log('PASS: supplier draft and employee archive work without QR checks or issuer requests');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
