import React from 'react';
import SupplierFilePicker from './SupplierFilePicker';
import {useSupplierText} from './SupplierLanguage';
import './weighing-photo.css';

export default function WeighingPhoto({taskId,photo,required,editable,working,error,adjusted,onUpload,onKeep}) {
  const t=useSupplierText();
  const id='weighing-photo-'+taskId;
  const url='/api/tasks/'+encodeURIComponent(taskId)+'/weighing-photo';
  const uploading=working==='photo';
  const label=t(photo?'替换称重照片':'上传称重照片');
  return <div className="weighing-photo">
    <dt>{t('物料称重照片')} {editable&&required&&<strong>{t('必传')}</strong>}</dt>
    <dd>
      <div className="weighing-photo-actions">
        {editable&&<SupplierFilePicker id={id} accept="image/*,.jpg,.jpeg,.png,.webp,.heic,.heif,.avif,.bmp,.tif,.tiff,.gif" aria-label={label}
          aria-describedby={id+'-hint'} aria-required={Boolean(required&&!photo)}
          buttonLabel={uploading?t('正在处理并上传照片…'):label} disabled={Boolean(working)}
          onChange={event=>{
            const file=event.currentTarget.files[0];
            event.currentTarget.value='';
            if(file)onUpload(file);
          }}/>}
        <span role="status">{photo?<a download={photo.filename} href={url+'?sha='+encodeURIComponent(photo.sha)}>
          {t('下载称重照片')} · {photo.filename}</a>:!editable&&t('未上传')}</span>
      </div>
      {editable&&<small id={id+'-hint'}>{t('请拍清物料和秤上读数。支持 JPG、PNG、WebP、HEIC、HEIF、AVIF、BMP、TIFF、GIF 等静态图片。单张不超过 30 MB、6400 万像素。大图可能缩小或转为 JPG 存档。')}</small>}
      {editable&&photo&&adjusted&&!error&&!uploading&&<small role="status">{t('照片已按调整后的尺寸、格式或文件名存档，请下载核对秤上读数是否清晰。')}</small>}
      {editable&&error&&<div role="alert" className="error-msg">{t(error)} {photo&&
        <button type="button" disabled={Boolean(working)} onClick={onKeep}>{t('保留原照片')}</button>}</div>}
    </dd>
  </div>;
}
