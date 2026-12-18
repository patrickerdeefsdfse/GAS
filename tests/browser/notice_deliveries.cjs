// No delivery-log requests on the dashboard. Settings load them with retry and stale-response protection.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import Pages from './Pages';
  const root=createRoot(document.getElementById('root'));
  window.show=(page,role)=>{
    const data={user:{name:'QA-'+role,role},rules:[],tasks:[],materials:[],templates:[],sla:[],company_contacts:[]};
    root.render(<Context.Provider value={{data,open:(kind,opts)=>window.modal={kind,...opts}}}>
      <Pages page={page}/>
    </Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[];
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.context().setOffline(true);
    let reads=0;
    await page.route('**/*',route=>{
      const request=route.request(),p=new URL(request.url()).pathname;
      const send=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/admin/workspace')return send({announcements:[],reminder_policies:[]});
      if(p==='/api/templates/presets')return send({layouts:{}});
      if(p==='/api/audit-register')return send({records:[],total:0,page:1,page_size:20});
      if(p==='/api/catalog/relations')return send({rows:[],total:0});
      if(p==='/api/catalog/supplier-names')return send({names:{'QA-S':'测试供应商'}});
      if(p==='/api/admin/notice-deliveries'&&request.method()==='GET'){
        reads++;
        if(reads===2)return route.fulfill({status:503,json:{error:'投递记录读取失败'}});
        return send({notices:[
          {kind:'任务下发',ref:'1',supplier:'QA-S',status:'缺联系人'},
          {kind:'任务退回',ref:'2',supplier:'QA-S',recipient:'qa@example.invalid',attempts:reads,
            status:reads===1?'待重试':'已投递',last_error:reads===1?'收件地址无效':''}
        ]});
      }
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const show=(target,role='reviewer')=>page.evaluate(args=>window.show(...args),[target,role]);
    const panel=page.getByRole('region',{name:'通知投递记录',exact:true});
    const button=name=>panel.getByRole('button',{name,exact:true});
    await show('工作台');
    await page.getByText('常用入口').waitFor();
    assert.equal(reads,0);
    await show('系统设置');
    await panel.getByText('待重试',{exact:true}).waitFor();
    await button('补录联系人').click();
    assert.equal(await page.evaluate(()=>window.modal.supplier),'QA-S');
    await button('查看详情').click();
    assert.equal(await page.evaluate(()=>window.modal.result['异常信息']),'收件地址无效');
    await button('刷新投递记录').click();
    await panel.getByRole('alert').filter({hasText:'投递记录读取失败'}).waitFor();
    assert.ok(await panel.getByText('待重试',{exact:true}).isVisible());
    await button('重试读取投递记录').click();
    await panel.getByText('已投递',{exact:true}).waitFor();
    assert.equal(await panel.getByRole('alert').count(),0);
    await show('系统设置','reader');
    await button('查看详情').waitFor();
    assert.equal(await button('补录联系人').count(),0);
    assert.equal(await button('邮件通道连接自检').count(),0);
    assert.equal(reads,4);
    assert.deepEqual(errors,[]);
    console.log('On-demand delivery log, contact actions, error recovery and read-only controls passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
