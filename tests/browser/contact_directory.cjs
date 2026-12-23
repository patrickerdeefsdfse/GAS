// Offline employee directory, including the master-data shortcut and exact add target.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import AdminPortal from './AdminPortal';
  import './style.css';
  import './admin-portal.css';
  const root=createRoot(document.getElementById('root'));
  window.renderDirectory=role=>root.render(
    <Context.Provider value={{data:{user:{role}},open:(action,body)=>window.opened=body}}>
      <AdminPortal key={role} page="供应商管理"/>
    </Context.Provider>);
  window.renderDirectory('reviewer');
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1366,height:768}});
    page.setDefaultTimeout(5000);
    const errors=[],requests=[];
    const a={code:'051001',name:'甲电子'},b={code:'051002',name:'乙电子'},c={code:'051003',name:'丙机械'};
    page.on('pageerror',err=>errors.push(err.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const url=new URL(route.request().url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
      const send=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/admin/workspace')return send({can_manage:false});
      if(p==='/api/catalog/suppliers')return send({rows:[a],total:1});
      if(p==='/api/catalog/directory-contacts'){
        requests.push(q);
        const choices=[a,b,c].filter(s=>q.target_q&&(s.code.includes(q.target_q)||s.name.includes(q.target_q)));
        const rows=[a,b].filter(s=>(!q.target_q||choices.includes(s))&&(!q.supplier||s.code===q.supplier))
          .map(s=>({id:s.code,supplier:s.code,supplier_name:s.name,name:s.name+'联络员',job:'工程师',origin:'普通联系人'}))
          .filter(r=>r.name.includes(q.q));
        const all=!q.q&&!q.target_q&&!q.supplier;
        return send({rows:all&&q.page==='2'?[{...rows[0],name:'第二页联系人'}]:rows,total:all?21:rows.length,supplier_choices:choices});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const field=name=>page.getByRole('searchbox',{name,exact:true});
    const btn=name=>page.getByRole('button',{name,exact:true});
    const wait=text=>page.getByText(text,{exact:true}).first().waitFor();
    const firm=field('厂商代码或名称'),contact=field('搜索联系人'),add=btn('新增联系人');
    await btn('下一页').click();await wait('第二页联系人');
    await contact.fill('乙');await wait('乙电子联络员');
    await firm.fill('电子');
    const picker=page.getByRole('combobox',{name:'选择厂商'});
    await picker.waitFor();
    assert.equal(requests.at(-1).q,'乙');
    assert.equal(requests.at(-1).page,'1');
    assert.equal(await add.isDisabled(),true);
    await picker.selectOption(b.code);
    await wait('乙电子联络员');
    assert.equal(requests.at(-1).supplier,b.code);
    await add.click();assert.equal(await page.evaluate(()=>window.opened.supplier),b.code);
    await btn('查看联系人').click();await wait('甲电子联络员');
    assert.equal(await firm.inputValue(),a.code);
    assert.equal(await contact.inputValue(),'');
    assert.equal(requests.at(-1).supplier,a.code);
    await firm.fill('051003');await wait('051003 · 丙机械');
    await add.click();assert.equal(await page.evaluate(()=>window.opened.supplier),c.code);
    await firm.fill('无匹配');await wait('没有符合筛选条件的联系人。');
    assert.equal(await add.isDisabled(),true);
    await btn('清除筛选').click();await wait('乙电子联络员');
    assert.equal(requests.at(-1).page,'1');
    assert.equal(requests.at(-1).target_q,undefined);
    await page.evaluate(()=>window.renderDirectory('reader'));
    await wait('乙电子联络员');
    assert.equal(await add.count(),0);
    assert.ok(requests.every(q=>q.directory==='management'));
    assert.deepEqual(errors,[]);
    console.log('Contact directory search, exact selection, reset and permissions passed');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
