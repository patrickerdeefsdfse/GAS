// Offline report recognition UI. Synthetic files only, with all HTTP requests intercepted.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const contents=`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import MaterialPacket from './MaterialPacket';
  import SupplierReportDraft from './SupplierReportDraft';
  import './style.css';
  const root=createRoot(document.getElementById('root'));
  const data={user:{role:'supplier',supplier:'QA',name:'test'},today:'2026-12-17',chemicals:[],tasks:[],materials:[]};
  window.show=language=>root.render(<Context.Provider key={language} value={{data,refresh:async()=>{},open:()=>{}}}>
    <SupplierLanguage.Provider value={language}><MaterialPacket/></SupplierLanguage.Provider>
  </Context.Provider>);
  window.showStaged=key=>root.render(<Context.Provider key={key} value={{data}}>
    <SupplierLanguage.Provider value="zh">
      <SupplierReportDraft kind="TEST" staged={{material:'draft',sha:'b'.repeat(64),url:'/file'}}
        onFields={fields=>window.applied=fields.number.value}/>
    </SupplierLanguage.Provider>
  </Context.Provider>);
`;
const files=buildSync({stdin:{contents,loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src')},
  bundle:true,write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:390,height:810}});
    page.setDefaultTimeout(6000);
    const errors=[],requests=[];
    page.on('pageerror',error=>errors.push(error.message));
    const sha='b'.repeat(64),url='/api/supplier/report-draft';
    let id='c'.repeat(64);
    const result={source_sha:sha,fields:{number:{value:'FROM-PDF'}},records:[
      {key:'Cd',value:'ND',page:1},{key:'Pb',value:'ND',page:2}
    ]};
    let state,stoppedPages=0,uploads=0,starts=0;
    const job=()=>({id,state,pages_done:({queued:0,running:1,cancelled:stoppedPages})[state]??3,pages_total:3,
      failed_pages:state==='partial'?[2]:[],...(['partial','done'].includes(state)?{result}:{})});
    await page.route('**/*',route=>{
      const req=route.request(),{origin,pathname:p,searchParams}=new URL(req.url());
      if(origin!=='https://offline.invalid'){errors.push(origin);return route.abort();}
      const json=data=>route.fulfill({json:data});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/material-policy')return json({clauses:[]});
      if(p==='/api/material-intake/pdf'){uploads++;return json({sha,filename:searchParams.get('filename')});}
      if(p==='/api/supplier/issuer-check')return json({status:'COMPLETE'});
      if(p===url&&searchParams.get('filename')==='msds.pdf')
        return json({source_sha:sha,records:[],fields:{},vision:{available:true,token:'fixture',pages:[1,2,3]}});
      if(p===url){
        const payload=req.postDataJSON();
        if(payload.draft_material)return json({...result,vision:{available:true,job:job()}});
        requests.push(payload);
        starts++;
        id=starts.toString(16).padStart(64,'0');
        return json({source_sha:sha,records:[],fields:{},vision:{available:true,job:job()}});
      }
      if(p===url+'/jobs/'+id&&state==='expired')return route.fulfill({status:404,json:{error:'识别任务已过期'}});
      if(p===url+'/jobs/'+id&&req.method()==='GET')return json(job());
      if(p===url+'/jobs/'+id+'/cancel'&&req.method()==='POST'){
        stoppedPages=job().pages_done;
        state='cancelled';
        return json(job());
      }
      if(p===url+'/jobs/'+id+'/retry'&&req.method()==='POST'){
        state='done';
        return json(job());
      }
      errors.push(p);return route.abort();
    });
    await page.goto('https://offline.invalid/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const field=key=>page.locator('[data-entry="'+key+'"]');
    const upload=(kind,name)=>field(kind+'-file').setInputFiles({name,mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n')});
    const panel=page.locator('[id$="-report-TEST"] .report-draft');
    for(const language of ['zh','en']){
      const en=language==='en';
      await page.evaluate(lang=>window.show(lang),language);
      state=en?'queued':'running';
      await upload('TEST','report.pdf');
      const bar=panel.getByRole('progressbar');
      await panel.getByText(en?/Report queued for a full read/:/正在自动识别整份报告/).first().waitFor();
      assert.equal(await bar.getAttribute('max'),'3');
      assert.equal(await bar.getAttribute('value'),en?'0':'1');
      await panel.getByRole('timer').filter({hasText:/0:0[1-9]/}).waitFor();
      assert.ok(await panel.locator('.draft-progress').evaluate(el=>el.scrollWidth<=el.clientWidth));
      await field('TEST-number').fill('MANUAL');
      await field('test-Cd').fill('7');
      await panel.getByRole('button',{name:en?'Cancel recognition':'取消识别'}).click();
      await panel.getByText(en?'Recognition cancelled':'已取消识别',{exact:true}).waitFor();
      assert.match(await panel.locator('.draft-progress').textContent(),en?/0 \/ 3/:/1 \/ 3/);
      assert.equal(await bar.count(),0);
      assert.equal(await field('test-Pb').inputValue(),'');
      state='partial';
      await panel.getByRole('button',{name:en?'Read the entire report':'自动识别整份报告'}).click();
      await panel.getByRole('button',{name:en?'Retry unread pages':'重试未识别的页面'}).click();
      await panel.getByText(en?'Full report read complete':'整份报告已识别',{exact:true}).waitFor();
      assert.equal(await field('TEST-number').inputValue(),'MANUAL');
      assert.equal(await field('test-Cd').inputValue(),'7');
      assert.equal(await field('test-Pb').inputValue(),'ND');
      await upload('MSDS','msds.pdf');
      await page.getByText(en?/No ingredients were extracted/:/未识别到成分/).waitFor();
    }
    assert.equal(uploads,2);
    assert.equal(starts,4);
    for(const request of requests)assert.deepEqual(request,{mode:'full',kind:'TEST',staged_pdf:{sha,filename:'report.pdf'}});
    for(const finalState of ['cancelled','expired']){
      state=finalState;
      await page.evaluate(key=>window.showStaged(key),state);
      await page.getByRole('button',{name:'把识别结果填入草稿'}).click();
      assert.equal(await page.evaluate(()=>window.applied),'FROM-PDF');
      assert.equal(await page.getByRole('button',{name:'自动识别整份报告'}).count(),1);
      assert.equal(await page.getByRole('button',{name:'重新获取识别进度'}).count(),0);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS: bilingual recognition progress, cancel, restart, retry, upload reuse, preserved entries and MSDS guidance');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
