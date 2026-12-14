import React,{useContext,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import catalog from '../../supplemental_catalog.json';
import {fmt} from './domain';
import {Btn} from './ui';
import {SupplierLanguage} from './SupplierLanguage';

export default function SupplementalResults({kind,values={},change,readings=[],fillBlankND}) {
  const [search,setSearch]=useState('');
  const [page,setPage]=useState(0);
  const en=useContext(SupplierLanguage)==='en';
  const entries=catalog[kind];
  const matches=entries.filter(row=>Object.values(row).join(' ').toLowerCase().includes(search.trim().toLowerCase()));
  const missing=entries.filter(row=>String(values[row.key]??'').trim()==='');
  const heading=kind==='REACH'?'SVHC':(en?'Halogens':'卤素');
  const confirmedND=[...new Set(readings.filter(r=>r.value==='ND'&&!r.issue&&values[r.key]==='NA').map(r=>r.key))];
  return <fieldset><legend>{heading}{en?' test results':'检测结果'}</legend>
    <p>{en?'Use ND for not detected, NA for explicitly untested or inapplicable items, or enter the measured value in ppm. Completed':'未检出填 ND，原件明确未测或不适用填 NA，有实测值按 ppm 填写。已填写'} <span aria-live="polite">{entries.length-missing.length} / {entries.length}</span></p>
    {change&&fillBlankND&&<div className="actions rohs-fill-actions">
      <Btn disabled={!missing.length} onClick={()=>fillBlankND(missing.map(row=>row.key))}>一键 ND（仅填空项）</Btn>
      {entries.length>20&&<span className="hint">{en?'Fills blank results on all pages of this report, including those hidden by the search.':'填写本报告所有页的空项，包括搜索时未显示的项目。'}</span>}
    </div>}
    {change&&confirmedND.length>0&&<Btn quiet onClick={()=>change(Object.fromEntries(confirmedND.map(key=>[key,'ND'])))}>{en?'Apply ND confirmed in the report':'填入原件已确认的 ND'}</Btn>}
    {entries.length>20&&<label>{en?'Search by substance name or CAS number':'查找物质名称或 CAS 号'}<input value={search} onChange={e=>{setSearch(e.target.value);setPage(0);}}/></label>}
    <div className="scroll"><FlexibleTable tableId={'supplemental-'+kind}><thead><tr><th>{en?'Item':'项目'}</th><th>{en?'Substance name':'中文物质名称'}</th><th>{en?'CAS number':'CAS 号'}</th><th data-keep={change?'true':undefined}>{en?'Result (ppm)':'结果（ppm）'}</th></tr></thead><tbody>
      {matches.slice(page*20,page*20+20).map(row=><tr key={row.key}><td>{row.key}</td><td title={en?row.zh:row.en}>{en?row.en||row.zh:row.zh||row.en}</td><td>{row.cas}</td>
        <td data-keep={change?'true':undefined}>{change?<input aria-label={row.key+(en?' test result':' 检测结果')} value={values[row.key]??''} onChange={e=>change({[row.key]:e.target.value})}/>:fmt(values[row.key])}</td></tr>)}
    </tbody></FlexibleTable></div>
    {matches.length>20&&<div className="actions"><Btn quiet disabled={!page} onClick={()=>setPage(page-1)}>{en?'Previous':'上一页'}</Btn>
      <span>{page+1} / {Math.ceil(matches.length/20)}</span><Btn quiet disabled={(page+1)*20>=matches.length} onClick={()=>setPage(page+1)}>{en?'Next':'下一页'}</Btn></div>}
  </fieldset>;
}
