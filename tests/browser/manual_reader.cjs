// No server or signed-in account is needed. Serve only local synthetic fixtures.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React,{useState} from 'react';
  import {createRoot} from 'react-dom/client';
  import './contacts.css';
  import ManualReader from './HelpWindow';
  import LearningCenter from './LearningCenter';
  import {SupplierLanguage} from './SupplierLanguage';
  import './style.css';
  import './studio.css';
  import './role-readability.css';
  import './workspace-spacing.css';
  function Demo(){
    const [open,setOpen]=useState(true);
    return <SupplierLanguage.Provider value={location.hash==='#en'?'en':'zh'}>
      {open?<ManualReader onClose={()=>setOpen(false)}/>:<LearningCenter/>}
    </SupplierLanguage.Provider>;
  }
  createRoot(document.getElementById('root')).render(<Demo/>);
`},bundle:true,write:false,outfile:'manual.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const zh={title:'核对原厂调查报告',text:[
  '「认证流程 → 冲突矿产调查」',
  '### 检查报告',
  '1. 选择「上传报告」，选择填写好的 CMRT 或 EMRT 文件。',
  '',
  '2. 核对每一行标红的 CID，按报告选择「重新上传」或「填写移除计划」。',
  '3. 核实所有原厂后，点击「提交审核」。',
  '> 如需重新填报，请在原文件旁选择「替换此报告」。',
  '### 检查清单',
  '- 负责人和计划日期已填写。',
  '- 送审后在「办理记录」核对处理状态。'
].join('\n')};
const en={title:'Check a survey report',text:[
  'Entry: Certification → Conflict Minerals Survey',
  '### Check the report',
  '1. Select **Upload report**.',
  '2. Review the CID for each unlisted smelter.',
  '3. Select **Submit for review**.',
  'Note: To upload a new file, select **Replace this report**.',
  '### Checklist',
  '- Verify the planned completion date.',
  '- Check the status after submission.'
].join('\n')};
const errors=[];
async function check(browser,english,supplier){
  const page=await browser.newPage({viewport:{width:1290,height:866}});
  page.setDefaultTimeout(6000);
  page.on('pageerror',err=>errors.push(err.message));
  const lang=english?'&lang=en':'';
  const manual='/api/help/manual?format=pdf'+lang;
  const sections=[
    {anchor:'s1',...(english?en:zh)},
    {anchor:'s2',title:'Reference',keywords:['alias'],text:'Legacy\n\n'+'A. '.repeat(1800)+'a+b <img> `ABC`'}
  ];
  const title=english?'Supplier Operations Manual':supplier?'供应商操作手册':'员工操作手册';
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
    if(u.pathname+u.search===manual)return route.fulfill({contentType:'application/pdf',body:'%PDF-1.7'});
    if(u.pathname==='/favicon.ico')return route.fulfill({status:204});
    if(u.pathname==='/api/help'||u.pathname==='/api/learning'){
      assert.equal(u.search,english?'?lang=en':'');
      return route.fulfill({json:u.pathname==='/api/help'?{sections,title,manual_url:manual}:
        {course:{title:'Training',lessons:[],quiz:[]},attempts:[],knowledge:sections.map(s=>({...s,id:s.anchor}))}});
    }
    errors.push(u.pathname);
    return route.abort();
  });
  await page.goto('http://127.0.0.1/'+(english?'#en':''));
  for(const file of files){
    if(file.path.endsWith('.css'))await page.addStyleTag({content:file.text});
    if(file.path.endsWith('.js'))await page.addScriptTag({content:file.text});
  }
  const dialog=page.getByRole('dialog',{name:title});
  const article=dialog.getByRole('article');
  await article.getByRole('heading',{name:sections[0].title}).waitFor();
  const checkBlocks=async scope=>{
    assert.equal(await scope.locator('ol li').count(),3);
    assert.equal(await scope.locator('ul li').count(),2);
    assert.equal(await scope.locator('h4').count(),2);
    assert.ok(await scope.locator('.manual-note').isVisible());
    assert.ok(await scope.locator('.manual-route').isVisible());
    assert.ok(await scope.locator('strong').count()>=2);
    assert.doesNotMatch(await scope.innerText(),/###|\*\*/);
  };
  await checkBlocks(article);
  if(english)assert.doesNotMatch(await dialog.innerText(),/[\u4e00-\u9fff]/);
  assert.ok(await dialog.getByRole('navigation').isVisible());
  await dialog.locator('.manual-pages button').last().click();
  assert.equal(await article.getAttribute('data-anchor'),'s2');
  assert.equal(await article.locator('img').count(),0);
  assert.equal(await article.locator('code').innerText(),'ABC');
  const box=dialog.getByRole('searchbox');
  await box.fill('alias');
  assert.equal(await dialog.locator('nav button').count(),1);
  await box.fill('a+b');
  const mark=article.locator('mark').first();
  await mark.waitFor();
  assert.ok(await mark.evaluate(el=>el.closest('article').scrollTop>0));
  await box.fill('[]()');
  await dialog.locator('.manual-empty').waitFor();
  await box.fill('cid');
  await article.locator('mark').first().waitFor();
  await box.fill('');
  await dialog.locator('nav button').first().click();
  for(const width of [1290,360]){
    await page.setViewportSize({width,height:794});
    assert.ok(await dialog.evaluate(el=>[el,...el.querySelectorAll('article,.manual-copy,.manual-route,.manual-pages')].every(x=>x.scrollWidth<=x.clientWidth+1)));
    if(process.env.GPM_MANUAL_SCREENSHOTS)await page.screenshot({path:path.join(process.env.GPM_MANUAL_SCREENSHOTS,(english?'en':supplier?'supplier':'employee')+width+'.png')});
  }
  const select=dialog.getByRole('combobox');
  await select.selectOption('s2');
  assert.equal(await article.getAttribute('data-anchor'),'s2');
  const link=dialog.getByRole('link',{name:english?'Download PDF':'下载 PDF'});
  assert.equal(await link.getAttribute('href'),manual);
  assert.ok(await link.evaluate(el=>el.hasAttribute('download')));
  await page.keyboard.press('Escape');
  const knowledge=page.locator('.learning-articles details').first();
  await knowledge.locator('summary').click();
  await checkBlocks(knowledge);
  await page.close();
}
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    for(const [en,supplier] of [[false,false],[false,true],[true,true]])await check(browser,en,supplier);
    assert.deepEqual(errors,[]);
    console.log('Employee and supplier manuals passed, including search, PDF links, mobile and learning center.');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
