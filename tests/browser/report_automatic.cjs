// Isolated test of the employee review and archive. Never follow QR or issuer URLs.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const contents=`
import React from 'react';
import {createRoot} from 'react-dom/client';
import {Context} from './ui';
import CertificationReview from './CertificationReview';
const root=createRoot(document.getElementById('root'));
let n=0;
window.show=(role='reviewer',mode='task')=>{
  const task={id:13,state:mode==='closed'?'CLOSED':'REVIEW'};
  const detail={review_stage:{reviewer:mode==='other'?'another':'tester',round_token:'a'}};
  root.render(<Context.Provider key={++n} value={{data:{user:{role,name:'tester'}},refresh:async()=>{}}}>
    <CertificationReview task={task} detail={detail} readOnly={mode==='readonly'}/>
  </Context.Provider>);
};
`;
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents},
  bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],decisions=[];
    page.on('pageerror',error=>errors.push(error.message));
    let reads=0,actor='GPM自动审核',eligible=false;
    await page.route('**/*',async route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      const send=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/tasks/13/material-checks')return send({employee_decision:{decision:'通过',actor,automatic:actor==='GPM自动审核',decided_at:'2026-12-17T02:00:00Z'}});
      if(p==='/api/tasks/13/certification-review'){
        reads++;
        // Ignore residual fields from archived checks during a rolling deployment.
        const screen=eligible?{status:'ELIGIBLE',reasons:[],report_count:1}:
          {status:'MANUAL',reasons:['需核对豁免','请核对送审归档'],unverified_count:1,report_count:1};
        const report={id:44,kind:'TEST',number:'QA-R1',standard_alerts:[],missing_items:[],blockers:[],
          differences:eligible?[]:[{field:'Pb',entered:'ND',reported:'20 ppm',page:3}],coverage_total:10,
          suggestion:eligible?'与申报一致':'手工复核'};
        if(!eligible)report.third_party={label:'尚无机构核验记录'};
        return send({task_id:13,decision_token:'v'+reads,summary:'review-'+reads,can_approve:true,material_blockers:[],screen,
          materials:[{material:'QA',name:'fixture',evidence:44,number:'QA-R1',engineer_reports:[report]}]});
      }
      if(p==='/api/action/certification_decision'){decisions.push(req.method());return route.abort();}
      if(p==='/api/reviews/ai-brief')return send({status:'unavailable'});
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const show=(role,mode)=>page.evaluate(([role,mode])=>window.show(role,mode),[role,mode]);
    const button=name=>page.getByRole('button',{name,exact:true});
    const noCheck=async()=>assert.doesNotMatch(await page.locator('body').innerText(),/验真|二维码|机构原件|核验|扫码/);
    for(const [role,mode] of [['reader','task'],['reviewer','readonly'],['reviewer','other'],['reviewer','task']]){
      await show(role,mode);
      await page.getByText('fixture',{exact:true}).waitFor();
      await page.getByText('需要人工复核',{exact:true}).waitFor();
      assert.match(await page.locator('.cert-screen').innerText(),/需核对豁免.*请核对送审归档/);
      await page.getByText('查看检测读数与依据').click();
      await page.getByText('查看审核依据').click();
      const link=name=>page.getByRole('link',{name,exact:true}).getAttribute('href');
      assert.equal(await link('打开供应商原件'),'/api/evidence/44?inline=1');
      assert.equal(await link('查看第 3 页'),'/api/evidence/44?inline=1#page=3');
      assert.equal(await page.getByText('预览退回意见草稿').count(),role==='reviewer'&&mode==='task'?1:0);
      await noCheck();
    }
    eligible=true;
    await show('reviewer','task');
    await page.getByText('符合自动审核条件').waitFor();
    await page.getByText('查看检测读数与依据').click();
    await page.getByText('与申报一致').waitFor();
    await noCheck();
    assert.equal(await button('通过').isEnabled(),true);
    for(const [name,kind] of [['GPM自动审核','自动审核'],['QA-reviewer','人工审核']]){
      actor=name;
      await show('reviewer','closed');
      await page.getByText('查看材料核对结论与报告').click();
      const decision=page.locator('.cert-review strong').filter({hasText:kind});
      await decision.waitFor();
      assert.match(await decision.innerText(),/通过/);
      const badge=decision.locator('.gpm-automatic-review');
      if(name==='GPM自动审核'){
        assert.equal(await badge.getAttribute('title'),name);
        assert.match(await badge.textContent(),/AI.*自动审核/);
      }else{
        assert.equal(await badge.count(),0);
        assert.ok((await decision.innerText()).includes(name));
      }
    }
    assert.deepEqual(decisions,[],'浏览器只展示审核状态，不能代替服务端自动结案');
    assert.deepEqual(errors,[]);
    console.log('Passed approval without issuer checks, original reports, return drafts, permissions and decision history');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
