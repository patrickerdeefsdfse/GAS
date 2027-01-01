// Offline contract test for the conflict mineral workspaces, with synthetic data only.
const assert=require('node:assert/strict');
const path=require('node:path');
const {createServer}=require('node:http');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const assets=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import MineralInvestigations from './MineralInvestigations';
  import SupplierPortal from './SupplierPortal';
  import {Navigation,supplierSections} from './WorkspaceNavigation';
  import './style.css';
  import './role-readability.css';
  const root=createRoot(document.getElementById('root'));
  let serial=0;
  function Portal({lang}){
    const [page,navigate]=React.useState('工作台'),[pending,setPending]=React.useState(3);
    const data={today:'2026-12-14',user:{role:'supplier',name:'offline',supplier:'S1'},
      mineral_pending_count:pending,contacts:[],
      tasks:[{supplier:'S1',id:1,state:'OPEN',item:'I-01',brand:'TEST-BRAND',mpn:'MPN-001'},
        {supplier:'S1',id:2,state:'OPEN',item:'I-02',review_note:'Returned'},
        {supplier:'S1',id:3,state:'REVIEW',kind:'环保调查'}],
      materials:[{supplier:'S1',id:'MAT-01',state:'DRAFT',model:'QA-model'},{supplier:'S1',id:'MAT-02',state:'PUBLISHED'}]};
    return <Context.Provider value={{data,refresh:async()=>setPending(n=>n-1),navigate}}>
      <SupplierLanguage.Provider value={lang}>
        <Navigation sections={supplierSections} allowed={supplierSections.flatMap(([,items])=>items)} current={page} navigate={navigate} supplier/>
        <React.Suspense fallback="loading"><SupplierPortal page={page} navigate={navigate} completedFirstContacts/></React.Suspense>
      </SupplierLanguage.Provider>
    </Context.Provider>;
  }
  window.portal=lang=>root.render(<Portal key={++serial} lang={lang}/>);
  window.show=([role,lang='zh'])=>root.render(
    <Context.Provider key={++serial} value={{data:{today:'2026-12-14',user:{role,name:'offline'},mineral_review_count:role==='reviewer'?2:0}}}>
      <SupplierLanguage.Provider value={lang}><MineralInvestigations/></SupplierLanguage.Provider>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'mineral.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

const iqc={ready:true,message:'IQC 原厂数据已同步',updated_at:'2026-12-17T06:00:00Z'};
const supplier={code:'S1',name:'Synthetic Co',emails:[],factories:['Alpha','Beta','Delta','Echo','Foxtrot'],
  iqc_factories:[' alpha ','Alpha IQC','IQC Only'],erp_factories:['Other','Alpha  IQC','ALPHA']};
const next={code:'S2',name:'Synthetic Two',emails:[],factories:['Alpha','Other'],iqc_factories:['Alpha']};
const tasks=['Alpha','Beta','Gamma'].map((name,index)=>({
  id:String(index+1).repeat(32),title:'Trial',supplier:'S1',supplier_name:supplier.name,year:2026,due:'2027-01-01',
  state:'OPEN',factories:[name],can_submit:index<2,
}));
const file={name:'模板 A.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from('synthetic-workbook')};
const uploadHint='普通文件可直接上传。企业加密文件请在授权电脑上通过公司安全网关上传。';
const protectedFile='服务器收到的仍是公司加密文件，IP-guard 尚未放行可读内容。';
const uploadError='收到的文件仍是密文。请联系 IT 核对本机和 GPM 的网关解密授权，放行后重新上传原文件。';
const requests=[];
const productFile=id=>'/api/minerals/product-exports/'+id+'.xlsx';
let polls=0;
let detail,filter,dismissNext=false,lastConfirmation='';
let releaseReplacement;
let replacementStarted;
const replacementReady=new Promise(resolve=>{replacementStarted=resolve;});
const replacementResponse=new Promise(resolve=>{releaseReplacement=resolve;});
const button=(root,name)=>root.getByRole('button',{name,exact:typeof name==='string'});
function reply(route){
  const req=route.request(),url=new URL(req.url());
  if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
  const routePath=url.pathname.replace(/^\/api\/minerals/,'');
  const ok=json=>route.fulfill({json});
  if(req.method()==='GET'){
    if(routePath==='/product-exports/batch'){
      polls++;
      return ok({id:'batch',state:'ready',download_url:productFile('batch')});
    }
    if([productFile('batch'),productFile('single')].includes(url.pathname))return route.continue();
    if(routePath==='/api/supplier/guide')return ok({seen:true});
    if(routePath==='/statistics'){
      const params=url.searchParams,kind=params.get('kind'),page=Number(params.get('page'));
      const counts={CMRT:2,EMRT:1,corrections:1},correct=kind==='corrections';
      const row={supplier:'S1',supplier_name:'Synthetic Co',factory:page===1?'Alpha':'Beta',classification:'电容类',
        kind:correct?'CMRT':kind,cid:'CID001234',metal:kind==='EMRT'?'Copper':'Tin',name:'Smelter '+page,
        year:2026,...(kind==='EMRT'?{}:{verdict:correct?'noncompliant':'compliant',status:correct?'Non-Conformant':'Conformant',list_version:'Q4'})};
      return ok({items:[row],page,page_size:1,total:counts[kind],years:[2026],metals:['Copper','Tin'],version:'Q4',counts});
    }
    if(routePath==='/boms'){
      assert.equal(url.searchParams.get('q'),'QA 产品');
      return ok({items:[{project:'QA 产品 & A',bom:'QA-BOM#7',item_count:2}]});
    }
    if(routePath==='/tasks'){
      filter=url.searchParams.get('state');
      return ok({items:tasks,total:3,page:1});
    }
    if(routePath==='/suppliers'){
      assert.equal(url.searchParams.get('by'),'factory');
      if(url.searchParams.get('q')==='Chip')return ok({iqc,items:[{
        code:'TEST-PENDING',name:'Synthetic pending',pending:'未找到启用的供应商账号',
        iqc_factories:['Chip',...Array.from({length:36},(_,n)=>'Factory '+n)],
      }]});
      if(url.searchParams.get('q')==='Bulk')return ok({iqc,items:Array.from({length:13},(_,i)=>({
        code:'QA-'+(101+i),name:'Synthetic '+(i+1),emails:[],factories:['Unavailable data'],erp_factories:[],iqc_factories:['Bulk'],
      }))});
      return ok({items:[supplier,next],iqc});
    }
    if(routePath==='/resources')return ok({defaults:{title:'麦格米特关于 {year} 年度冲突矿产调查的通知',
      requirements:'一、提交要求\n请于 {due} 前完成 {year} 年调查，使用 EMRT current。'},items:[
      {id:'current',kind:'RMAP',version:'new',active:1,filename:'current.xlsx'},
      {id:'old',kind:'RMAP',version:'old',active:0,filename:'old.xlsx'},
      {id:'template',kind:'EMRT',version:'current',active:1,filename:'emrt.xlsx'},
    ]});
    if(detail&&routePath==='/tasks/'+detail.id)return ok(detail);
    if(routePath==='/tasks/'+tasks[0].id)return ok({...tasks[0],factories:[{name:'Alpha',reports:[
      {kind:'CMRT',id:'old-cmrt',filename:'CMRT.xlsx',unlisted_cids:[]},
      {kind:'EMRT',id:'old-emrt',filename:'EMRT.xlsx'},
    ]}]});
    if(routePath==='/tasks/'+tasks[2].id)return ok({...tasks[2],factories:[{name:'Gamma',reports:[]}],remaining:1});
  }
  if(req.method()==='POST'){
    const multipart=req.headers()['content-type'].startsWith('multipart/form-data');
    if(multipart){
      const batchName=['batch-good.xlsx','batch-cid.xlsx','last.xlsx'].find(n=>req.postDataBuffer().includes(n));
      assert.deepEqual(url.searchParams.getAll('filename'),[batchName||file.name]);
      assert.deepEqual(url.searchParams.getAll('size'),[String(file.buffer.length)]);
      assert.match(req.headers()['content-type'],/boundary=/);
      assert.ok(req.postDataBuffer().includes(file.buffer));
      if(routePath==='/resources'||routePath==='/suppliers/preview'){
        const parts=[...req.postDataBuffer().toString().matchAll(/Content-Disposition: form-data; name="([^"]+)"/gi)];
        assert.deepEqual(parts.map(part=>part[1]),['file']);
      }
    }
    requests.push({path:routePath,body:multipart?req.postDataBuffer().toString():req.postDataJSON()});
    if(routePath==='/product-exports'){
      const {project,bom}=requests.at(-1).body;
      if(project)return ok({id:'single',state:'ready',download_url:productFile('single')});
      if(bom==='LARGE')return route.fulfill({status:202,json:{id:'batch',state:'pending'}});
      return route.fulfill({status:400,json:{error:'此 BOM 编号对应多个项目，请先选择项目。'}});
    }
    if(routePath==='/suppliers/preview')return ok({items:[supplier],iqc,issues:[{row:3,code:'X',reason:'无匹配记录'}],total_rows:3,duplicate_count:1,invalid_count:1,valid_count:1});
    if(routePath==='/resources'&&url.searchParams.get('version')==='encrypted'){
      assert.equal(url.searchParams.get('kind'),'CMRT');
      return route.fulfill({status:422,json:{error:protectedFile,code:'company_encrypted_upload',upload_format:'tsd',request_id:'qa-mineral-upload-01'}});
    }
    if(routePath==='/tasks')return ok({count:6});
    if(routePath==='/resources/current/retire'||routePath==='/resources/old/retire'||routePath==='/resources/template/retire'||routePath==='/resources')return ok({ok:true});
    if(routePath==='/tasks/batch-submit')return ok({count:2});
    if(routePath==='/tasks/'+tasks[0].id+'/decision')return ok({ok:true});
    if(detail&&routePath==='/tasks/'+detail.id+'/removal-plan'){
      const {file_id,plan,plan_due,unlisted_scope}=requests.at(-1).body;
      const reports=detail.factories[0].reports;
      const report=reports.find(r=>r.id===file_id);
      assert.ok(report);
      assert.equal(unlisted_scope,report.unlisted_scope);
      assert.ok(plan_due>=detail.server_today);
      if(plan.includes('invalid'))return route.fulfill({status:400,json:{error:'请核对移除计划'}});
      Object.assign(report,{needs_plan:false,removal_plan:plan,plan_due});
      detail.needs_plan=reports.some(r=>r.needs_plan);
      detail.can_submit=!detail.needs_plan;
      return ok({ok:true});
    }
    if(detail&&routePath==='/tasks/'+detail.id+'/remove-report'){
      const files=detail.factories[0].reports;
      const draft=files.find(r=>r.id===requests.at(-1).body.file_id);
      assert.ok(draft?.draft);
      files.splice(files.indexOf(draft),1);
      if(draft.can_restore&&!requests.at(-1).body.mode)files.push({id:'prior',kind:'EMRT',filename:'restored.xlsx'});
      return ok({ok:true});
    }
    if(detail?.upload&&routePath==='/tasks/'+detail.id+'/upload'){
      const report=detail.upload;
      detail.factories[0].reports.push(report);
      detail.needs_plan=true;detail.can_submit=false;
      delete detail.upload;
      return ok({id:report.id,needs_plan:true});
    }
    if(routePath==='/tasks/'+tasks[0].id+'/upload'){
      replacementStarted();
      return replacementResponse.then(()=>ok({ok:true}));
    }
    if(routePath==='/tasks/'+tasks[2].id+'/upload'){
      if(/(batch-good|last)\.xlsx/.test(requests.at(-1).body))return ok({duplicate:false});
      if(requests.at(-1).body.includes('batch-cid.xlsx'))
        return route.fulfill({status:400,json:{error:'工作表「Smelter List」单元格 A4（xl/worksheets/sheet3.xml）的 CID 公式缺少计算结果。请在 Excel 中重新计算并保存。'}});
      const wrongKind=requests.at(-1).body.includes('EMRT');
      return route.fulfill({status:wrongKind?400:422,json:{error:wrongKind?'工作簿声明的报告类型与当前 CMRT / EMRT 上传栏不一致':protectedFile}});
    }
  }
  throw Error(routePath);
}

async function replaceWhileReady(page){
  await page.evaluate(()=>window.show(['supplier','en']));
  await button(page.locator('tr').filter({hasText:'Alpha'}),'Respond').click();
  const submit=button(page,'Submit for review');
  assert.ok(await submit.isEnabled());
  await page.locator('.min-slot input[type=file]').first().setInputFiles(file);
  await replacementReady;
  try{
    assert.ok(await submit.isDisabled());
    assert.ok(await page.locator('.min-slot input[type=file]').last().isDisabled());
    assert.match(requests.at(-1).body,/name="mode"\s+append/);
  }finally{releaseReplacement();}
  await page.getByText('Reports uploaded and parsed.').waitFor();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('button')).some(b=>b.innerText==='Submit for review'&&!b.disabled));
  const emrt=page.locator('.min-slot').filter({has:page.getByRole('heading',{name:'EMRT',exact:true})});
  await emrt.locator('input[type=file]').setInputFiles(file);
  await emrt.getByText('Reports uploaded and parsed.').waitFor();
  assert.match(requests.at(-1).body,/name="kind"\s+EMRT/);
  assert.match(requests.at(-1).body,/name="mode"\s+append/);
  assert.equal(await page.locator('.min-plan-dialog,.min-slot table').count(),0);
}

