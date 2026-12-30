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
import {EvidenceAuthenticity} from './EvidenceAuthenticity';
const root=createRoot(document.getElementById('root'));
let n=0;
window.show=(role='reviewer',mode='task')=>{
  const task={id:13,state:mode==='closed'?'CLOSED':'REVIEW'};
  const detail={review_stage:{reviewer:mode==='other'?'another':'tester',round_token:'a'}};
  root.render(<Context.Provider key={++n} value={{data:{user:{role,name:'tester'}},refresh:async()=>{}}}>
    {mode==='archive'?<EvidenceAuthenticity id={44} close={()=>{}}/>:
      <CertificationReview task={task} detail={detail} readOnly={mode==='readonly'}/>}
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
    const errors=[],writes=[],decisions=[];
    page.on('pageerror',error=>errors.push(error.message));
    const base='/api/evidence/44/authenticity',sha='a'.repeat(64),official_sha='b'.repeat(64);
    const report={id:44,kind:'TEST',sha,number:'QA-R1'};
    const state={report,comparison_version:0,comparison:null,version:0,history:[],comparison_history:[],
      verification_result:{status:'NOT_CHECKED',label:'尚无机构核验记录'}};
    const automatic={issuer:'SGS',status:'MANUAL',can_open:true,message:'请在官网核验',checked_at:'2026-12-17T02:00:00Z'};
    state.automatic={status:'NO_CODE',message:'旧版提示'};
    let reads=0,scans=0,opened=0,release,actor='GPM自动审核';
    const pause=new Promise(resolve=>{release=resolve;});
    await page.route('**/*',async route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      const send=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/tasks/13/material-checks')return send({employee_decision:{decision:'通过',actor,automatic:actor==='GPM自动审核',decided_at:automatic.checked_at}});
      if(p==='/api/tasks/13/certification-review'){
        reads++;
        const verified=state.verification_result.status==='STAMP_VERIFIED';
        return send({task_id:13,decision_token:'v'+reads,summary:'review-'+reads,can_approve:true,material_blockers:[],
          screen:{status:verified?'ELIGIBLE':'MANUAL',reasons:verified?[]:['请核查机构原件','需核对豁免','请核对送审归档'],
            unverified_count:verified?0:1,report_count:1},
          materials:[{material:'QA',name:'fixture',evidence:44,number:'QA-R1',engineer_reports:[{
            ...report,third_party:state.verification_result,differences:[],standard_alerts:[],missing_items:[],
            blockers:[],suggestion:'手工复核',coverage_total:10}]}]});
      }
      if(p==='/api/action/certification_decision'){decisions.push(req.method());return route.abort();}
      if(p==='/api/reviews/ai-brief')return send({status:'unavailable'});
      if(p===base&&req.method()==='GET'){opened++;return send(state);}
      if(p===base+'/qr')return send({codes:[{host:'example.invalid',page:1,url:'https://example.invalid/?secret=fake-private-key'}]});
      if(p===base+'/automatic'){
        writes.push(req.postDataJSON());
        scans++;
        if(scans===1){
          await pause;
          return send({...state,automatic});
        }
        if(scans===2)return route.fulfill({status:409,json:{error:'资料已更新'}});
        state.automatic={...automatic,status:'OFFICIAL_PDF',message:'已获取报告'};
        state.comparison_version=1;
        state.comparison={version:1,status:'DIFFERENT',official_sha,stamp_candidate:true,stamp_confirmed:false,
          has_original:true,stamp_pages:[1,3],detail_complete:true};
        state.verification_result={status:'DIFFERENT',label:'机构原件有差异'};
        return send(state);
      }
      if(p===base+'/confirm-stamp'){
        writes.push(req.postDataJSON());
        state.verification_result={status:'STAMP_VERIFIED',label:'已核实仅加盖章'};
        state.comparison.stamp_confirmed=true;
        state.comparison.stamp_reviewer='QA-seal-reviewer';
        state.comparison.stamp_confirmed_at='2026-12-18T02:07:10+00:00';
        return send(state);
      }
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const show=(role,mode)=>page.evaluate(([role,mode])=>window.show(role,mode),[role,mode]);
    const button=name=>page.getByRole('button',{name,exact:true});
    const open=button('办理第三方验真'),scan=button('一键扫码验真'),close=button('关闭核验');
    for(const [role,mode] of [['reader','task'],['reviewer','readonly'],['reviewer','other']]){
      await show(role,mode);
      await page.getByText('fixture',{exact:true}).waitFor();
      assert.equal(await open.count(),0);
    }
    await show('reviewer','task');
    await page.getByText(/需要人工复核/).first().waitFor();
    await page.getByText(/未验真 1 份/).first().waitFor();
    assert.match(await page.locator('.cert-screen').innerText(),/请核查机构原件.*需核对豁免.*请核对送审归档/);
    await open.click();
    await scan.waitFor();
    assert.equal(opened,1);
    await page.getByText(/最近一次扫码.*无二维码，需人工核验/).waitFor();
    await page.getByText(/无法自动下载机构原档，其余检查继续/).waitFor();
    assert.equal(writes.length,0);
    assert.equal(await page.locator('.cert-decisions button').first().isDisabled(),true);
    await button('读取供应商报告二维码').click();
    await page.getByText(/example.invalid/).waitFor();
    assert.ok(!(await page.content()).includes('fake-private-key'));
    await Promise.all([page.waitForRequest(r=>new URL(r.url()).pathname===base+'/automatic'),scan.click()]);
    assert.equal(await close.isDisabled(),true);
    assert.equal(await button('正在向机构查询…').isDisabled(),true);
    await page.keyboard.press('Escape');
    assert.equal(await page.getByRole('dialog').count(),1);
    release();
    const official=page.getByRole('link',{name:'在官网核验本报告'});
    assert.equal(await official.getAttribute('href'),base+'/official');
    assert.equal(await official.getAttribute('target'),'_blank');
    assert.match(await official.getAttribute('rel'),/noreferrer/);
    assert.equal(await page.getByText(/无二维码，需人工核验/).count(),0);
    await page.getByText(/最近一次扫码.*SGS.*需在官网核验/).waitFor();
    assert.equal(await button('确认仅加盖章').count(),0);
    await scan.click();
    await button('重新读取比对状态').waitFor();
    assert.equal(await scan.isDisabled(),true);
    await button('重新读取比对状态').click();
    await scan.click();
    await page.getByText(/请复核第 1、3 页/).waitFor();
    assert.equal(await page.getByRole('link',{name:'打开本次比对的机构原件'}).getAttribute('href'),base+'/original?version=1');
    const confirm=button('确认仅加盖章');
    assert.equal(await confirm.isDisabled(),true);
    await page.getByLabel(/我已核对两份报告/).check();
    await confirm.click();
    await page.getByText('已核实仅加盖章',{exact:true}).waitFor();
    await page.getByText('QA-seal-reviewer',{exact:true}).waitFor();
    await page.getByText(/本次比对的盖章差异已由审核员确认/).waitFor();
    await page.getByText('26-12-18 10:07',{exact:true}).waitFor();
    assert.equal(await confirm.count(),0);
    assert.deepEqual(writes,[{sha,version:0},{sha,version:0},{sha,version:0},{sha,version:1,official_sha,confirmed:true}]);
    const before=reads;
    await close.click();
    await page.getByText('review-'+(before+1),{exact:true}).waitFor();
    await page.getByText('符合自动审核条件').waitFor();
    assert.equal(await button('通过').isEnabled(),true);
    await page.getByText('查看检测读数与依据').click();
    await page.getByText('已核实仅加盖章',{exact:true}).waitFor();
    await button('核验此报告').click();
    await scan.waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('dialog').waitFor({state:'hidden'});
    state.comparison.stamp_reviewer='GPM自动审核';
    await show('reviewer','archive');
    await scan.waitFor();
    await page.getByText(/系统已自动确认本次差异仅为加盖红章/).waitFor();
    assert.equal(await page.getByText(/由审核员确认/).count(),0);
    await button('保存核验记录').waitFor();
    await button('比对并保存结果').waitFor();
    await show('supplier','archive');
    await scan.waitFor({state:'hidden'});
    assert.equal(opened,4);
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
    console.log('Passed automatic issuer lookup, conflict refresh, stamp confirmation, reviewer permissions and decision refresh');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
