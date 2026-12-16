// Keep IAM on the public port. Only a verified GPM upload endpoint may receive files.
const publicOrigin='https://gpm.megmeet.com:7443';
const standardOrigin='https://gpm.megmeet.com';
let probe,expires=0;
async function canReachStandardPort(){
  if(window.location.origin!==publicOrigin)return false;
  if(probe&&Date.now()<expires)return probe;
  expires=Date.now()+60000;
  probe=(async()=>{
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),3000);
    try{
      const response=await fetch(standardOrigin+'/api/uploads/ready',{
        signal:controller.signal,credentials:'omit',mode:'cors',redirect:'error',cache:'no-store'
      });
      return response.ok && response.headers.get('Content-Type')?.includes('application/json')
        && (await response.json()).upload==='gpm-multipart-v1';
    }catch{return false;}
    finally{clearTimeout(timer);}
  })();
  return probe;
}

const isFile=value=>typeof File!=='undefined'&&value instanceof File;
function requestBody(value){
  if(value instanceof FormData)return value;
  if(isFile(value)){
    const form=new FormData();form.append('file',value);return form;
  }
  const files=[];
  const json=JSON.stringify(value,(_,item)=>{
    if(!isFile(item))return item;
    return {__gpm_file__:files.push(item)-1};
  });
  if(!files.length)return json;
  // JSON carries business fields only. Original files are separate native parts.
  const form=new FormData();
  for(const file of files)form.append('file',file);
  form.append('payload',json);
  return form;
}

export async function preparePost(path,value,options){
  options.method='POST';
  options.headers={'X-Workbench':'1'};
  options.body=requestBody(value);
  if(!(options.body instanceof FormData)){
    options.headers['Content-Type']='application/json';
    return path;
  }
  const files=options.body.getAll('file').filter(file=>isFile(file)&&file.name);
  if(!files.length)return path;
  const url=new URL(path,window.location.href);
  if(url.origin!==window.location.origin||!url.pathname.startsWith('/api/'))throw Error('上传地址无效。');
  url.searchParams.delete('filename');
  url.searchParams.delete('size');
  const query=files.map(file=>'filename='+encodeURIComponent(file.name)+'&size='+file.size).join('&');
  // Check reachability without a file. Never retry an ambiguous or rejected POST.
  const crossPort=await canReachStandardPort();
  Object.assign(options,{mode:crossPort?'cors':'same-origin',credentials:crossPort?'include':'same-origin',
    redirect:'error',cache:'no-store'});
  return (crossPort?standardOrigin:'')+url.pathname+url.search+(url.search?'&':'?')+query;
}