async function filteredRecipients(page){
  await page.evaluate(()=>window.show(['reviewer']));
  await button(page,'发起调查').click();
  await page.locator('[name=title]').fill('Synthetic recipient check');
  await button(page,'按原厂查找').click();
  await page.getByLabel('搜索原厂').fill('Bulk');
  await page.locator('.min-search-results').getByText(/IQC 近一年候选 · Bulk/).first().waitFor();
  assert.equal(await page.getByText(/Unavailable data/).count(),0);
  await button(page,'加入本次查询结果').click();
  const selection=page.locator('.min-selected tbody tr');
  const before=requests.length;
  const search=page.getByLabel('查找已选供应商');
  const send=button(page,/^下发调查/);
  await search.fill('not-selected');
  assert.ok(await send.isDisabled());
  await button(page,'显示全部').click();
  assert.equal(await selection.count(),12);
  assert.ok(await send.isDisabled(),'adding candidates does not authorize dispatch');
  await page.getByLabel('跨页勾选当前匹配的全部供应商').check();
  await search.fill('qa-113');
  assert.equal(await selection.count(),1);
  await page.getByText('匹配 1 家，共 13 家。',{exact:false}).waitFor();
  dismissNext=true;
  await send.click();
  assert.match(lastConfirmation,/12 家已勾选.*也将收到调查/);
  assert.match(lastConfirmation,/已勾选的 13 家供应商下发 13 条原厂调查/);
  await button(selection,'移除').click();
  assert.equal(await selection.count(),12,'remaining recipients must stay visible when the filter disappears');
  assert.equal(await search.count(),1);
  assert.equal(await button(page,'显示全部').count(),0);
  assert.ok(await send.isEnabled());
  await button(page,'全部移除').click();
  assert.equal(await selection.count(),0);
  assert.ok(await send.isDisabled());
  assert.equal(requests.length,before);
  await button(page,'加入本次查询结果').click();
  await page.getByLabel('勾选供应商 QA-101',{exact:true}).check();
  await button(page,'下发调查（1 家供应商，1 条原厂调查）').click();
  await page.getByText(/已向 1 家供应商下发/).waitFor();
  assert.deepEqual(requests.at(-1).body.suppliers,[{code:'QA-101',factories:['Bulk']}]);
  assert.equal(await selection.count(),12,'unchecked suppliers should stay in the list');
  assert.ok(await send.isDisabled());
  const target=selection.filter({hasText:'QA-102'});
  const another=page.getByLabel('勾选供应商 QA-103',{exact:true});
  await another.check();
  await target.getByRole('checkbox').check();
  await button(target,'编辑').click();
  const issueOne=button(page.getByRole('dialog'),'保存并下发');
  const previouslySent=requests.length;
  dismissNext=true;
  await issueOne.click();
  assert.match(lastConfirmation,/确认仅向 QA-102 /);
  assert.equal(requests.length,previouslySent);
  await issueOne.click();
  await target.waitFor({state:'detached'});
  assert.deepEqual(requests.at(-1).body.suppliers,[{code:'QA-102',factories:['Bulk']}]);
  assert.ok(await another.isChecked(),'the other marked recipient is retained without being sent');
  await another.uncheck();
  await page.getByLabel('搜索原厂').fill('Chip');
  await page.locator('.min-search-results').getByText(/等 37 家/).waitFor();
  await button(page,'加入待发名单').click();
  await search.fill('TEST-PENDING');
  await selection.getByText('已选 1 / 共 37 家原厂').waitFor();
  await button(selection,'编辑').click();
  const choices=page.getByRole('dialog').getByRole('checkbox');
  assert.equal(await choices.count(),37);
  await choices.last().check();
  await button(page,'保存并返回名单').click();
  await selection.getByText('已选 2 / 共 37 家原厂').waitFor();
  await selection.getByRole('checkbox').check();
  assert.ok(await send.isDisabled(),'a pending account cannot receive a survey');
}

