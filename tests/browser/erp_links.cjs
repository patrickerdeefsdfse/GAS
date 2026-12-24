// Offline ERP navigation: item links are fetched on demand, and scoped to the selected data set.
const assert=require('node:assert/strict');
const path=require('node:path');
const {readFile}=require('node:fs/promises');
const {createServer}=require('node:http');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import ErpConsole from './ErpConsole';
  import {ProductLookup} from './AdminPortal';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  const data={user:{name:'QA',role:'reviewer'},tasks:[],materials:[]};
  const root=createRoot(document.getElementById('root'));
  window.renderPage=(product=false)=>root.render(
    <Context.Provider value={{data,refresh:async()=>{},navigate:(page,opts)=>window.taskOpened=opts.task,open:(key,opts)=>window.itemOpened=opts.item}}>
      {product?<ProductLookup selectBom={key=>window.pickedBom=key}/>:<ErpConsole/>}
    </Context.Provider>);
  window.renderPage();
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  const server=createServer();
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900}});
    page.setDefaultTimeout(5000);
    const errors=[],lists=[],relations=[],boms=[],members=[],exports=[],downloads=[];
    const code='R009+15',supplier='005001',supplier_name='示例电子有限公司',brand='TestBrand',mpn='MPN-718';
    const project='示例工程 A & B',bom='BOM-42/1',component='COMPONENT-001';
    const attachments=[
      {name:'环保明细 + 1.xlsx',type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',body:Buffer.from('PK\x03\x04QA spreadsheet')},
      {name:'测试报告 A.pdf',type:'application/pdf',body:Buffer.from('%PDF-1.4\nQA report\n%%EOF')}
    ];
    const manifest=attachments.map(({name,body},i)=>({name,size:body.length,
      url:'/api/employee-downloads/'+'a'.repeat(32)+'/'+i+'/'+encodeURIComponent(name)}));
    // Chromium can fetch <a download> attachments outside Playwright's page routes.
    server.on('request',(req,res)=>{
      const file=attachments[manifest.findIndex(f=>f.url===req.url)];
      if(!file)return res.writeHead(404).end();
      res.writeHead(200,{'Content-Type':file.type,'Content-Disposition':"attachment; filename*=UTF-8''"+encodeURIComponent(file.name)});
      res.end(file.body);
    });
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const origin='http://127.0.0.1:'+server.address().port;
    const saved=[];
    page.on('download',download=>saved.push(download));
    async function verifyDownload(download,index){
      assert.equal(download.suggestedFilename(),attachments[index].name);
      assert.equal(new URL(download.url()).pathname,manifest[index].url);
      assert.deepEqual(await readFile(await download.path()),attachments[index].body);
    }
    const item={code,description:'贴片电阻',english_name:'Chip resistor',environment:'RoHS2.0',erp_status:'ENABLED',
      maker_count:1,makers:[{manufacturer_code:'M-01',manufacturer_name:'示例原厂',model_name:'CAT-06',active:true}],
      brand:'示例原厂',model_name:'CAT-06',relation_count:2,bom_count:1};
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname,params=Object.fromEntries(url.searchParams);
      if(url.origin!==origin)return route.abort();
      const send=json=>route.fulfill({json});
      const result=rows=>send({rows,total:rows.length,page:1,limit:20});
      if(p==='/api/catalog/supplier-names'&&req.method()==='POST')return send({names:{[supplier]:supplier_name}});
      if(req.method()!=='GET'){errors.push(req.method()+' '+p);return route.abort();}
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/erp-console')return send({batches:[]});
      if(p==='/api/erp-console/legacy'){
        const messages=['AUTO','OLD','UNKNOWN','DIRECT','HOLD','SUPPLY'].map((message_id,i)=>({message_id,kind:'syncflow',api_name:'SyncFlow',
          digest:String(i).repeat(64),total_status:0,pending:i?1:3,row_count:i?1:5,applied:i?0:2}));
        Object.assign(messages[3],{total_status:1,pending:0,applied:1});
        Object.assign(messages[4],{total_status:1,pending:0,applied:1});
        Object.assign(messages[5],{kind:'syncpartsupplierrel',api_name:'SyncPartSupplierRel'});
        if(!params.kind)return send({summary:[],messages,total:messages.length,limit:50});
        if(params.preview)return send({preview:{rows:[{row:1,flow_type:'1'}],total:1}});
        const message=messages.find(m=>m.message_id===params.message_id);
        if(message.message_id==='HOLD')return send({message:{...message,auto_retry_eligible:true,rows:[
          {row:1,status:'APPLIED',task_id:603,auto_retry:'applied',account_hold:true,delivery_hint:'待开通或激活账号 · 暂未计时'},
        ]}});
        if(message.message_id==='DIRECT')return send({message:{...message,auto_retry_eligible:true,rows:[
          {row:1,status:'APPLIED',task_id:602,delivery_hint:'未开通供应商账号 · 邮件推送已关闭'},
        ]}});
        if(message.message_id==='AUTO')return send({message:{...message,auto_retry_eligible:true,rows:[
          {row:1,status:'PENDING',auto_retry:'waiting',auto_retry_reason:'请先同步分销商主档'},
          {row:2,status:'PENDING',auto_retry:'ready'},
          {row:3,status:'PENDING',auto_retry:'manual'},
          {row:4,status:'APPLIED',auto_retry:'applied',task_id:601,delivery_hint:'邮件推送已关闭'},
          {row:5,status:'SKIPPED',auto_retry:'skipped'},
        ]}});
        return send({message:{...message,auto_retry_eligible:message.message_id==='OLD'?false:undefined,
          rows:[{row:1,status:'PENDING',reason:'历史回执'}]}});
      }
      if(p==='/api/item'&&params.export==='dossier'){
        downloads.push(params);
        return send({files:params.bom||params.supplier?manifest:manifest.slice(0,1),warnings:1});
      }
      if(manifest.some(file=>file.url===p))return route.continue();
      if(p==='/api/erp-console/pending-review')return send({
        ...params,as_of:'2026-12-21T00:00:00Z',batch_count:2,pending_count:12,snapshot:'frozen',
        current:[{kind:'SyncFlow',counts:{supply:12}}],recorded:{item:12},
        categories:[{key:'supply',label:'缺精确供货关系',help:'请核对型号'}],
        gaps:{total:1,rows:12,counts:{supply:1},top:[{status:'缺精确供货关系',identifier:'TEST-001',
          count:12,raw_supplier:'0007123',maker:'MF',model_id:'007',model:'X',part_id:'P1',maker_id:'M1'}]}
      });
      if(p==='/api/erp-console/pending-review.csv'){
        exports.push(params);
        return route.fulfill({contentType:'text/csv',body:'fixture'});
      }
      if(p==='/api/catalog/items'){
        lists.push(params);
        if(params.scope==='demo')return result([{code:'QA-SAMPLE',description:'演示件',relation_count:0,bom_count:0}]);
        if(params.q==='MULTI'){
          const makers=Array.from({length:12},(_,i)=>({manufacturer_code:i<10?'X':'Y',
            manufacturer_name:i<10?'甲厂':'乙厂',brand:'同品牌',model_name:'PART-'+String(i).padStart(2,'0'),active:true}));
          return result([{...item,code:'MULTI',makers,maker_count:makers.length}]);
        }
        const match=params.lookup==='relation'?supplier_name:params.lookup==='bom'?bom:code;
        return result(!params.q||match.includes(params.q)?[item]:[]);
      }
      if(p==='/api/catalog/relations'){
        relations.push(params);
        if(params.columns)return route.fulfill({status:503,json:{error:'供货筛选失败'}});
        return result([mpn,'MPN-719'].map((model,index)=>({item:code,supplier,supplier_name,brand,mpn:model,active:1,exempt:'',
          ...(index?{task_status:'OPEN',account_hold:1,task_id:603}:{task_status:'REVIEW',flow_no:'PN-202612220001',task_id:517})})));
      }
      if(p==='/api/catalog/boms'){
        boms.push(params);
        if(params.columns)return route.fulfill({status:503,json:{error:'BOM 筛选失败'}});
        return result([{project,bom,is_parent:0}]);
      }
      if(p==='/api/bom/sources'){
        members.push(params);
        return send({items:[{item:component,description:'子件',supplier,options:[{supplier}]}]});
      }
      errors.push(p);
      return route.abort();
    });
    await page.goto(origin);
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const tabs=page.getByRole('group',{name:'ERP 联调数据类别'});
    const scope=page.getByRole('combobox',{name:'数据范围'});
    const heading='物料与供货、BOM';
    const cell=text=>page.locator('tbody').getByText(text,{exact:true}).first();
    await scope.selectOption('formal');
    for(const name of ['物料','供货关系','BOM'])assert.equal(await tabs.getByRole('button',{name,exact:true}).count(),0);
    await tabs.getByRole('button',{name:heading,exact:true}).click();
    await cell(code).waitFor();
    const first=lists[0];
    assert.deepEqual([first.scope,first.links,first.q,first.page,first.limit],['formal','1','','1','20']);
    const row=page.getByRole('row').filter({hasText:code});
    assert.equal(first.profile,'1');
    for(const value of [item.description,item.english_name,item.environment,item.erp_status,item.brand,item.model_name,'2','1'])
      await row.getByText(value,{exact:true}).waitFor();
    const exportAll=page.getByRole('button',{name:'导出明细及报告'});
    const exportOne=page.getByRole('button',{name:'导出该供应商资料'}).first();
    const dialog=page.locator('dialog.employee-downloads');
    const closeDialog=()=>dialog.getByRole('button',{name:'关闭'}).click();
    const exportSingle=async()=>{
      const [download]=await Promise.all([page.waitForEvent('download'),exportAll.click()]);
      await verifyDownload(download,0);
      await dialog.getByText(/资料提示/).waitFor();
      await closeDialog();
    };
    await exportSingle();
    assert.deepEqual(downloads[0],{item:code,scope:'formal',export:'dossier',download:'files'});
    assert.deepEqual([relations,boms,members],[[],[],[]]);
    const toggle=page.getByRole('button',{name:code});
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    await toggle.click();
    for(const value of [supplier,supplier_name,brand,mpn,'MPN-719',project,bom])await cell(value).waitFor();
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');
    assert.equal(await toggle.evaluate(el=>el.closest('tr').nextElementSibling.querySelectorAll('table').length),3);
    assert.equal(relations[0].profile,'1');
    assert.equal(boms[0].profile,'1');
    await cell('待审核').waitFor();
    await cell('暂存（待开通或激活账号）').waitFor();
    await page.getByRole('button',{name:'PN-202612220001 · 详情'}).click();
    assert.equal(await page.evaluate(()=>window.taskOpened),517);
    await exportOne.click();
    await dialog.waitFor();
    assert.equal(await page.locator('table dialog.employee-downloads').count(),0);
    assert.equal(saved.length,1);
    const [one]=await Promise.all([page.waitForEvent('download'),dialog.getByRole('link',{name:attachments[1].name}).click()]);
    await verifyDownload(one,1);
    await closeDialog();
    assert.deepEqual(downloads[1],{item:code,scope:'formal',export:'dossier',download:'files',supplier});
    await page.locator('.erp-makers summary').click();
    await cell('M-01').waitFor();
    assert.deepEqual(relations.map(r=>[r.item,r.scope]),[[code,'formal']]);
    assert.deepEqual(boms.map(b=>[b.linked_item,b.scope]),[[code,'formal']]);
    assert.deepEqual(members,[]);
    for(const [index,error,found] of [[0,'供货筛选失败',mpn],[1,'BOM 筛选失败',bom]]){
      const detail=page.locator('.erp-item-detail');
      await detail.locator('table').nth(index?2:0).locator('.filter-trigger').first().click();
      const field=page.locator('.column-search-popup input');
      await field.fill('TEST');await field.press('Enter');
      await detail.getByRole('alert').filter({hasText:error}).waitFor();
      await detail.getByRole('button',{name:'清空列筛选'}).click();
      await cell(found).waitFor();
    }
    await page.getByRole('button',{name:bom,exact:true}).click();
    await cell(component).waitFor();
    assert.deepEqual(members.map(m=>[m.project,m.bom]),[[project,bom]]);
    await scope.selectOption('demo');
    await cell('QA-SAMPLE').waitFor();
    for(const value of [code,supplier_name,bom,component])assert.equal(await page.getByText(value,{exact:true}).count(),0);
    assert.equal(lists.at(-1).scope,'demo');
    await scope.selectOption('formal');
    await cell(code).waitFor();

    const lookup=page.getByRole('combobox',{name:'查找方式'});
    const search=page.getByRole('searchbox');
    for(const [mode,q] of [['relation',supplier_name],['bom',bom]]){
      await lookup.selectOption(mode);
      const received=page.waitForResponse(response=>{
        const url=new URL(response.url());
        return url.pathname==='/api/catalog/items'&&url.searchParams.get('q')===q;
      });
      await search.fill(q);
      await received;
      await cell(code).waitFor();
      const last=lists.at(-1);
      assert.deepEqual([last.lookup,last.scope,last.links,last.q,last.page],[mode,'formal','1',q,'1']);
    }
    // Each expanded list is read once, filtered once, then restored once.
    assert.deepEqual([relations.length,boms.length,members.length],[3,3,1]);
    await page.getByText('待匹配复核',{exact:true}).click();
    await page.getByRole('button',{name:'核对当前主档'}).click();
    await page.getByText('需补齐或核实 1 项，涉及 12 行').waitFor();
    await page.getByText(/历史积压和人工申请（TYPE=0）不自动补发/).waitFor();
    await page.getByText('按影响行数查看缺口',{exact:false}).click();
    await cell('0007123').waitFor();
    for(const kind of ['去重缺口','逐行核对']){
      const downloaded=page.waitForEvent('download');
      await page.getByRole('button',{name:'下载'+kind+'清单（CSV）'}).click();
      assert.match((await downloaded).suggestedFilename(),/\.csv$/);
    }
    assert.deepEqual(exports.map(x=>[x.view,x.snapshot]),[['gaps','frozen'],['details','frozen']]);
    await tabs.getByRole('button',{name:'旧接口收件箱'}).click();
    const openReceipt=mid=>page.getByRole('row').filter({has:page.getByText(mid,{exact:true})}).getByRole('button',{name:'查看逐行回执'}).click();
    await openReceipt('AUTO');
    await page.getByText(/每 5 分钟复核本批待处理的自动申请/).waitFor();
    for(const text of ['待补资料','请先同步分销商主档','资料已齐，待自动复核','仅人工核对','已自动补发','已复用或跳过'])
      await cell(text).waitFor();
    await cell('邮件推送已关闭').waitFor();
    await page.getByRole('button',{name:'查看流程',exact:true}).click();
    assert.equal(await page.evaluate(()=>window.taskOpened),601);
    await openReceipt('DIRECT');
    await cell('未开通供应商账号 · 邮件推送已关闭').waitFor();
    await page.getByText(/流程已创建不代表邮件已送达或供应商已读/).waitFor();
    assert.equal(await page.locator('th[data-field=retry_status]').count(),0);
    await page.getByRole('button',{name:'查看流程',exact:true}).click();
    assert.equal(await page.evaluate(()=>window.taskOpened),602);
    await openReceipt('HOLD');
    await cell('暂存（待开通或激活账号）').waitFor();
    await cell('待开通或激活账号 · 暂未计时').waitFor();
    await cell('已自动建单，暂存').waitFor();
    await page.getByText(/取得办理权限后才开始计时/).waitFor();
    await page.getByRole('button',{name:'查看流程',exact:true}).click();
    assert.equal(await page.evaluate(()=>window.taskOpened),603);
    await openReceipt('SUPPLY');
    await page.getByText(/系统每 5 分钟复核最新批次中待处理的供货关系/).waitFor();
    await openReceipt('OLD');
    await page.getByText(/本批不参与定时复核/).waitFor();
    await cell('历史回执').waitFor();
    assert.equal(await page.getByRole('button',{name:'查看流程',exact:true}).count(),0);
    await openReceipt('UNKNOWN');
    await page.getByText(/本批暂无自动复核信息/).waitFor();
    assert.equal(await page.locator('th[data-field=retry_status]').count(),0);
    assert.equal(await page.locator('th[data-field=delivery_hint]').count(),0);
    await page.evaluate(()=>window.renderPage(true));
    await page.getByRole('searchbox',{name:'料号、品名、BOM 编号或项目'}).fill(code);
    await cell(item.english_name).waitFor();
    await exportSingle();
    assert.deepEqual(downloads[2],{item:code,scope:'all',export:'dossier',download:'files'});
    await toggle.click();
    await page.getByRole('button',{name:'查看环保资料'}).click();
    assert.equal(await page.evaluate(()=>window.itemOpened),code);
    await page.locator('.erp-item-detail').getByRole('button',{name:'选择并查看'}).click();
    assert.equal(await page.evaluate(()=>window.pickedBom),JSON.stringify([project,bom]));
    for(const selector of ['.erp-item-detail','.admin-product-results']){
      const downloadBom=page.locator(selector).getByRole('button',{name:'导出该 BOM 明细及报告'});
      await downloadBom.click();
      const initial=saved.length;
      const [first]=await Promise.all([page.waitForEvent('download'),dialog.getByRole('button',{name:'全部下载'}).click()]);
      if(selector==='.erp-item-detail'){
        await dialog.getByRole('button',{name:'停止后续下载'}).click();
        await page.waitForTimeout(900);
        assert.equal(saved.length,initial+1);
        const [resumed]=await Promise.all([page.waitForEvent('download'),dialog.getByRole('button',{name:'继续下载'}).click()]);
        await verifyDownload(resumed,1);
        assert.equal(saved.length,initial+2);
      }else{
        const second=await page.waitForEvent('download');
        await verifyDownload(second,1);
        assert.equal(saved.length,initial+2);
      }
      await verifyDownload(first,0);
      await closeDialog();
      assert.deepEqual(downloads.at(-1),{scope:'all',export:'dossier',download:'files',project,bom});
    }
    await page.getByRole('searchbox',{name:'料号、品名、BOM 编号或项目'}).fill('MULTI');
    await page.getByText(/共 1 个料号，按料号分页/).waitFor();
    const toggles=page.getByRole('button',{name:'MULTI'});
    assert.equal(await toggles.count(),2);
    const firstMaker=await toggles.first().evaluate(el=>el.closest('tr').innerText);
    const secondMaker=await toggles.last().evaluate(el=>el.closest('tr').innerText);
    assert.match(firstMaker,/甲厂/);
    assert.match(firstMaker,/PART-00[\s\S]+PART-09/);
    assert.doesNotMatch(firstMaker,/乙厂|PART-10/);
    assert.match(secondMaker,/乙厂/);
    assert.match(secondMaker,/PART-10[\s\S]+PART-11/);
    assert.doesNotMatch(secondMaker,/甲厂|PART-09/);
    await toggles.last().click();
    await page.locator('.erp-item-detail').getByText('供货关系 · MULTI').waitFor();
    assert.equal(await toggles.first().getAttribute('aria-expanded'),'false');
    assert.equal(await toggles.last().getAttribute('aria-expanded'),'true');
    assert.deepEqual(errors,[]);
    console.log('ERP item, supply and BOM navigation passed');
  }finally{server.close();await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
