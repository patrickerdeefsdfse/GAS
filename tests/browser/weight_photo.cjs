// Offline supplier and employee task views. No real task, uploads or notifications.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const bundle=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import SupplierPortal from './SupplierPortal';
  import {SupplierLanguage} from './SupplierLanguage';
  import {AdminTaskDetail} from './AdminPortal';
  const root=createRoot(document.getElementById('root'));
  let serial=0;
  window.show=({task,role='supplier',history=false,language='zh'})=>{
    const data={user:{role,name:'offline',supplier:'S1'},today:'2026-12-21',tasks:[task],materials:[],contacts:[]};
    root.render(<Context.Provider key={++serial} value={{data,initialTask:49,clearInitialTask:()=>{},refresh:async()=>{}}}>
      <SupplierLanguage.Provider value={language}>
        {role==='supplier'?<SupplierPortal page={history?'流程查询':'待办任务'} completedFirstContacts/>:<AdminTaskDetail task={task} readOnly/>}
      </SupplierLanguage.Provider>
    </Context.Provider>);
  };
`},bundle:true,write:false,outfile:'tasks.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],uploads=[];
    page.on('pageerror',e=>{errors.push(e.message);console.error(e.message);});
    const task={id:49,kind:'首次认证',state:'OPEN',supplier:'S1',received:'2026-12-21',item:'QA-TEST-03',brand:'QA',mpn:'QA-03'};
    const detail={task,weighing_photo_required:true,weighing_photo:null,item_weight_g:2,
      links:[{material:'MAT-1',name:'test',state:'PUBLISHED',unit:'g',grams:2,path:'[]'}]};
    const bytes=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
    const file={name:'物料 3.png',mimeType:'image/png',buffer:bytes};
    const url='/api/tasks/49/weighing-photo';
    let submitted,fail=false;
    await page.route('**/*',route=>{
      const request=route.request(),u=new URL(request.url()),p=u.pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<div id="root"></div>'});
      if(p==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
      if(p==='/api/tasks/49')return route.fulfill({json:detail});
      if(p===url&&request.method()==='POST'){
        uploads.push(request);
        if(fail)return route.fulfill({status:400,json:{error:'请上传可正常打开、格式与扩展名一致的单张称重照片。'}});
        detail.weighing_photo={filename:u.searchParams.get('filename'),sha:String(uploads.length).repeat(64),size:bytes.length};
        return route.fulfill({json:{weighing_photo:detail.weighing_photo}});
      }
      if(p===url&&request.method()==='GET')return route.fulfill({contentType:'image/png',body:bytes});
      if(p==='/api/action/task_submit'){
        submitted=request.postDataJSON();
        return route.fulfill({json:{ok:true}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1:7442/');
    await page.addStyleTag({content:bundle.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:bundle.find(f=>f.path.endsWith('.js')).text});
    const show=(options={})=>page.evaluate(opts=>window.show(opts),{task:detail.task,...options});
    const input=page.locator('#weighing-photo-49'),form=page.locator('.supplier-reply');
    const submit=form.locator('button[type="submit"]'),feedback=form.locator('textarea');
    const link=page.locator('.weighing-photo a[download]');
    await show();
    await input.waitFor();
    assert.equal(await submit.isDisabled(),true);
    await form.locator('a[href="#weighing-photo-49"]').click();
    assert.equal(await input.evaluate(el=>el===document.activeElement),true);
    await feedback.fill('已提供物料重量');
    await input.setInputFiles({...file,name:'invalid.pdf'});
    await page.getByText(/请上传不超过 10 MB/).waitFor();
    assert.equal(uploads.length,0);
    await input.setInputFiles(file);
    await link.waitFor();
    assert.equal(await feedback.inputValue(),'已提供物料重量');
    assert.equal(await submit.isEnabled(),true);
    const request=uploads[0];
    assert.equal(request.url(),'http://127.0.0.1:7442'+url+'?filename='+encodeURIComponent(file.name)+'&size='+bytes.length);
    assert.match(request.headers()['content-type'],/^multipart\/form-data; boundary=/);
    assert.ok(request.postDataBuffer().includes('name="file"; filename="'+file.name+'"'));
    assert.ok(request.postDataBuffer().includes(bytes));
    fail=true;
    await input.setInputFiles(file);
    const keep=page.getByRole('button',{name:'保留原照片'});
    await keep.waitFor();
    assert.equal(await submit.isDisabled(),true);
    await keep.click();
    assert.equal(await submit.isEnabled(),true);
    fail=false;
    await input.setInputFiles({...file,name:'new.png'});
    await link.filter({hasText:'new.png'}).waitFor();
    const href=url+'?sha='+detail.weighing_photo.sha;
    assert.equal(await link.getAttribute('href'),href);
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/action/task_submit')),submit.click()]);
    assert.deepEqual(submitted,{task_id:49,response:'已提供物料重量',correction_note:'',weighing_photo_sha:detail.weighing_photo.sha});
    await show({history:true,language:'en'});
    await link.filter({hasText:'Download Weighing Photo'}).waitFor();
    assert.equal(await input.count(),0);
    await show({role:'reviewer'});
    await page.locator('.admin-task-detail .weighing-photo a').waitFor();
    assert.equal(await link.getAttribute('href'),href);
    assert.equal(await input.count(),0);
    await Promise.all([page.waitForEvent('download'),link.click()]);
    detail.weighing_photo=null;
    detail.task={...task,received:null};
    await show();
    await page.locator('#receive-49').waitFor();
    assert.equal(await input.count(),0);
    detail.task=task;
    delete detail.weighing_photo_required;
    await show();
    await submit.waitFor();
    assert.equal(await submit.isEnabled(),true);
    assert.equal(await input.count(),0);
    detail.task={...task,kind:'环保调查'};
    detail.weighing_photo_required=true;
    await show();
    await page.getByText('填写调查反馈').waitFor();
    assert.equal(await page.locator('.weighing-photo').count(),0);
    assert.deepEqual(errors,[]);
    console.log('Weighing photo upload, replacement, submission, history and employee download passed.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
