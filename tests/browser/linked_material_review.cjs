// Offline material decision checks, using only local synthetic data.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx',contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import './style.css';
  import {Context} from './ui';
  import {AdminTaskDetail} from './AdminPortal';
  const root=createRoot(document.getElementById('root'));
  let seq=0;window.refreshed=0;
  window.loadTest=({task,current,role,history,readOnly})=>{
    const data={user:{role,name:'QA-reviewer'},tasks:[task],materials:[current]};
    root.render(<Context.Provider key={++seq} value={{data,refresh:async()=>{window.refreshed++}}}>
      <AdminTaskDetail task={task} history={history} readOnly={readOnly}/>
    </Context.Provider>);
  };
`},bundle:true,platform:'browser',write:false,outfile:'offline.js',
define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const task={id:100,state:'REVIEW',item:'QA-part',supplier:'QA-only',supplier_name:'QA 厂商',kind:'首次认证'};
const current={id:'MAT-202612140009',name:'QA 铜材',supplier:task.supplier,revision:2,state:'REVIEW',review_round:'material-round'};
const row={...current,material:current.id,item:task.item,path:'[]',grams:2,unit:'g'};
const stage={round_token:current.review_round};
const errors=[],posts=[];
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1460,height:960}});
    page.setDefaultTimeout(5000);
    page.on('pageerror',e=>{errors.push(e.message);console.error(e)});
    let state,material,review_stage,source,canApprove=true;
    const blocked='料号 QA-part 的均质材料 '+current.id+'（第 2 版）待审核，请先审核通过该均质材料';
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      const reply=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/tasks/100')return reply({task,review_stage:{round_token:'parent-round'},evidence_source:source,links:[{...row,state}]});
      if(p==='/api/tasks/100/certification-review')return reply({task_id:100,materials:[],decision_token:'qa-'+state,
        material_progress:{linked:1,reviewing:state==='REVIEW'?1:0,unapproved:state==='PUBLISHED'?0:1,unconfirmed:0},
        can_approve:state==='PUBLISHED',material_blockers:state==='PUBLISHED'?[]:[blocked],
        summary:'建议通过',screen:state==='PUBLISHED'?{status:'ELIGIBLE'}:
          {status:'MANUAL',reasons:['关联待核对','需核对豁免','请核对送审归档']}});
      if(p==='/api/reviews/ai-brief')return reply({status:'unavailable'});
      if(p==='/api/material'&&url.searchParams.get('material')===current.id)return reply({
        automatic_review_hint:{revision:2,status:'MANUAL',issues:[{reason:'油漆油墨须核实涂层单独取样',next_step:'对照原件核对样品形态。'}]},
        material,review_stage,review_token:'material-snapshot',items:[{item:task.item}],reports:[{id:88,revision:2,kind:'TEST'}]});
      if(req.method()==='POST')posts.push([p,req.postDataJSON()]);
      if(p==='/api/reviews/start')return reply({...stage,reviewer:'QA-reviewer'});
      if(p==='/api/action/approve'||p==='/api/action/reject'){
        if(!canApprove)return route.fulfill({status:400,json:{error:'请先核实豁免条款'}});
        state=p.endsWith('/approve')?'PUBLISHED':'DRAFT';
        return reply({saved:true});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('js')).text});
    const actions=page.locator('.linked-material-actions');
    const parent=page.getByRole('region',{name:'物料审核'});
    const btn=(locator,name)=>locator.getByRole('button',{name,exact:true});
    const dlg=page.getByRole('dialog');
    async function load(options={},kind='current'){
      state='REVIEW';material=current;review_stage=stage;source=kind;
      const old=await actions.elementHandles();
      await page.evaluate(opts=>window.loadTest(opts),{task,current,role:'reviewer',...options});
      if(old.length)await old[0].waitForElementState('hidden');
      await actions.waitFor();
    }
    for(const opts of [{role:'reader'},{readOnly:true},{history:true},{current:{...current,current_reviewer:'QA-other'}},{current:{...current,revision:3}}]){
      await load(opts);assert.equal(await actions.getByRole('button').count(),1);
    }
    await load({},'certification_snapshot');assert.equal(await actions.getByRole('button').count(),1);
    await load();
    await parent.getByText(blocked).waitFor();
    await parent.getByText(/关联 1 种均质材料.*1 种尚未审核通过/).waitFor();
    await parent.getByText(/自动审核待核对项.*请核对送审归档/).waitFor();
    assert.ok(await btn(parent,'通过').isDisabled());
    assert.ok(await btn(parent,'驳回').isEnabled());
    assert.doesNotMatch(await parent.innerText(),/建议通过|符合自动审核条件/);
    for(const bad of [{...current,revision:1},{...current,supplier:'QA-other'}]){
      material=bad;await btn(actions,'通过').click();
      await dlg.getByText(/材料版本、送审批次/).waitFor();await btn(dlg,'取消').click();
    }
    material=current;review_stage={round_token:'new'};
    await btn(actions,'通过').click();await dlg.getByText(/材料版本、送审批次/).waitFor();await btn(dlg,'取消').click();
    review_stage={...stage,reviewer:'QA-other'};
    await btn(actions,'通过').click();await dlg.getByText(/请联系当前审核人/).waitFor();await btn(dlg,'取消').click();
    review_stage=stage;
    await btn(actions,'通过').click();await btn(dlg,'确认通过').waitFor();
    await dlg.getByText('A18 自动审核 · 需人工复核').waitFor();
    await dlg.getByText('油漆油墨须核实涂层单独取样').waitFor();
    await dlg.getByText(/对照原件核对样品形态/).waitFor();
    await page.keyboard.press('Escape');
    assert.deepEqual(posts,[]);
    // An automatic assignment is not an explicit start. On retry reuse the first successful claim.
    review_stage={...stage,reviewer:'QA-reviewer',started_at:null};
    canApprove=false;
    await btn(actions,'通过').click();await btn(dlg,'确认通过').click();await dlg.getByText(/请先核实豁免条款/).waitFor();
    canApprove=true;
    await btn(dlg,'确认通过').click();await page.getByText(/第 2 版已通过/).waitFor();
    await page.getByRole('cell',{name:'通过',exact:true}).waitFor();
    await parent.getByText('符合自动审核条件').waitFor();
    assert.ok(await btn(parent,'通过').isEnabled());
    await load();
    review_stage=stage;
    await btn(actions,'驳回').click();await btn(dlg,'确认驳回').waitFor();
    await dlg.locator('textarea').fill('   ');assert.ok(await btn(dlg,'确认驳回').isDisabled());
    await dlg.locator('textarea').fill('请补充清晰报告');await btn(dlg,'确认驳回').click();
    await page.getByText(/第 2 版已驳回/).waitFor();await actions.waitFor();
    await parent.getByText(blocked).waitFor();
    assert.ok(await btn(parent,'通过').isDisabled());
    const payload={material:current.id,revision:2,expected_round:current.review_round};
    const start=['/api/reviews/start',payload];
    const approval=['/api/action/approve',{...payload,review_token:'material-snapshot'}];
    assert.deepEqual(posts,[start,approval,approval,start,['/api/action/reject',{...approval[1],reason:'请补充清晰报告',material_return_note_only:true}]]);
    assert.equal(await page.evaluate(()=>window.refreshed),2);
    assert.deepEqual(errors,[]);
    console.log('Linked material decisions passed, parent remains open, no parent writes.');
  }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
