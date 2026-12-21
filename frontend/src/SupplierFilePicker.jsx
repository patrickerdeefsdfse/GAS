import React from 'react';
import {useSupplierText} from './SupplierLanguage';
import './supplier-file-picker.css';

export default function SupplierFilePicker({multiple,buttonLabel,...props}) {
  const t=useSupplierText();
  return <span className="supplier-file-picker">
    <input {...props} type="file" multiple={multiple}/>
    <span aria-hidden="true">{buttonLabel??t(multiple?'选择多个文件':'选择文件')}</span>
  </span>;
}
