// Isolated interaction checks. All accounts, responses and uploads are synthetic.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const assets=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  import RdConfig from './RdConfig';
  createRoot(document.getElementById('root')).render(
    <Context.Provider value={{data:{user:{name:'reviewer',role:'reviewer'}}}}>
      <div className="page"><RdConfig/></div>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'rd.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const base='/api/admin/rd-config';
const staff=['测试甲','测试乙','测试丙'].map((display_name,i)=>({display_name,employee:'M0000000'+(i+1),available:true}));
const [a,b,c]=staff.map(p=>p.employee);
const data={revision:'1',employees:staff,owners:staff.slice(0,2),
  categories:[{id:'c1',code:'0021',category:'电容',owner:a},{id:'c2',code:'0021',category:'开关',owner:b},
              {id:'c3',code:'19999',category:'备用物料',owner:''},
              ...Array.from({length:25},(_,i)=>({id:'c'+(i+4),code:String(i+1234),category:'外购零件 '+(i+1),owner:a}))]};
let last,conflict=false,applied=false;
async function respond(route){
  const req=route.request(),url=new URL(req.url());
  const ok=json=>route.fulfill({json});
  if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
  if(url.pathname===base+'/match'){
    assert.equal(url.searchParams.get('item'),'R0021-A');
    return ok({assigned:true,owner:a,display_name:'测试甲',code:'0021',category:'电容',source:'ERP',message:'已匹配'});
  }
  if(req.method()==='GET'&&url.pathname===base)return ok(data);
  assert.equal(req.headers()['x-workbench'],'1');
  if(url.pathname===base+'/import'){
    const text=req.postDataBuffer().toString();
    assert.equal(url.searchParams.get('filename'),'分工.xlsx');
    assert.match(text,/name="file"/);
    assert.ok(text.includes('name="revision"\r\n\r\n'+data.revision));
    if(text.includes('name="apply"\r\n\r\n0'))return ok({added:3,updated:4,owners_added:1,unchanged:50});
    assert.match(text,/name="apply"\s+1/);
    applied=true;
    return ok(data);
  }
  assert.equal(url.pathname,base);
  const arg=last=req.postDataJSON();
  assert.equal(arg.revision,data.revision);
  if(conflict)return route.fulfill({status:409,json:{error:'配置已变化，请刷新配置。'}});
  data.revision=String(Number(data.revision)+1);
  switch(arg.action){
    case 'save_category':
      if(!arg.id)data.categories.unshift({...arg,id:'c99'});
      else Object.assign(data.categories.find(r=>r.id===arg.id),arg);
      break;
    case 'delete_category':data.categories=data.categories.filter(r=>r.id!==arg.id);break;
    case 'assign':data.categories.forEach(r=>{if(arg.ids.includes(r.id))r.owner=arg.owner;});break;
    case 'save_owner':data.owners.push({...arg,available:true});break;
    case 'delete_owner':
      data.owners=data.owners.filter(p=>p.employee!==arg.employee);
      data.categories.forEach(r=>{if(r.owner===arg.employee)r.owner=arg.transfer_to;});
      break;
    default:throw Error('Unknown operation');
  }
  return ok(data);
}
const button=(scope,name)=>scope.getByRole('button',{name,exact:typeof name==='string'});
async function check(page){
  const dialog=page.locator('dialog.rd-dialog');
  async function submit(text='保存'){
    await button(dialog,text).click();
    await dialog.waitFor({state:'hidden'});
  }
  const screenshot=async name=>{
    if(process.env.GPM_RD_SCREENSHOTS)await page.screenshot({path:path.join(process.env.GPM_RD_SCREENSHOTS,name+'.png')});
  };
  await page.locator('td').getByText('需匹配名称',{exact:true}).first().waitFor();
  await screenshot('rd-list');
  await button(page,'按料号试查').click();
  await dialog.getByLabel('物料编码').fill('R0021-A');
  await button(dialog,'查询').click();
  await dialog.getByText('测试甲 · '+a).waitFor();
  await page.keyboard.press('Escape');
  await button(page,'筛选分类代码').click();
  await page.getByRole('searchbox',{name:/筛选关键词/}).fill('0021');
  await page.keyboard.press('Enter');
  await button(page,'全选筛选结果').click();
  await button(page,'批量调整负责人（2）').click();
  assert.ok(await button(dialog,'保存').isDisabled());
  await dialog.getByRole('combobox',{name:'负责人'}).selectOption(b);
  await submit();
  assert.deepEqual(last.ids,['c1','c2']);assert.equal(last.owner,b);
  assert.equal(data.categories[2].owner,'');
  await button(page,/^负责人 /).click();
  await button(page,'查看测试乙的 2 个类别').click();
  await page.getByText('正在查看',{exact:false}).waitFor();
  assert.equal(await page.locator('tbody tr').count(),2);
  await button(page,'查看全部类别').click();
  await button(page,/^负责人 /).click();
  await button(page,'新增负责人').click();
  await dialog.getByLabel('从员工名录选择').selectOption(c);
  assert.equal(await dialog.getByLabel('姓名').inputValue(),'测试丙');
  await submit();
  assert.equal(last.employee,c);
  await button(page.locator('tr').filter({hasText:'测试乙'}),'移除').click();
  assert.ok(await button(dialog,'移除负责人').isDisabled());
  await dialog.getByLabel('交接给').selectOption(c);
  await submit('移除负责人');
  assert.equal(last.transfer_to,c);
  await button(page,/^类别分工/).click();
  await button(page,'新增类别').click();
  await dialog.getByLabel('分类代码').fill('0199');
  await dialog.getByLabel('分类名称').fill('端子');
  await dialog.getByRole('combobox',{name:'负责人'}).selectOption(c);
  await submit();
  assert.equal(last.code,'0199');
  const terminal=page.locator('tr').filter({hasText:'端子'});
  await button(terminal,'编辑').click();
  await dialog.getByLabel('分类代码').fill('0230');
  await screenshot('rd-edit');
  await submit();
  assert.equal(last.id,'c99');assert.equal(last.code,'0230');
  await button(terminal,'删除').click();
  await button(dialog,'取消').click();
  assert.equal(data.categories.length,29);
  await button(terminal,'删除').click();
  await submit('删除类别');
  assert.equal(data.categories.length,28);
  await button(page,'导入分工表').click();
  assert.equal(await dialog.getByRole('link').getAttribute('href'),base+'/export.xlsx');
  await dialog.locator('input[type=file]').setInputFiles({name:'分工.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from('demo')});
  await button(dialog,'预览导入').click();
  await dialog.getByText(/新增 3 个类别/).waitFor();
  assert.equal(applied,false);
  await submit('确认导入');
  assert.equal(applied,true);
  await page.setViewportSize({width:375,height:780});
  await button(page,'按列筛选').waitFor();
  await screenshot('rd-mobile');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  conflict=true;
  await button(page,'编辑').first().click();
  await button(dialog,'保存').click();
  await dialog.getByRole('alert').filter({hasText:'请刷新配置'}).waitFor();
  await button(dialog,'取消').click();
}
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1190,height:850}});
    page.setDefaultTimeout(4500);
    const errors=[];
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',route=>respond(route).catch(e=>{errors.push(e.message);console.error(e);return route.abort();}));
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:assets.find(a=>a.path.endsWith('.css')).text});
    await page.addScriptTag({content:assets.find(a=>a.path.endsWith('.js')).text});
    await check(page);
    assert.deepEqual(errors,[]);
    console.log('R&D configuration browser checks passed');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