async function employeeIqc(page){
  await page.evaluate(()=>window.show(['reviewer']));
  await button(page,'发起调查').click();
  const title=page.locator('[name=title]'),requirements=page.locator('[name=requirements]');
  await page.waitForFunction(()=>document.querySelector('[name=title]')?.value.includes('2026 年'));
  assert.match(await requirements.inputValue(),/2027-01-14.*2026 年.*EMRT current/);
  await page.locator('[name=year]').fill('2027');
  assert.match(await title.inputValue(),/2027 年/);
  await requirements.fill((await requirements.inputValue())+' 自定义补充');
  await page.locator('[name=due]').fill('2027-02-10');
  assert.match(await requirements.inputValue(),/2027-02-10.*2027 年.*自定义补充/);
  await page.route('**/suppliers/preview*',route=>route.fulfill({json:{items:[
    {...supplier,source:'IQC',factories:[],iqc_factories:['Alpha','Beta','Gamma','Delta','Echo'],erp_factories:['Other']},
    {code:'UNKNOWN',source:'IQC',name:'Pending',factories:[],iqc_factories:['Pending factory'],pending:'待核实收件账号'},
    {code:'RECEIVED',source:'IQC',name:'Received',factories:[],iqc_factories:[],erp_factories:['Reference only']},
  ],iqc,total_rows:3,duplicate_count:0,invalid_count:0}}),{times:1});
  await page.locator('input[type=file]').setInputFiles(file);
  await page.locator('.min-preview').getByText(/MES 有来料记录，未提供有效原厂/).waitFor();
  await button(page.locator('.min-preview'),'全选匹配项').click();
  assert.ok(await button(page,/^下发调查/).isDisabled());
  const unknown=page.locator('.min-selected tbody tr').filter({hasText:'UNKNOWN'});
  await unknown.getByText('Pending factory').waitFor();
  await button(unknown,'修改').click();
  await page.getByLabel('本次指定邮箱').fill('pending@example.test');
  await page.getByRole('dialog').getByRole('checkbox').check();
  await button(page,'确认邮箱').click();
  await unknown.getByText('手工录入').waitFor();
  await button(unknown,'编辑').click();
  assert.ok(await page.getByLabel('Pending factory',{exact:false}).isChecked());
  await button(page.getByRole('dialog'),'取消').click();
  await page.getByLabel('跨页勾选当前匹配的全部供应商').check();
  assert.ok(await button(page,/^下发调查/).isDisabled(),'a selected supplier still needs a factory');
  await button(page.locator('.min-selected tbody tr').filter({hasText:'RECEIVED'}),'编辑').click();
  await page.getByLabel('RECEIVED 的其他原厂').fill('Manually verified');
  await page.getByLabel('RECEIVED 的其他原厂').press('Enter');
  assert.equal(await page.getByLabel('RECEIVED 的其他原厂').inputValue(),'');
  assert.ok(await page.getByRole('dialog').getByRole('checkbox',{name:'Manually verified'}).isChecked());
  await button(page,'保存并返回名单').click();
  const row=page.locator('.min-selected tbody tr').first();
  await row.getByText('已选 5 / 共 5 家原厂').waitFor();
  await button(row,'编辑').click();
  const recent=page.getByRole('group',{name:'原厂候选'});
  assert.equal(await page.getByText(/ERP 候选/).count(),0);
  await recent.getByRole('searchbox').fill('Alp');
  await button(recent,'全不选').click();
  await page.getByRole('dialog').getByText('已选 4 / 共 5 家').waitFor();
  await button(recent,'反选').click();
  await page.getByRole('dialog').locator('summary').click();
  await page.getByLabel('S1 的其他原厂').fill('TDK、onsemi\ntdk\nalpha');
  await button(page.getByRole('dialog'),'添加').click();
  assert.equal(await page.getByLabel('S1 的其他原厂').inputValue(),'');
  assert.ok(await recent.getByRole('checkbox',{name:'TDK',exact:true}).isChecked());
  await page.getByRole('dialog').getByText('已选 7 / 共 7 家').waitFor();
  await button(page.getByRole('dialog'),'保存并下发').waitFor();
  await button(page,'保存并返回名单').click();
  await row.getByText('已选 7 / 共 7 家原厂').waitFor();
  await row.getByText('TDK',{exact:true}).waitFor();
  await row.getByText('onsemi',{exact:true}).waitFor();
  assert.doesNotMatch(await row.locator('.min-factory-tags').innerText(),/手工补充/);
  await button(row,'+4').click();
  await row.getByText('Echo').waitFor();
  await button(row,'编辑').click();
  assert.equal(await recent.getByRole('group',{name:'手工补充'}).getByRole('checkbox').count(),2);
  for(const name of ['TDK','onsemi']){
    assert.ok(await recent.getByLabel(new RegExp(name)).isChecked());
    await recent.getByLabel(new RegExp(name)).uncheck();
  }
  await button(page,'保存并返回名单').click();
  await button(page,/^下发调查/).click();
  await button(page,'查看调查台账').waitFor();
  assert.match(lastConfirmation,/待核实的 1 家不会收到/);
  const body=requests.at(-1).body;
  assert.deepEqual(body.template_ids,{EMRT:'template'});
  assert.equal(body.suppliers.length,2);
  assert.deepEqual(body.suppliers[1],{code:'RECEIVED',iqc_name:'Received',factories:['Manually verified']});
  assert.equal(body.suppliers[0].iqc_name,supplier.name);
  assert.equal(body.suppliers[0].factories.length,5);
}

async function employee(page){
  await page.evaluate(()=>window.show(['reviewer']));
  await page.getByText('待审核 2 项').waitFor();
  const pending=page.waitForResponse(r=>new URL(r.url()).searchParams.get('state')==='REVIEW');
  await button(page,'查看待审核调查').click();
  await pending;
  assert.equal(filter,'REVIEW');
  await button(page,'发起调查').click();
  await page.locator('[name=title]').fill('Test survey');
  assert.equal(await page.getByText(uploadHint+'也可手动输入编码。',{exact:true}).count(),0);
  await button(page,'手动输入编码').waitFor();
  assert.equal(await page.getByText('下载供应商编码模板').getAttribute('href'),'/api/minerals/supplier-template.xlsx');
  await page.locator('input[type=file]').setInputFiles(file);
  await page.getByText('无匹配记录').waitFor();
  await page.locator('.min-preview').getByText(/IQC 近一年候选 · alpha、Alpha IQC、IQC Only/).waitFor();
  assert.equal(await page.getByText(/ERP 候选/).count(),0);
  assert.equal(requests.length,1);
  assert.equal(await button(page,'加入匹配的供应商').count(),0);
  assert.equal(await button(page,'展开全文').count(),0);
  await button(page.locator('.min-preview .min-slot-title'),'全选匹配项').click();
  const selected=page.locator('.min-selected');
  await button(selected,'撤销').click();
  await button(selected,'编辑').click();
  const dialog=page.getByRole('dialog');
  assert.equal(await dialog.locator('input[type=checkbox]').count(),3);
  await dialog.getByLabel('IQC Only').check();
  await button(dialog,'取消').click();
  await selected.getByText('已选 0 / 共 3 家原厂').waitFor();
  await button(selected,'修改').click();
  const emailInput=dialog.getByLabel('本次指定邮箱');
  await emailInput.fill('mistake');
  await emailInput.press('Enter');
  await dialog.getByText(/邮箱格式有误/).waitFor();
  await button(dialog,'删除 mistake').click();
  await emailInput.fill('test@example.test,');
  await emailInput.evaluate(el=>{
    const data=new DataTransfer();
    data.setData('text/plain','TEST@example.test, second@example.test；third@example.test\nfourth@example.test fifth@example.test');
    el.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
  });
  assert.equal(await dialog.locator('.min-addresses>span').count(),5);
  assert.ok(await button(dialog,'确认邮箱').isDisabled());
  await dialog.getByRole('checkbox').check();
  await button(dialog,'确认邮箱').click();
  await selected.getByText('test@example.test').waitFor();
  await button(page,'按原厂查找').click();
  await page.getByLabel('搜索原厂').fill('Alpha');
  await page.locator('.min-search-results').getByText(/IQC 近一年候选 · alpha、Alpha IQC/).waitFor();
  await button(page,'加入本次查询结果').click();
  await page.getByLabel('跨页勾选当前匹配的全部供应商').check();
  await button(page,/^下发调查/).click();
  await button(page,'查看调查台账').waitFor();
  assert.deepEqual(requests.at(-1).body.suppliers,[
    {code:'S1',factories:['alpha','Alpha IQC'],contact:{emails:['test@example.test','second@example.test','third@example.test',
      'fourth@example.test','fifth@example.test'],confirmed:true,name:supplier.name}},{code:'S2',factories:['Alpha']},
  ]);
  await button(page,'模板与合规清单').click();
  await page.getByText(uploadHint,{exact:true}).waitFor();
  await button(page.locator('tr').filter({hasText:'emrt.xlsx'}),'删除当前版').waitFor();
  assert.equal(await button(page,'删除当前版').count(),2);
  await button(page.locator('tr').filter({hasText:'current.xlsx'}),'删除当前版').click();
  await page.getByText('已删除当前版本',{exact:false}).waitFor();
  assert.match(lastConfirmation,/暂停 CMRT 判定/);
  assert.deepEqual(requests.at(-1),{path:'/resources/current/retire',body:{withdraw_current:true}});
  await button(page.locator('tr').filter({hasText:'emrt.xlsx'}),'删除当前版').click();
  await page.getByText('已删除当前版本',{exact:false}).waitFor();
  assert.equal(requests.at(-1).path,'/resources/template/retire');
  await button(page,'删除旧版').click();
  await page.getByText('已删除历史版本',{exact:false}).waitFor();
  assert.equal(requests.at(-1).path,'/resources/old/retire');
  await page.locator('[name=version]').fill('encrypted');
  await page.locator('input[type=file]').setInputFiles(file);
  const priorUploads=requests.length;
  await button(page,'发布版本').click();
  await page.getByRole('alert').filter({hasText:uploadError+' 问题编号 qa-mineral-upload-01'}).waitFor();
  assert.equal(requests.length,priorUploads+1);
  await page.locator('[name=version]').fill('test');
  await button(page,'发布版本').click();
  await page.getByText('已保存。',{exact:true}).waitFor();
  assert.equal(requests.at(-1).path,'/resources');
  await page.locator('[name=kind]').selectOption('RMAP');
  await page.locator('[name=version]').fill('Q4');
  await page.locator('input[type=file]').setInputFiles(file);
  await page.getByText(/清单需含 CID.*整改邮件/).waitFor();
  const before=requests.length;
  dismissNext=true;
  await button(page,'更新合规清单').click();
  assert.equal(requests.length,before);
  assert.equal(await page.locator('[name=version]').inputValue(),'Q4');
  const warn=page.waitForEvent('dialog'),update=page.waitForResponse(r=>r.url().includes('/resources?')&&r.request().method()==='POST');
  await button(page,'更新合规清单').click();
  const message=(await warn).message();
  assert.match(message,/仅重新比对.*CMRT.*整改邮件/);
  assert.doesNotMatch(message,/EMRT/);
  assert.equal(await page.getByText('判定规则',{exact:true}).count(),0);
  await update;
  assert.equal(requests.at(-1).path,'/resources');
}

