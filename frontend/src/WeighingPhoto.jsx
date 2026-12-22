import React from 'react';
import SupplierFilePicker from './SupplierFilePicker';
import {useSupplierText} from './SupplierLanguage';
import './weighing-photo.css';

export default function WeighingPhoto({taskId,photo,required,editable,working,error,onUpload,onKeep}) {
  const t=useSupplierText();
  const id='weighing-photo-'+taskId;
  const url='/api/tasks/'+encodeURIComponent(taskId)+'/weighing-photo';
  const uploading=working==='photo';
  const label=t(photo?'替换称重照片':'上传称重照片');
  return <div className="weighing-photo">
    <dt>{t('物料称重照片')} {editable&&required&&<strong>{t('必传')}</strong>}</dt>
    <dd>
      <div className="weighing-photo-actions">
        {editable&&<SupplierFilePicker id={id} accept=".jpg,.jpeg,.png,.webp" aria-label={label}
          aria-describedby={id+'-hint'} aria-required={Boolean(required&&!photo)}
          buttonLabel={uploading?t('正在上传…'):label} disabled={Boolean(working)}
          onChange={event=>{
            const file=event.currentTarget.files[0];
            event.currentTarget.value='';
            if(file)onUpload(file);
          }}/>}
        <span role="status">{photo?<a download={photo.filename} href={url+'?sha='+encodeURIComponent(photo.sha)}>
          {t('下载称重照片')} · {photo.filename}</a>:!editable&&t('未上传')}</span>
      </div>
      {editable&&<small id={id+'-hint'}>{t('请拍清物料和秤上读数。支持 JPG、PNG、WebP，最大 10 MB。')}</small>}
      {editable&&error&&<div role="alert" className="error-msg">{t(error)} {photo&&
        <button type="button" disabled={Boolean(working)} onClick={onKeep}>{t('保留原照片')}</button>}</div>}
    </dd>
  </div>;
}
