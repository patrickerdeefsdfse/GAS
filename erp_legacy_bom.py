"""Import complete legacy parent/child BOM snapshots into a source-owned project."""
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from decimal import Decimal, localcontext

from core import js,one,require,rows
from erp import bom_record
from erp_record_details import MAX_BOM_ITEMS,_quantity,normalize_bom_components,reference_key,store_reference
from erp_reference import clean_text,stored_reference


PROJECT="旧 ERP BOM（按母件）"
OWNER_KIND="legacy-bom-identities"
EVENT_KIND="legacy-bom-events"
WAIT_KIND="legacy-bom-missing-items"


class NeedMaster(Exception):
    pass


def must(value,reason):
    if not value:
        raise NeedMaster(reason)


def value(row,key):
    v=row.get(key)
    if type(v) is int:
        v=str(v)
    return clean_text(v if v is not None else "",key)


def digest(value):
    return hashlib.sha256(js(value).encode()).hexdigest()


def reference(db,kind,key):
    data=stored_reference(db,kind,reference_key(key))
    return data["record"] if data else None


def replacements(raw):
    if raw is None or raw=="":
        return []
    if isinstance(raw,str):
        raw=[raw]
    require(isinstance(raw,list) and len(raw)<=MAX_BOM_ITEMS,"REPLACE 须为逗号分隔的料号或数组")
    values=set()
    for r in raw:
        require(isinstance(r,str),"REPLACE 须为料号字符串或料号字符串数组")
        for token in r.split(","):
            if token.strip():
                values.add(clean_text(token,"REPLACE",required=True))
    require(len(values)<=MAX_BOM_ITEMS,"替代料超过 3000 条")
    return sorted(values)


def qty(value):
    if type(value) is float:
        require(math.isfinite(value),"NUM 须为有限的非负数量")
        return format(Decimal(str(value)),"f")
    if isinstance(value,str):
        v=value.strip()
        if v.startswith(".") and v[1:].isascii() and v[1:].isdecimal():
            return "0"+v
    return value


def _chunks(entries):
    keys=list(entries)
    for i in range(0,len(keys),350):
        yield keys[i:i+350]


class Parts:
    """Resolve codes and optional legacy ERP IDs, with one lookup per chunk rather than per child."""
    def __init__(self,db,pairs,alternates):
        codes={p[0] for p in pairs if p[0]}|alternates
        ids={p[1] for p in pairs if p[1]}|alternates
        self.known=set()
        self.ids=defaultdict(set)
        self.claimed=defaultdict(set)
        code_ids={}
        for chunk in _chunks(codes):
            blanks=",".join("?" for _ in chunk)
            self.known.update(r["code"] for r in rows(db,f"select code from item where code in ({blanks})",*chunk))
            for r in rows(db,f"select payload from erp_reference where kind='items' and record_key in ({blanks})",
                          *(reference_key(x) for x in chunk)):
                entry=json.loads(r["payload"]); legacy_id=entry.get("details",{}).get("erp_id")
                if legacy_id:code_ids[entry["item"]]=legacy_id
        expr=("json_extract(payload,'$.details.erp_id')" if isinstance(db,sqlite3.Connection)
              else "(payload::jsonb #>> '{details,erp_id}')")
        for chunk in _chunks(ids):
            blanks=",".join("?" for _ in chunk)
            for r in rows(db,f"select payload from erp_reference where kind='items' and {expr} in ({blanks})",*chunk):
                entry=json.loads(r["payload"])
                self.ids[entry["details"]["erp_id"]].add(entry["item"])
        # ID-only alternates/parents can resolve to codes not present verbatim
        # in the payload. Verify their actual master, not just the ERP mapping.
        for chunk in _chunks({c for values in self.ids.values() for c in values}-codes):
            blanks=",".join("?" for _ in chunk)
            self.known.update(r["code"] for r in rows(db,f"select code from item where code in ({blanks})",*chunk))
        for c,i in pairs:
            if c and i:
                must(not code_ids.get(c) or code_ids[c]==i,"料号 "+c+" 与主数据登记的 ERP ID 不一致。")
                self.claimed[i].add(c)

    def item(self,code,old_id,*,child=False):
        if code:
            must(code in self.known or (child and software_candidate(code)),
                 "物料 "+code+" 尚未同步，保留原 BOM。")
            other=self.ids[old_id]|self.claimed[old_id] if old_id else set()
            must(not other or other=={code},"ERP 物料 ID 对应不同料号，请核对后重试。")
            return code
        must(old_id,"缺少可识别的料号或其 ERP ID，保留原 BOM。")
        found=self.ids[old_id]|self.claimed[old_id]
        must(len(found)==1,"ERP 物料 ID "+old_id+" 尚无唯一料号映射，保留原 BOM。")
        return self.item(next(iter(found)),old_id,child=child)

    def alternate(self,key):
        found=self.ids[key]|self.claimed[key]|({key} if key in self.known or software_candidate(key) else set())
        must(len(found)==1,"替代料 "+key+" 尚无唯一料号映射，保留原 BOM。")
        return next(iter(found))


