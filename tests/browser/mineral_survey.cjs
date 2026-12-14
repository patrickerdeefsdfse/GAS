// Offline contract test for the conflict mineral workspaces, with synthetic data only.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const assets=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import MineralInvestigations from './MineralInvestigations';
  import './style.css';
  const root=createRoot(document.getElementById('root'));
  let serial=0;
  window.show=([role,lang='zh'])=>root.render(
    <Context.Provider key={++serial} value={{data:{today:'2026-12-14',user:{role,name:'offline'}}}}>
      <SupplierLanguage.Provider value={lang}><MineralInvestigations/></SupplierLanguage.Provider>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'mineral.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

const supplier={code:'S1',name:'Synthetic Co',emails:[],factories:['Alpha','Beta','Delta','Echo','Foxtrot'],erp_factories:['Other']};
const next={code:'S2',name:'Synthetic Two',emails:[],factories:['Alpha','Other']};
const tasks=['Alpha','Beta','Gamma'].map((name,index)=>({
  id:String(index+1).repeat(32),title:'Trial',supplier:'S1',supplier_name:supplier.name,year:2026,due:'2027-01-01',
  state:'OPEN',factories:[name],can_submit:index<2,
}));
const file={name:'模板 A.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from('synthetic-workbook')};
const requests=[];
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
    if(routePath==='/tasks')return ok({items:tasks,total:3,page:1});
    if(routePath==='/suppliers'){
      assert.equal(url.searchParams.get('by'),'factory');
      return ok({items:[supplier,next]});
    }
    if(routePath==='/resources')return ok({items:[
      {id:'current',kind:'RMAP',version:'new',active:1,filename:'current.xlsx'},
      {id:'old',kind:'RMAP',version:'old',active:0,filename:'old.xlsx'},
    ]});
    if(routePath==='/tasks/'+tasks[0].id)return ok({...tasks[0],factories:[{name:'Alpha',reports:[
      {kind:'CMRT',id:'old-cmrt',filename:'CMRT.xlsx',rows:[]},
      {kind:'EMRT',id:'old-emrt',filename:'EMRT.xlsx',rows:[]},
    ]}]});
    if(routePath==='/tasks/'+tasks[2].id)return ok({...tasks[2],factories:[{name:'Gamma',reports:[]}],remaining:1});
  }
  if(req.method()==='POST'){
    const multipart=req.headers()['content-type'].startsWith('multipart/form-data');
    if(multipart){
      assert.equal(url.searchParams.get('filename'),file.name);
      assert.equal(url.searchParams.get('size'),String(file.buffer.length));
      assert.ok(req.postDataBuffer().includes(file.buffer));
    }
    requests.push({path:routePath,body:multipart?req.postDataBuffer().toString():req.postDataJSON()});
    if(routePath==='/suppliers/preview')return ok({items:[supplier],issues:[{row:3,code:'X',reason:'无匹配记录'}],total_rows:3,duplicate_count:1,invalid_count:1,valid_count:1});
    if(routePath==='/tasks')return ok({count:6});
    if(routePath==='/resources/old/retire'||routePath==='/resources')return ok({ok:true});
    if(routePath==='/tasks/batch-submit')return ok({count:2});
    if(routePath==='/tasks/'+tasks[0].id+'/decision')return ok({ok:true});
    if(routePath==='/tasks/'+tasks[0].id+'/upload'){
      replacementStarted();
      return replacementResponse.then(()=>ok({ok:true}));
    }
    if(routePath==='/tasks/'+tasks[2].id+'/upload')return route.fulfill({status:400,json:{error:'文件仍为密文'}});
  }
  throw Error(routePath);
}

async function replaceWhileReady(page){
  await page.evaluate(()=>window.show(['supplier','en']));
  await button(page.locator('tr').filter({hasText:'Alpha'}),'Respond').click();
  const submit=button(page,'Submit for review');
  assert.ok(await submit.isEnabled());
  await page.locator('.min-slot article input[type=file]').first().setInputFiles(file);
  await replacementReady;
  try{
    assert.ok(await submit.isDisabled());
    assert.ok(await page.locator('.min-slot input[type=file]').last().isDisabled());
    assert.match(requests.at(-1).body,/name="replace_id"\s+old-cmrt/);
  }finally{releaseReplacement();}
  await page.getByText('Reports uploaded and parsed.').waitFor();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('button')).some(b=>b.innerText==='Submit for review'&&!b.disabled));
}

