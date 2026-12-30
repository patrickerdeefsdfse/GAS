"""Employee read-only reassessment of archived ERP receipts. Never calls ingestion or replay."""
import csv
import hashlib
import io
import json
import re
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from datetime import date, datetime, time as midnight, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Response, abort, g, jsonify, request

from core import Problem, one, require, rows
from erp_legacy import ACTIONS
import erp_legacy_bom as bom
import erp_legacy_source as source

ZONE=ZoneInfo("Asia/Shanghai")
MAX_ROWS=40_000
MAX_BATCHES=4000
MAX_BYTES=160*1024*1024
TTL=300
LABELS={
    "item":("缺物料档案","请 ERP 核对本行列出的料号，并补推有效物料档案。"),
    "alternate":("替代料匹配不唯一","请 ERP 核对替代标识对应的物料编码和 ERP 源 ID。"),
    "supplier":("供应商尚未同步","请核对分销商编码 SUPPLIER，并按相同的 CODE 补推供应商档案。"),
    "supplier_conflict":("原回执供应商标识待核对","请按分销商编码 SUPPLIER 对应供应商档案 CODE 重新核对。"),
    "supply":("缺精确供货关系","请核对 SyncFlow 的料号、分销商代码、制造商和型号与对应主档是否一致。"),
    "inactive":("来源停用或免认证","请业务人员核对当前供货状态和认证范围。"),
    "ready":("资料已齐，可人工复核","请按消息号核对适用版本、重复行和下发范围。"),
    "existing":("已有供货关系或 BOM","请核对已有版本、启停状态和变更先后顺序。"),
    "resolved":("后续已补齐","对应供货关系已由后续报文写入且当前启用，无需补传。"),
    "replaced":("同消息号已有新报文","请核对同接口该消息号的最新版本。"),
    "other":("需人工核对","请在接口收件箱按消息号查看逐行回执及原始报文。"),
}
CSV_COLS=("接口","消息编号","原报文行号","料号或母件","供应商标识","厂家编码","型号标识",
          "归档回执原因","当前复核结果","首个需核对的标识","同一组原报文供货标识的行数","同一已匹配来源行数","处理建议")
GAP_COLS=("当前缺口","影响行数","BOM 行","供货关系行","认证申请行","首个需核对的标识",
          "供应商标识","厂家编码","型号 ID","厂家型号","料号源 ID","厂家源 ID",
          "示例接口","示例消息编号","示例原报文行号","处理建议")


def _period(args):
    today=datetime.now(ZONE).date()
    try:
        end=date.fromisoformat(args.get("to") or today.isoformat())
        start=date.fromisoformat(args.get("from") or (end-timedelta(days=6)).isoformat())
    except (ValueError,OverflowError):
        raise Problem("请选择有效的起止日期") from None
    require(start<=end<=today and (end-start).days<31,"请选择截至今天、最多 31 天的接收日期")
    return start,end


def _utc(day):
    return datetime.combine(day,midnight.min,ZONE).astimezone(timezone.utc).isoformat()


def _describe(reason):
    text=str(reason)
    if "替代料" in text and "唯一" in text: return "alternate"
    if "尚未同步" in text and ("物料" in text or "料号" in text) and "供货关系" not in text: return "item"
    if "供应商标识对应多家" in text: return "supplier_conflict"
    if text==source.UNKNOWN_SUPPLIER_CODE or "供应商编码或源 ID 尚未对应" in text: return "supplier"
    if "供货关系尚未同步" in text: return "supply"
    if "停用" in text: return "inactive"
    return "other"


def _typed(obj,key):
    value=obj.get(key)
    return str(value).strip() if isinstance(value,(str,int)) and not isinstance(value,bool) else ""


def _tokens(kind,rec):
    item=_typed(rec,"PARENT_PART" if kind=="syncbom" else "PART")
    return (item,_typed(rec,"SUPPLIER"),_typed(rec,"MPN"),_typed(rec,"MPN_MODEL_ID") or _typed(rec,"MPN_MODEL"))


def _lookup_parts(db,known,codes):
    # Subtracting a dict_keys view traverses every item accumulated so far
    # for every small incoming batch. Probe just this batch instead.
    unknown=sorted(code for code in codes if code and code not in known)
    for i in range(0,len(unknown),500):
        part=unknown[i:i+500]
        marks=",".join("?" for _ in part)
        found={r[0] for r in db.execute(f"select code from item where code in ({marks})",part)}
        known.update((item,item in found) for item in part)


