// The overview can refresh independently of a task being viewed. Never retry a missing task in a loop.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const js=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import SupplierPortal from './SupplierPortal';
  import {AdminTaskDetail} from './AdminPortal';
  const root=createRoot(document.getElementById('root'));
  const task={id:49,kind:'环保调查',state:'OPEN',supplier:'S1',survey_title:'Synthetic survey'};
  let serial=0;
  window.show=role=>{
    const key=++serial;
    const render=()=>{
      const data={user:{role,name:'offline',supplier:'S1'},today:'2026-12-17',tasks:[task],materials:[],contacts:[]};
      root.render(<Context.Provider key={key} value={{data,initialTask:49,clearInitialTask:()=>{},refresh:window.refreshFixture}}>
        {role==='supplier'?<SupplierPortal page="待办任务" completedFirstContacts/>:<AdminTaskDetail task={task}/>}
      </Context.Provider>);
    };
    window.refreshes=0;
    window.refreshFixture=async()=>{if(++window.refreshes<=4)render();};
    render();
  };
`},bundle:true,write:false,outfile:'tasks.js',define:{'process.env.NODE_ENV':'"production"'}})
  .outputFiles.find(f=>f.path.endsWith('.js')).text;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(3500);
    const errors=[];
    let count=0,closed=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const p=new URL(route.request().url()).pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<div id="root"></div>'});
      if(p==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
      if(p==='/api/tasks/49'){
        count++;
        if(closed)return route.fulfill({json:{task:{id:49,state:'CLOSED'}}});
        return route.fulfill({status:404,json:{error:'任务不存在'}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:js});
    for(const role of ['reviewer','supplier']){
      count=0;
      await page.evaluate(role=>window.show(role),role);
      await page.getByText('任务不存在',{exact:true}).waitFor();
      for(let i=0;i<3;i++)await page.evaluate(async()=>{
        await window.refreshFixture();await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      });
      assert.equal(count,1,role+' should not refetch a missing task on unrelated overview changes');
      await page.getByRole('button',{name:'重新读取流程'}).click();
      await page.getByText('任务不存在',{exact:true}).waitFor();
      assert.equal(count,2);
    }
    count=0;closed=true;
    await page.evaluate(()=>window.show('supplier'));
    await page.waitForFunction(()=>window.refreshes>0);
    await page.getByText('流程状态已变更，请返回流程列表。',{exact:true}).waitFor();
    assert.equal(count,1);
    assert.deepEqual(errors,[]);
    console.log('Stale task recovery checks passed');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