async function employee(page){
  await page.evaluate(()=>window.show(['reviewer']));
  await button(page,'发起调查').click();
  await page.locator('[name=title]').fill('Test survey');
  assert.equal(await page.getByText('下载供应商编码模板').getAttribute('href'),'/api/minerals/supplier-template.xlsx');
  await page.locator('input[type=file]').setInputFiles(file);
  await page.getByText('无匹配记录').waitFor();
  assert.equal(requests.length,1);
  await button(page,'加入匹配的供应商').click();
  const selected=page.locator('.min-selected');
  const expanded=selected.locator('details').first();
  assert.equal(await expanded.getAttribute('open'),null);
  await expanded.locator('summary').click();
  assert.equal(await selected.locator(':checked').count(),5);
  assert.ok(!await selected.getByLabel('Other').isChecked());
  await button(page,'按原厂查找').click();
  await page.getByLabel('搜索原厂').fill('Alpha');
  await button(page,'加入本次查询结果').click();
  await button(page,/^下发调查/).click();
  await button(page,'查看调查台账').waitFor();
  assert.deepEqual(requests.at(-1).body.suppliers,[
    {code:'S1',factories:supplier.factories},{code:'S2',factories:['Alpha']},
  ]);
  await button(page,'模板与合规清单').click();
  await button(page,'删除旧版').click();
  await page.getByText('已删除历史版本',{exact:false}).waitFor();
  assert.equal(requests.at(-1).path,'/resources/old/retire');
  await page.locator('[name=version]').fill('test');
  await page.locator('input[type=file]').setInputFiles(file);
  await button(page,'发布版本').click();
  await page.getByText('已保存。',{exact:true}).waitFor();
  assert.equal(requests.at(-1).path,'/resources');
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
  await button(table.locator('tr').filter({hasText:'Gamma'}),en?'Respond':'办理').click();
  await page.locator('.min-slot input[type=file]').first().setInputFiles(file);
  await page.getByRole('alert').filter({hasText:en?'still encrypted':'仍处于加密状态'}).waitFor();
  assert.equal(requests.at(-1).path,'/tasks/'+tasks[2].id+'/upload');
  assert.match(requests.at(-1).body,/name="factory"\s+Gamma/);
  assert.match(requests.at(-1).body,/name="kind"\s+CMRT/);
}

async function correctiveNotes(page,en){
  Object.assign(tasks[0],{state:'REMEDIATION',can_submit:false,needs_correction_note:true,can_submit_with_note:true});
  const note=en?'Verified the manufacturer response today.':'已向原厂核实，原资料仍然有效。';
  try{
    await page.evaluate(lang=>window.show(['supplier',lang]),en?'en':'zh');
    await page.locator('.min-batch input[type=checkbox]').check();
    const send=button(page,en?/^Submit selected/:/^提交已选/);
    assert.ok(await send.isDisabled());
    await page.locator('.min-batch textarea').fill(note);
    await send.click();
    await page.locator('.supplier-success').filter({hasText:'2'}).waitFor();
    assert.deepEqual(requests.at(-1).body,{ids:[tasks[0].id,tasks[1].id],note});
    await button(page.locator('tr').filter({hasText:'Alpha'}),en?'Respond':'办理').click();
    const single=button(page,en?'Submit for review':'提交审核');
    assert.ok(await single.isDisabled());
    await page.getByLabel(en?'Correction note':'整改说明',{exact:true}).fill(note);
    await single.click();
    await page.getByText(en?'Saved.':'已保存。',{exact:true}).waitFor();
    assert.deepEqual(requests.at(-1).body,{action:'submit',note});
    if(en)assert.doesNotMatch(await page.locator('.min-decision').innerText(),/[\u3400-\u9fff]/);
  }finally{
    Object.assign(tasks[0],{state:'OPEN',can_submit:true,can_submit_with_note:false,needs_correction_note:false});
  }
}

async function resizeSurveyTable(page){
  const prior=tasks[0].title;
  tasks[0].title='Manufacturer annual conflict mineral review and supplemental documentation for the 2027 reporting period';
  try{
    await page.evaluate(()=>window.show(['supplier','en']));
    const t=page.locator('.min-surveys'),grip=t.getByRole('separator',{name:'Resize column Survey title',exact:true});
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
    const cell=t.getByRole('cell',{name:tasks[0].title,exact:true});
    await cell.hover();
    await page.getByRole('tooltip').filter({hasText:tasks[0].title}).waitFor();
    const hidden=await cell.evaluate(td=>getComputedStyle(td).whiteSpace==='nowrap'&&td.scrollWidth>td.clientWidth);
    assert.ok(hidden);
    await page.keyboard.press('Escape');
    await page.getByRole('tooltip').waitFor({state:'hidden'});
    await page.evaluate(()=>window.show(['supplier','en']));
    await grip.waitFor();
    assert.ok(Math.abs((await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width))-width)<3);
    await grip.press('Home');
    assert.ok((await grip.locator('..').evaluate(h=>h.getBoundingClientRect().width))>width+15);
  }finally{tasks[0].title=prior;}
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1520,height:870}});
    const errors=[];
    page.setDefaultTimeout(4500);
    page.on('pageerror',err=>{errors.push(err.message);console.error(err);});
    page.on('dialog',dialog=>dialog.accept());
    await page.route('**/*',route=>{try{return reply(route);}catch(err){errors.push(err.message);console.error(err);return route.abort();}});
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:assets.find(file=>file.path.endsWith('.css')).text});
    await page.addScriptTag({content:assets.find(file=>file.path.endsWith('.js')).text});
    await employee(page);
    await respond(page,false);
    await respond(page,true);
    await replaceWhileReady(page);
    await correctiveNotes(page,false);
    await correctiveNotes(page,true);
    await resizeSurveyTable(page);
    assert.deepEqual(errors,[]);
    console.log('Mineral survey browser checks passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