def _covered_source(db, native, rel, rec, archive_id):
    """A matching pair alone cannot settle an old supplier/model error."""
    if not archive_id or not rel["active"] or not source.binary(rec,"SUPPLIER_STATUS"):
        return False
    saved=(source._identity(db,native) or {}).get("record",{})
    if (saved.get("archive_id") or 0)<=archive_id:
        return False
    for field,key in (("MPN","manufacturer_code"),("MPN_MODEL_ID","model_id"),("MPN_MODEL","model_name")):
        if _typed(rec,field) and _typed(rec,field)!=saved.get(key):
            return False
    return True


def _assess(db,kind,rec,keys,known,resolve=None,*,archive_id=None):
    item,supplier,_,_=keys
    if kind=="syncbom":
        if item and not known[item]: return "item",item,None
        try:
            parent,_,_=bom._prepare(db,rec)
        except (Problem,bom.NeedMaster) as exc:
            state=_describe(exc)
            match=(re.fullmatch(r"替代料 (.+) 尚无唯一料号映射，保留原 BOM。",str(exc))
                   or re.fullmatch(r"物料 (.+) 尚未同步，保留原 BOM。",str(exc)))
            return state,match[1] if match else item,None
        owner=(bom.PROJECT,parent)
        exists=(one(db,"select 1 from erp_bom_snapshot where project=? and bom=?",*owner)
                or one(db,"select 1 from bom where project=? and bom=?",*owner)
                or bom.reference(db,"bom",owner) or bom.reference(db,bom.OWNER_KIND,owner))
        return ("existing" if exists else "ready"),parent,None
    if kind not in ("syncpartsupplierrel","syncflow"):
        return "other",item,None
    if item and not known[item]: return "item",item,None
    # Match erp_legacy_mapping.project_row on both the read-only report and
    # automatic reassessment. Preserve business codes (including leading zeros).
    numeric={k:str(v) for k,v in rec.items()
             if k in ("ID","PART_ID","MPN_ID","MPN_MODEL_ID") and type(v) is int and v>=0}
    if numeric:
        rec={**rec,**numeric}
    try:
        if kind=="syncflow":
            native,rel,catalog=source.flow_supply(db,rec,resolve)
        else:
            native,rel,catalog=source.resolve_source(db,rec) if resolve is None else resolve(rec)
        identity=tuple(native[k] for k in ("item","supplier","mpn","brand"))
        if kind=="syncpartsupplierrel":
            active=source.binary(rec,"SUPPLIER_STATUS")
            flags={source.binary(rec,k) for k in ("Deault_STATUS","DEAULT_STATUS","DEFAULT_STATUS")
                   if rec.get(k) not in ("",None)}
            if len(flags)>1: return "other",item,None
            if rel:
                if catalog.get("active") is not False and _covered_source(db,native,rel,rec,archive_id):
                    return "resolved","",identity
                return "existing",item,identity
            if (not active or catalog.get("active") is False or not
                    one(db,"select 1 from supplier_master where code=? and active=1",native["supplier"])):
                return "inactive",item,None
            return "ready",item,identity
        enabled=one(db,"select active from supplier_master where code=?",native["supplier"])
        if (catalog.get("active") is False or (rel and (not rel["active"] or rel["exempt"])) or not enabled or not enabled["active"]):
            return "inactive",item,None
        source.binary(rec,"TYPE")
        if not source.text(rec,"ID"): return "other",item,None
        return "ready",item,None
    except (Problem,source.MissingMapping) as exc:
        state=_describe(exc)
        return state,supplier if state in ("supplier","supplier_conflict") else item,None


def annotate_sources(db, archive_id, payload, outcomes):
    requests=json.loads(payload.lstrip("\ufeff"))["REQUESTS"]
    pending=[(rec,out) for rec,out in zip(requests,outcomes)
             if out.get("status")=="PENDING" and isinstance(rec,dict)]
    known={}
    _lookup_parts(db,known,{_typed(rec,"PART") for rec,_ in pending})
    resolve=source.planning_resolver(db)
    for rec,out in pending:
        kind="syncpartsupplierrel"
        state,_,_=_assess(db,kind,rec,_tokens(kind,rec),known,resolve,archive_id=archive_id)
        out["current_review"]=LABELS[state][0]


