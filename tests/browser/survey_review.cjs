// Isolated employee survey decisions. All requests are intercepted in the browser.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx',contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SurveyReview} from './AdminPortal';
  const root=createRoot(document.getElementById('root'));
  const data={user:{role:'reviewer',name:'QA-reviewer'}};
  let id=0;
  window.loadTest=({note,rectification,reviewer}={})=>{
    const task={id:55,state:'REVIEW',supplier:'QA-only',kind:'环保调查',review_note:note};
    root.render(<Context.Provider key={++id} value={{data,refresh:async()=>{}}}>
      <SurveyReview task={task} reviewStage={{round_token:'round',reviewer}} rectification={rectification}
        attachments={[]} replyAttachments={[]}/>
    </Context.Provider>);
  };
`},bundle:true,platform:'browser',write:false,outfile:'offline.js',
define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(6000);
    const errors=[],posts=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<div id="root"></div>'});
      if(req.method()==='POST')posts.push([p,req.postDataJSON()]);
      if(p==='/api/reviews/start')return route.fulfill({json:{round_token:'round',reviewer:'QA-reviewer'}});
      if(p==='/api/admin/survey_review')return route.fulfill({json:{saved:true}});
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('js')).text});
    const button=name=>page.getByRole('button',{name,exact:true});
    await page.evaluate(()=>window.loadTest({reviewer:'other'}));
    await page.getByText(/请联系当前审核人/).waitFor();
    assert.equal(await button('同意').count(),0);
    await page.evaluate(()=>window.loadTest());
    await button('驳回').click();
    const reason=page.getByRole('textbox',{name:'驳回意见'});
    await reason.waitFor();
    assert.equal(await page.locator('form select').count(),0);
    assert.equal(await page.locator('form textarea').count(),1);
    assert.doesNotMatch(await page.locator('form').innerText(),/退回对象|原因分类|待补充项清单/);
    await reason.fill('  ');
    assert.ok(await button('确认驳回').isDisabled());
    await button('取消驳回').click();
    assert.deepEqual(posts,[]);
    await button('同意').click();
    await page.getByText('已审核通过。').waitFor();
    const note='请补充附件';
    await page.evaluate(note=>window.loadTest({note,rectification:{target:'',category:'',checklist:[note]}}),note);
    await page.getByText(note).waitFor();
    assert.equal(await page.getByText(note).count(),1);
    await button('驳回').click();
    await reason.fill(' 补充检测数据 ');
    await button('确认驳回').click();
    await page.getByText('已驳回，供应商可补充后重新提交。').waitFor();
    const ref={task_id:55,expected_round:'round'},claim=['/api/reviews/start',ref];
    assert.deepEqual(posts,[claim,['/api/admin/survey_review',{...ref,approve:true,reason:''}],
      claim,['/api/admin/survey_review',{...ref,approve:false,reason:'补充检测数据'}]]);
    assert.deepEqual(errors,[]);
    console.log('Survey: note-only rejection, approval, cancellation and reviewer ownership passed.');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
