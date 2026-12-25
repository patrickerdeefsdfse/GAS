// The process list keeps all columns selected and the three review actions aligned.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import './admin-portal.css';
  import TaskCenter from './TaskCenter';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  const tasks=[{id:10,state:'REVIEW',kind:'首次认证',supplier:'S1',supplier_name:'Example',item:'QA-10',item_name:'测试物料'}];
  const root=createRoot(document.getElementById('root'));
  window.refreshInbox=()=>root.render(
    <Context.Provider value={{data:{user:{name:'QA',role:'reviewer'},tasks,materials:[]},refresh:async()=>{}}}>
      <TaskCenter/>
    </Context.Provider>);
  window.refreshInbox();
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],decisions=[];
    let blockers=['MAT-1 送审第 1 版，当前第 2 版，版本已变化','MAT-2 待审核'],briefReads=0;
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      const send=json=>route.fulfill({json});
      if(p==='/api/catalog/supplier-names')return send({names:{S1:'Example'}});
      if(p==='/api/reviews/ai-brief')return ++briefReads===1
        ?route.fulfill({status:409,json:{error:'审核资料已更新'}}):send({status:'unavailable'});
      if(p==='/api/action/certification_decision'){
        decisions.push(req.postDataJSON().decision);
        return send({saved:true});
      }
      if(p==='/api/tasks/certification-reviews')return send({reviews:{10:{task_id:10,decision_token:'qa',
        can_approve:!blockers.length,material_blockers:blockers,
        screen:{status:'MANUAL',reasons:['请核查报告原件','需核对豁免','请核对送审归档'],unverified_count:1,report_count:1},summary:'审核摘要'.repeat(15)}}});
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const buttons=page.locator('.cert-list-actions button');
    await page.getByText(blockers[0]).waitFor();
    assert.ok(await buttons.nth(0).isDisabled());
    assert.ok(await buttons.nth(1).isEnabled());
    assert.ok(await buttons.nth(2).isEnabled());
    assert.match(await buttons.first().getAttribute('title'),/先审核关联均质材料/);
    blockers=[];
    // The summary requests AI advice only while the column is in view.
    await page.setViewportSize({width:3600,height:850});
    await page.evaluate(()=>window.refreshInbox());
    await page.getByText('审核资料已更新').waitFor();
    assert.ok(await buttons.nth(0).isDisabled());
    // The source may be unchanged after a transient conflict. Do not keep
    // the previous decision token permanently marked as out of date.
    await page.getByRole('button',{name:'重新读取分析'}).click();
    await page.getByText('需要人工复核').waitFor();
    const compact=await page.locator('.cert-screen').innerText();
    assert.match(compact,/请核查报告原件.*需核对豁免.*共 3 项/);
    assert.doesNotMatch(compact,/请核对送审归档/);
    assert.ok(await buttons.nth(0).isEnabled());
    for(const width of [1536,1024,768,390,320]){
      await page.setViewportSize({width,height:850});
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
      assert.ok(await page.locator('.column-options[open] input:checked').count()>1);
      assert.equal(await page.locator('.column-options input:not(:checked)').count(),0);
      const sizes=await buttons.evaluateAll(items=>items.map(el=>{
        const r=el.getBoundingClientRect(),cell=el.closest('td').getBoundingClientRect();
        return {text:el.textContent,mid:r.y+r.height/2,height:r.height,x:r.x,end:r.right,
          fits:r.x>=cell.x-1&&r.right<=cell.right+1&&el.scrollWidth<=el.clientWidth+1};
      }));
      assert.deepEqual(sizes.map(s=>s.text),['通过','驳回','查看资料']);
      assert.ok(sizes.every(s=>s.fits&&s.x>=0&&s.end<=width+1&&Math.abs(s.mid-sizes[0].mid)<1),JSON.stringify({width,sizes}));
      assert.ok(sizes[0].height<= (width>768?32:40));
      if(width>768){
        const summary=await page.locator('.workbench-table .cert-analysis').evaluate(el=>({
          height:el.closest('td').getBoundingClientRect().height,
          width:el.closest('.table-value').getBoundingClientRect().width,
        }));
        assert.ok(summary.height<70&&summary.width<660,JSON.stringify({width,summary}));
      }
    }
    await buttons.first().click();
    await page.getByText(/流程 10 已通过/).waitFor();
    assert.deepEqual(decisions,['approve']);
    assert.deepEqual(errors,[]);
    console.log('Passed single-line certification actions with all columns across 320–1536 px');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