def _cell(value):
    # Spreadsheet readers must treat arbitrary ERP identifiers as text.
    text=str(value)
    if text.lstrip().startswith(("=","+","-","@")):
        text="'"+text
    return "".join(" " if ord(c)<32 or ord(c)==127 else c for c in text)


def _gap_key(state,missing,rec):
    # Use a first blocker once per archived row. A BOM may need additional
    # children later. A different model ID must never be folded into a label.
    if not missing:
        return None
    if state=="supply":
        return (state,missing,*(_typed(rec,k) for k in
               ("SUPPLIER","MPN","MPN_MODEL_ID","MPN_MODEL","PART_ID","MPN_ID")))
    if state in ("item","alternate","supplier","supplier_conflict"):
        return state,missing,"","","","","",""
    return None


def _gap_report(groups):
    body=io.StringIO(newline="")
    writer=csv.writer(body)
    writer.writerow(GAP_COLS)
    counts=Counter()
    sample=[]
    total=0
    for key in sorted(groups,key=lambda key:(-sum(groups[key][0].values()),key)):
        state,missing,supplier,maker,model_id,model,part_id,maker_id=key
        kinds,example=groups[key]
        n=sum(kinds.values())
        counts[state]+=1
        total+=n
        label,help_text=LABELS[state]
        writer.writerow([_cell(v) for v in (
            label,n,kinds["syncbom"],kinds["syncpartsupplierrel"],kinds["syncflow"],
            missing,supplier,maker,model_id,model,part_id,maker_id,*example,help_text)])
        if len(sample)<10:
            # Display the received business code unchanged, including leading zeros.
            sample.append(dict(status=label,identifier=missing,raw_supplier=supplier,maker=maker,
                               model_id=model_id,model=model,part_id=part_id,maker_id=maker_id,count=n))
    return dict(total=len(groups),rows=total,counts=counts,top=sample),body.getvalue().encode("utf-8-sig")