def software_candidate(code):
    # The prefix permits keeping the line for reconciliation, never an
    # exemption. An unknown parent, ID-only reference or ambiguous ID still waits.
    return len(code)>3 and code.startswith("R31") and code.isascii() and code.isalnum()


def _same_fields(item):
    return {k:v for k,v in item.items() if k not in ("quantity","updated_at")}


def _combine(children,lines,item,line,*,legacy_max):
    code=item["item"]
    old=children.get(code)
    if legacy_max:
        # Reconstruct the historical value only for the guarded repair tool.
        if not old or Decimal(item["quantity"])>=Decimal(old["quantity"]):
            children[code]=item
        return
    repeated=False
    if line:
        fields=(_same_fields(item),item["quantity"])
        repeated=line in lines
        must(lines.setdefault(line,fields)==fields,"同一 BOM 子件行号对应不同内容，保留原 BOM。")
    if not old:
        children[code]=item
        return
    must(_same_fields(old)==_same_fields(item),
         "同一子件含冲突的单位、替代料或属性，无法合并，保留原 BOM。")
    if item.get("updated_at","")>old.get("updated_at",""):
        old["updated_at"]=item["updated_at"]
    if not repeated:
        # 38 integer + 64 fractional digits and up to 3000 summands. Do not
        # let Decimal's default precision silently round ERP usage.
        with localcontext() as ctx:
            ctx.prec=106
            old["quantity"]=_quantity(format(Decimal(old["quantity"])+Decimal(item["quantity"]),"f"))


def _prepare(db,row,*,deferred=None,legacy_max=False):
    source=row.get("ITEMS")
    must(isinstance(source,list) and source,"缺少非空的 ITEMS 完整快照，未清空已有 BOM。")
    require(len(source)<=MAX_BOM_ITEMS,"BOM 子件最多 3000 条")
    require(all(isinstance(x,dict) for x in source),"BOM 子件须为对象")
    parent_pair=(value(row,"PARENT_PART"),value(row,"PARENT_PART_ID"))
    pairs=[(value(x,"PART"),value(x,"PART_ID")) for x in source]
    alts=[replacements(x.get("REPLACE")) for x in source]
    reader=Parts(db,[parent_pair,*pairs],{token for tokens in alts for token in tokens})
    parent=reader.item(*parent_pair)
    details={"parent_item":parent}
    if parent_pair[1]:
        details["parent_item_id"]=parent_pair[1]
    children={}
    lines={}
    for c,pair,alt in zip(source,pairs,alts):
        code=reader.item(*pair,child=True)
        require(code!=parent,"BOM 子件不能是母件本身")
        child={"item":code,"quantity":qty(c.get("NUM")),"unit":value(c,"UNIT") or "pcs"}
        if pair[1]:child["item_id"]=pair[1]
        if model := value(c,"MPN_MODEL") or value(c,"厂家型号"):
            child["manufacturer_model"]=model
        if alt:
            child["replacement_list"]=sorted({reader.alternate(x) for x in alt})
        for old,new in (("UPDATE_TIME","updated_at"),("REMARK1","remark1"),("REMARK2","remark2"),("REMARK3","remark3")):
            if v:=value(c,old):child[new]=v
        for old,new in (("IS_PRO","is_pro"),("IS_TOUCH","is_touch")):
            v=c.get(old)
            if v is None or isinstance(v,str) and not v.strip():continue
            require(type(v) in (str,int,bool) and str(int(v) if type(v) is bool else v).strip() in ("0","1"),
                    old+" 仅支持 0、1 或空值")
            child[new]=(v if type(v) is bool else str(v).strip()=="1")
        item=normalize_bom_components({"components":[child]})[1][0]
        line=next(((k,v) for k in ("LINE_ID","COMPONENT_SEQUENCE_ID","ROW_ID","ID") if (v:=value(c,k))),None)
        _combine(children,lines,item,line,legacy_max=legacy_max)
        for child_code in (code,*item.get("replacement_list",())):
            if child_code not in reader.known:
                must(software_candidate(child_code),"物料 "+child_code+" 尚未同步，保留原 BOM。")
                if deferred is not None:
                    deferred.add(child_code)
    return parent,details,[children[c] for c in sorted(children)]


