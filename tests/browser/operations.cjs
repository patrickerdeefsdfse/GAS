// Exercise the employee dashboard entirely offline, including mobile tables.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  import Operations from './Operations';
  const data={user:{name:'QA',role:'reviewer'},tasks:[],materials:[]};
  createRoot(document.getElementById('root')).render(
    <Context.Provider value={{data,navigate:p=>document.title=p}}><Operations/></Context.Provider>);
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

const code='R+009/15',mid='MAT-202612210003';
const health={mes_vendor:{queried:3500,failed:2,row_count:4056000,pending:149,added:21,disabled:7,resumed:5,
  last_attempt:'2026-12-21T03:21:00+00:00',last_success:'2026-12-21T03:06:00+00:00'},check:{
  checked:'2026-12-21T03:00:00Z',stale:true,erp:18,alerts:[{text:'BOM 待核对',page:'ERP 联调'}],
  http:{requests:850,errors:0,slow:1,limited:0},ai:{n:21,errors:1},backup:'备份校验成功',
  services:[{label:'ERP 自动补齐',status:'成功',finished:'12-21 10:56'}],
  receipts:[{kind:'syncbom',outstanding:18,latest:'2026-12-21T02:05:00Z'}],
  daily:[{day:'2026-12-21',alerts:1,erp:18,requests:850,slow:1,errors:0}]
}};
const reviews={from_date:'2026-11-22',through_date:'2026-12-21',pending:1,automatic:2,approved:5,
  auto_percent:40,avg_hours:1.5,timed:5,
  approvals_by_type:[{label:'均质材料',approved:5,automatic:2,manual:3,rejected:0}],
  reasons:[{reason:'缺少原件',count:1}],owners:[{owner:'审核人甲',materials:1,tasks:0,pending:1,started:0}],
  recent_automatic:[{subject:'task',code:'PN-AUTO-01',supplier:'005001',approved_at:'2026-12-20T09:00:00Z'}],
  cases:[{subject:'material',code:mid,ref:mid,supplier:'005001',revision:2,owner:'审核人甲',reason:'缺少原件'}]};
const suppliers=Array.from({length:26},(_,i)=>({code:String(5001+i),company:'示例电子'+(i+1),
  waiting:2,overdue:1,late_rate:'50%',reviewing:0,decided:2,passed:2,pass_rate:'100%',returned:0,return_rate:'0%'}));