async function employeeTaskShortcut(browser){
  // Exercise the actual route so the shortcut filter cannot affect normal navigation.
  const app=buildSync({entryPoints:[path.resolve(__dirname,'../../frontend/src/main.jsx')],bundle:true,write:false,
    outfile:'app.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
  const page=await browser.newPage({viewport:{width:1480,height:880}});
  try{
    page.setDefaultTimeout(4500);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/api/auth/options')return route.fulfill({json:{mode:'accounts'}});
      if(url.pathname==='/api/overview')return route.fulfill({json:{
        today:'2026-12-17',user:{name:'offline',role:'reviewer'},tasks:[],materials:[],mineral_review_count:2}});
      if(url.pathname==='/'||url.pathname==='/api/minerals/tasks')return reply(route);
      errors.push(url.pathname);return route.abort();
    });
    await page.goto('http://127.0.0.1/?page='+encodeURIComponent('待办任务'));
    await page.addStyleTag({content:app.find(file=>file.path.endsWith('.css')).text});
    await page.addScriptTag({content:app.find(file=>file.path.endsWith('.js')).text});
    const tabs=page.locator('.workbench-tabs button');
    await tabs.nth(3).waitFor();
    assert.deepEqual(await tabs.locator('span').allTextContents(),['0','0','0','2']);
    assert.match(await tabs.nth(3).innerText(),/冲突矿产调查.*待人工审核/);
    await tabs.nth(3).click();
    await page.locator('.min-surveys').waitFor();
    assert.equal(filter,'REVIEW');
    await page.goBack();
    await tabs.nth(3).waitFor();
    await button(page.locator('aside'),'冲突矿产调查').click();
    await page.locator('.min-surveys').waitFor();
    assert.equal(filter,null);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
}

async function pendingSurveys(page,en){
  await page.evaluate(lang=>window.portal(lang),en?'en':'zh');
  const nav=page.locator('.workbench-nav');
  await nav.locator('.mineral-nav-count').filter({hasText:'3'}).waitFor();
  const metric=page.locator('.supplier-metric').filter({hasText:en?'Pending mineral surveys':'冲突矿产调查待办'});
  assert.equal(await metric.locator('strong').innerText(),'3');
  assert.equal(await page.locator('.supplier-metric').first().locator('strong').innerText(),'6');
  assert.equal(await nav.locator('.task-nav-count').innerText(),'6');
  await button(nav,en?/^Pending Tasks/:/^待办任务/).click();
  const tabs=page.locator('.workbench-tabs button');
  await tabs.nth(3).waitFor();
  assert.equal(await page.locator('.supplier-mineral-pending').count(),0);
  assert.deepEqual(await tabs.locator('span').allTextContents(),['2','1','0','3']);
  const colors=await tabs.locator('span').evaluateAll(spans=>spans.map(n=>getComputedStyle(n).color));
  assert.notEqual(colors[0],colors[2]);
  assert.equal(colors[0],'rgb(180, 35, 24)');
  assert.equal(colors[3],colors[0]);
  if(en)assert.doesNotMatch(await page.locator('.workbench-tabs').innerText(),/[\u3400-\u9fff]/);
  const search=page.getByRole('searchbox');
  assert.match(await search.getAttribute('placeholder'),en?/brand.*model/:/品牌.*型号/);
  for(const term of ['test-brand','mpn-001']){
    await search.fill(term);
    await page.getByText('I-02',{exact:true}).waitFor({state:'hidden'});
    await page.getByText('I-01',{exact:true}).waitFor();
    await search.fill('');
    await page.getByText('I-02',{exact:true}).waitFor();
  }
  await tabs.nth(3).click();
  await page.locator('.min-surveys').waitFor();
  assert.equal(filter,'PENDING');
  assert.equal(await button(page,'冶炼厂统计').count(),0);
  await button(page,en?'Submit':'提交').first().click();
  await nav.locator('.mineral-nav-count').filter({hasText:'2'}).waitFor();
  assert.equal(await nav.locator('.task-nav-count').innerText(),'5');
  await button(page,en?'View all statuses':'查看全部状态').click();
  await page.locator('.min-surveys').waitFor();
  assert.equal(filter,null);
}

async function statistics(page){
  await page.evaluate(()=>window.show(['reviewer']));
  await button(page,'冶炼厂统计').click();
  await page.getByRole('cell',{name:'Tin',exact:true}).waitFor();
  assert.doesNotMatch(await page.locator('.min-stat-table').innerText(),/供应商分类|电容类/);
  await button(page,'下一页').click();
  await page.getByRole('cell',{name:'Smelter 2',exact:true}).waitFor();
  await button(page,/^EMRT /).click();
  await page.getByRole('cell',{name:'Copper',exact:true}).waitFor();
  assert.doesNotMatch(await page.locator('.min-stat-table').innerText(),/供应商分类|电容类/);
  assert.equal(await page.locator('.min-stat-table').getByRole('columnheader',{name:/RMAP 状态|判定|清单版本/}).count(),0);
  assert.equal(await page.getByRole('cell',{name:'Synthetic Co',exact:true}).count(),1);
  await page.getByLabel('调查年度',{exact:true}).selectOption('2026');
  await page.getByLabel('原厂',{exact:true}).fill('Alpha & Beta');
  await page.getByLabel('供应商编码 / 名称',{exact:true}).fill('S1');
  await page.getByRole('button',{name:/供应商编码 .*模糊匹配/}).click();
  await page.getByLabel('冶炼厂 CID',{exact:true}).fill('CID001234');
  await page.getByLabel('金属',{exact:true}).selectOption('Copper');
  assert.ok(await page.getByLabel('RMAP 状态',{exact:true}).isDisabled());
  await button(page,'查询统计').click();
  const links=page.locator('.min-stat-links a');
  await links.first().waitFor();
  const query='?year=2026&supplier=S1&supplier_mode=exact&factory=Alpha+%26+Beta&cid=CID001234&cid_mode=exact&metal=Copper';
  assert.equal(await links.first().getAttribute('href'),'/api/minerals/statistics.xlsx'+query);
  assert.equal(await links.last().getAttribute('href'),'/api/minerals/corrections.xlsx'+query);
  await button(page,/^整改清单 /).click();
  await page.getByRole('cell',{name:'不合规',exact:true}).waitFor();
  await page.getByLabel('RMAP 状态',{exact:true}).selectOption('noncompliant');
  await button(page,'查询统计').click();
  await page.getByRole('button',{name:'移除筛选 RMAP'}).click();
  await button(page,'重置').click();
  await links.first().waitFor();
  assert.equal(await links.first().getAttribute('href'),'/api/minerals/statistics.xlsx');
  assert.doesNotMatch(await page.locator('.min-stat-table').innerText(),/供应商分类|电容类/);
  assert.equal(await page.locator('.min-product-export').count(),0);
  await button(page,'项目 / BOM 冶炼厂清单').click();
  const search=page.locator('.min-product-export input'),direct=button(page,'按 BOM 编号直接导出');
  assert.ok(await direct.isDisabled());
  await search.fill('  LARGE  ');
  await direct.click();
  await button(page,'暂停查询').click();
  assert.equal(polls,0);
  const [batch]=await Promise.all([page.waitForEvent('download'),button(page,'继续查询').click()]);
  assert.deepEqual(requests.at(-1).body,{bom:'LARGE'});
  assert.equal(polls,1);
  assert.equal(new URL(batch.url()).pathname,productFile('batch'));
  assert.equal(await batch.failure(),null);
  await search.fill('QA-BOM#7');
  await direct.click();
  await page.getByRole('alert').filter({hasText:'对应多个项目'}).waitFor();
  await search.fill('QA 产品');
  await button(page,'查找 BOM').click();
  const file=button(page,'导出产品清单');
  const [single]=await Promise.all([page.waitForEvent('download'),file.click()]);
  assert.deepEqual(requests.at(-1),{path:'/product-exports',body:{project:'QA 产品 & A',bom:'QA-BOM#7'}});
  assert.equal(new URL(single.url()).pathname,productFile('single'));
  assert.equal(await single.failure(),null);
  await search.fill('changed');
  assert.equal(await file.count(),0);
}

async function drafts(page,en){
  detail={...tasks[0],state:'REMEDIATION',factories:[{name:'Alpha',reports:[
    {kind:'CMRT',id:'cmrt',filename:'draft.xlsx',unlisted_cids:[],draft:true,can_remove:true},
    {kind:'EMRT',id:'emrt',filename:'wrong.xlsx',draft:true,can_remove:true,can_restore:true},
  ]}]};
  try{
    await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
    await button(page.locator('tr').filter({hasText:'Alpha'}),en?'Respond':'办理').click();
    const remove=button(page,en?'Delete':'删除');
    assert.equal(await remove.count(),2);
    assert.equal(await page.getByText(/撤销替换|替换此报告|增加同类报告|Undo replacement|Replace this report|Add another report/).count(),0);
    await remove.last().click();
    await page.getByRole('link',{name:/wrong.xlsx/}).waitFor({state:'detached'});
    assert.deepEqual(requests.at(-1),{path:'/tasks/'+detail.id+'/remove-report',body:{file_id:'emrt',mode:'delete'}});
    assert.equal(await page.getByText(/restored.xlsx|Cannot obtain|无法获取原厂报告/).count(),0);
    assert.equal(await remove.count(),1);
    await remove.click();
    await page.getByRole('link',{name:/draft.xlsx/}).waitFor({state:'detached'});
    assert.deepEqual(requests.at(-1).body,{file_id:'cmrt',mode:'delete'});
    assert.equal(await remove.count(),0);
    if(en)assert.doesNotMatch(await page.locator('.min-factory').innerText(),/[\u3400-\u9fff]/);
  }finally{detail=null;}
}

async function employeeReports(page){
  const factories=[{name:'Alpha',archive:[{filename:'retired.xlsx'}],reports:[
    {kind:'CMRT',id:'c',filename:'CMRT.xlsx',rows:[{metal:'Gold',cid:'CID001234',name:'Smelter C',verdict:'compliant'}]},
    {kind:'EMRT',id:'e',filename:'EMRT.xlsx',rows:[{metal:'Cobalt',cid:'CID004321',name:'Smelter E'}]},
    {kind:'EMRT',id:'d',filename:'private-draft.xlsx',draft:true,rows:[]},
  ]}];
  try{
    for(const state of ['OPEN','SUBMITTED','REMEDIATION']){
      detail={...tasks[0],state,factories,requirements:'Internal test instructions',due:'2026-12-11'};
      await page.evaluate(()=>window.show(['reviewer']));
      await button(page.locator('tr').filter({hasText:'Alpha'}),'查看').click();
      await page.locator('.min-factory').waitFor();
      assert.equal(await page.getByText(/历史报告版本|retired.xlsx|private-draft.xlsx/).count(),0);
      if(state==='OPEN'){
        assert.equal(await page.locator('.min-slot a').count(),0);
        assert.equal(await page.getByText('导出本次比对明细').count(),0);
        assert.equal(await page.getByText('批量下载报告').count(),0);
        continue;
      }
      assert.equal(await page.getByText(/Internal test instructions|下载模板、填写指南与合规清单/).count(),0);
      assert.equal(await page.locator('.min-task-info,.min-correction-card').count(),0);
      const bundle='/api/minerals/tasks/'+detail.id+'/reports.zip';
      const selection=page.locator('.min-slot input[type=checkbox]');
      const batch=name=>page.getByRole('link',{name,exact:true}).getAttribute('href');
      assert.equal(await batch('批量下载报告'),bundle);
      assert.equal(await selection.count(),2);
      await selection.last().check();
      assert.equal(await batch('下载已选 1 份'),bundle+'?ids=e');
      await selection.first().check();
      assert.equal(await batch('下载已选 2 份'),bundle+'?ids=c,e');
      await selection.first().uncheck();
      await selection.last().uncheck();
      assert.equal(await batch('批量下载报告'),bundle);
      const comparison=page.locator('.min-report-toolbar').getByRole('link',{name:'导出本次比对明细'});
      assert.equal(await comparison.getAttribute('href'),'/api/minerals/export.xlsx?mode=detail&task='+detail.id);
      if(state==='SUBMITTED'){
        assert.match(await page.locator('.min-task-panel>.min-report-toolbar').innerText(),/已提交报告[\s\S]*2 份/);
        const note=page.getByLabel('审核意见',{exact:true}),scope=page.getByLabel('退回范围',{exact:true});
        const send=button(page,'退回整改');
        assert.ok(await send.isDisabled());
        assert.equal(await scope.locator('option').count(),3);
        await scope.selectOption('c');
        assert.ok(await button(page,'审核通过').isDisabled());
        await note.fill('改善周期不符合要求');
        await send.click();
        await page.waitForFunction(()=>document.querySelector('.min-decision textarea')?.value==='');
        assert.deepEqual(requests.at(-1).body,{action:'return',note:'改善周期不符合要求',file_id:'c'});
        assert.equal(await scope.inputValue(),'');
        await note.fill('整单资料不全');
        await send.click();
        await page.waitForFunction(()=>document.querySelector('.min-decision textarea')?.value==='');
        assert.deepEqual(requests.at(-1).body,{action:'return',note:'整单资料不全'});
      }
      for(const [kind,name] of [['CMRT','Smelter C'],['EMRT','Smelter E']]){
        const slot=page.locator('.min-slot').filter({has:page.getByRole('heading',{name:kind,exact:true})});
        assert.equal(await slot.getByRole('link').getAttribute('href'),'/api/minerals/files/'+kind[0].toLowerCase());
        await button(slot,'查看明细').click();
        await slot.getByText(name).waitFor();
        if(kind==='EMRT')assert.equal(await slot.getByRole('columnheader',{name:/RMAP 状态|判定|清单版本/}).count(),0);
        else await slot.getByText('合规',{exact:true}).waitFor();
      }
    }
  }finally{detail=null;}
}

async function respond(page,en){
  await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
  const table=page.locator('.min-surveys');
  await table.getByText('Gamma').waitFor();
  assert.ok(await table.getByRole('checkbox').nth(2).isDisabled());
  if(en)assert.doesNotMatch(await table.innerText(),/[\u3400-\u9fff]/);
  await button(table,en?'Submit':'提交').first().click();
  await page.locator('.supplier-success').waitFor();
  assert.equal(requests.at(-1).path,'/tasks/'+tasks[0].id+'/decision');
  await page.locator('.min-batch input').check();
  assert.equal(await table.locator(':checked').count(),2);
  await button(page,en?/^Submit selected/:/^提交已选/).click();
  await page.locator('.supplier-success').filter({hasText:'2'}).waitFor();
  assert.deepEqual(requests.at(-1),{path:'/tasks/batch-submit',body:{ids:[tasks[0].id,tasks[1].id]}});
  assert.equal(await table.getByRole('columnheader',{name:/Survey title|调查主题/}).count(),0);
  const pack=page.getByRole('link',{name:en?'Download templates, guides and conformant list':'下载模板、填写指南与合规清单'});
  assert.equal(await pack.getAttribute('href'),'/api/minerals/resources.zip');
  assert.ok(await pack.evaluate(a=>a.hasAttribute('download')));
  const zip=Buffer.from('UEsDBBQAAAAAAM9WlV01x57KBQAAAAUAAAAQAAAAR1VJREUvc2FtcGxlLnR4dGd1aWRlUEsBAhQAFAAAAAAAz1aVXTXHnsoFAAAABQAAABAAAAAAAAAAAAAAAIABAAAAAEdVSURFL3NhbXBsZS50eHRQSwUGAAAAAAEAAQA+AAAAMwAAAAAA','base64');
  const downloads=[];
  const record=file=>downloads.push(file.suggestedFilename());
  page.on('download',record);
  await page.route('**/resources.zip',route=>route.fulfill({contentType:'application/zip',body:zip.subarray(0,-1)}),{times:1});
  await page.route('**/resources-index',route=>route.fulfill({json:{items:[{id:'guide',filename:'guide.pdf'}]}}),{times:1});
  await pack.click();
  const fallback=page.getByRole('alert').getByRole('link',{name:'guide.pdf'});
  assert.equal(await fallback.getAttribute('href'),'/api/minerals/files/guide');
  assert.equal(downloads.length,0);
  await page.route('**/resources.zip',route=>route.fulfill({contentType:'application/zip',body:zip}),{times:1});
  const [download]=await Promise.all([page.waitForEvent('download'),pack.click()]);
  assert.deepEqual(downloads,[en?'Mineral survey resources.zip':'矿产调查填报资料.zip']);
  assert.deepEqual(require('node:fs').readFileSync(await download.path()),zip);
  page.off('download',record);
  assert.equal(await fallback.count(),0);
  await button(table.locator('tr').filter({hasText:'Gamma'}),en?'Respond':'办理').click();
  await page.locator('.min-factory').waitFor();
  assert.equal(await pack.count(),0);
  assert.equal(await page.locator('.min-task-info').count(),0);
  assert.equal(await page.locator('.min-slot input[multiple]').count(),2);
  await page.locator('.min-slot input[type=file]').first().setInputFiles(file);
  await page.getByRole('alert').filter({hasText:en?'The file is still encrypted. Ask IT to check the security gateway permissions':uploadError}).waitFor();
  assert.equal(requests.at(-1).path,'/tasks/'+tasks[2].id+'/upload');
  assert.match(requests.at(-1).body,/name="factory"\s+Gamma/);
  assert.match(requests.at(-1).body,/name="kind"\s+CMRT/);
  const emrt=page.locator('.min-slot').filter({has:page.getByRole('heading',{name:'EMRT',exact:true})});
  await emrt.locator('input[type=file]').setInputFiles(file);
  await emrt.getByRole('alert').filter({hasText:en?'does not match':'上传栏不一致'}).waitFor();
  assert.match(requests.at(-1).body,/name="kind"\s+EMRT/);
  const beforeBatch=requests.length;
  await emrt.locator('input[type=file]').setInputFiles(['batch-good.xlsx','batch-cid.xlsx','last.xlsx'].map(name=>({...file,name})));
  await emrt.getByRole('alert').filter({hasText:en?'Smelter List!A4':'单元格 A4'}).waitFor();
  await emrt.getByText(en?/Saved 2.*failed 1/:/已保存 2.*失败 1/).waitFor();
  await emrt.getByText(en?'Parsing failed':'解析失败',{exact:true}).first().waitFor();
  assert.equal(requests.length-beforeBatch,3);
}

async function correctiveReports(page,en){
  Object.assign(tasks[0],{state:'REMEDIATION',can_submit:false,needs_correction_note:true,can_submit_with_note:true});
  try{
    await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
    await page.locator('.min-batch input[type=checkbox]').check();
    const send=button(page,en?/^Submit selected/:/^提交已选/);
    const row=page.locator('tr').filter({hasText:'Alpha'});
    assert.equal(await page.locator('.min-batch textarea').count(),0);
    assert.ok(await row.getByRole('checkbox').isDisabled());
    assert.match(await send.innerText(),/\(1\)/);
    await button(row,en?'Respond':'办理').click();
    const single=button(page,en?'Submit for review':'提交审核');
    assert.ok(await single.isDisabled());
    assert.equal(await page.locator('.min-report-toolbar button').count(),1);
    assert.equal(await page.getByLabel(en?'Correction note':'整改说明',{exact:true}).count(),0);
    await page.locator('.min-correction-card').getByText(en?/Update the reports or removal plan/:/请更新报告或移除计划/).waitFor();
    if(en)assert.doesNotMatch(await page.locator('.min-decision').innerText(),/[\u3400-\u9fff]/);
  }finally{
    Object.assign(tasks[0],{state:'OPEN',can_submit:true,can_submit_with_note:false,needs_correction_note:false});
  }
}

async function correctionDeadlines(page){
  const original=tasks[0];
  try{
    tasks[0]={...original,issuance_warning:'无启用账号 · 下发邮件缺联系人'};
    detail={...tasks[0],factories:[{name:'Alpha',reports:[]}]};
    await page.evaluate(()=>window.show(['reviewer']));
    const invitation=page.locator('.min-surveys tr').filter({hasText:'Alpha'});
    await invitation.getByTitle(tasks[0].issuance_warning).waitFor();
    await button(invitation,'查看').click();
    await page.getByText(/无启用账号.*下发邮件缺联系人.*避免重复下发/).waitFor();
    for(const [dates,planStatus,remaining] of [
      [{due:'2027-01-24',plan_tracking:true,plan_due:'2026-12-13',plan_overdue:true},'移除计划逾期 1 天','逾期 1 天'],
      [{due:'2026-12-10',correction_due:'2026-12-17',plan_due:'2026-12-12',plan_overdue:true},'移除计划逾期 2 天','剩余 3 天'],
      [{due:'2026-12-10',plan_tracking:true,plan_confirmed:true,plan_due:'2026-12-17'},'已确认清零',''],
    ]){
      tasks[0]={...original,...dates,state:'REMEDIATION'};
      detail={...tasks[0],factories:[{name:'Alpha',reports:[{kind:'CMRT',id:'dated',filename:'Old.xlsx',removal_plan:'plan content',plan_due:dates.plan_due}]}]};
      await page.evaluate(()=>window.show(['reviewer']));
      const row=page.locator('.min-surveys tr').filter({hasText:'Alpha'});
      if(remaining)await row.getByText(remaining,{exact:true}).waitFor();
      else await row.getByText(/已确认清零/).waitFor();
      await button(row,'查看').click();
      const status=await page.locator('.min-file-plan').innerText();
      assert.equal(await page.locator('.min-task-info,.min-correction-card').count(),0);
      assert.ok(status.includes(planStatus));
    }
  }finally{tasks[0]=original;detail=null;}
}

async function reportReturn(page,en){
  const reason=en?'Revise this timeline':'改善周期不符合要求';
  const reports=[{id:'c1',kind:'CMRT',filename:'CMRT-1.xlsx',return_reason:reason,can_detach:true},
    {id:'c2',kind:'CMRT',filename:'CMRT-2.xlsx'},{id:'e1',kind:'EMRT',filename:'EMRT-1.xlsx'}];
  const open=async()=>{
    await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
    await button(page.locator('tr').filter({hasText:'Alpha'}),en?'Respond':'办理').click();
    await page.locator('.min-factory').waitFor();
  };
  detail={...tasks[0],state:'REMEDIATION',can_submit:false,can_submit_with_note:true,needs_correction_note:true,
    return_reason:'',return_filename:reports[0].filename,report_return_reason:reason,factories:[{name:'Alpha',reports}],
    history:[{action:'退回供应商',note:reason,at:'2026-12-13T09:00:00Z'}]};
  try{
    await open();
    const single=button(page,en?'Submit for review':'提交审核');
    assert.ok(await single.isDisabled());
    assert.equal(await single.count(),1);
    const a=await single.boundingBox(),b=await page.locator('.min-report-toolbar h2').boundingBox();
    assert.ok(a.x>b.x+b.width&&Math.abs(a.y+a.height/2-b.y-b.height/2)<5);
    const articles=page.locator('.min-slot article');
    assert.ok((await articles.nth(0).innerText()).includes(reason));
    for(const i of [1,2])assert.ok(!(await articles.nth(i).innerText()).includes(reason));
    assert.equal(await page.locator('.min-correction-card').count(),0);
    const card=page.locator('.min-correction-card');
    const generated='合规清单 Q4 新增不合规冶炼厂，请核对整改明细并更新报告';
    detail.history.unshift({action:'生成整改要求',note:generated+'。原退回意见：'+reason});
    await open();
    assert.match(await card.innerText(),en?/List Q4 identified/:/合规清单 Q4/);
    assert.ok(!(await card.innerText()).includes(reason));
    assert.ok((await articles.nth(0).innerText()).includes(reason));
    detail.history.shift();
    reports.shift();
    await open();
    assert.match(await page.locator('.min-correction-card').innerText(),/CMRT-1.xlsx/);
    assert.equal(await page.locator('.min-return-reason').count(),0);
    Object.assign(detail,{return_filename:'',report_return_reason:'',return_reason:en?'Missing documents':'整单资料不全'});
    await open();
    assert.ok((await card.innerText()).includes(detail.return_reason));
    assert.ok((await card.boundingBox()).y<(await page.locator('.min-factory').boundingBox()).y);
    assert.equal(await page.locator('.min-return-reason').count(),0);
    const rejected=en?'Provide new evidence':'请补充有效证明';
    Object.assign(detail,{return_reason:'',dispute:{state:'REJECTED'},correction_due:'2026-12-24',
      history:[{action:'生成整改要求',note:rejected},{action:'异议驳回',note:rejected},
        {action:'整改资料复验后送审',note:''},{action:'生成整改要求',note:'obsolete'}]});
    await open();
    assert.match(await page.locator('.min-response-meta').innerText(),en?/Correction due date 2026-12-24/:/整改截止日期 2026-12-24/);
    assert.match(await card.innerText(),en?/Reason for dispute rejection/:/异议驳回原因/);
    assert.equal((await card.innerText()).split(rejected).length,2);
    detail.history.unshift({action:'异议驳回',note:'Updated decision'},{action:'提出异议',note:'second dispute'});
    await open();
    assert.match(await card.innerText(),/Updated decision/);
    assert.ok(!(await card.innerText()).includes(rejected));
    detail.dispute=null;
    detail.history.unshift({action:'生成整改要求',note:generated},{action:'整改资料复验后送审',note:''});
    await open();
    assert.match(await card.innerText(),en?/List Q4 identified/:/合规清单 Q4/);
    assert.ok(!(await card.innerText()).includes(rejected));
    assert.doesNotMatch(await card.innerText(),/obsolete/);
    detail.history.unshift({action:'移除计划审核通过',note:''});
    detail.plan_tracking=true;
    await open();
    assert.doesNotMatch(await card.innerText(),/Q4|obsolete/);
  }finally{detail=null;}
}

async function trackedPlan(page,en){
  const before=tasks[0];
  tasks[0]={...before,state:'REMEDIATION',plan_tracking:true,plan_due:'2026-12-21',plan_reminder:'移除计划将在 7 天后到期',can_submit:false};
  const report={id:'active',kind:'CMRT',filename:'active.xlsx',removal_plan:'Replace the smelter before deadline',
    plan_due:tasks[0].plan_due,unlisted_cids:['CID000001'],can_detach:true};
  detail={...tasks[0],factories:[{name:'Alpha',reports:[report,{id:'other',kind:'EMRT',filename:'other.xlsx'}]}]};
  const show=()=>page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
  const row=page.locator('.min-surveys tr').filter({hasText:'Alpha'});
  try{
    await show();
    await row.getByText(en?'Corrective action':'整改中',{exact:true}).waitFor();
    await row.getByText(en?'7 days left':'剩余 7 天',{exact:true}).waitFor();
    assert.doesNotMatch(await row.innerText(),/移除计划|Removal plan/);
    assert.equal(await page.locator('.min-supplier-alert').count(),0);
    assert.ok(await row.getByRole('checkbox').isDisabled());
    await button(row,en?'Respond':'办理').click();
    assert.equal(await page.locator('.min-saved-plan').count(),0);
    await button(page,en?'View or edit plan':'查看或修改计划').click();
    await button(page,en?'Edit removal plan':'修改移除计划').waitFor();
    await page.getByText(report.removal_plan,{exact:true}).waitFor();
    assert.ok(await button(page,en?'Submit for review':'提交审核').isDisabled());
    assert.match(await page.locator('.min-plan-tracking').innerText(),/2026-12-21/);
    Object.assign(tasks[0],{plan_confirmed:true,plan_reminder:''});
    Object.assign(detail,{plan_confirmed:true,plan_reminder:''});
    await show();
    await row.getByText(en?/Clearance confirmed/:/已确认清零/).waitFor();
    await button(row,en?'View':'查看').click();
    await page.locator('.min-factory').waitFor();
    assert.equal(await page.locator('.min-slot input[type=file]').count(),0);
    assert.equal(await button(page,en?'Submit for review':'提交审核').count(),0);
    assert.equal(await button(page,en?'Edit removal plan':'修改移除计划').count(),0);
  }finally{tasks[0]=before;detail=null;}
}

async function planLayout(page){
  const before=tasks[0],previousSize=page.viewportSize();
  const reminder='2026-12-14 提醒，冶炼厂移除计划今日到期，请更新 CMRT 并重新送审。';
  tasks[0]={...before,state:'REMEDIATION',title:'QA-20261224 冲突矿产调查演练',plan_due:'2026-12-14',plan_tracking:true,
    plan_reminder:reminder,can_submit:false,report_counts:{CMRT:2,EMRT:1}};
  const submitted=[1,2,3].map((number,index)=>({
    id:'actual-'+number,kind:index===2?'EMRT':'CMRT',filename:(index===2?'EMRT':'CMRT')+'-test-report-'+number+'.xlsx',
    created:'2026-12-08T07:25:00Z',version:number,byte_size:1536000,can_detach:true,
    rows:index===2?[{verdict:'not_applicable'}]:Array.from({length:number},(_,i)=>({verdict:'unlisted',cid:'CID00000'+i})),
    ...(index===2?{}:{removal_plan:'整改内容 '+number,plan_due:tasks[0].plan_due}),
  }));
  try{
    for(const role of ['reviewer','supplier']){
      const staff=role==='reviewer';
      const reports=staff?[...submitted,{id:'private',filename:'secret-draft.xlsx',removal_plan:'秘密草稿',draft:true,kind:'CMRT'}]:
        submitted.map(({rows,...report})=>({...report,unlisted_cids:rows.filter(r=>r.verdict==='unlisted').map(r=>r.cid)}));
      detail={...tasks[0],factories:[{name:'Alpha',reports}],history:[{at:'2026-12-08T08:52:00Z',actor:'S1',action:'供应商送审'}],
        notices:staff?[{id:'notice',status:'待投递',kind:'矿产调查退回'},
          {id:'upcoming',status:'已投递',kind:'到期前提醒',reminder:false},
          ...['first','copy'].map(id=>({id,status:'已投递',kind:'矿产调查催办',reminder:true,round:1})),
          {id:'retry',status:'发送失败',kind:'矿产调查催办',reminder:true,round:2}]:[]};
      await page.evaluate(role=>window.show([role]),role);
      const row=page.locator('.min-surveys tr').filter({hasText:'Alpha'});
      await row.getByText('整改中',{exact:true}).waitFor();
      assert.doesNotMatch(await row.innerText(),/今日到期|更新 CMRT/);
      await button(row,staff?'查看':'办理').click();
      await page.locator('.min-task-heading h2').getByText('冲突矿产调查演练',{exact:true}).waitFor();
      const plan=page.locator('.min-correction-card');
      assert.equal(await plan.count(),staff?0:1);
      assert.equal(await page.locator('.min-saved-plan').count(),0);
      assert.equal(await page.locator('.min-document').count(),3);
      assert.equal(await page.locator('.min-report-unlisted').count(),2);
      const logs=page.locator('.min-task-logs');
      assert.equal(await logs.locator('details[open]').count(),0);
      if(staff){
        assert.equal(await page.locator('.min-file-plan').filter({hasText:'移除计划今日到期'}).count(),2);
        assert.equal(await button(page,'查看计划').count(),2);
        assert.equal(await button(page,'查看明细').count(),3);
        await logs.getByText('1 条待投递').waitFor();
        await logs.getByText('通知记录').click();
        await logs.getByText(/已发送催办 1 次/).waitFor();
        await logs.getByText('通知记录').click();
      }else{
        assert.equal(await button(page,'删除').count(),3);
        assert.equal(await button(page,'修改移除计划').count(),0);
        assert.equal(await button(page,'查看明细').count(),0);
        assert.equal(await logs.getByText('通知记录').count(),0);
      }
      await page.setViewportSize({width:390,height:820});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(staff){
        await button(page,'查看计划').last().click();
        await page.locator('.min-document').nth(1).getByText('整改内容 2').waitFor();
        await page.getByText('提交时间 26-12-08 16:52').waitFor();
        assert.equal(await page.getByText('整改内容 1').count(),0);
      }else{
        await button(plan,'查看或修改计划').click();
        await plan.getByText('整改内容 2').waitFor();
      }
      if(!staff){
        await button(plan,'修改移除计划').last().click();
        const dialog=page.locator('.min-plan-dialog');
        await dialog.getByText(/CMRT-test-report-2.xlsx/).waitFor();
        await page.keyboard.press('Escape');
      }
      assert.doesNotMatch(await page.locator('.min-task-view').innerText(),/secret-draft|秘密草稿/);
      await logs.getByText('办理记录').click();
      await logs.getByText(/供应商送审/).waitFor();
      await page.setViewportSize(previousSize);
    }
  }finally{tasks[0]=before;detail=null;await page.setViewportSize(previousSize);}
}

async function overdueReport(page,en){
  const report={id:'late',kind:'CMRT',filename:'overdue.xlsx',can_resume_plan:true,
    removal_plan:'Replace source by deadline',plan_due:'2026-12-13'};
  detail={...tasks[0],state:'REMEDIATION',resume_required:true,plan_overdue:true,
    plan_due:report.plan_due,can_submit:false,needs_plan:true,server_today:'2026-12-15',
    factories:[{name:'Alpha',reports:[report,{id:'other',kind:'EMRT',filename:'other.xlsx'}]}]};
  try{
    await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
    await button(page.locator('tr').filter({hasText:'Alpha'}),en?'Respond':'办理').click();
    await page.getByText(en?'Unlisted smelters to address':'待处理未收录冶炼厂',{exact:true}).waitFor();
    await page.getByText(en?'2 days overdue':'逾期 2 天',{exact:true}).waitFor();
    const resume=button(page,en?'Update report for removal plan':'按移除计划更新报告');
    assert.equal(await resume.count(),1);
    assert.match(await resume.locator('xpath=ancestor::article').innerText(),/overdue.xlsx/);
    assert.equal(await page.locator('.min-slot input[type=file]').count(),0);
    assert.equal(await button(page,en?'Submit for review':'提交审核').count(),0);
  }finally{detail=null;}
}

async function removalPlans(page,en){
  const rows=Array.from({length:26},(_,i)=>({metal:'Tin',cid:'CID0000'+String(i).padStart(2,'0'),verdict:i?'compliant':'unlisted'}));
  rows.push({metal:'Gold',cid:'CID000000',verdict:'unlisted'},{name:'Missing ID',cid:'',verdict:'unlisted'});
  if(!en)rows.push({metal:'Tin',cid:'CID900001',verdict:'noncompliant'});
  const report={kind:'CMRT',id:'needs-plan',filename:'Report-2.xlsx',unlisted_cids:['CID000000','CID000000',''],
    unlisted_scope:'snapshot-id',needs_plan:true,draft:true};
  const reports=[{kind:'CMRT',id:'other',filename:'Report-1.xlsx',unlisted_cids:[]},{kind:'EMRT',id:'emrt',filename:'EMRT.xlsx'}];
  const open=()=>button(page.locator('tr').filter({hasText:'Alpha'}),en?'Respond':'办理').click();
  const lang=en?'en':'zh',dialog=page.locator('.min-plan-dialog');
  detail={...tasks[0],server_today:'2026-12-15',upload:report,factories:[{name:'Alpha',reports}]};
  const plan=en?'Our purchasing team will replace all listed smelters within 30 days.':'采购部将在 30 天内移除所有未收录冶炼厂并更新报告。';
  try{
    await page.evaluate(lang=>window.show(['supplier',lang]),lang);
    await open();
    const cmrt=page.locator('.min-slot').filter({has:page.getByRole('heading',{name:'CMRT',exact:true})});
    await cmrt.waitFor();
    assert.equal(await cmrt.locator('input[type=file]').count(),1);
    assert.equal(await button(cmrt,en?'Add another report':'增加同类报告').count(),0);
    assert.equal(await cmrt.locator('input[type=file]').count(),1);
    await cmrt.locator('input[multiple]').setInputFiles(file);
    await dialog.waitFor();
    assert.equal(await dialog.locator('li').count(),3);
    assert.equal(await dialog.getByText('CID000000',{exact:true}).count(),2);
    await dialog.getByText(en?'Missing CID':'缺少 CID',{exact:true}).waitFor();
    if(en)assert.doesNotMatch(await dialog.innerText(),/[\u3400-\u9fff]/);
    assert.equal(await dialog.getByText('CID900001').count(),0);
    await button(dialog,en?'Close':'关闭').click();
    await dialog.waitFor({state:'hidden'});
    const submit=button(page,en?'Submit for review':'提交审核');
    assert.ok(await submit.isDisabled());
    await button(page,en?/^Review and resolve/:/^查看并处理/).click();
    await page.keyboard.press('Escape');
    await dialog.waitFor({state:'hidden'});
    assert.equal(await cmrt.locator('input[multiple]').count(),1);
    assert.equal(await cmrt.locator('article input[type=file]').count(),0);
    const article=page.locator('.min-slot article').filter({hasText:'Report-2.xlsx'});
    assert.equal(await page.locator('.min-slot table,.min-slot summary').count(),0);
    await button(article,en?'Resolve unlisted entries':'处理未收录项').click();
    await button(dialog,en?'Provide a smelter removal plan':'提供不合规冶炼厂移除计划').click();
    const save=button(dialog,en?'Save removal plan':'保存移除计划');
    assert.ok(await save.isDisabled());
    await dialog.locator('textarea').fill('invalid invalid');
    assert.ok(await save.isDisabled());
    const due=dialog.locator('input[type=date]');
    assert.equal(await due.getAttribute('min'),detail.server_today);
    await due.fill('2026-12-14');
    assert.ok(await save.isDisabled());
    await due.fill(detail.server_today);
    assert.ok(await save.isEnabled());
    await due.fill('2027-01-05');
    await save.click();
    await dialog.getByRole('alert').waitFor();
    await dialog.locator('textarea').fill(plan);
    await save.click();
    await dialog.waitFor({state:'hidden'});
    await article.getByText(plan).waitFor();
    assert.deepEqual(requests.at(-1).body,{file_id:report.id,plan,plan_due:'2027-01-05',unlisted_scope:'snapshot-id'});
    await article.getByText(/2027-01-05/).waitFor();
    await button(article,en?'Edit removal plan':'修改移除计划').waitFor();
    assert.ok(await submit.isEnabled());
    tasks[0].needs_plan=true;tasks[0].unlisted_count=2;
    await page.evaluate(lang=>window.show(['supplier',lang]),lang);
    const row=page.locator('.min-surveys tr').filter({hasText:'Alpha'});
    await row.getByText(en?'Awaiting response':'待填报',{exact:true}).waitFor();
    assert.doesNotMatch(await row.innerText(),/待处理未收录|Unlisted smelters to address/);
    assert.ok(await row.getByRole('checkbox').isDisabled());
    delete tasks[0].needs_plan;delete tasks[0].unlisted_count;
    detail.state='SUBMITTED';report.draft=false;report.rows=rows;
    await page.evaluate(()=>window.show(['reviewer']));
    await button(page.locator('tr').filter({hasText:'Alpha'}),'查看').click();
    await button(article,'查看计划').click();
    await article.getByText(plan).waitFor();
    await article.getByText('整改完成时间 2027-01-05').waitFor();
    await button(article,'查看明细').click();
    await article.locator('tr.min-overdue').first().waitFor();
    await button(article,'第 2 页').click();
    assert.equal(await article.locator('tr.min-overdue').count(),en?2:3);
    assert.equal(await dialog.count(),0);
  }finally{detail=null;delete tasks[0].needs_plan;}
}

async function replaceUnlisted(page){
  const previousSize=page.viewportSize(),dialog=page.locator('.min-plan-dialog');
  const uploads=[],uploadPattern='**/api/minerals/tasks/'+tasks[0].id+'/upload*',listPattern='**/api/minerals/tasks?*';
  const list=route=>route.fulfill({json:{items:tasks,total:3,page:1,state_counts:{all:3,REMEDIATION:1}}});
  const reports=[{kind:'CMRT',id:'old',filename:'old.xlsx',draft:true,needs_plan:true,unlisted_scope:'old',
    unlisted_cids:Array.from({length:9},(_,i)=>'CID10000'+i)},
    {kind:'CMRT',id:'other',filename:'unchanged.xlsx'},{kind:'EMRT',id:'e',filename:'EMRT.xlsx',not_applicable:true,smelter_count:0}];
  detail={...tasks[0],server_today:'2026-12-15',can_submit:false,needs_plan:true,factories:[{name:'Alpha',reports}]};
  const upload=route=>{
    uploads.push(route.request().postDataBuffer().toString());
    if(uploads.length===1)return route.fulfill({status:400,json:{error:'invalid file'}});
    const clean=uploads.length===3;
    reports[0]={...reports[0],id:clean?'clean':'rev',filename:clean?'clean.xlsx':'a.xls',unlisted_scope:clean?'clean':'rev',
      unlisted_cids:clean?[]:['CID200001'],not_applicable:clean,needs_plan:!clean};
    detail.can_submit=clean;
    detail.needs_plan=!clean;
    return route.fulfill({json:{id:reports[0].id}});
  };
  async function replace(name){
    const [picker]=await Promise.all([page.waitForEvent('filechooser'),button(dialog,'重新上传报告').click()]);
    await picker.setFiles({...file,name});
  }
  await page.route(listPattern,list);
  await page.route(uploadPattern,upload);
  try{
    await page.setViewportSize({width:390,height:550});
    await page.evaluate(()=>window.show(['supplier']));
    await page.locator('.min-correction-count').filter({hasText:'1'}).waitFor();
    await button(page.locator('tr').filter({hasText:'Alpha'}),'办理').click();
    await button(dialog,'提供不合规冶炼厂移除计划').click();
    const save=button(dialog,'保存移除计划');
    await save.scrollIntoViewIfNeeded();
    assert.ok(await dialog.locator('.min-plan-body').evaluate(el=>el.scrollHeight>el.clientHeight));
    const box=await save.boundingBox(),bounds=await dialog.boundingBox();
    assert.ok(box.y>=bounds.y&&box.y+box.height<=bounds.y+bounds.height);
    assert.equal(await dialog.locator('input[type=file]').getAttribute('accept'),'.xls,.xlsx');
    await replace('bad.xls');
    await dialog.getByRole('alert').waitFor();
    assert.equal(await dialog.locator('li').count(),9);
    await replace('a.xls');
    await dialog.getByText('CID200001').waitFor();
    assert.equal(await dialog.locator('li').count(),1);
    assert.match(uploads[1],/name="replace_id"\r\n\r\nold\r\n/);
    assert.match(uploads[1],/name="factory"\r\n\r\nAlpha\r\n/);
    assert.match(uploads[1],/name="kind"\r\n\r\nCMRT\r\n/);
    assert.match(uploads[1],/filename="a.xls"/);
    assert.ok(await button(page,'提交审核').isDisabled());
    await replace('clean.xlsx');
    await dialog.waitFor({state:'hidden'});
    await page.getByText(/可提交审核/).waitFor();
    assert.match(uploads[2],/name="replace_id"\r\n\r\nrev\r\n/);
    assert.equal(await page.locator('.min-status-tag').filter({hasText:'无（不涉及） · 0 条'}).count(),2);
    assert.equal(await page.locator('.min-document').filter({hasText:'unchanged.xlsx'}).count(),1);
    assert.ok(await button(page,'提交审核').isEnabled());
  }finally{
    detail=null;
    await page.unroute(uploadPattern,upload);
    await page.unroute(listPattern,list);
    await page.setViewportSize(previousSize);
  }
}

async function resizeSurveyTable(page){
  const prior=tasks[0].factories[0];
  tasks[0].factories[0]='Manufacturer annual conflict mineral review and supplemental documentation for the 2027 reporting period';
  try{
    await page.evaluate(()=>window.show(['supplier','en']));
    const t=page.locator('.min-surveys'),grip=t.getByRole('separator',{name:'Resize column Manufacturer',exact:true});
    await grip.waitFor();
    assert.equal(await t.locator('th').first().getByRole('separator').count(),0);
    assert.equal(await t.locator('th').last().getByRole('separator').count(),0);
    const initial=await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width);
    assert.ok(initial>150);
    await grip.scrollIntoViewIfNeeded();
    const rect=await grip.boundingBox(),x=rect.x+rect.width/2,y=rect.y+rect.height/2;
    await page.mouse.move(x,y);await page.mouse.down();
    await page.mouse.move(x-initial+125,y,{steps:8});await page.mouse.up();
    const width=await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width);
    assert.ok(width<initial-20,`Width was ${initial}, now ${width}`);
    const cell=t.getByRole('cell',{name:tasks[0].factories[0],exact:true});
    await cell.hover();
    await page.getByRole('tooltip').filter({hasText:tasks[0].factories[0]}).waitFor();
    const hidden=await cell.evaluate(td=>getComputedStyle(td).whiteSpace==='nowrap'&&td.scrollWidth>td.clientWidth);
    assert.ok(hidden);
    await page.keyboard.press('Escape');
    await page.getByRole('tooltip').waitFor({state:'hidden'});
    await page.evaluate(()=>window.show(['supplier','en']));
    await grip.waitFor();
    assert.ok(Math.abs((await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width))-width)<3);
    await grip.press('Home');
    assert.ok((await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width))>width+15);
  }finally{tasks[0].factories[0]=prior;}
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  const server=createServer((request,response)=>{
    if(![productFile('single'),productFile('batch')].includes(request.url))return response.writeHead(404).end();
    response.writeHead(200,{'Content-Type':'application/octet-stream','Content-Disposition':'attachment; filename="product.xlsx"'}).end(file.buffer);
  });
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const page=await browser.newPage({viewport:{width:1520,height:870}});
    const errors=[];
    page.setDefaultTimeout(4500);
    page.on('pageerror',err=>{errors.push(err.message);console.error(err);});
    page.on('dialog',dialog=>{lastConfirmation=dialog.message();if(dismissNext){dismissNext=false;return dialog.dismiss();}return dialog.accept();});
    await page.route('**/*',route=>{try{return reply(route);}catch(err){errors.push(err.message);console.error(err);return route.abort();}});
    await page.goto('http://127.0.0.1:'+server.address().port+'/');
    await page.addStyleTag({content:assets.find(file=>file.path.endsWith('.css')).text});
    await page.addScriptTag({content:assets.find(file=>file.path.endsWith('.js')).text});
    await employee(page);
    await employeeIqc(page);
    await filteredRecipients(page);
    await employeeReports(page);
    await correctionDeadlines(page);
    await statistics(page);
    await employeeTaskShortcut(browser);
    await pendingSurveys(page,false);
    await pendingSurveys(page,true);
    await drafts(page,false);
    await drafts(page,true);
    await respond(page,false);
    await respond(page,true);
    await replaceWhileReady(page);
    await correctiveReports(page,false);
    await correctiveReports(page,true);
    await reportReturn(page,false);
    await reportReturn(page,true);
    await trackedPlan(page,false);
    await trackedPlan(page,true);
    await planLayout(page);
    await overdueReport(page,false);
    await overdueReport(page,true);
    await removalPlans(page,false);
    await removalPlans(page,true);
    await replaceUnlisted(page);
    await resizeSurveyTable(page);
    assert.deepEqual(errors,[]);
    console.log('Mineral survey browser checks passed');
  }finally{server.close();await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
