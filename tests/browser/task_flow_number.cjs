// Display PNs without using them as API identifiers. Everything is intercepted locally.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import SupplierPortal from './SupplierPortal';
  import Pages from './Pages';
  import PriorityTasks from './PriorityTasks';
  import {TaskEvidence} from './TaskCenter';
  import {SupplierLanguage,supplierText} from './SupplierLanguage';
  const root=createRoot(document.getElementById('root'));
  let serial=0;
  window.englishEvidence=flow_records=>root.render(
    <Context.Provider key={++serial} value={{data:{user:{role:'supplier'},tasks:[],materials:[]}}}>
      <SupplierLanguage.Provider value="en">
        <TaskEvidence detail={{flow_records}} summary readOnly/>
      </SupplierLanguage.Provider>
    </Context.Provider>);
  window.englishText=value=>supplierText('en',value);
  window.show=({role,tasks,page})=>{
    const materials=[{id:'MAT-202612180004',name:'均质测试',supplier:'S1',supplier_name:'Example',state:'PUBLISHED'}];
    const data={user:{role,name:'QA',supplier:role==='supplier'?'S1':''},today:'2026-12-18',tasks,materials};
    root.render(<Context.Provider key={++serial} value={{data,refresh:async()=>data,clearInitialTask:()=>{},
      navigate:(target,args)=>window.navigation={target,...args}}}>
      {page==='工作台'?<PriorityTasks tasks={tasks} today={data.today}/>:role==='supplier'?
        <SupplierPortal page={page} completedFirstContacts/>:<Pages page={page}/>}
    </Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],writes=[],ids=[];
    const pn='PN-202612180001',id=78493;
    const primary={flow_no:pn,id,item:'PART-A',kind:'首次认证',state:'REVIEW',supplier:'S1',supplier_name:'Example',due:'2026-12-21'};
    primary.brand='旧 ERP 厂家编码 · 国巨';
    primary.mpn='AC0603FR-0771K5L · 旧 ERP 型号 ID · 10226676';
    const legacy={...primary,id:56841,item:'PART-B',flow_no:null,mpn:'旧 ERP 型号 ID · 162133'};
    const survey={...primary,id:30862,item:'',kind:'环保调查',survey_title:'环保样例',flow_no:null};
    let tasks;
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      const send=json=>route.fulfill({json});
      const review=task=>({task_id:task.id,decision_token:'token'+task.id,can_approve:true,material_blockers:[],materials:[],summary:'测试报告'});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/supplier/guide')return send({seen:true});
      if(p==='/api/tasks/certification-reviews'){
        ids.push(url.searchParams.get('ids'));
        return send({reviews:{[id]:review(primary),[legacy.id]:review(legacy)}});
      }
      if(p==='/api/tasks/'+id)return send({task:tasks[0],review_stage:{round_token:'qa'},links:[],flow_records:[]});
      if(p==='/api/tasks/'+id+'/certification-review')return send(review(primary));
      if(p==='/api/reviews/ai-brief')return send({status:'unavailable'});
      if(p==='/api/action/certification_decision'||p==='/api/action/receive'){
        writes.push([p,req.postDataJSON().task]);
        return send({saved:true});
      }
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const button=name=>page.getByRole('button',{name,exact:true});
    const cell=value=>page.locator('tbody td:first-child').getByText(String(value),{exact:true});
    for(const role of ['reviewer','supplier']){
      const employee=role==='reviewer';
      tasks=[primary,legacy,survey].map(task=>({...task,state:employee?'REVIEW':'OPEN'}));
      const show=target=>page.evaluate(opts=>window.show(opts),{tasks,role,page:target});
      await show('工作台');
      await page.locator('.priority-item').filter({hasText:pn}).click();
      assert.deepEqual(await page.evaluate(()=>window.navigation),{target:'待办任务',task:id});
      await show('流程查询');
      for(const number of [pn,legacy.id,survey.id,'MAT-202612180004'])await cell(number).waitFor();
      const search=page.getByRole('searchbox');
      assert.doesNotMatch(await page.locator('body').innerText(),/旧 ERP|10226676|162133/);
      for(const term of [pn.toLowerCase(),String(id),'AC0603FR-0771K5L']){
        await search.fill(term);
        await cell(legacy.id).waitFor({state:'hidden'});
        await cell(pn).waitFor();
        await search.fill('');
        await cell(legacy.id).waitFor();
      }
      await button('筛选流程编号').click();
      const column=page.getByRole('dialog').getByRole('searchbox');
      await column.fill(String(id));
      await column.press('Enter');
      await cell(legacy.id).waitFor({state:'hidden'});
      await cell(pn).waitFor();
      const [download]=await Promise.all([page.waitForEvent('download'),button('导出流程清单').click()]);
      const chunks=[];
      for await(const chunk of await download.createReadStream())chunks.push(chunk);
      const csv=Buffer.concat(chunks).toString('utf8');
      assert.ok(csv.includes('"'+pn+'"')&&!csv.includes(String(legacy.id)));
      assert.ok(csv.includes('"国巨"')&&csv.includes('"AC0603FR-0771K5L"'));
      assert.doesNotMatch(csv,/旧 ERP|10226676/);
      await show('待办任务');
      await cell(pn).waitFor();
      const row=page.getByRole('row').filter({hasText:pn});
      if(employee){
        await row.getByRole('button',{name:'通过',exact:true}).click();
        await page.getByText('流程 '+pn+' 已通过。').waitFor();
      }
      await row.getByRole('button',{name:employee?'查看资料':'签收',exact:true}).click();
      await page.locator('dl').getByText(pn,{exact:true}).waitFor();
      const detail=await page.locator('body').innerText();
      assert.match(detail,/AC0603FR-0771K5L/);
      assert.doesNotMatch(detail,/旧 ERP|10226676/);
      if(!employee){
        await button('签收').click();
        await page.getByText('任务已签收。',{exact:true}).waitFor();
      }
    }
    assert.ok(ids.length&&ids.every(s=>s.split(',').every(value=>[String(id),String(legacy.id)].includes(value))));
    assert.deepEqual(writes,[['/api/action/certification_decision',id],['/api/action/receive',id]]);
    const held='暂存（待开通或激活账号）';
    tasks=[{...primary,state:'OPEN',reason:'ERP 自动发起物料认证',account_hold:1,due:null,issued:null},
      {...legacy,state:'OPEN',issue_source:'manual',account_hold:0,due:null}];
    const showStaff=pageName=>page.evaluate(opts=>window.show(opts),{tasks,role:'reviewer',page:pageName});
    await showStaff('流程查询');
    const heldRow=page.getByRole('row').filter({hasText:pn});
    await heldRow.getByText(held,{exact:true}).waitFor();
    await heldRow.getByText('暂未计时',{exact:true}).first().waitFor();
    const manualRow=page.getByRole('row').filter({hasText:legacy.item});
    await manualRow.getByText('待提交',{exact:true}).waitFor();
    await manualRow.getByText('待核实',{exact:true}).waitFor();
    await page.getByRole('combobox',{name:'流程状态'}).selectOption(held);
    await cell(legacy.id).waitFor({state:'hidden'});
    const [exportHold]=await Promise.all([page.waitForEvent('download'),button('导出流程清单').click()]);
    const holdData=[];
    for await(const chunk of await exportHold.createReadStream())holdData.push(chunk);
    const holdCSV=Buffer.concat(holdData).toString('utf8');
    assert.ok(holdCSV.includes(held)&&holdCSV.includes('暂未计时'));
    assert.doesNotMatch(holdCSV,/待提交|已逾期|办理截止日期 · 未填写/);
    await heldRow.getByRole('button',{name:'查看流程'}).click();
    await page.getByText(/ERP 自动申请已暂存/).waitFor();
    await page.locator('dl').getByText('暂未计时',{exact:true}).waitFor();
    await page.locator('dl').getByText('暂未下发',{exact:true}).waitFor();
    tasks=[{...tasks[0],due:'2026-12-01'}];
    await showStaff('工作台');
    await page.getByText('暂无已设办理截止日期的待办任务。').waitFor();
    tasks=[{...tasks[0],account_hold:0,due:'2026-12-30'}];
    await showStaff('流程查询');
    await heldRow.getByText('待提交',{exact:true}).waitFor();
    await heldRow.getByText('期限内',{exact:true}).waitFor();
    await heldRow.getByText('26-12-30',{exact:true}).waitFor();
    await page.evaluate(()=>window.englishEvidence([
      {node:'下发任务',result:'发起',note:'ERP 自动发起物料认证'},
      {node:'下发任务',result:'发起',note:'ERP 手工发起物料认证'},
      {node:'审核通过',result:'通过',note:'系统自动通过。关联的 2 种均质材料均已通过，3 份检测报告与填报内容核对通过，A18 判定符合，无需豁免。'},
    ]));
    await page.getByText(/Approved automatically\. All linked homogeneous materials passed \(2\).*reports matched the submitted data \(3\)/).waitFor();
    for(const word of ['automatically','manually'])await page.getByText('Material certification initiated '+word+' by ERP').or(
      page.getByText('Material certification initiated '+word+' in ERP')).waitFor();
    for(const message of ['退出登录未完成。请从供应商入口登录；问题编号：fake-ref1','供应商入口不提供此服务',
      '请从供应商入口激活账号或重置密码','供应商入口配置不一致，请联系管理员','请从对应的登录入口重新登录',
      '此入口仅允许供应商登录','会话已结束，请重新登录。','SVHC-253 用途备注','待核实',
      '同编号报告的用途备注不一致，请在原草稿中修正','用途备注仅适用于当前 REACH SVHC 检测清单中的项目']){
      const translated=await page.evaluate(text=>window.englishText(text),message);
      assert.doesNotMatch(translated,/[\u3400-\u9fff]/);
      if(message.includes('fake-ref1'))assert.ok(translated.includes('fake-ref1'));
    }
    assert.deepEqual(errors,[]);
    console.log('PN display, legacy filters, CSV, priority navigation and numeric task actions passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
