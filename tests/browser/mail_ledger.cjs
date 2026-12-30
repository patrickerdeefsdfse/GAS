// Offline UI checks. Only GETs to the mock ledger are permitted.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import Pages from './Pages';
  import './studio.css';
  const root=createRoot(document.getElementById('root'));
  window.show=(page,role)=>{
    const data={user:{name:'QA-'+role,role},rules:[],tasks:[],materials:[],templates:[],sla:[],company_contacts:[]};
    root.render(<Context.Provider value={{data}}><Pages page={page}/></Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],reads=[];
    page.setDefaultTimeout(6000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.context().setOffline(true);
    const first={id:'m1',supplier:'531001',supplier_name:'甲公司',recipient:'qa@example.invalid',subject:'合并提醒',
      status:'已投递',kind:'任务下发、任务退回',notice_count:2,has_body:true,
      created_at:'2026-12-29T18:59:00+00:00',sent_at:'2026-12-29T19:00:00+00:00'};
    const old={...first,id:'n2',has_body:false,subject:'',kind:'任务下发',notice_count:1};
    let detailAttempts=0;
    await page.route('**/*',route=>{
      const request=route.request(),url=new URL(request.url()),p=url.pathname;
      const send=json=>route.fulfill({json});
      if(request.method()!=='GET'){errors.push(request.method()+' '+p);return route.abort();}
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/admin/workspace')return send({can_manage:true,announcements:[],reminder_policies:[]});
      if(p==='/api/templates/presets')return send({layouts:{}});
      if(p==='/api/audit-register')return send({records:[],total:0,page:1,page_size:20});
      if(p==='/api/catalog/relations')return send({rows:[],total:0});
      if(p==='/api/admin/notice-deliveries')return send({notices:[]});
      if(p.startsWith('/api/admin/mail-ledger'))reads.push(url);
      if(p==='/api/admin/mail-ledger'){
        const page=Number(url.searchParams.get('page'));
        if(url.searchParams.get('q'))return send({page,limit:20,total:0,rows:[]});
        return send({page,limit:20,total:21,rows:page===1?[first]:[old]});
      }
      if(p==='/api/admin/mail-ledger/m1'){
        if(++detailAttempts===1)return route.fulfill({status:503,json:{error:'暂时无法读取原文'}});
        return send({...first,body:'第一行\n<b>第二行</b>',attachments:['资料.xlsx'],
          notices:[{notice_id:1,kind:'任务下发',ref:'PN-1001',body:'对应业务通知'},
                   {notice_id:3,kind:'任务退回',ref:'PN-1002',body:'整改要求'}]});
      }
      if(p==='/api/admin/mail-ledger/n2')return send({...old,body:null,attachments:[],
        notices:[{notice_id:2,kind:'任务下发',ref:'PN-0099',body:null}]});
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const show=(target,role='reviewer')=>page.evaluate(args=>window.show(...args),[target,role]);
    const panel=page.getByRole('region',{name:'业务邮件台账',exact:true});
    const dialog=page.getByRole('dialog',{name:'业务邮件详情'});
    const click=name=>panel.getByRole('button',{name,exact:true}).click();
    await show('系统管理');
    await panel.waitFor();
    assert.equal(reads.length,0);
    await panel.locator('summary').first().click();
    await panel.getByText('qa@example.invalid').waitFor();
    assert.match(await panel.innerText(),/不收录验证码/);
    assert.match(await panel.innerText(),/26-12-30 03:00/);
    assert.equal(reads.length,1);
    await click('查看原文');
    await dialog.getByText('暂时无法读取原文').waitFor();
    await dialog.getByRole('button',{name:'重新读取'}).click();
    await dialog.getByText('资料.xlsx').waitFor();
    assert.equal(await dialog.locator('.mail-body').first().textContent(),'第一行\n<b>第二行</b>');
    assert.equal(await dialog.locator('.mail-body b').count(),0);
    await dialog.getByText(/PN-1002/).click();
    await dialog.getByText('整改要求').waitFor();
    await page.keyboard.press('Escape');
    await click('下一页');
    await panel.getByText('历史通知未留存邮件原文',{exact:true}).waitFor();
    assert.equal(reads.at(-1).searchParams.get('page'),'2');
    await click('查看详情');
    await dialog.getByText(/PN-0099/).waitFor();
    assert.match(await dialog.innerText(),/历史通知未留存邮件原文/);
    assert.equal(await dialog.locator('.mail-body').count(),0);
    await dialog.getByRole('button',{name:'关闭'}).click();
    await panel.getByLabel('搜索邮件').fill('供应商+1');
    await panel.getByRole('combobox',{name:'通知类型'}).selectOption('任务下发');
    await panel.getByRole('combobox',{name:'投递状态'}).selectOption('待核实');
    await panel.getByLabel('开始日期').fill('2026-12-30');
    await panel.getByLabel('结束日期').fill('2026-12-29');
    assert.ok(await panel.getByRole('button',{name:'查询邮件'}).isDisabled());
    await panel.getByLabel('结束日期').fill('2026-12-31');
    await click('查询邮件');
    await panel.getByText('没有符合条件的业务邮件记录。').waitFor();
    assert.deepEqual(Object.fromEntries(reads.at(-1).searchParams),{page:'1',limit:'20',q:'供应商+1',kind:'任务下发',status:'待核实',start:'2026-12-30',end:'2026-12-31'});
    await click('重置');
    await panel.getByText('合并提醒').waitFor();
    assert.equal(reads.at(-1).searchParams.size,2);
    await show('系统管理','reader');
    await panel.waitFor({state:'detached'});
    await show('系统设置');
    await panel.waitFor();
    await page.getByRole('region',{name:'通知投递记录',exact:true}).waitFor();
    await show('系统设置','reader');
    await panel.waitFor({state:'detached'});
    assert.deepEqual(errors,[]);
    console.log('Mail ledger roles, lazy loading, search, pagination, time, snapshot, retry and historical detail passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
