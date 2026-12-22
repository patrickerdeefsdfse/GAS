// Standalone employee workflow exercise. All endpoints are intercepted locally.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React,{useState} from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import MesPcnRecords from './MesPcnRecords';
  import ChangeNotices from './ChangeNotices';
  import TaskCenter from './TaskCenter';
  function View(){
    const [requested,select]=useState(null);
    const [version,refresh]=useState(0);
    return <>
      <MesPcnRecords internalVersion={version} onOpenInternal={id=>select({id})}/>
      <ChangeNotices requested={requested} onUpdated={()=>refresh(n=>n+1)}/>
    </>;
  }
  const root=createRoot(document.getElementById('root'));
  const tasks=[{id:11,kind:'首次认证',reason:'ERP 自动发起物料认证'},
    {id:12,kind:'变更重认证',issue_source:'MES_PCN'},
    {id:13,kind:'变更重认证',issue_source:'SUPPLIER_PCN'},
    {id:14,kind:'首次认证',issue_source:'manual',reason:'ERP 自动发起物料认证'}]
    .map(t=>({...t,state:'CLOSED',supplier:'S1',supplier_name:'Example'}));
  window.show=history=>root.render(<Context.Provider value={{data:{user:{name:'QA',role:'reviewer'},tasks,materials:[]},refresh:async()=>{}}}>
    {history?<TaskCenter history/>:<View/>}
  </Context.Provider>);
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],writes=[],reads=[];
    page.on('pageerror',err=>errors.push(err.message));
    const current={id:'PCN-T',source_mes_code:'MES-2',item:'X1',supplier:'S1',supplier_name:'Example',
      mes_auto:true,source_kind:'MES_PCN',kind:'其他变更',state:'待评估',assessment:{},updated:'1'};
    const source={item:'X1',supplier:'S1',brand:'T',mpn:'Model1'};
    const impact={items:['X1'],projects:[],sources:[source],customers:[],mes_code:'MES-2',
      mes_summary:'变更前：旧名称',mes_warning:'',mes_fingerprint:'hash1'};
    const change={supplier_name:'Example',item:'X1',supplier_code:'S1',model:'Model1',flow_status:'流程审批中',
      in_erp_item:true,approval_at:'2026-12-04T09:15:00+08:00',supplier_matches:[{code:'S1',supplies_item:true}]};
    await page.route('**/*',route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      const send=json=>route.fulfill({json});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/mes/pcn'){
        const q=Object.fromEntries(new URL(req.url()).searchParams);
        reads.push(q);
        let records=[
          {...change,code:'MES-1',supplier_matches:[],trigger_status:'WAITING',trigger_note:'待补供货关系'},
          {...change,code:'MES-2',internal_id:current.id,internal_state:current.state,trigger_status:'LINKED'},
          {...change,code:'MES-3',approval_at:'',trigger_status:'WAITING',trigger_note:'缺少进入审批时间'},
          {...change,code:'MES-4',flow_status:'已删除',is_closed:true},
          {...change,code:'MES-5',flow_status:'',approval_at:''},
          {...change,code:'MES-6',flow_status:'等待会签'}];
        if(q.code)records=records.filter(r=>r.code===q.code);
        if(q.query)records=records.filter(r=>r.code.includes(q.query));
        if(q.linked==='no')records=records.filter(r=>!r.internal_id);
        const flow_status_counts=[...new Set(records.map(r=>r.flow_status))].map(status=>
          ({status,count:records.filter(r=>r.flow_status===status).length}));
        if(q.open_only==='yes')records=records.filter(r=>!r.is_closed);
        if(q.flow_status)records=records.filter(r=>(r.flow_status||'__missing__')===q.flow_status);
        const start=(Number(q.page)-1)*3;
        return send({total:records.length,page:Number(q.page),page_size:3,pcn_count:records.length,
          flow_status_counts,records:records.slice(start,start+3)});
      }
      if(p==='/api/pcn')return send({types:['工艺变更','其他变更'],records:[current]});
      if(p==='/api/pcn/PCN-T/impact')return send(impact);
      if(p==='/api/catalog/supplier-names')return send({names:{S1:'Example'}});
      if(p==='/api/pcn/assess'){
        const form=req.postDataJSON();
        writes.push(form);
        Object.assign(current,{kind:form.kind,customer_plan:form.customer_plan,effective:form.effective,
          assessment:{...impact,assessment_note:form.note},updated:'2',state:'待重认证'});
        return send({id:current.id,saved:true});
      }
      if(p==='/api/pcn/issue'){
        writes.push(req.postDataJSON());
        Object.assign(current,{updated:'3',state:'重认证中',tasks:[41]});
        return send({id:current.id,saved:true});
      }
      errors.push(p);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/?mes=pending');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    await page.evaluate(()=>window.show(false));
    const button=(name,root=page)=>root.getByRole('button',{name,exact:true});
    const row=code=>page.locator('tbody tr').filter({hasText:code}).filter({hasText:'查看变更详情'});
    const dialog=page.getByRole('dialog');
    const statuses=page.getByRole('combobox',{name:'MES 流程状态'});
    await row('MES-1').waitFor();
    assert.equal(reads[0].open_only,'yes');
    assert.equal(reads[0].environmental,'yes');
    assert.equal(reads[0].linked,'no');
    assert.equal(await statuses.locator('[value="已删除"]').textContent(),'已删除（1 条）');
    await button('下一页',page.getByRole('navigation',{name:'MES 变更记录'})).click();
    await row('MES-6').waitFor();
    assert.equal(reads.at(-1).page,'2');
    await statuses.selectOption('已删除');
    await row('MES-4').waitFor();
    assert.equal(reads.at(-1).page,'1');
    assert.equal(reads.at(-1).open_only,undefined);
    assert.equal(reads.at(-1).flow_status,'已删除');
    await button('查看变更详情',row('MES-4')).click();
    await dialog.getByText(/仅供查阅/).waitFor();
    assert.equal(await button('转入内部 PCN 评估',dialog).count(),0);
    await button('关闭',dialog).click();
    await statuses.selectOption('__missing__');
    await row('MES-5').getByText('未提供状态',{exact:true}).waitFor();
    await statuses.selectOption('等待会签');
    await row('MES-6').waitFor();
    await page.getByPlaceholder('PCN 编码、物料编码、供应商或厂家型号').fill('MES-4');
    await page.getByText('没有匹配的 MES 变更记录。').waitFor();
    assert.equal(await statuses.inputValue(),'等待会签');
    await button('清除筛选').click();
    await row('MES-2').waitFor();
    assert.equal(reads.at(-1).flow_status,undefined);
    assert.equal(reads.at(-1).environmental,'');
    assert.equal(reads.at(-1).linked,'');
    await page.setViewportSize({width:375,height:812});
    await statuses.selectOption('流程审批中');
    await row('MES-2').getByText('流程审批中',{exact:true}).waitFor();
    await row('MES-2').getByText(/09:15/).waitFor();
    await button('查看变更详情',row('MES-1')).click();
    await button('查看此 PCN 的全部物料',dialog).click();
    await button('查看全部 PCN').waitFor();
    await row('MES-1').waitFor();
    assert.equal(reads.at(-1).code,'MES-1');
    assert.equal(reads.at(-1).flow_status,undefined);
    await button('查看全部 PCN').click();
    await page.setViewportSize({width:1280,height:800});
    await row('MES-2').waitFor();
    await button('查看变更详情',row('MES-1')).click();
    await dialog.getByText('待补供货关系').waitFor();
    assert.equal(await button('转入内部 PCN 评估',dialog).count(),0);
    await button('关闭',dialog).click();
    await button('查看变更详情',row('MES-3')).click();
    await button('转入内部 PCN 评估',dialog).click();
    assert.deepEqual(await dialog.getByLabel('评估的供货范围').locator('option').evaluateAll(rows=>rows.map(r=>r.value)),['','S1']);
    await button('关闭',dialog).click();
    await row('MES-2').getByText(/09:15/).waitFor();
    await button('查看评估单',row('MES-2')).click();
    const detail=page.locator('.workspace-detail');
    await detail.getByText('变更前：旧名称').waitFor();
    assert.deepEqual(writes,[]);
    await detail.getByLabel('核实变更类型').selectOption('工艺变更');
    await detail.getByLabel('核实计划生效日').fill('2027-01-01');
    await detail.getByLabel('核实客户通知要求或计划').fill('核实客户');
    await detail.getByLabel('影响评估意见').fill('已核实');
    await button('保存影响评估').click();
    const issue=button('下发重认证任务');
    await issue.waitFor();
    assert.equal(writes.length,1);
    assert.deepEqual(writes[0].expected_scope,impact);
    assert.equal(writes[0].effective,'2027-01-01');
    await detail.getByLabel('影响评估意见').fill('未保存');
    assert.equal(await issue.isDisabled(),true);
    await detail.getByLabel('影响评估意见').fill('已核实');
    impact.mes_fingerprint='hash2';impact.mes_warning='供应商状态有变化';
    await button('刷新影响范围').click();
    await detail.getByText('供应商状态有变化').waitFor();
    assert.equal(await button('保存影响评估').isDisabled(),true);
    assert.equal(await issue.isDisabled(),true);
    impact.mes_warning='';impact.mes_fingerprint='hash1';
    await button('刷新影响范围').click();
    page.once('dialog',d=>d.dismiss());
    await issue.click();
    assert.equal(writes.length,1);
    page.once('dialog',d=>d.accept());
    await issue.click();
    await detail.getByText(/关联重认证任务.*#41/).waitFor();
    await row('MES-2').getByText(/重认证中/).waitFor();
    assert.deepEqual(writes.slice(1),[{id:'PCN-T'}]);
    await page.evaluate(()=>window.show(true));
    for(const label of ['ERP · 首次认证','MES PCN · 变更重认证','供应商 PCN · 变更重认证','员工补发 · 首次认证'])
      await page.getByText(label,{exact:true}).waitFor();
    assert.deepEqual(errors,[]);
    console.log('MES assessment, blocked mismatches, explicit issue, cancel, origins and task link passed');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
