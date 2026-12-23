import React,{useEffect,useRef,useState} from 'react';
import {CatalogControls,useCatalog} from './Catalog';
import {api,terms} from './domain';
import {Btn,ErrorText,Field,SearchTable,Table,useApp} from './ui';
import {statusName} from './TaskCenter';

export const columnLabels={batch_id:'批次编号',batch_kind:'数据类型',received_at:'接收时间',data_scope:'数据范围',
  outcome:'处理结果',task:terms.flowNumber,row_count:'总行数',result_counts:'逐行统计',row:'原报文行号',item_count:'成员数',
  available_suppliers:'可选供应商',manufacturer_code:'制造商编码',manufacturer_name:'制造商名称',model_code:'型号编码',
  model_name:'型号名称',organization:'组织',model_match:'型号匹配',line_id:'子件行号',quantity:'用量',unit:'单位',
  is_pro:'工艺标记',is_touch:'接触标记',replacement_list:'替代料号'};

export function sampleKey(...values) {
  return values.some(value=>typeof value==='string'&&value.startsWith('QA-'));
}

export function withScope(row,demo) {
  return {...row,demo,data_scope:demo?'联调演示':'业务数据'};
}

export function useErpRead(url,version) {
  const [state,setState]=useState(null);
  useEffect(()=>{
    if(!url) return;
    const request=new AbortController();
    api(url,undefined,request.signal).then(data=>{
      if(!request.signal.aborted) setState({url,version,data});
    }).catch(error=>{
      if(!request.signal.aborted) setState({url,version,error});
    });
    return ()=>request.abort();
  },[url,version]);
  return state&&state.url===url&&state.version===version?state:{loading:Boolean(url)};
}

function ItemDossierDownload({item,scope,supplier,project,bom}) {
  const [busy,setBusy]=useState(false),[error,setError]=useState(null),[notice,setNotice]=useState('');
  const request=useRef(null);
  const byBom=Boolean(project&&bom);
  useEffect(()=>()=>request.current?.abort(),[]);

  async function download() {
    if(request.current)return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(true);setError(null);setNotice('');
    try {
      const params=new URLSearchParams({scope,export:'dossier',...(byBom?{project,bom}:{item})});
      if(!byBom&&supplier)params.set('supplier',supplier);
      const {blob,warnings}=await api('/api/item?'+params,undefined,controller.signal,{downloadInfo:true});
      if(controller.signal.aborted)return;
      const href=URL.createObjectURL(blob);
      const link=document.createElement('a');
      const prefix=byBom?[project,bom]:[item,supplier];
      link.href=href;link.download=[...prefix,'环保资料'].filter(Boolean).join('-')+'.zip';
      document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(href),3000);
      setNotice(warnings?'已下载，请查阅表内「资料提示」':'已下载物料明细及报告。');
    } catch (e) {
      if(controller.signal.aborted)return;
      setError(e);
    } finally {
      if(!controller.signal.aborted){request.current=null;setBusy(false);}
    }
  }
  return <>
    <Btn link disabled={busy} onClick={download}>{busy?'正在打包…':byBom?'导出该 BOM 明细及报告':supplier?'导出该供应商资料':'导出明细及报告'}</Btn>
    {notice&&<p className="hint" role="status">{notice}</p>}<ErrorText error={error}/>
  </>;
}

function BomDetails({loaded}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取 BOM 成员…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const rows=(loaded.data?.items||[]).map(row=>({...row,available_suppliers:(row.options||[]).map(option=>option.supplier)}));
  const columns=['item','description','supplier','available_suppliers'];
  const engineering=loaded.data?.erp,components=engineering?.components||[];
  const componentColumns=['line_id','item','quantity','unit','is_pro','is_touch','replacement_list'];
  return <><SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={columnLabels}
    empty="这个 BOM 暂无成员。"/>
    {components.length>0&&<><h3>ERP 子件明细 · {engineering.version}</h3>
      <SearchTable rows={components} cols={componentColumns} mobileColumns={componentColumns} columnLabels={columnLabels}/></>}
  </>;
}