def project_bom(db,row,user,sequence=None):
    try:
        return _apply_bom(db,row,user,sequence)
    except NeedMaster as exc:
        return {"status":"PENDING","reason":str(exc)}


def job_number(job):
    return int(job) if job and job.isascii() and job.isdecimal() else None


def _business_digest(details,components):
    return digest([details,[{k:v for k,v in c.items() if k not in
                  ("updated_at","pending_master","pending_replacements")} for c in components]])


def _event_signature(db,event,parent,job):
    """Old MAX hashes alone cannot distinguish 1+2, 2+2 and a single 2."""
    if event.get("sum_lines"):
        return event["sha"]
    from erp_legacy import payload_from
    archive,line=divmod(event.get("sequence",0),1<<32)
    message=one(db,"select raw_payload,digest from erp_legacy_message where kind='syncbom' and id=?",archive)
    must(message and line,"缺少旧版 BOM 作业原文，无法确认是否重复，保留原版本。")
    _,body,checksum=payload_from(message["raw_payload"].encode("utf-8"))
    records=body.get("REQUESTS")
    must(checksum==message["digest"] and isinstance(records,list) and line<=len(records),
         "旧版 BOM 原文与接收记录不符，请核对。")
    original=records[line-1]
    must(isinstance(original,dict) and value(original,"ID")==job,"旧版 BOM 作业编号不符，请核对。")
    saved,details,previous=_prepare(db,original,legacy_max=True)
    must(saved==parent and digest([details,previous])==event["sha"],"旧版 BOM 作业明细不符，请核对。")
    return _business_digest(*_prepare(db,original)[1:])


