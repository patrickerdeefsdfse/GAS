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
  const root=createRoot(document.getElementById('root'));
  window.show=role=>{
    const data={user:{role,name:'offline',supplier:role==='supplier'?'TEST-01':''},today:'2026-12-17',
      tasks:[],materials:[],chemicals:[]};
    const test={kind:'TEST',issuer:'Example Lab',values_json:'{}'};
    const detail={
      material:{id:'M-01',revision:2,state:'PUBLISHED',name:'Example',supplier:'TEST-01',supplier_name:'Test supplier'},
      review_events:[],links:[],composition:[],additional_files:[],
      reports:[{...test,id:2,revision:2,sha:'c'.repeat(64),filename:'new.pdf',number:'R2',
        issuer_check:{status:'COMPLETE',label:'与机构原件完全一致',note:'已核对机构记录'}},
        {...test,id:1,revision:1,sha:'b'.repeat(64),filename:'old.pdf',number:'R1'}]};
    root.render(<Context.Provider key={role} value={{data,open:()=>{},refresh:async()=>{}}}>
      {role==='supplier'?<MaterialPacket detail={{draft_fields:{}}}/>:<Archive detail={detail}/>}
    </Context.Provider>);
  };
  const timers=new Map(),schedule=window.setTimeout.bind(window),cancel=window.clearTimeout.bind(window);
  let next=-1;
  window.setTimeout=(callback,ms,...args)=>{
    if(ms!==15000)return schedule(callback,ms,...args);
    const id=next--;timers.set(id,callback);return id;
  };
  window.clearTimeout=id=>{timers.delete(id);cancel(id);};
  window.waiting=()=>timers.size;
  window.tick=()=>{const [id,callback]=timers.entries().next().value;timers.delete(id);return callback();};
`;
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents},
  bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],posts=[],gets=[],staged=[],reads=[];
    const sha=name=>name[0].repeat(64);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname,name=url.searchParams.get('filename');
      if(url.origin!=='https://offline.invalid'){errors.push(url.origin);return route.abort();}
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(p==='/api/supplier/report-draft'){
        const read=req.postDataJSON();
        reads.push(read);
        return route.fulfill({json:{source_sha:read.staged_pdf.sha,records:[],fields:{}}});
      }
      if(p==='/api/material-intake/pdf'){
        staged.push({name,type:req.headers()['content-type'],size:url.searchParams.get('size')});
        return route.fulfill({json:{filename:name,sha:sha(name)}});
      }
      if(p==='/api/supplier/issuer-check'){
        if(req.method()==='POST'){
          posts.push(req.postDataJSON());
          if(posts.at(-1).sha===sha('c'))return route.fulfill({status:503,json:{error:'offline'}});
          return route.fulfill({json:{status:'QUEUED',label:'核验排队中'}});
        }
        gets.push(url.searchParams.get('sha'));
        const complete=gets.at(-1)===sha('b')&&gets.length===2;
        return route.fulfill({json:complete?{status:'COMPLETE',label:'核验完成',note:'已比对本次原件'}:
          {status:'RUNNING',label:'正在核验'}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('https://offline.invalid/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    await page.evaluate(()=>window.show('supplier'));
    const buffer=Buffer.from('%PDF-1.4\n');
    const upload=name=>page.locator('[data-entry="TEST-file"]').setInputFiles({name,mimeType:'application/pdf',buffer});
    const tick=async()=>{
      await page.waitForFunction(()=>window.waiting()===1);
      await page.evaluate(()=>window.tick());
    };
    await page.getByText(/不向机构发送 PDF/).waitFor();
    await upload('a.pdf');
    await page.getByText(/核验排队中/).waitFor();
    await upload('b.pdf');
    await page.getByText(/核验排队中/).waitFor();
    await tick();
    await page.getByText(/正在核验/).waitFor();
    await tick();
    await page.getByText(/已比对本次原件/).waitFor();
    assert.deepEqual(gets,[sha('b'),sha('b')]);
    assert.equal(await page.evaluate(()=>window.waiting()),0);
    await upload('c.pdf');
    await page.getByText(/暂时无法核验，可继续填报/).waitFor();
    await page.locator('[data-entry="TEST-number"]').fill('CAN-EDIT');
    assert.equal(await page.getByText(/已比对本次原件/).count(),0);
    await upload('d.pdf');
    for(let i=0;i<10;i++)await tick();
    await page.getByText(/仍在等待核验结果/).waitFor();
    assert.equal(await page.evaluate(()=>window.waiting()),0);
    assert.equal(gets.filter(value=>value===sha('d')).length,10);
    await upload('e.pdf');
    await page.getByText(/核验排队中/).waitFor();
    await page.evaluate(()=>window.show('reviewer'));
    await page.getByText('与机构原件完全一致').first().waitFor();
    assert.equal(await page.evaluate(()=>window.waiting()),0);
    assert.deepEqual(posts,['a.pdf','b.pdf','c.pdf','d.pdf','e.pdf'].map(filename=>({sha:sha(filename),filename})));
    assert.equal(staged.length,5);
    assert.deepEqual(reads,posts.map(staged_pdf=>({kind:'TEST',mode:'full',staged_pdf})));
    assert.ok(staged.every(r=>r.type.startsWith('multipart/form-data; boundary=')&&r.size===String(buffer.length)));
    const row=filename=>page.locator('tr').filter({hasText:filename}).first();
    assert.match(await row('old.pdf').innerText(),/未核验/);
    assert.match(await row('new.pdf').innerText(),/已核对机构记录/);
    assert.match(await row('new.pdf').innerText(),/真伪核验/);
    assert.deepEqual(errors,[]);
    console.log('PASS: automatic supplier QR checks, polling cap, replacement, failure, employee archive');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
