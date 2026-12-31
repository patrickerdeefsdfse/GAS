// Offline check of the two reminder controls and the separate deadlines.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import AdminPortal from './AdminPortal';
  import ActionForm from './ActionForm';
  const data={user:{role:'reviewer',name:'QA'},sla:[{kind:'首次认证',days:30},{kind:'变更重认证',days:21}],company_contacts:[]};
  createRoot(document.getElementById('root')).render(
    <Context.Provider value={{data,refresh:async()=>data,open:()=>{}}}>
      <AdminPortal page="系统设置"><ActionForm action="sla"/></AdminPortal>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],changes=[];
    page.setDefaultTimeout(4500);
    page.on('pageerror',e=>errors.push(e.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/admin/workspace')return route.fulfill({json:{can_manage:true,reminder_policies:[
        {kind:'task',enabled:true,lead_days:4,interval_days:5},{kind:'report',enabled:true,lead_days:20,interval_days:7}
      ]}});
      if(p==='/api/admin/reminder_policy'||p==='/api/action/sla'){
        changes.push(req.postDataJSON());return route.fulfill({json:{}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const policy=page.locator('.admin-policy').filter({hasText:'物料认证与普通环保调查提醒'});
    const reports=page.locator('.admin-policy').filter({hasText:'报告到期提醒'});
    assert.match(await policy.innerText(),/截止日当天未提交时提醒一次.*每周一提醒一次，提交后停止/);
    assert.equal(await reports.getByLabel('提前提醒（天）').inputValue(),'20');
    assert.equal(await reports.getByLabel('重复提醒间隔（天）').inputValue(),'7');
    await policy.getByLabel('普通环保调查提前提醒（天）').fill('2');
    await policy.getByLabel('启用物料认证与普通环保调查提醒').uncheck();
    await policy.getByText('保存规则').click();
    await policy.getByText('提醒规则已保存。').waitFor();
    assert.deepEqual(changes,[{kind:'task',lead_days:2,interval_days:5,enabled:false}]);
    const form=page.locator('form').filter({hasText:'首次认证和变更重认证默认均为 30 天'});
    const field=form.getByRole('spinbutton');
    assert.equal(await field.inputValue(),'30');
    await form.getByRole('combobox').selectOption('变更重认证');
    assert.equal(await field.inputValue(),'21');
    await field.fill('366');
    assert.equal(await field.evaluate(el=>el.validity.rangeOverflow),true);
    await field.fill('60');
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/action/sla')),form.getByRole('button').click()]);
    assert.deepEqual(changes[1],{kind:'变更重认证',days:'60'});
    assert.deepEqual(errors,[]);
    console.log('Certification, survey and report reminder settings passed');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
