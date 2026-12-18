// Never empty an output directory. Only the default local build may retire
// previously generated, unchanged JS/CSS from its verified Vite graph.
import {createHash} from 'node:crypto';
import {lstatSync, readFileSync, readdirSync, realpathSync, unlinkSync, writeFileSync} from 'node:fs';
import {dirname, join, resolve, sep} from 'node:path';
import {fileURLToPath} from 'node:url';
import {build} from 'vite';

const here=dirname(fileURLToPath(import.meta.url)),repo=dirname(here);
const local=join(repo,'static'),record='bundle-manifest.json';
const [flag,dir,...extra]=process.argv.slice(2);
if(flag!==undefined&&(!['--outDir','--manifest-only'].includes(flag)||!dir||extra.length))
  throw Error('Expected --outDir EMPTY_DIRECTORY or --manifest-only BUILT_DIRECTORY');
const root=dir?resolve(here,dir):local;
const digest=data=>createHash('sha256').update(data).digest('hex');
const stat=path=>lstatSync(path,{throwIfNoEntry:false});
const regular=path=>{const s=stat(path);return s?.isFile()&&s.nlink===1;};
const chunk=/[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css)/g;
function snapshot(){
  const bundle=join(root,'bundle'),index=join(root,'index.html');
  if(!regular(index)||!stat(bundle)?.isDirectory())throw Error('Missing or unsafe Vite directory');
  const html=readFileSync(index),todo=html.toString().match(chunk)||[],assets={};
  if(!todo.some(n=>/^index-.{8}\.js$/.test(n)))throw Error('Missing Vite entry');
  while(todo.length){
    const name=todo.pop();
    if(Object.hasOwn(assets,name))continue;
    const path=join(bundle,name);
    if(!regular(path))throw Error('Invalid or missing Vite chunk');
    const data=readFileSync(path);
    assets[name]=digest(data);
    todo.push(...(data.toString().match(chunk)||[]));
  }
  return {format:1,index:digest(html),assets:Object.fromEntries(Object.keys(assets).sort().map(n=>[n,assets[n]]))};
}
function previous(path){
  try{
    if(!regular(path))return {};
    const old=JSON.parse(readFileSync(path,'utf8')),live=snapshot();
    return old.format===1&&old.index===live.index&&Object.keys(live.assets).every(n=>old.assets[n]===live.assets[n])
      ?live.assets:{};
  }catch{return {};}
}
if(flag==='--manifest-only'){
  process.stdout.write(JSON.stringify(snapshot(),null,2)+'\n');
}else{
  const isolated=flag==='--outDir',manifest=join(isolated?root:here,record);
  let parent=root;
  while(!stat(parent)&&dirname(parent)!==parent)parent=dirname(parent);
  if(realpathSync(parent)!==parent||!stat(parent)?.isDirectory())throw Error('Unsafe build directory');
  if(isolated){
    if((root+sep).startsWith(repo+sep)||(stat(root)&&readdirSync(root).length))
      throw Error('Use an empty output directory outside this repository');
  }else{
    const bundle=join(local,'bundle');
    if(stat(bundle)&&(!stat(bundle).isDirectory()||readdirSync(bundle).some(n=>!regular(join(bundle,n)))))
      throw Error('Unexpected directory or link in static/bundle');
    for(const file of [manifest,join(root,'index.html'),join(root,'favicon.ico')])
      if(stat(file)&&!regular(file))throw Error('Unsafe build target');
  }
  const old=isolated?{}:previous(manifest);
  await build({root:here,build:{outDir:root,assetsDir:'bundle',emptyOutDir:false}});
  const next=snapshot();
  writeFileSync(manifest,JSON.stringify(next,null,2)+'\n');
  if(!isolated&&root===local&&realpathSync(join(local,'bundle'))===join(local,'bundle')){
    for(const [name,hash] of Object.entries(old)){
      if(Object.hasOwn(next.assets,name))continue;
      const target=join(local,'bundle',name);
      if(regular(target)&&digest(readFileSync(target))===hash)unlinkSync(target);
    }
  }
}
