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
  const root=createRoot(document.getElementById('root'));
  let serial=0;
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
    const legacy={...primary,id:56841,item:'PART-B',flow_no:null};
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
      for(const term of [pn.toLowerCase(),String(id)]){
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
      await show('待办任务');
      await cell(pn).waitFor();
      const row=page.getByRole('row').filter({hasText:pn});
      if(employee){
        await row.getByRole('button',{name:'通过',exact:true}).click();
        await page.getByText('流程 '+pn+' 已通过。').waitFor();
      }
      await row.getByRole('button',{name:employee?'查看资料':'签收',exact:true}).click();
      await page.locator('dl').getByText(pn,{exact:true}).waitFor();
      if(!employee){
        await button('签收').click();
        await page.getByText('任务已签收。',{exact:true}).waitFor();
      }
    }
    assert.ok(ids.length&&ids.every(s=>s.split(',').every(value=>[String(id),String(legacy.id)].includes(value))));
    assert.deepEqual(writes,[['/api/action/certification_decision',id],['/api/action/receive',id]]);
    assert.deepEqual(errors,[]);
    console.log('PN display, legacy filters, CSV, priority navigation and numeric task actions passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
