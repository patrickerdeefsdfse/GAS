import React, {useEffect, useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import './native-tables.css';
import {api, EMPTY_DISPLAY} from './domain';
import {ErrorText} from './ui';
import {ColumnButton,ColumnDialog,ActiveColumns} from './ColumnSearch';

const columns = {category:'报告类别',owner:'旧供应商',parts:'旧料号',report:'报告信息',expiry:'旧库到期日',original:'原件'};
const header = key => columns[key];
const display = value => value || EMPTY_DISPLAY;

export default function LegacyReports() {
  const [term, setTerm] = useState('');
  const [query, setQuery] = useState({q:'', verified:'all', page:1,columns:{}});
  const [editing,setEditing]=useState(null);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    setError('');
    const {columns:filters,...other}=query;
    const params=new URLSearchParams(other);
    if(Object.keys(filters).length)params.set('columns',JSON.stringify(filters));
    api('/api/legacy-reports?' + params, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setResult(value); })
      .catch(err => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [query]);
  function change(changes) { setQuery(previous => ({...previous, page:1, ...changes})); }
  function setColumns(filters){change({columns:filters})}
  function closeFilter(){const button=editing?.button;setEditing(null);button?.focus()}
  return <section aria-label="旧系统历史报告">
    <p>按旧料号、供应商或报告编号查询。报告信息来自旧 GPCM，供查阅和下载原件。当前物料认证结论请在认证流程中查看。</p>
    <form className="actions" onSubmit={event => { event.preventDefault(); change({q:term.trim()}); }}>
      <label>查询条件<input type="search" maxLength={220} value={term} onChange={e => setTerm(e.target.value)}
        placeholder="旧料号、供应商、报告编号或档案编号"/></label>
      <label>原件状态<select value={query.verified} onChange={e => change({verified:e.target.value, q:term.trim()})}>
        <option value="all">全部</option><option value="yes">可下载</option><option value="no">待回传核验</option>
      </select></label><button type="submit">查询</button>
    </form>
    <ActiveColumns filters={query.columns} setFilters={setColumns} header={header}/>
    {editing&&<ColumnDialog current={editing} header={header} filters={query.columns} apply={setColumns} close={closeFilter}/>}
    <ErrorText error={error}/>
    {!result&&!error&&<p role="status">正在查询历史报告…</p>}
    {result&&<p role="status">共 {result.total} 份</p>}
    <div className="table-wrap legacy-table-wrap"><FlexibleTable tableId="legacy-reports" aria-label="旧系统历史报告"><thead><tr>
        {Object.entries(columns).map(([key,label])=><th key={key} scope="col" data-keep={key==='original'?'true':undefined}><span className="filter-heading"><span className="heading-label">{label}</span>
          <ColumnButton label={label} active={!!query.columns[key]} open={button=>setEditing({key,button})}/>
        </span></th>)}
      </tr></thead><tbody>{result?.rows.map(row => <tr key={row.id}>
        <td>{display(row.category_label || row.category)}</td>
        <td>{[row.owner_name,row.owner_code].filter(Boolean).join(' · ')||EMPTY_DISPLAY}</td>
        <td data-keep={row.parts.length>1?'true':undefined} title={row.parts.join('、')}>{row.parts.length>1?<details className="native-cell-details"><summary>{row.parts[0]} 等 {row.parts.length} 个</summary>
          {row.parts.map(part => <div key={part}>{part}</div>)}</details>:display(row.parts[0])}</td>
        <td data-keep="true" title={[row.report_number,row.registration&&'旧登记号 '+row.registration,row.sample&&'样品 '+row.sample,'档案编号 '+row.id,row.filename].filter(Boolean).join(' · ')}>
          <details className="native-cell-details"><summary>{row.report_number||row.registration||row.sample||'档案编号 '+row.id}</summary>
            {row.registration&&<div>旧登记号 {row.registration}</div>}{row.sample&&<div>样品 {row.sample}</div>}
            <div>档案编号 {row.id}</div>{row.filename&&<div>{row.filename}</div>}
          </details></td>
        <td>{display(row.expiry?.slice(0,10))}</td>
        <td data-keep="true">{row.verified?<a href={'/api/legacy-reports/'+row.id+'/original'} download>下载原件</a>:'待回传核验'}</td>
      </tr>)}</tbody></FlexibleTable></div>
      {result&&!result.rows.length&&<p>没有符合条件的旧报告。</p>}
      {result&&result.total>result.page_size&&<div className="actions">
        <button type="button" disabled={query.page===1} onClick={()=>change({page:query.page-1})}>上一页</button>
        <span>第 {result.page} / {Math.ceil(result.total/result.page_size)} 页</span>
        <button type="button" disabled={query.page*result.page_size>=result.total} onClick={()=>change({page:query.page+1})}>下一页</button>
      </div>}
  </section>;
}