def _apply_bom(db,row,user,sequence,*,repair=None,preview=False):
    require(sequence is None or type(sequence) is int and sequence>=0,"BOM 接收顺序无效")
    deferred=set()
    parent,details,components=_prepare(db,row,deferred=deferred)
    identity=(PROJECT,parent)
    job=value(row,"ID")
    signature=_business_digest(details,components)
    meta=reference(db,OWNER_KIND,identity)
    latest=one(db,"select * from erp_bom_snapshot where project=? and bom=?",*identity)
    members=sorted(r["item"] for r in rows(db,"select item from bom where project=? and bom=?",*identity))
    if meta:
        must(latest and latest["digest"]==meta["native_digest"] and digest(members)==meta["members_sha"],
             "此母件的已有 BOM 被其他来源更改，保留现有版本，请核对。")
        must(not meta.get("parent_id") or not details.get("parent_item_id") or
             meta["parent_id"]==details["parent_item_id"],"母件编码对应不同的 ERP ID，保留原 BOM。")
    else:
        must(not latest and not members and not reference(db,"bom",identity),
             "此母件的专属 BOM 编号已有其他来源使用，未覆盖原有 BOM。")
    event_key=(*identity,"JOB",job) if job else (*identity,"CONTENT",signature)
    event=reference(db,EVENT_KIND,event_key)
    if not job and not event:
        event=reference(db,EVENT_KIND,(*identity,"CONTENT",digest([details,components])))
        if not event and meta and len(row["ITEMS"])>len(components):
            _,_,prior_lines=_prepare(db,row,legacy_max=True)
            event=reference(db,EVENT_KIND,(*identity,"CONTENT",digest([details,prior_lines])))
    current_sha=(meta or {}).get("sha")
    if meta and not meta.get("sum_lines"):
        stored=reference(db,"bom",identity)
        must(stored and digest([stored["details"],stored["components"]])==current_sha,
             "现有 BOM 明细与接收记录不符，请先核对。")
        current_sha=_business_digest(stored["details"],stored["components"])
    if repair:
        must(meta and meta["sequence"]==sequence and meta.get("job_id")==job,
             "母件版本已变更，不处理历史快照。")
        if repair=="quantity":
            must(not meta.get("sum_lines") and not deferred and current_sha!=signature,
                 "无需修正历史用量。")
            _,_,old=_prepare(db,row,legacy_max=True)
            if not job:
                event=reference(db,EVENT_KIND,(*identity,"CONTENT",digest([details,old])))
            must(meta["sha"]==digest([details,old]),"旧用量与原报文不一致，保留原 BOM。")
        else:
            must(repair=="master" and signature==current_sha and deferred<set(meta.get("deferred",())),
                 "尚无可补齐的主档或原记录已变化。")
        must(event and event["sha"]==meta["sha"] and event["sequence"]==sequence,
             "原始作业与当前 BOM 不一致，不处理。")
    elif event:
        if not job and meta and current_sha!=signature:
            raise NeedMaster("缺少作业编号且内容与历史旧快照一致，无法确认是重放还是恢复旧版。")
        original_sha=_event_signature(db,event,parent,job)
        if not job and original_sha!=signature:
            raise NeedMaster("旧版 BOM 最大用量相同但合计用量不同，无法确认版本，保留原 BOM。")
        require(original_sha==signature,"同一母件和 ERP BOM 作业编号对应不同内容，未覆盖原版本")
        return {"status":"SKIPPED","reason":"该母件快照已处理，未重复写入。"}
    elif not job and meta and current_sha!=signature:
        # Legacy content keys included UPDATE_TIME. A later envelope alone
        # cannot prove that an unnumbered changed snapshot is newer.
        raise NeedMaster("无作业编号的清单无法确认比当前版本更新，保留原 BOM。")
    sequence=sequence if sequence is not None else (meta.get("sequence",0)+1 if meta else 1)
    high=job_number(job)
    prior=(meta or {}).get("numeric_job")
    watermark=(meta or {}).get("receive_high",(meta or {}).get("sequence",0))
    ordered=high is not None and meta and job_number(meta.get("job_id")) is not None
    if not repair and meta and ((not ordered and sequence<watermark)
            or (high is not None and prior is not None and high<prior)):
        return {"status":"SKIPPED","reason":"旧的母件快照不会覆盖已接收的新快照。"}
    if not repair and meta and high is not None and high==prior and current_sha!=signature:
        raise NeedMaster("同一母件的相同作业序号对应不同内容，未覆盖现版本。")
    same=meta and current_sha==signature and set(meta.get("deferred",()))==deferred
    version=meta["native_version"] if same else (latest["source_version"]+1 if latest else 1)
    if preview:
        return {"status":"SKIPPED" if same else "APPLIED","revision":version}
    if not same:
        bom_record(db,{"project":PROJECT,"bom":parent,"version":"旧 ERP 接收修订 "+str(version),
                    "source_version":version,"components":components,"details":details},user,pending_master=deferred)
        latest=one(db,"select digest from erp_bom_snapshot where project=? and bom=?",*identity)
    if deferred:
        store_reference(db,WAIT_KIND,identity,{"parent":parent,"sequence":sequence,"items":sorted(deferred)})
    elif (meta or {}).get("deferred"):
        db.execute("delete from erp_reference where kind=? and record_key=?",(WAIT_KIND,reference_key(identity)))
    store_reference(db,EVENT_KIND,event_key,{"sha":signature,"native_version":version,
                    "sequence":sequence,"sum_lines":True})
    store_reference(db,OWNER_KIND,identity,{"sha":signature,"native_digest":latest["digest"],"native_version":version,
                    "members_sha":digest(sorted(c["item"] for c in components if c["item"] not in deferred)),
                    "sequence":sequence,"receive_high":max(watermark,sequence),"sum_lines":True,"deferred":sorted(deferred),
                    "numeric_job":high if high is not None else (meta or {}).get("numeric_job"),
                    "parent_id":details.get("parent_item_id") or (meta or {}).get("parent_id",""),"job_id":job})
    return {"status":"SKIPPED" if same else "APPLIED","project":PROJECT,"bom":parent,"revision":version,
            "reason":("已保留 BOM 及用量，尚有 "+str(len(deferred))+" 个 R31 料号待补主档，未判定合规。" if deferred
                      else "相同母件数据无需重复生成版本。" if same else "已同步母件 BOM 及子件用量。")}
