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
  import {prepareWeighingPhoto} from './prepareWeighingPhoto';
  import {SupplierLanguage} from './SupplierLanguage';
  import {AdminTaskDetail} from './AdminPortal';
  const root=createRoot(document.getElementById('root'));
  window.preparePhoto=prepareWeighingPhoto;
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
    const detail={task,weighing_photo_required:true,weighing_photo:null,item_weight_g:10.809999999999999,
      links:[9.29,.42,.21,.89].map((grams,i)=>({material:'MAT-'+i,name:'test',state:'PUBLISHED',unit:'g',grams,path:'[]'}))};
    const bytes=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
    const file={name:'物料 3.png',mimeType:'image/png',buffer:bytes};
    const url='/api/tasks/49/weighing-photo';
    let submitted,fail='',adjustedName='',weightPayload;
    await page.route('**/*',route=>{
      const request=route.request(),u=new URL(request.url()),p=u.pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<div id="root"></div>'});
      if(p==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
      if(p==='/api/tasks/49')return route.fulfill({json:detail});
      if(p===url&&request.method()==='POST'){
        uploads.push(request);
        if(fail)return route.fulfill({status:400,json:{error:fail,request_id:'photo-001'}});
        detail.weighing_photo={filename:adjustedName||u.searchParams.get('filename'),sha:String(uploads.length).repeat(64),size:Number(u.searchParams.get('size'))};
        return route.fulfill({json:{weighing_photo:detail.weighing_photo,photo_adjusted:Boolean(adjustedName)}});
      }
      if(p===url&&request.method()==='GET')return route.fulfill({contentType:'image/png',body:bytes});
      if(p==='/api/action/task_material_weights'){
        weightPayload=request.postDataJSON();
        for(const change of weightPayload.changes) {
          const row=detail.links.find(r=>r.id===change.link_id);
          row.grams=Number(change.total);
          row.weight_version+='-saved';
        }
        detail.item_weight_g=detail.links.reduce((sum,r)=>sum+r.grams,0);
        return route.fulfill({json:{updated:weightPayload.changes.length,links:detail.links,item_weight_g:detail.item_weight_g}});
      }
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
    await page.getByText('均质材料合计重量',{exact:true}).waitFor();
    await page.getByText('10.81 g',{exact:true}).waitFor();
    assert.equal(await submit.isDisabled(),true);
    await form.locator('a[href="#weighing-photo-49"]').click();
    assert.equal(await input.evaluate(el=>el===document.activeElement),true);
    await feedback.fill('已提供物料重量');
    const accept=(await input.getAttribute('accept')).split(',');
    for(const format of ['image/*','.jpg','.jpeg','.png','.webp','.heic','.heif','.avif','.bmp','.tiff','.tif','.gif'])
      assert.ok(accept.includes(format));
    await input.setInputFiles({...file,buffer:Buffer.alloc(0)});
    await page.getByText(/请上传不超过 30 MB/).waitFor();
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
    fail='无法读取这张照片，请用看图软件打开后另存为 JPG 或 PNG 再上传。';
    await input.setInputFiles({...file,name:'invalid.jpg',buffer:Buffer.from('not a photo')});
    const keep=page.getByRole('button',{name:'保留原照片'});
    await keep.waitFor();
    await page.getByText(/无法读取这张照片.*photo-001/).waitFor();
    assert.equal(await submit.isDisabled(),true);
    await keep.click();
    assert.equal(await submit.isEnabled(),true);
    fail='';
    // Small files reach the service even with an unfamiliar extension. Use the
    // service's saved name, never the hint from the picker.
    adjustedName='scale.png';
    await input.setInputFiles({...file,name:'scale.unknown',mimeType:'application/octet-stream'});
    await link.filter({hasText:'scale.png'}).waitFor();
    assert.ok(uploads[uploads.length-1].postDataBuffer().includes(bytes));
    await page.getByText(/已按调整后的尺寸/).waitFor();
    adjustedName='';
    const checks=await page.evaluate(async()=>{
      const c=document.createElement('canvas');
      c.width=4000;c.height=2000;
      const ctx=c.getContext('2d');
      ctx.fillStyle='red';ctx.fillRect(0,0,2000,2000);
      ctx.fillStyle='blue';ctx.fillRect(2000,0,2000,2000);
      const jpg=await new Promise(r=>c.toBlob(r,'image/jpeg',.96));
      const exif=new Uint8Array([255,225,0,34,69,120,105,102,0,0,73,73,42,0,8,0,0,0,1,0,18,1,3,0,1,0,0,0,6,0,0,0,0,0,0,0]);
      const jpeg=(marker)=>new File([jpg.slice(0,2),marker,jpg.slice(2)],'scale.JPEG',{type:'image/jpeg'});
      const rotated=jpeg(exif);
      const result=await window.preparePhoto(rotated);
      const bitmap=await createImageBitmap(result);
      c.width=2;c.height=4;
      ctx.drawImage(bitmap,0,0,c.width,c.height);
      const upright=bitmap.width===1600&&bitmap.height===3200&&ctx.getImageData(0,0,1,1).data[0]>240&&ctx.getImageData(0,3,1,1).data[2]>240;
      bitmap.close();
      const native=window.createImageBitmap;
      const pass=async f=>(await window.preparePhoto(f))===f;
      const errors=[];
      const MiB=1024*1024;
      const small=await new Promise(r=>c.toBlob(r,'image/jpeg',.9));
      const smallUntouched=await pass(new File([small],'small.jpg',{type:'image/jpeg'}));
      // Incompressible pixels make a real >2 MiB JPEG without padding or metadata.
      c.width=1800;c.height=1400;
      const pixels=ctx.createImageData(c.width,c.height);
      let sample=17;
      for(let i=0;i<pixels.data.length;i++){
        sample=(Math.imul(1664525,sample)+1013904223)>>>0;
        pixels.data[i]=i%4===3?255:sample>>>24;
      }
      ctx.putImageData(pixels,0,0);
      const dense=await new Promise(r=>c.toBlob(r,'image/jpeg',1));
      const packed=await window.preparePhoto(new File([dense],'dense.jpeg',{type:'image/jpeg'}));
      const packedImage=await createImageBitmap(packed);
      const repacked=dense.size>2*MiB&&packed.size<dense.size&&packedImage.width===c.width&&packedImage.height===c.height;
      packedImage.close();
      c.width=c.height=0;
      const max=new File([new Uint8Array(30*MiB)],'scale.heic');
      const huge=new File([max,'x'],'large.jpg');
      const bigPixels=new File([new Uint8Array([255,216,255,192,0,8,8,32,0,32,0,0,255,218,0,3,0,255,217])],'scale.jpg');
      for(const original of [huge,bigPixels]){
        try{await window.preparePhoto(original);}catch(e){errors.push(e.message);}
      }
      let decoded=0;
      window.createImageBitmap=async()=>{decoded++;throw Error('decoder unavailable');};
      const untouched=[];
      try{
        for(const f of [max,jpeg(new Uint8Array([255,226,0,6,77,80,70,0])),
              ...['GIF89a','RIFF1234WEBP','II*','ftypavif','ftypheic','\x89PNG'].map(s=>new File([s,max.slice(0,3*MiB)],'wrong.jpg'))])
          untouched.push(await pass(f));
        if(decoded!==0)throw Error('Multi-frame format sent to local JPEG decoder');
        untouched.push(await pass(rotated));
        window.createImageBitmap=undefined;
        untouched.push(await pass(rotated));
      }finally{window.createImageBitmap=native;}
      const transfer=new DataTransfer();
      transfer.items.add(rotated);
      const input=document.querySelector('#weighing-photo-49');
      input.files=transfer.files;
      input.dispatchEvent(new Event('change',{bubbles:true}));
      return {upright,smaller:result.size<rotated.size,type:result.type,smallUntouched,repacked,untouched:untouched.every(Boolean),errors};
    });
    assert.deepEqual(checks,{upright:true,smaller:true,type:'image/jpeg',smallUntouched:true,repacked:true,untouched:true,
      errors:['请上传不超过 30 MB 的单张称重照片。','照片像素过高，请缩小至 6400 万像素以内。']});
    await link.filter({hasText:'scale.jpg'}).waitFor();
    await page.getByText(/已按调整后的尺寸/).waitFor();
    assert.equal(await feedback.inputValue(),'已提供物料重量');
    await input.setInputFiles({...file,name:'new.png'});
    await link.filter({hasText:'new.png'}).waitFor();
    assert.equal(await page.getByText(/已按调整后的尺寸/).count(),0);
    const href=url+'?sha='+detail.weighing_photo.sha;
    assert.equal(await link.getAttribute('href'),href);
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/action/task_submit')),submit.click()]);
    assert.deepEqual(submitted,{task_id:49,response:'已提供物料重量',correction_note:'',weighing_photo_sha:detail.weighing_photo.sha});
    await show({history:true,language:'en'});
    await link.filter({hasText:'Download Weighing Photo'}).waitFor();
    await page.getByText('Total homogeneous material weight',{exact:true}).waitFor();
    assert.equal(await input.count(),0);
    await show({role:'reviewer'});
    await page.locator('.admin-task-detail .weighing-photo a').waitFor();
    await page.getByText('均质材料合计重量',{exact:true}).waitFor();
    await page.getByText('10.81 g',{exact:true}).waitFor();
    await page.getByText('实称重量请以称重照片为准。',{exact:true}).waitFor();
    assert.equal(await link.getAttribute('href'),href);
    assert.equal(await input.count(),0);
    await Promise.all([page.waitForEvent('download'),link.click()]);
    await show({language:'en'});
    await page.getByText(/30 MB and 64 megapixels/).waitFor();
    fail='请上传单张静态称重照片，暂不支持动图或多页图片。';
    await input.setInputFiles({...file,name:'animated.gif',mimeType:'image/gif',buffer:Buffer.from('GIF89a')});
    await page.getByText(/Animated or multi-page images.*photo-001/).waitFor();
    await page.getByRole('button',{name:'Keep Existing Photo'}).click();
    fail='';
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
    detail.task=task;
    detail.evidence_source='current';
    detail.can_unlink=true;
    detail.links=detail.links.map((r,i)=>({...r,id:i+1,state:'REVIEW',weight_version:'tag-'+i}));
    await show();
    const weights=page.locator('input.task-weight-input:visible');
    await weights.first().waitFor();
    assert.equal(await weights.count(),4);
    const save=page.getByRole('button',{name:'保存重量'});
    await weights.first().fill('0');
    assert.equal(await save.isDisabled(),true);
    assert.equal(await submit.isDisabled(),true);
    await page.getByRole('button',{name:'取消修改'}).click();
    assert.equal(await weights.first().inputValue(),'9.29');
    await weights.first().fill('9.28');
    await weights.nth(1).fill('0.2759');
    assert.equal(await submit.isDisabled(),true);
    await save.click();
    await page.getByText('使用重量已保存。').waitFor();
    assert.deepEqual(weightPayload,{task_id:49,changes:[{link_id:1,total:'9.28',weight_version:'tag-0'},
      {link_id:2,total:'0.2759',weight_version:'tag-1'}]});
    await page.getByText('10.6559 g',{exact:true}).first().waitFor();
    await show({language:'en'});
    await weights.first().waitFor();
    assert.equal(await weights.nth(1).inputValue(),'0.2759');
    await weights.first().fill('9.27');
    await page.getByRole('button',{name:'Save weights'}).waitFor();
    await show({history:true});
    await page.getByText('10.6559 g',{exact:true}).first().waitFor();
    assert.equal(await weights.count(),0);
    detail.task={...task,kind:'环保调查'};
    detail.weighing_photo_required=true;
    await show();
    await page.getByText('填写调查反馈').waitFor();
    assert.equal(await page.locator('.weighing-photo').count(),0);
    assert.deepEqual(errors,[]);
    console.log('Weighing photo size, orientation, original-file fallback, upload, replacement, submission, history and employee download passed.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