def _snapshot(db,start,end,*,include_gaps=False):
    stamps=(_utc(start),_utc(end+timedelta(days=1)))
    sqlite=isinstance(db,sqlite3.Connection)
    pending="json_extract(m.result,'$.pending')" if sqlite else "(m.result::jsonb->>'pending')::int"
    size="length(cast(m.raw_payload as blob))" if sqlite else "octet_length(m.raw_payload)"
    scope=f"m.received_at>=? and m.received_at<? and {pending}>0"
    weight=one(db,f"select count(*) batches,coalesce(sum({pending}),0) pending,coalesce(sum({size}),0) bytes from erp_legacy_message m where {scope}",*stamps)
    require(weight["pending"]<=MAX_ROWS and weight["batches"]<=MAX_BATCHES and weight["bytes"]<=MAX_BYTES,
            "所选区间的待复核资料较多，请缩短接收日期后分段核对。")
    summary={}
    recorded_counts=Counter()
    decisions=[]
    known={}
    resolve=source.planning_resolver(db)
    gaps={}
    duplicates=Counter()
    raw_sources=Counter()
    last_id=0
    while True:
        messages=rows(db,f"""select m.id,m.kind,m.message_id,m.raw_payload,m.result,{pending} pending,
              exists(select 1 from erp_legacy_message n where n.kind=m.kind and n.message_id=m.message_id and n.id>m.id) replaced
              from erp_legacy_message m where {scope} and m.id>? order by m.id limit 10""",*stamps,last_id)
        if not messages: break
        for msg in messages:
            last_id=msg["id"]
            kind=msg["kind"]
            requests=json.loads(msg["raw_payload"].lstrip("\ufeff"))["REQUESTS"]
            outcomes=json.loads(msg["result"])["rows"]
            require(len(requests)==len(outcomes),"归档回执行数与原报文不符，请核对原批次")
            pending_rows=[(i,rec,out) for i,(rec,out) in enumerate(zip(requests,outcomes),1) if out.get("status")=="PENDING"]
            require(len(pending_rows)==msg["pending"],"归档回执汇总与逐行结果不符，请核对原批次")
            codes=set()
            for _,rec,_ in pending_rows:
                if isinstance(rec,dict):
                    codes.add(_typed(rec,"PARENT_PART" if kind=="syncbom" else "PART"))
            _lookup_parts(db,known,codes)
            for index,rec,out in pending_rows:
                require(out.get("row")==index and isinstance(rec,dict),"归档回执行号无效，请核对原批次")
                keys=_tokens(kind,rec)
                previous=_describe(out.get("reason",""))
                recorded_counts[previous]+=1
                state,missing,identity=("replaced","",None) if msg["replaced"] else _assess(
                    db,kind,rec,keys,known,resolve,archive_id=msg["id"])
                gap=_gap_key(state,missing,rec)
                if gap:
                    if gap not in gaps:
                        gaps[gap]=(Counter(),(ACTIONS.get(kind,kind),msg["message_id"],index))
                    gaps[gap][0][kind]+=1
                if identity is not None: duplicates[identity]+=1
                if not msg["replaced"] and kind=="syncpartsupplierrel" and all(keys):
                    raw_sources[keys]+=1
                counts=summary.setdefault(kind,Counter())
                counts[state]+=1
                decisions.append((ACTIONS.get(kind,kind),msg["message_id"],index,keys,previous,state,missing,identity))
    body=io.StringIO(newline="")
    writer=csv.writer(body)
    writer.writerow(CSV_COLS)
    for kind,msg,index,keys,previous,state,missing,identity in decisions:
        repeats=raw_sources.get(keys,"") if kind=="SyncPartSupplierRel" and state!="replaced" else ""
        writer.writerow([_cell(v) for v in (kind,msg,index,*keys,LABELS[previous][0],LABELS[state][0],missing,
                         repeats,duplicates[identity] if identity else "",LABELS[state][1])])
    content=body.getvalue().encode("utf-8-sig")
    gap_info,gap_content=_gap_report(gaps)
    digest=hashlib.sha256(content)
    digest.update(gap_content)
    labels=[{"key":k,"label":v[0],"help":v[1]} for k,v in LABELS.items()]
    resolved=sum(v["resolved"] for v in summary.values())
    replaced=sum(v["replaced"] for v in summary.values())
    info={"from":str(start),"to":str(end),"as_of":datetime.now(timezone.utc).isoformat(),
          "snapshot":digest.hexdigest()[:24],"batch_count":weight["batches"],"archived_count":len(decisions),
          "resolved_count":resolved,"replaced_count":replaced,
          "pending_count":len(decisions)-resolved-replaced,"gaps":gap_info,
          "recorded":recorded_counts,"current":[{"kind":ACTIONS.get(k,k),"counts":v} for k,v in sorted(summary.items())],
          "repeated_source_groups":sum(n>1 for n in duplicates.values()),
          "repeated_source_rows":sum(n for n in duplicates.values() if n>1),
          "repeated_source_keys":sum(n>1 for n in raw_sources.values()),"categories":labels}
    return (info,content,gap_content) if include_gaps else (info,content)


def register_pending_review(app,employee):
    # Per application/worker, no supplier identifiers in shared external caches.
    cache=OrderedDict()
    lock=threading.Lock()
    @app.get("/api/erp-console/pending-review")
    @app.get("/api/erp-console/pending-review.csv")
    def pending_review():
        if not employee() or g.user["role"]!="reviewer":
            abort(403)
        period=_period(request.args)
        view=request.args.get("view","details")
        require(view in ("details","gaps"),"不支持此复核清单")
        if not lock.acquire(blocking=False):
            return jsonify(error="系统正在复核本次资料，请稍后重试。"),429,{"Retry-After":"4"}
        try:
            entry=cache.get(period)
            if not entry or time.monotonic()-entry[0]>=TTL or request.args.get("refresh")=="1":
                info,content,gap_content=_snapshot(g.db,*period,include_gaps=True)
                cache[period]=(time.monotonic(),info,content,gap_content)
                cache.move_to_end(period)
                while len(cache)>2: cache.popitem(last=False)
            else:
                _,info,content,gap_content=entry
        finally:
            lock.release()
        if request.path.endswith(".csv"):
            if request.args.get("snapshot",info["snapshot"])!=info["snapshot"]:
                return jsonify(error="资料已更新，请重新查看统计后下载。"),409
            report="erp-gaps" if view=="gaps" else "erp-pending"
            response=Response(gap_content if view=="gaps" else content,content_type="text/csv; charset=utf-8")
            response.headers["Content-Disposition"]=f'attachment; filename="{report}-{period[0]}-{period[1]}.csv"'
        else:
            response=jsonify(info)
        response.headers["Cache-Control"]="private, no-store"
        return response
