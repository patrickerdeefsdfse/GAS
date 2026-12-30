// Offline archive regression on the real employee and supplier components.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');

const contents=`
import React from 'react';
import {createRoot} from 'react-dom/client';
import {Context} from './ui';
import {Archive} from './Archive';
import './style.css';
import './role-readability.css';
const root=createRoot(document.getElementById('root'));
window.show=(role,detail)=>{
  const data={user:{role,name:'offline-'+role,supplier:role==='supplier'?'TEST-01':''},today:'2026-12-17',
    tasks:[],materials:[detail.material],chemicals:[]};
  root.render(<Context.Provider key={role} value={{data,refresh:async()=>{},open:()=>{}}}>
    <Archive detail={detail}/>
  </Context.Provider>);
};`;

function archive(){
  const msds={kind:'MSDS',sha:'a'.repeat(64),issued:'2026-01-10',expires:'2031-01-10',filename:'safety.pdf'};
  const rohs={kind:'TEST',issuer:'Lab',values_json:'{"Pb":"ND"}'};
  // The API withholds deleted revisions from reports, retaining employee-only
  // audit snapshots separately. Revision 4 carries the earlier MSDS unchanged.
  return {
    material:{id:'MAT-01',revision:4,state:'PUBLISHED',name:'Example',model:'A1',class:'金属',
      supplier:'TEST-01',supplier_name:'Example Company',maker:'Example Company'},
    review_events:[
      {action:'审核通过',revision:1,actor:'审核员',note:'AI 建议已核实'},
      {action:'审核通过',revision:4,actor:'GPM自动审核',automatic:true}
    ],
    links:[],composition:[{revision:4,cas:'7440-50-8',ppm:1000000,name_en:'Copper'}],
    reports:[
      {...rohs,id:42,revision:4,sha:'c'.repeat(64),number:'NO-NEW',filename:'new.pdf',issued:'2026-12-02',expires:'2027-12-01'},
      {...msds,id:41,revision:4},
      {...msds,id:11,revision:1},
      {...rohs,id:12,revision:1,sha:'b'.repeat(64),number:'NO-OLD',filename:'old.pdf',issued:'2025-12-02',expires:'2026-12-01'},
    ],
    discarded_drafts:[2,3].map(revision=>({revision,events:[],attachments:[],
      reports:[{id:10*revision,kind:'TEST',filename:'discarded-'+revision+'.pdf'}]})),
    additional_files:[{slot:'primary',kind:'TEST',revision:4,filename:'replaced.pdf',sha:'d'.repeat(64)},
      {slot:'extra-1',kind:'MSDS',revision:4,version:1,sha:'e'.repeat(64),filename:'deleted.pdf'},
      {slot:'extra-1',kind:'MSDS',revision:4,version:2,sha:null,filename:'deleted.pdf'}]
  };
}

const identities={
  12:{supplier_name:'Supplier A',sample_name:'Example',material_name:'Copper',sample_model:'M1'},
  42:{supplier_name:'Supplier B',sample_name:'Example',material_name:'Tin',sample_model:'M2'},
};
const tableValues=table=>table.locator('tbody tr').evaluateAll(rows=>rows.map(row=>
  [...row.querySelectorAll('td .table-value')].map(cell=>cell.textContent.trim())));