function ItemDetails({item,scope,selectBom,disabled}) {
  const {navigate,open}=useApp();
  const {code,makers=[],maker_count=0}=item;
  const sources=useCatalog('relations',{scope,item:code,profile:1});
  const boms=useCatalog('boms',{scope,linked_item:code,profile:1});
  const [picked,pick]=useState(null),[retry,setRetry]=useState(0);
  const selected=boms.rows.find(r=>r.project===picked?.project&&r.bom===picked?.bom);
  const detail=useErpRead(selected?'/api/bom/sources?'+new URLSearchParams({project:selected.project,bom:selected.bom}):null,retry);
  const sourceHeaders={item:'物料编码',supplier:'供应商编码',supplier_name:'供应商名称',flow_status:'最新认证状态',
    flow_no:'相关流程',brand:'品牌 / 制造商',mpn:'厂家型号',active:'供货状态',is_default:'默认供货',manufacturer_code:'制造商编码',exempt:'免触发说明'};
  const sourceRows=sources.rows.map(r=>({...r,brand:r.source_brand??r.brand,mpn:r.model_name||r.mpn,
    flow_status:r.task_id?statusName({state:r.task_status,returned:r.returned}):'未关联'}));
  const noSupplier=makers.length?'已收到制造商资料，尚无对应的供应商供货关系。':'当前范围内没有该物料的供货关系。';
  return <div className="erp-item-detail">
    <div className="erp-item-meta">
      <strong>{code}</strong>
      {(item.category_code||item.category_name)&&<span>物料分类　{[item.category_code,item.category_name].filter(Boolean).join(' · ')}</span>}
      {item.organization&&<span>组织　{item.organization}</span>}
      {item.revision&&<span>修订版　{item.revision}</span>}
      <Btn link onClick={()=>open('item',{item:code})}>查看环保资料</Btn>
    </div>
    <h3>供货关系 · {code}</h3>
    {(!sources.loading&&!sources.error||sources.hasColumns)&&<Table label="供货关系" rows={sourceRows} cols={Object.keys(sourceHeaders)}
      columnLabels={sourceHeaders} {...sources.tableFilters}
      actions={r=><ItemDossierDownload key={r.supplier} item={code} supplier={r.supplier} scope={scope}/>}
      empty={sources.loading?'正在读取…':sources.error?'读取失败，请重试或清除筛选。':noSupplier+' 请核对 ERP 物料与供应商关系推送。'}
      renderCell={(key,row)=>{
        if(key==='supplier')return row.supplier;
        if(key==='brand')return [row.brand,row.manufacturer_name].filter((v,i,a)=>v&&a.indexOf(v)===i).join(' · ')||'—';
        if(key==='active')return row.active?'启用':'停用';
        if(key==='flow_no'&&row.task_id)return <Btn link onClick={()=>navigate(terms.history,{task:row.task_id})}>
          {row.flow_no||'#'+row.task_id} · 详情</Btn>;
        return null;
      }}/>}
    <CatalogControls catalog={sources}/>
    {makers.length>0&&<details className="erp-makers" open={!item.relation_count}>
      <summary>ERP 制造商与型号 · {maker_count} 条</summary>
      <p className="hint">制造商资料仅供核对，供货供应商以 ERP 供货关系为准。</p>
      <Table label="ERP 制造商与型号" rows={makers} cols={['manufacturer_code','manufacturer_name','brand','model_name','model_code','active','origin']}
        columnLabels={{...columnLabels,model_name:'厂家型号',active:'型号状态',origin:'资料来源'}}
        renderCell={(k,r)=>k==='active'?(r.active==null?'—':r.active?'启用':'停用'):k==='origin'?(r.origin==='sources'?'供货关系':'制造商主档'):null}/>
    </details>}
    <h3>关联 BOM</h3>
    {(!boms.loading&&!boms.error||boms.hasColumns)&&<Table label="关联 BOM" rows={boms.rows} cols={['project','bom','is_parent']}
      actions={selectBom&&(b=><><Btn link disabled={disabled} onClick={()=>selectBom(bomKey(b))}>选择并查看</Btn>
        <ItemDossierDownload key={bomKey(b)} project={b.project} bom={b.bom} scope={scope}/></>)}
      {...boms.tableFilters} columnLabels={{is_parent:'物料位置'}} empty={boms.loading?'正在读取…':boms.error?'读取失败，请重试或清除筛选。':
        '当前范围内未找到该料号作为母件或子件的 BOM。请核对 ERP 母件编号、子件清单和 BOM 同步回执。'}
      renderCell={(key,row)=>key==='is_parent'?(row.is_parent?'母件':'子件'):key==='bom'?
        <Btn link aria-expanded={row===selected} onClick={()=>pick(row===selected?null:row)}>{row.bom}</Btn>:null}/>}
    <CatalogControls catalog={boms}/>
    {selected&&<section aria-label="BOM 成员">
      <div className="toolbar"><h3>{selected.project} · {selected.bom} 成员</h3>
        <Btn quiet onClick={()=>pick(null)}>收起成员</Btn></div>
      <BomDetails loaded={detail}/>
      {detail.error&&<Btn quiet onClick={()=>setRetry(n=>n+1)}>重试读取</Btn>}
    </section>}
  </div>;
}

const lookups=[['item','物料编码或名称'],['relation','供应商、品牌或厂家型号'],['bom','项目或 BOM 编号']];
export const bomKey=({project,bom})=>JSON.stringify([project,bom]);

