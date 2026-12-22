// Offline end-to-end UI, with intercepted API requests (no real submissions).
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import {Navigation,MobileMenu,employeeSections,supplierSections} from './WorkspaceNavigation';
  import {navigationPages} from './domain';
  import {SuggestionInbox} from './SupplierSuggestions';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  function Fixture(){
    const params=new URLSearchParams(location.search),role=params.get('role'),supplier=role==='supplier';
    const [current,navigate]=React.useState('工作台');
    const nav={current,navigate,supplier,firstContacts:params.has('locked'),sections:supplier?supplierSections:employeeSections,
      allowed:supplier?['工作台',...supplierSections.flatMap(([,items])=>items)]:navigationPages(role)};
    const data={user:{role,name:'QA',supplier:supplier?'QA-01':''},tasks:[],materials:[]};
    return <SupplierLanguage.Provider value={params.get('lang')||'zh'}><Context.Provider value={{data}}>
      <div id="shell"><aside><Navigation {...nav}/></aside><main>
        <header className="workspace-header"><div className="workspace-header-main"><MobileMenu {...nav}/></div></header>
        {current==='供应商建议'&&<SuggestionInbox/>}
      </main></div>
    </Context.Provider></SupplierLanguage.Provider>;
  }
  createRoot(document.getElementById('root')).render(<Fixture/>);
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],posts=[],queries=[],reads=[];
    const supplier='QA-01',supplier_name='测试供应商',created_at='2026-12-18T01:30:00+00:00';
    const messages=['请增加环保示例\n<b>保留原文</b>','Improve instructions'];
    const rows=[],uploads=[];
    const png={name:'screen.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')};
    const doc={name:'note.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.7 test fixture')};
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      const send=json=>route.fulfill({json});
      if(p==='/api/catalog/supplier-names')return send({names:{[supplier]:supplier_name}});
      if(p==='/api/supplier/suggestions'&&req.method()==='POST'){
        if(req.headers()['content-type']?.startsWith('multipart/form-data')){
          uploads.push({url,raw:req.postDataBuffer()});
          rows.push({id:3,supplier,supplier_name,created_at,read_at:null,body:'截图与说明',category:'platform',
            attachments:[png,doc].map((file,i)=>({position:i+1,filename:file.name,mime:file.mimeType,size:file.buffer.length}))});
          return send({id:3});
        }
        const payload=req.postDataJSON();
        posts.push(payload);
        if(posts.length===1)return route.fulfill({status:503,json:{error:'稍后重试'}});
        if(posts.length===3)return route.fulfill({status:400,json:{error:'请填写有效的建议内容，最多 1000 字',request_id:'QA-400-id'}});
        if(posts.length===4)return route.fulfill({status:429,json:{error:'建议提交频繁',request_id:'QA-429-id'}});
        rows.push({id:rows.length+1,supplier,supplier_name,created_at,read_at:null,body:payload.body,category:payload.category});
        return send({id:rows.length});
      }
      if(p==='/api/admin/suggestions'&&req.method()==='GET'){
        const params=Object.fromEntries(url.searchParams);
        queries.push(params);
        const {q,category,state}=params;
        const matches=rows.filter(r=>(!category||category===r.category)&&[supplier,supplier_name,r.body].some(s=>s.includes(q)));
        const read=matches.filter(r=>r.read_at).length;
        const items=matches.filter(r=>!state||(r.read_at?'read':'unread')===state);
        return send({items,page:1,page_size:20,total:items.length,counts:{all:matches.length,read,unread:matches.length-read}});
      }
      if(p==='/api/admin/suggestions/1/read'&&req.method()==='POST'){
        reads.push(p);
        rows[0].read_at=created_at;
        return send({ok:true});
      }
      if(p==='/api/admin/suggestions/3/attachments/1'&&url.searchParams.get('preview')==='1')
        return route.fulfill({contentType:'image/png',body:png.buffer});
      errors.push(p);
      return route.abort();
    });
    async function load(params,width=1280,origin='http://127.0.0.1'){
      await page.setViewportSize({width,height:760});
      await page.goto(origin+'/?role='+params);
      await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
      await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
      await page.locator('aside nav').waitFor({state:'attached'});
    }
    const button=(scope,name)=>scope.getByRole('button',{name,exact:true});
    const dialog=page.locator('dialog.suggestion-box');
    await load('supplier&locked');
    assert.equal(await page.locator('.suggestion-nav').count(),0);
    for(const en of [false,true]){
      await load(en?'supplier&lang=en':'supplier',en?320:1280);
      if(en)await page.locator('.menu-opener').click();
      const trigger=button(page.locator(en?'.mobile-menu-drawer':'aside'),en?'Feedback':'建议和意见');
      await trigger.click();
      await dialog.waitFor();
      if(en)assert.equal(await page.locator('.mobile-menu-drawer[open]').count(),0);
      assert.ok(await dialog.evaluate(el=>el.getBoundingClientRect().left>=0&&el.getBoundingClientRect().right<=innerWidth&&
        [el,el.querySelector('.suggestion-content')].every(node=>node.scrollWidth<=node.clientWidth+1)));
      const text=dialog.getByLabel(en?'Your feedback':'建议内容'),submit=button(dialog,en?'Send feedback':'提交建议');
      assert.equal(await dialog.getByRole('radio').count(),3);
      assert.ok(await dialog.getByRole('radio',{name:en?'Platform':'系统使用'}).isChecked());
      await dialog.getByRole('radio',{name:en?'Other':'环保管理'}).check();
      await text.fill('   ');
      assert.ok(await submit.isDisabled());
      await text.fill('🙂'.repeat(1000));
      assert.ok(await submit.isEnabled());
      await text.fill('🙂'.repeat(1001));
      assert.ok(await submit.isDisabled());
      const message=messages[Number(en)];
      await text.fill(' '+message+' ');
      await submit.click();
      if(!en){
        await dialog.getByRole('alert').filter({hasText:'稍后重试'}).waitFor();
        assert.equal((await text.inputValue()).trim(),message);
        await submit.click();
      }else{
        for(const error of [/valid feedback.*QA-400-id/,/5 messages per hour and 20 in 24 hours.*QA-429-id/]){
          await dialog.getByRole('alert').filter({hasText:error}).waitFor();
          assert.equal((await text.inputValue()).trim(),message);
          await submit.click();
        }
      }
      await dialog.getByRole('status').waitFor();
      assert.equal(posts.at(-1).body,message);
      assert.equal(posts.at(-1).category,en?'other':'environment');
      await button(dialog,en?'Done':'完成').click();
      await dialog.waitFor({state:'detached'});
      assert.ok(await (en?page.locator('.menu-opener'):trigger).evaluate(el=>el===document.activeElement));
    }
    assert.equal(posts.length,5);
    assert.match(posts[0].client_id,/^[0-9a-f]{32}$/);
    assert.deepEqual(posts[0],posts[1]);
    assert.notEqual(posts[1].client_id,posts[2].client_id);
    assert.deepEqual(posts[2],posts[4]);
    await load('reader');
    assert.equal(await button(page,'供应商建议').count(),0);
    await load('reviewer');
    await button(page,'供应商建议').click();
    const inbox=page.locator('.suggestion-inbox');
    const state=name=>button(inbox.locator('.suggestion-filter'),name);
    await state('全部 2').waitFor();
    await inbox.getByRole('searchbox').fill(' 环保示例 ');
    await button(inbox,'查询').click();
    await state('全部 1').waitFor();
    assert.equal(queries.at(-1).q,'环保示例');
    await inbox.getByRole('combobox',{name:'建议类别'}).selectOption('environment');
    await state('未读 1').click();
    await inbox.locator('.suggestion-new').waitFor();
    assert.deepEqual(queries.at(-1),{q:'环保示例',category:'environment',state:'unread',page:'1'});
    await button(inbox,'查看详情').click();
    await dialog.getByText(supplier_name+' · '+supplier).waitFor();
    assert.equal(await dialog.locator('.suggestion-body').textContent(),messages[0]);
    assert.equal(reads.length,0);
    await button(dialog,'标为已读').click();
    await inbox.getByText('暂无符合条件的建议').waitFor();
    assert.equal(reads.length,1);
    await state('已读 1').click();
    await button(inbox,'查看详情').click();
    await dialog.getByText(/已读于/).waitFor();
    assert.equal(await button(dialog,'标为已读').count(),0);
    await button(dialog,'关闭').click();
    await button(inbox,'重置').click();
    await state('全部 2').waitFor();
    assert.equal(await inbox.locator('.suggestion-new').count(),1);

    await load('supplier');
    await button(page,'建议和意见').click();
    await dialog.getByLabel('建议内容').fill('截图与说明');
    const picker=dialog.locator('input[type=file]');
    await picker.setInputFiles({...png,name:'bad.gif'});
    await dialog.getByRole('alert').waitFor();
    await picker.setInputFiles(Array(6).fill(png));
    await dialog.getByText(/附件不能为空/).waitFor();
    await picker.setInputFiles([png,doc]);
    await button(dialog,'移除 note.pdf').click();
    await button(dialog,'移除 screen.png').click();
    await dialog.getByLabel('建议内容').evaluate((node,bytes)=>{
      const data=new DataTransfer();
      data.items.add(new File([new Uint8Array(bytes)],'screen.png',{type:'image/png'}));
      node.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,clipboardData:data}));
    },Array.from(png.buffer));
    await button(dialog,'移除 screen.png').waitFor();
    await picker.setInputFiles(doc);
    await button(dialog,'提交建议').click();
    await dialog.getByRole('status').waitFor();
    assert.equal(uploads.length,1);
    const {url,raw}=uploads[0];
    assert.deepEqual(url.searchParams.getAll('filename'),[png.name,doc.name]);
    assert.deepEqual(url.searchParams.getAll('size'),[png,doc].map(file=>String(file.buffer.length)));
    assert.ok(raw.includes(png.buffer)&&raw.includes(doc.buffer)&&raw.includes('截图与说明'));
    assert.equal(raw.toString().match(/name="file"/g).length,2);
    await load('reviewer');
    await button(page,'供应商建议').click();
    await inbox.getByRole('row').filter({hasText:'截图与说明'}).getByText('查看详情').click();
    const preview=dialog.locator('img');
    await preview.waitFor();
    assert.equal(await preview.getAttribute('src'),'/api/admin/suggestions/3/attachments/1?preview=1');
    assert.deepEqual(await dialog.locator('a[download]').evaluateAll(links=>links.map(a=>a.pathname)),
      ['/api/admin/suggestions/3/attachments/1','/api/admin/suggestions/3/attachments/2']);

    // No employee navigation should suggest switching to a different upload port.
    // Fulfil all navigations locally and keep the browser offline even if a route is missed.
    await page.context().setOffline(true);
    const internal='https://gpm.megmeet.com',external=internal+':7443';
    for(const [role,origin] of [['supplier',external],['reviewer',internal],['reviewer','https://example.test:7443']]){
      await load(role,1280,origin);
      assert.equal(await page.locator('nav a.internal-upload-link').count(),0,role+' '+origin);
    }
    async function checkNoShortcut(){
      assert.equal(await page.locator('nav a.internal-upload-link').count(),0);
      assert.equal(await page.getByRole('link',{name:/内网文件上传/}).count(),0);
    }
    await load('reviewer&page=old&code=fixture&state=example#test',1280,external);
    await checkNoShortcut();
    await button(page,'冲突矿产调查').click();
    await checkNoShortcut();
    await page.setViewportSize({width:360,height:760});
    await page.locator('.menu-opener').click();
    await checkNoShortcut();
    assert.deepEqual(errors,[]);
    console.log('Supplier feedback, staff inbox and navigation without upload shortcut passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
