import Pager from './Pager';
import React,{forwardRef,useContext,useImperativeHandle,useRef,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import catalog from '../../supplemental_catalog.json';
import {decode,fmt} from './domain';
import {Btn} from './ui';
import {SupplierLanguage} from './SupplierLanguage';
import './svhc-notes.css';

const exceeds=value=>Number.isFinite(Number(value))&&Number(value)>1000;
const blank=value=>!String(value??'').trim();
const incomplete=note=>!/\p{L}/u.test(note||'')||/^(?:ND|N\/?A|无|不适用)$/i.test(note.trim());

export function svhcNoteIssues(values={},notes={}) {
  const issues=[];
  for(const {key} of catalog.REACH) {
    if(exceeds(values[key])&&incomplete(notes[key]))issues.push({key,field:'note'});
    else if(blank(values[key])&&!blank(notes[key]))issues.push({key,field:'result'});
  }
  return issues;
}

export function SvhcReviewNotes({report}) {
  if(report.kind!=='REACH'||!report.use_notes)return null;
  const values=report.values??decode(report.values_json,{});
  const items=catalog.REACH.filter(row=>!blank(report.use_notes[row.key]));
  if(!items.length)return null;
  return <details className="svhc-review-notes" open={items.some(row=>exceeds(values[row.key]))}>
    <summary>SVHC 用途及原因（{items.length} 项）</summary>
    {items.map(({key,zh,en})=><div key={key}>
      <strong>{key} · {zh||en}　{fmt(values[key])}{Number.isFinite(Number(values[key]))?' ppm':''}</strong>
      <p>{report.use_notes[key]}</p>
    </div>)}
  </details>;
}

const SupplementalResults=forwardRef(function SupplementalResults({kind,values={},change,readings=[],fillBlankND,notes={},onNote},ref) {
  const [search,setSearch]=useState('');
  const [page,setPage]=useState(0);
  const fieldset=useRef(null);
  const en=useContext(SupplierLanguage)==='en';
  const entries=catalog[kind];
  const matches=entries.filter(row=>Object.values(row).join(' ').toLowerCase().includes(search.trim().toLowerCase()));
  const missing=entries.filter(row=>String(values[row.key]??'').trim()==='');
  const reach=kind==='REACH';
  const over=reach?entries.filter(row=>exceeds(values[row.key])):[];
  const outstanding=over.filter(row=>incomplete(notes[row.key]));
  function locate(key,field='note'){
    const index=entries.findIndex(row=>row.key===key);
    if(index<0)return;
    setSearch('');setPage(Math.floor(index/20));
    requestAnimationFrame(()=>{
      const el=fieldset.current?.querySelector('[data-entry="REACH-'+field+'-'+key+'"]');
      el?.scrollIntoView({block:'center'});el?.focus({preventScroll:true});
    });
  }
  useImperativeHandle(ref,()=>({locate}));
  const heading=kind==='REACH'?'SVHC':(en?'Halogens':'卤素');
  const confirmedND=[...new Set(readings.filter(r=>r.value==='ND'&&!r.issue&&values[r.key]==='NA').map(r=>r.key))];
  return <fieldset ref={fieldset}><legend>{heading}{en?' test results':'检测结果'}</legend>
    <p>{en?'Use ND for not detected, NA for explicitly untested or inapplicable items, or enter the measured value in ppm. Completed':'未检出填 ND，原件明确未测或不适用填 NA，有实测值按 ppm 填写。已填写'} <span aria-live="polite">{entries.length-missing.length} / {entries.length}</span></p>
    {change&&fillBlankND&&<div className="actions rohs-fill-actions">
      <Btn disabled={!missing.length} onClick={()=>fillBlankND(missing.map(row=>row.key))}>一键 ND（仅填空项）</Btn>
      {entries.length>20&&<span className="hint">{en?'Fills blank results on all pages of this report, including those hidden by the search.':'填写本报告所有页的空项，包括搜索时未显示的项目。'}</span>}
    </div>}
    {change&&confirmedND.length>0&&<Btn quiet onClick={()=>change(Object.fromEntries(confirmedND.map(key=>[key,'ND'])))}>{en?'Apply ND confirmed in the report':'填入原件已确认的 ND'}</Btn>}
    {reach&&onNote&&<div className="svhc-note-guide">
      <span>{en?'Above 0.1% (1,000 ppm), explain the specific use of each substance and why its concentration exceeds this level.':'单项超过 0.1%（1,000 ppm）时，须在备注中说明该物质的具体用途及超出原因。'}</span>
      {outstanding.length>0&&<Btn link onClick={()=>locate(outstanding[0].key)}>
        {en?'Go to missing notes ('+outstanding.length+')':'定位待填备注（'+outstanding.length+' 项）'}</Btn>}
    </div>}
    {entries.length>20&&<label>{en?'Search by substance name or CAS number':'查找物质名称或 CAS 号'}<input value={search} onChange={e=>{setSearch(e.target.value);setPage(0);}}/></label>}
    {over.length>0&&!onNote&&<div className="svhc-note-guide"><strong>{en?'Above 0.1%':'超过 0.1%'}</strong>
      {over.map(({key})=><Btn key={key} link onClick={()=>locate(key)}>{key}</Btn>)}</div>}
    <div className="scroll"><FlexibleTable tableId={'supplemental-'+kind} className={reach?'svhc-table':''}><thead><tr>
      <th>{en?'Item':'项目'}</th><th>{en?'Substance name':'中文物质名称'}</th><th>{en?'CAS number':'CAS 号'}</th>
      <th data-keep={change?'true':undefined}>{en?'Result (ppm)':'结果（ppm）'}</th>
      {reach&&<th data-keep={onNote?'true':undefined}>{en?'Notes (use and reason)':'备注（用途及超出原因）'}</th>}
    </tr></thead><tbody>
      {matches.slice(page*20,page*20+20).map(row=>{
        const required=reach&&exceeds(values[row.key]);
        const note=notes[row.key]||'';
        const needNote=required&&incomplete(note);
        return <tr key={row.key} className={required?'svhc-over':undefined}>
          <td>{row.key}</td><td title={en?row.zh:row.en}>{en?row.en||row.zh:row.zh||row.en}</td><td>{row.cas}</td>
          <td data-keep={change?'true':undefined}>{change?<input data-entry={kind+'-result-'+row.key} aria-label={row.key+(en?' test result':' 检测结果')} value={values[row.key]??''}
            aria-invalid={reach&&blank(values[row.key])&&!blank(note)||undefined} onChange={e=>change({[row.key]:e.target.value})}/>:fmt(values[row.key])}</td>
          {reach&&<td data-keep={onNote?'true':undefined} className="svhc-note-cell">
            {onNote?<textarea rows={1} maxLength={500} data-entry={'REACH-note-'+row.key} value={note}
              title={note||undefined} aria-label={row.key+(en?' notes on use and reason':' 备注（用途及超出原因）')}
              aria-required={required} aria-invalid={needNote||undefined}
              placeholder={required?(en?'Required · use and reason':'必填 · 请说明具体用途及超出原因'):''}
              onChange={e=>onNote(row.key,e.target.value)}/>:
              <span tabIndex={required?-1:undefined} data-entry={'REACH-note-'+row.key} title={note||undefined}>{note||(required?(en?'No note recorded':'未记录说明'):'—')}</span>}
          </td>}
        </tr>;
      })}
    </tbody></FlexibleTable></div>
    {matches.length>20&&<Pager page={page+1} pages={Math.ceil(matches.length/20)} onChange={n=>setPage(n-1)}/>}
  </fieldset>;
});

export default SupplementalResults;