// Page by part number. Expand manufacturer groups only after the page arrives
// so adding a model cannot split one item across pages or alter the totals.
function manufacturerRows(item){
  const groups=new Map();
  for(const maker of item.makers||[]){
    const key=maker.manufacturer_code?['code',maker.manufacturer_code]:
      maker.manufacturer_name?['name',maker.manufacturer_name]:['brand',maker.brand||''];
    const id=JSON.stringify([item.code,...key]);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(maker);
  }
  if(!groups.size)return [{...item,rowKey:JSON.stringify([item.code])}];
  const unique=values=>[...new Set(values.filter(Boolean))];
  return Array.from(groups,([rowKey,models])=>{
    const names=unique(models.map(m=>m.manufacturer_name));
    const brands=unique(models.map(m=>m.brand));
    const label=names.join('、')||models[0].manufacturer_code;
    const brand=unique([label,...brands]).join(' · ');
    const model_name=unique(models.map(m=>{
      const model=m.model_name||m.model_code;
      return brands.length>1&&m.brand&&model?m.brand+' · '+model:model;
    })).join('\n');
    return {...item,rowKey,brand,model_name};
  });
}

export default function ItemLinks({scope,selectedBom,selectBom,disabled}){
  const [lookup,setLookup]=useState('item'),[q,setQ]=useState(''),[expanded,expand]=useState(null);
  const search=q.trim();
  const enabled=!selectBom||Boolean(search);
  const includeBoms=Boolean(selectBom&&search&&lookup!=='relation');
  const bomCatalog=useCatalog('boms',{scope,q:search},includeBoms);
  const catalog=useCatalog('items',{scope,links:1,profile:1,q:search,...(lookup==='item'?{}:{lookup})},enabled);
  const rows=catalog.rows.flatMap(r=>manufacturerRows(withScope(r,sampleKey(r.code))));
  const headers={code:'物料编码',description:'物料名称',english_name:'英文名称',brand:'品牌 / 制造商',model_name:'厂家型号',
    environment:'环保要求',erp_status:'ERP 状态码',relation_count:'供货关系',bom_count:'关联 BOM',data_scope:'数据范围'};
  return <>
    <div className="toolbar monitor-filters erp-item-query">
      <Field label="查找方式" value={lookup} options={lookups} onChange={v=>{setLookup(v);setQ('');expand(null);}}/>
      <Field type="search" label={selectBom?'料号、品名、BOM 编号或项目':'搜索'} placeholder={lookups.find(([id])=>id===lookup)[1]}
        maxLength={100} value={q} onChange={v=>{setQ(v);expand(null);}}/>
      <span className="hint">点击料号查看环保资料、供货关系和 BOM。按料号导出全部制造商资料，产品包含各级 BOM 子件。缺少资料时请查看表内「资料提示」。</span>
    </div>
    {rows.length>catalog.rows.length&&<p className="hint">每家制造商单独一行，同一料号的供货关系和 BOM 数量按料号统计。共 {catalog.total} 个料号，按料号分页。</p>}
    {enabled&&(!catalog.loading&&!catalog.error||catalog.hasColumns)&&<Table label="物料与供货、BOM" cols={Object.keys(headers)}
      columnLabels={headers} rows={rows} {...catalog.tableFilters} compactColumns={Object.keys(headers)}
      actions={row=><ItemDossierDownload key={row.rowKey} item={row.code} scope={scope}/>}
      empty={catalog.loading?'正在读取…':'当前范围内没有匹配的物料。'}
      renderCell={(key,row)=>key==='code'?<button type="button" className="link erp-item-toggle"
        aria-expanded={expanded===row.rowKey} onClick={()=>expand(expanded===row.rowKey?null:row.rowKey)}>{row.code}</button>:
        key==='model_name'&&row.model_name?<span style={{whiteSpace:'pre-line'}}>{row.model_name}</span>:null}
      rowDetail={row=>expanded===row.rowKey&&<ItemDetails key={row.rowKey} item={row} scope={scope} selectBom={selectBom} disabled={disabled}/>}/>}
    {enabled&&<CatalogControls catalog={catalog}/>}
    {includeBoms&&<div className="admin-product-results" aria-live="polite">
      {(!!bomCatalog.rows.length||bomCatalog.hasColumns)&&<><h4>项目与 BOM（{bomCatalog.total}）</h4>
        <Table label="项目与 BOM" {...bomCatalog.tableFilters} rows={bomCatalog.rows} cols={['project','bom']}
          actions={b=><><Btn link disabled={disabled} onClick={()=>selectBom(bomKey(b))}>{bomKey(b)===selectedBom?'查看当前 BOM':'选择并查看'}</Btn>
            <ItemDossierDownload key={bomKey(b)} project={b.project} bom={b.bom} scope={scope}/></>}/></>}
      <CatalogControls catalog={bomCatalog}/>
    </div>}
  </>;
}
