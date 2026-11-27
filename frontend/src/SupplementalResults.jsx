import React,{useContext,useState} from 'react';
import catalog from '../../supplemental_catalog.json';
import {fmt} from './domain';
import {Btn} from './ui';
import {SupplierLanguage} from './SupplierLanguage';

export default function SupplementalResults({kind,values={},change}) {
  const [search,setSearch]=useState('');
  const [page,setPage]=useState(0);
  const en=useContext(SupplierLanguage)==='en';
  const entries=catalog[kind];
  const matches=entries.filter(row=>Object.values(row).join(' ').toLowerCase().includes(search.trim().toLowerCase()));
  const missing=entries.filter(row=>String(values[row.key]??'').trim()==='');
  const heading=kind==='REACH'?(en?'SVHC (253 substances)':'SVHC 253 项'):(en?'Halogens (3 substances)':'卤素 3 项');
  return <fieldset><legend>{heading}{en?' test results':'检测结果'}</legend>
    <p>{en?'Enter ND, NA or the reported value in ppm. Leave untested items blank. Completed':'按原件填写 ND、NA 或数值（ppm），未检测项可留空。已填写'} {entries.length-missing.length} / {entries.length}</p>
    {change&&<Btn quiet disabled={!missing.length} onClick={()=>change({...values,...Object.fromEntries(missing.map(row=>[row.key,'ND']))})}>{en?'Fill blanks with ND':'一键 ND（仅填空项）'}</Btn>}
    {entries.length>20&&<label>{en?'Search by substance name or CAS number':'查找物质名称或 CAS 号'}<input value={search} onChange={e=>{setSearch(e.target.value);setPage(0);}}/></label>}
    <div className="scroll"><table><thead><tr><th>{en?'Item':'项目'}</th><th>{en?'Substance name':'中文物质名称'}</th><th>{en?'CAS number':'CAS 号'}</th><th>{en?'Result (ppm)':'结果（ppm）'}</th></tr></thead><tbody>
      {matches.slice(page*20,page*20+20).map(row=><tr key={row.key}><td>{row.key}</td><td title={en?row.zh:row.en}>{en?row.en||row.zh:row.zh||row.en}</td><td>{row.cas}</td>
        <td>{change?<input aria-label={row.key+(en?' test result':' 检测结果')} value={values[row.key]??''} onChange={e=>change({...values,[row.key]:e.target.value})}/>:fmt(values[row.key])}</td></tr>)}
    </tbody></table></div>
    {matches.length>20&&<div className="actions"><Btn quiet disabled={!page} onClick={()=>setPage(page-1)}>{en?'Previous':'上一页'}</Btn>
      <span>{page+1} / {Math.ceil(matches.length/20)}</span><Btn quiet disabled={(page+1)*20>=matches.length} onClick={()=>setPage(page+1)}>{en?'Next':'下一页'}</Btn></div>}
  </fieldset>;
}
