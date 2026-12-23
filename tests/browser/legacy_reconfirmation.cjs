// Offline regression of supplier reconfirmation and employee archive-gap triage.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({entryPoints:[path.resolve(__dirname,'../../frontend/src/main.jsx')],
  bundle:true,write:false,outfile:'app.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

const supplier='QA-001',mid='MAT-LEGACY',name='合成材料甲',revision=3;
const cases=[
  {id:mid,name},{id:'MAT-CLAIMED',under_review:true},{id:'MAT-NOROUND',review_round:null},
  {id:'MAT-OK',archive_gap:false},{id:'MAT-OTHER',supplier:'QA-002'}
].map(m=>({supplier,revision,name:m.id,state:'REVIEW',linked_items:[],archive_gap:true,review_round:'round-one',...m}));
const task={subject:'task',code:'PN-SYNTHETIC',ref:'123',supplier,owner:'审核员',reason:'待核对关联材料'};
const gap={subject:'material',code:mid,ref:mid,supplier,revision,owner:'审核员',reason:'需人工确认用途',
  archive_gap:true,follow_up:'请供应商在均质库核对送审资料'};
const claimed={...gap,code:'MAT-CLAIMED',ref:'MAT-CLAIMED',follow_up:'由审核员核对原件'};
const reviews={from_date:'2026-11-22',through_date:'2026-12-21',pending:3,automatic:0,approved:0,timed:0,
  approvals_by_type:[],reasons:[],owners:[],cases:[task,gap,claimed],missing_material_archives:2,archive_cases:[gap,claimed]};

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900}});
    page.setDefaultTimeout(6000);
    const errors=[],posts=[],checks=[],prompts=[];
    let employee=false,confirmed=false,accept=false,basis='a'.repeat(64);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('dialog',async d=>{
      prompts.push(d.message());
      if(accept)await d.accept();else await d.dismiss();
    });
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),{origin,pathname:p,searchParams:args}=new URL(req.url());
      const send=json=>route.fulfill({json});
      if(origin==='http://test.invalid'&&req.method()==='GET'){
        if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
        if(p==='/api/auth/options')return send({mode:'iam_supplier',portal_mode:employee?'employee':'supplier'});
        if(p==='/api/overview')return send({today:'2026-12-23',tasks:[],contacts:[],announcements:[],
          user:employee?{role:'reviewer',name:'QA'}:{role:'supplier',supplier,name:supplier},
          materials:employee?[]:cases.map(m=>m.id===mid&&confirmed?{...m,archive_gap:false}:m)});
        if(p==='/api/supplier/guide')return send({seen:true});
        if(p==='/api/pcn')return send({records:[],types:[]});
        if(p==='/api/material'){
          const material=cases.find(m=>m.id===args.get('material'));
          if(material)return send({material,reports:[],composition:[],review_events:[],links:[],
            ...(confirmed?{}:{reconfirmation_basis:basis})});
        }
        if(employee&&p==='/api/operations'){
          const section=args.get('section');
          if(section==='health')return send({check:null});
          if(section==='reviews')return send(reviews);
          if(section==='review-check'){
            checks.push(Object.fromEntries(args));
            return send({status:'MANUAL',reasons:['本轮缺少送审快照']});
          }
        }
      }
      if(origin==='http://test.invalid'&&req.method()==='POST'&&p==='/api/catalog/supplier-names')
        return send({names:{[supplier]:'合成供应商'}});
      if(!employee&&origin==='http://test.invalid'&&req.method()==='POST'&&p==='/api/action/reconfirm_material'){
        posts.push(req.postDataJSON());
        if(posts.length===1){
          basis='b'.repeat(64);
          return route.fulfill({status:400,json:{error:'送审资料或审核状态已变化，请重新打开档案核对'}});
        }
        confirmed=true;
        return send({ok:true});
      }
      errors.push(req.method()+' '+p);return route.abort();
    });
    async function load(view){
      await page.goto('http://test.invalid/?page='+encodeURIComponent(view));
      await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
      await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    }
    const button=(label,area=page)=>area.getByRole('button',{name:label,exact:true});
    const row=code=>page.locator('tbody tr').filter({hasText:code});
    const dialog=page.getByRole('dialog');
    const inspect=()=>button('核对送审资料',row(mid));
    const submit=()=>button('确认资料并重新送审',dialog);
    await load('均质库');
    await inspect().waitFor();
    assert.equal(await button('核对送审资料').count(),1);
    assert.equal(await row('MAT-OTHER').count(),0);
    for(const code of ['MAT-CLAIMED','MAT-NOROUND','MAT-OK'])assert.equal(await button('查看',row(code)).count(),1);
    // Read-only views must not show the action even if a response includes a basis.
    await button('查看',row('MAT-CLAIMED')).click();
    await dialog.locator('.document-summary').waitFor();
    assert.equal(await submit().count(),0);
    assert.equal(await button('撤回送审',dialog).count(),0);
    await page.keyboard.press('Escape');
    await inspect().click();
    await dialog.getByText('本版缺少送审归档').waitFor();
    await submit().click();
    assert.equal(posts.length,0);
    assert.ok(prompts[0].includes(mid+' · '+name));
    accept=true;
    await submit().click();
    await dialog.getByText(/送审资料或审核状态已变化/).waitFor();
    assert.deepEqual(posts,[{material:mid,revision,basis:'a'.repeat(64)}]);
    await page.keyboard.press('Escape');
    await inspect().click();
    await submit().click();
    await dialog.getByText('已重新送审并归档。',{exact:true}).waitFor();
    assert.equal(prompts.length,3);
    assert.equal(posts.length,2);
    assert.deepEqual(posts[1],{material:mid,revision,basis:'b'.repeat(64)});
    assert.equal(await submit().count(),0);
    await page.keyboard.press('Escape');
    await button('查看',row(mid)).waitFor();
    assert.equal(await inspect().count(),0);

    employee=true;
    await load('运营看板');
    await button('审核分析').click();
    await row(task.code).waitFor();
    assert.equal(await page.getByText('缺少本轮送审归档的均质材料 2 份').count(),1);
    await button('只看缺归档材料').click();
    await row(mid).getByText(gap.follow_up).waitFor();
    assert.equal(await row(task.code).count(),0);
    assert.equal(await row(claimed.code).getByText(claimed.follow_up).count(),1);
    assert.equal(await row(mid).getByText(gap.reason).count(),1);
    assert.equal(await button('确认资料并重新送审').count(),0);
    await button('查看自动审核条件',row(mid)).click();
    await page.getByText('本轮缺少送审快照').waitFor();
    assert.deepEqual(checks,[{section:'review-check',subject:'material',ref:mid,revision:String(revision)}]);
    await button('显示全部待审').click();
    await row(task.code).waitFor();
    assert.equal(await page.getByText('本轮缺少送审快照').count(),0);
    assert.equal(await row(mid).getByText(gap.follow_up).count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS: supplier reconfirmation permissions, cancellation, stale basis, refresh and archive-gap review filters');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
