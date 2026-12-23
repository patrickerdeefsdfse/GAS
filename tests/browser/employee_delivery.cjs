// Synthetic responses only. Exercise the employee customer and mineral downloads in a browser.
const assert=require('node:assert/strict');
const {createServer}=require('node:http');
const {readFileSync}=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {DeliveryForm} from './Pages';
  import MineralTask from './MineralTask';
  import './style.css';
  const data={user:{role:'reviewer'},templates:[{active:true,customer:'示例客户',version:'1'}]};
  createRoot(document.getElementById('root')).render(<Context.Provider value={{data}}>
    <DeliveryForm selected={{project:'QA',bom:'BOM-1'}} onBusy={()=>{}}/>
    <MineralTask id="mock" supplier={false} today="2026-01-01"/>
  </Context.Provider>);
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  const server=createServer();
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(6000);
    const errors=[],posts=[],downloads=[];
    const file=(name,i)=>({name,size:4,url:'/api/employee-downloads/sample/'+i+'/'+encodeURIComponent(name)});
    const work=[file('待补清单.xlsx',1),file('报告.pdf',2)],formal=[file('正式资料.xlsx',3)];
    const task={title:'示例调查',id:'mock',state:'OPEN',supplier:'QA',factories:[],due:'2026-02-01'};
    const resources=[{id:'2',filename:'template.xlsx',download_name:'CMRT-6.6-template.xlsx'},
      {id:'3',filename:'template.xlsx',download_name:'EMRT-2.1-template.xlsx'},{id:'4',filename:'填写指南.pdf'}];
    const batch='b'.repeat(32);
    let renewals=0;
    let state='missing',index={items:[]};
    page.on('pageerror',err=>errors.push(err.message));
    page.on('download',download=>downloads.push(download));
    // Native attachment requests may bypass routing. Serve only the synthetic files on loopback.
    const names=new Map([...work,...formal].map(f=>[f.url,f.name]));
    for(const f of resources)names.set('/api/minerals/files/'+f.id+(f.download_name?'?named=1':''),f.download_name||f.filename);
    server.on('request',(req,res)=>{
      const name=names.get(req.url);
      if(!name){errors.push(req.url);res.writeHead(404);return res.end();}
      res.writeHead(200,{'Content-Type':'application/octet-stream',
        'Content-Disposition':"attachment; filename*=UTF-8''"+encodeURIComponent(name)});
      res.end('TEST');
    });
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const origin='http://127.0.0.1:'+server.address().port;
    await page.context().route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(url.origin!==origin)return route.abort();
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/delivery'){
        const args=req.postDataJSON();posts.push(args);
        if(state==='large')return route.fulfill({json:{files:Array.from({length:3001},(_,i)=>file(i+'.pdf',i)),
          lease:{seconds:1800,batch}}});
        if(args.preview)return route.fulfill({json:{ready:true,item_count:1,gaps:[]}});
        if(args.mode==='working')return route.fulfill({json:{files:work,warnings:1}});
        if(state==='missing')return route.fulfill({status:409,json:{ready:false,item_count:1,gaps:[{item:'QA',issue:'报告待补'}]}});
        if(state==='legacy')return route.fulfill({contentType:'application/zip',body:'LEGACY'});
        return route.fulfill({json:{files:formal,warnings:0}});
      }
      if(p==='/api/employee-downloads/'+batch+'/renew'&&req.method()==='POST'){
        renewals++;
        if(renewals===1)return route.fulfill({status:503,json:{error:'暂时不可用'}});
        return route.fulfill({json:{lease:{seconds:1800,batch}}});
      }
      if(p==='/api/minerals/tasks/mock')return route.fulfill({json:task});
      if(p==='/api/minerals/tasks/mock/resources-index')return route.fulfill({json:index});
      if(names.has(p+url.search))return route.continue();
      errors.push(p);return route.abort();
    });
    await page.goto(origin);
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const button=name=>page.getByRole('button',{name,exact:true});
    const wait=text=>page.getByText(text).first().waitFor();
    const dialog=page.getByRole('dialog');
    const close=()=>dialog.getByRole('button',{name:'关闭'}).click();
    await page.getByRole('checkbox',{name:'示例客户'}).check();
    await button('检查完整性').click();await wait('资料齐全，可以正式交付');
    await button('下载正式资料').click();await wait('报告待补');
    assert.equal(await dialog.count(),0);assert.equal(downloads.length,0);
    await button('下载资料工作稿').click();await wait('部分资料待补齐');
    assert.deepEqual(await dialog.getByRole('link').allTextContents(),work.map(f=>f.name));
    await Promise.all([page.waitForEvent('download',d=>d.suggestedFilename()==='报告.pdf'),button('全部下载').click()]);
    await wait('已发起 2 / 2');
    await close();
    state='legacy';
    await button('下载正式资料').click();await wait('未获取到可下载的客户资料');
    assert.equal(await dialog.count(),0);assert.equal(downloads.length,2);
    state='ready';
    await Promise.all([page.waitForEvent('download'),button('下载正式资料').click()]);
    await close();
    const preview={project:'QA',bom:'BOM-1',customers:['示例客户'],mode:'formal',preview:true};
    const base={...preview,preview:false,download:'files'};
    assert.deepEqual(posts,[preview,base,{...base,mode:'working'},base,base]);
    const mineral=button('下载模板、填写指南与合规清单');
    await mineral.click();await wait('本次调查暂无可下载的资料');
    index={items:resources};
    await mineral.click();await dialog.waitFor();
    assert.deepEqual(await dialog.getByRole('link').allTextContents(),resources.map(f=>f.download_name||f.filename));
    assert.doesNotMatch(await dialog.innerText(),/30 分钟/);
    await Promise.all([page.waitForEvent('download'),dialog.getByRole('link',{name:'EMRT-2.1-template.xlsx'}).click()]);
    await Promise.all([page.waitForEvent('download'),dialog.getByRole('link',{name:'填写指南.pdf'}).click()]);
    await close();
    assert.deepEqual(downloads.map(d=>d.suggestedFilename()),['待补清单.xlsx','报告.pdf','正式资料.xlsx','EMRT-2.1-template.xlsx','填写指南.pdf']);
    for(const d of downloads)assert.equal(readFileSync(await d.path(),'utf8'),'TEST');
    // Advance a synthetic clock instead of writing thousands of files to disk.
    state='large';
    await page.evaluate(()=>{
      const timeout=window.setTimeout;
      let now=Date.now();
      Date.now=()=>now;
      window.sent=[];
      HTMLAnchorElement.prototype.click=function(){window.sent.push(this.download);};
      window.setTimeout=(cb,ms,...args)=>{
        if(ms!==750)return timeout(cb,ms,...args);
        now+=ms;
        queueMicrotask(cb);
      };
    });
    await button('下载资料工作稿').click();
    await button('全部下载').click();
    await wait('下载链接续期失败');
    assert.equal(await page.evaluate(()=>window.sent.length),1200);
    await button('继续下载').click();
    await wait('已发起 3001 / 3001');
    assert.equal(renewals,3);
    assert.deepEqual(await page.evaluate(()=>window.sent),Array.from({length:3001},(_,i)=>i+'.pdf'));
    await close();
    assert.deepEqual(errors,[]);
    console.log('Employee delivery preview, 409, working files, formal file and mineral attachments passed.');
  } finally {server.close();await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