const reports=[
  {mid,vendor_code:'005001',version:1,report_kind:'RoHS',expires_on:'2026-12-20',days_left:-1,window:'已过期'},
  {mid:'MAT-202612210004',vendor_code:'005002',version:2,report_kind:'MSDS',expires_on:'2026-12-27',days_left:6,window:'30 天内'}
];
const item={found:true,code,description:'示例零件',sources:2,incomplete:1,missing:[{code:'005002',company:'示例乙'}],
  rows:[{mid,material_name:'示例材料',vendor_code:'005001',company:'示例甲',revision:2,positions:3,
    rohs:'2027-01-01',msds:'—',issues:'缺 MSDS 报告'}]};

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900}});
    const errors=[],calls=[];
    page.on('pageerror',error=>errors.push(error.message));
    page.setDefaultTimeout(6000);
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url());
      if(req.method()==='GET'&&url.pathname==='/')return route.fulfill({contentType:'text/html',
        body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(req.method()==='POST'&&url.pathname==='/api/catalog/supplier-names')
        return route.fulfill({json:{names:{'005001':'示例甲','005002':'示例乙'}}});
      if(req.method()!=='GET'||url.pathname!=='/api/operations'){errors.push(req.method()+' '+url.pathname);return route.abort();}
      const args=Object.fromEntries(url.searchParams);
      calls.push(args);
      const send=json=>route.fulfill({json});
      const {section,q}=args;
      if(section==='health')return send(health);
      if(section==='reviews')return send(reviews);
      if(section==='review-check')return send({status:'MANUAL',reasons:['RoHS 报告读数有待核对']});
      if(section==='item')return send(args.code===code?item:{found:false,code:args.code});
      const page=Number(args.page);
      const list=(rows,totals)=>{
        const selected=rows.filter(r=>Object.values(r).some(value=>String(value).includes(q)));
        return send({...totals,total:selected.length,page,rows:selected.slice((page-1)*25,page*25)});
      };
      if(section==='suppliers')return list(suppliers,{start:'2026-09-23',count:26,waiting:52,overdue:26,returned:0});
      if(section==='expiry')return list(reports,{buckets:[
        {label:'已过期',rohs:1,msds:0,total:1},{label:'30 天内',rohs:0,msds:1,total:1}]});
      errors.push(section);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const tabs=page.getByRole('navigation',{name:'运营看板栏目'});
    const button=name=>page.getByRole('button',{name,exact:true});
    const cell=text=>page.locator('tbody').getByText(text,{exact:true}).first().waitFor();
    const metrics=async expected=>assert.deepEqual(await page.locator('.ops-metrics dd:first-of-type').allTextContents(),expected);
    const fits=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),
      'dashboard should scroll horizontally only inside its tables');
    await page.getByText('巡检结果已过期',{exact:false}).waitFor();
    assert.equal(await tabs.getByRole('button').count(),5);
    assert.equal(await button('系统巡检').getAttribute('aria-pressed'),'true');
    await metrics(['1','18','850','0']);
    await page.getByText('MES 分销商同步',{exact:true}).waitFor();
    await page.getByText(/最近成功 .*11:06/).waitFor();
    await page.getByText('已查询 3,500 家',{exact:true}).waitFor();
    await page.getByText('读取 4,056,000 行',{exact:true}).waitFor();
    await page.getByText('待复核 149 条',{exact:true}).waitFor();
    await page.getByText('查询失败 2 家',{exact:true}).waitFor();
    await page.getByText('新增 21 · 停用 7 · 恢复 5',{exact:true}).waitFor();
    await page.locator('.ops-alert button').click();
    assert.equal(await page.title(),'ERP 联调');
    await fits();
    await button('审核分析').click();
    await cell(mid);
    await metrics(['1','2','40%','1.5 小时']);
    await page.locator('.ops-bars').getByText('缺少原件').waitFor();
    await cell('PN-AUTO-01');
    await button('查看自动审核条件').click();
    await page.getByText('RoHS 报告读数有待核对',{exact:true}).waitFor();
    await button('办理待审任务').click();
    assert.equal(await page.title(),'待办任务');
    await button('供应商履约').click();
    await cell('示例电子1');
    await button('下一页').click();
    await cell('示例电子26');
    const search=page.getByRole('searchbox',{name:'搜索供应商编码或名称'});
    await search.fill('示例电子8');
    await search.press('Enter');
    await cell('示例电子8');
    assert.deepEqual(calls.at(-1),{section:'suppliers',page:'1',q:'示例电子8'});
    await metrics(['26','52','26','0']);
    await page.setViewportSize({width:375,height:800});
    await fits();
    await button('报告到期').click();
    await cell('MSDS 文件');
    await page.getByTitle('筛选已过期').click();
    await page.getByText(/当前筛选「已过期」/).waitFor();
    await cell('RoHS');
    assert.equal(await page.locator('tbody tr').count(),1);
    await fits();
    await button('重置').click();
    await cell('MSDS 文件');
    await button('物料自查').click();
    assert.ok(await button('检查物料').isDisabled());
    assert.equal(calls.filter(r=>r.section==='item').length,0);
    const input=page.getByRole('searchbox',{name:'输入完整物料编码'});
    await input.fill('UNKNOWN');
    await button('检查物料').click();
    await page.getByText(/未找到物料 UNKNOWN/).waitFor();
    await input.fill(' '+code+' ');
    await input.press('Enter');
    await cell('缺 MSDS 报告');
    assert.deepEqual(calls.at(-1),{section:'item',page:'1',code});
    await metrics(['2','1','1','1']);
    await page.getByText(/尚未关联均质材料 · 005002 示例乙/).waitFor();
    await fits();
    await button('重置').click();
    await page.getByText(/按料号查看供应商/).waitFor();
    assert.equal(await page.locator('tbody tr').count(),0);
    await button('系统巡检').click();
    await page.locator('.ops-alert').waitFor();
    await fits();
    health.mes_vendor={queried:0};
    await button('刷新数据').click();
    await page.getByText(/尚无同步记录/).waitFor();
    await fits();
    delete health.mes_vendor;
    health.check.checked='2026-12-21T03:52:00Z';
    await button('刷新数据').click();
    await page.getByText(/巡检于 .*11:52/).waitFor();
    assert.equal(await page.getByText('MES 分销商同步',{exact:true}).count(),0);
    assert.deepEqual(errors,[]);
    console.log('Operations dashboard passed all five sections, desktop and mobile');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
