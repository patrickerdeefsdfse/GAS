const MiB=1024*1024;
const maxSide=3200;

// Only inspect enough metadata to choose a JPEG resize. The service validates
// the actual file. Do not flatten animated formats, multi-page photos or MPOs.
function jpegSize(data){
  if(data.byteLength<4||data.getUint16(0)!==0xffd8)return;
  let width=0,height=0,orientation=1;
  for(let i=2;i+4<=data.byteLength;){
    if(data.getUint8(i++)!==0xff)return;
    const marker=data.getUint8(i++);
    const end=i+data.getUint16(i);
    if(end<=i+2||end>data.byteLength)return;
    if(marker===0xda){
      if(!width||!height)return;
      return orientation>=5?{width:height,height:width}:{width,height};
    }
    if(marker===0xe2&&data.getUint32(i+2)===0x4d504600)return; // MPF
    if(marker===0xe1&&data.getUint32(i+2)===0x45786966&&data.getUint16(i+6)===0){
      // Resize options use upright dimensions. The decoder applies the rotation.
      const start=i+8;
      const little=data.getUint16(start)===0x4949;
      if((!little&&data.getUint16(start)!==0x4d4d)||data.getUint16(start+2,little)!==42)return;
      const dir=start+data.getUint32(start+4,little);
      if(dir+2>end)return;
      const entries=data.getUint16(dir,little);
      if(dir+2+entries*12>end)return;
      for(let j=0;j<entries;j++){
        const tag=dir+2+j*12;
        if(data.getUint16(tag,little)!==0x0112)continue;
        if(data.getUint16(tag+2,little)!==3||data.getUint32(tag+4,little)!==1)return;
        orientation=data.getUint16(tag+8,little);
        if(orientation<1||orientation>8)return;
      }
    }
    if(marker===0xc0||marker===0xc2){
      if(width||end<i+8)return;
      height=data.getUint16(i+3);
      width=data.getUint16(i+5);
    }
    i=end;
  }
}

async function shrink(file,{width,height}){
  const scale=Math.min(1,maxSide/Math.max(width,height));
  const w=Math.max(1,Math.round(width*scale)),h=Math.max(1,Math.round(height*scale));
  const canvas=document.createElement('canvas');
  const bitmap=await createImageBitmap(file,{
    imageOrientation:'from-image',resizeWidth:w,resizeHeight:h,resizeQuality:'high'
  });
  try{
    if(bitmap.width!==w||bitmap.height!==h)return file;
    canvas.width=w;
    canvas.height=h;
    canvas.getContext('2d').drawImage(bitmap,0,0);
    const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',.92));
    if(!blob?.size||blob.type!=='image/jpeg'||blob.size>=file.size)return file;
    const base=file.name.replace(/\.[^.]*$/,'')||'weighing';
    return new File([blob],base+'.jpg',{type:'image/jpeg'});
  }finally{
    bitmap.close();
    canvas.width=canvas.height=0;
  }
}

export async function prepareWeighingPhoto(file){
  if(!file.size||file.size>30*MiB)throw Error('请上传不超过 30 MB 的单张称重照片。');
  if(typeof createImageBitmap!=='function'||!file.arrayBuffer)return file;
  let size;
  try{
    size=jpegSize(new DataView(await file.slice(0,256*1024).arrayBuffer()));
    if(!size||new DataView(await file.slice(-2).arrayBuffer()).getUint16(0)!==0xffd9)return file;
  }catch{return file;}
  if(size.width*size.height>64000000)throw Error('照片像素过高，请缩小至 6400 万像素以内。');
  if(file.size<=2*MiB&&Math.max(size.width,size.height)<=maxSide)return file;
  try{return await shrink(file,size);}
  catch{return file;} // Older browser, unsupported decoder or insufficient local memory.
}