async function verify(page,role,requests){
  const detail=archive();
  detail.review_events[0].actor=null;
  if(role==='reviewer'){
    Object.assign(detail.review_events[0],{actor:'iam:M0088101',actor_name:'陈明'});
    detail.review_events.unshift({action:'提交审核',revision:1,actor:'530224'},
      {action:'审核退回',revision:1,actor:'iam:M0088102'});
  }
  await page.evaluate(([role,detail])=>window.show(role,detail),[role,detail]);
  const panel=page.locator('section.panel').filter({has:page.getByRole('heading',{name:'报告与历史版本',exact:true})});
  await panel.waitFor();
  const badges=page.locator('.gpm-automatic-review');
  assert.equal(await badges.count(),1,'Only an automatic approval gets the AI label');
  assert.match(await badges.first().textContent(),/AI.*自动审核/);
  assert.doesNotMatch(await page.locator('#root').textContent(),/iam:|M008810[12]/);
  if(role==='reviewer'){
    for(const name of ['陈明','姓名待补充','530224'])
      await page.getByText(name,{exact:true}).first().waitFor();
  }else assert.doesNotMatch(await page.locator('#root').textContent(),/陈明|姓名待补充/);
  const history=panel.locator('table').first();
  const files=await tableValues(history);
  assert.deepEqual(files.map(row=>[row[0],row.at(-1)]).sort(),
    [['1','old.pdf'],['1','safety.pdf'],['2','new.pdf']]);
  assert.match(files.find(row=>row.at(-1)==='safety.pdf')[1],/MSDS/);
  assert.ok(files.filter(row=>row[1].includes('RoHS')).length===2);
  assert.doesNotMatch(await page.locator('#root').textContent(),/已删除草稿|discarded-|deleted\.pdf|replaced\.pdf|附件版本历史/);
  const selects=panel.locator('.toolbar select');
  assert.deepEqual(await selects.evaluateAll(nodes=>nodes.map(el=>el.selectedOptions[0].textContent)),['第 1 版','第 2 版']);
  assert.deepEqual(await selects.first().locator('option').allTextContents(),['第 2 版','第 1 版']);
  const settings=page.locator('.column-options');
  assert.ok(await settings.count()>=2);
  for(const group of await settings.all()){
    assert.equal(await group.evaluate(el=>el.open),true);
    const boxes=group.getByRole('checkbox');
    assert.ok(await boxes.count()>2);
    assert.ok(await boxes.evaluateAll(list=>list.every(box=>box.checked)));
  }
  assert.equal(requests.length,0);
  const compare=panel.getByRole('button',{name:'对比字段差异',exact:true});
  await compare.click();
  const diff=panel.locator('table').nth(1);
  await diff.waitFor();
  assert.deepEqual(requests.sort(),['12','42']);
  assert.deepEqual(await tableValues(diff),[
    ['供应商名称（报告所列）','Supplier A','Supplier B','有变化'],
    ['测试样品名称','Example','Example','相同'],
    ['原材料名称','Copper','Tin','有变化'],
    ['样品型号','M1','M2','有变化'],
  ]);
  assert.equal(await diff.locator('tr.changed').count(),3);
  assert.doesNotMatch(await diff.textContent(),/报告编号|文件摘要|生效日期|失效日期|NO-OLD|NO-NEW|202[567]-|b{64}|c{64}/);
  await selects.first().selectOption('42');
  assert.ok(await compare.isDisabled());
  assert.equal(await diff.count(),0);
  console.log('Report history passed for '+role);
}

(async()=>{
  const files=buildSync({stdin:{contents,resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx'},
    bundle:true,platform:'browser',write:false,outfile:'offline.js',
    define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
  const browser=await chromium.launch({channel:process.env.GPM_BROWSER_CHANNEL||undefined,headless:true});
  try {
    for(const role of ['reviewer','supplier']){
      const page=await browser.newPage({viewport:{width:1500,height:1010}});
      const requests=[],errors=[];
      page.setDefaultTimeout(4500);
      page.on('pageerror',error=>{errors.push(error.message);console.error(error);});
      await page.route('**/*',route=>{
        const request=route.request(),url=new URL(request.url());
        if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
        const match=/^\/api\/report-identity\/(12|42)$/.exec(url.pathname);
        if(match&&request.method()==='POST'){
          requests.push(match[1]);
          return route.fulfill({json:{fields:identities[match[1]]}});
        }
        errors.push(url.pathname);return route.abort();
      });
      await page.goto('http://127.0.0.1/');
      await page.addStyleTag({content:files.find(file=>file.path.endsWith('.css')).text});
      await page.addScriptTag({content:files.find(file=>file.path.endsWith('.js')).text});
      await verify(page,role,requests);
      assert.deepEqual(errors,[]);
      await page.close();
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
