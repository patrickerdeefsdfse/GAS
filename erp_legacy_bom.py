"""Import complete legacy parent/child BOM snapshots into a source-owned project."""
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from decimal import Decimal

from core import js,one,require,rows
from erp import bom_record
from erp_record_details import MAX_BOM_ITEMS,normalize_bom_components,reference_key,store_reference
from erp_reference import clean_text,stored_reference


PROJECT="旧 ERP BOM（按母件）"
OWNER_KIND="legacy-bom-identities"
EVENT_KIND="legacy-bom-events"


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
        for c,i in pairs:
            if c and i:
                must(not code_ids.get(c) or code_ids[c]==i,"料号 "+c+" 与主数据登记的 ERP ID 不一致。")
                self.claimed[i].add(c)

    def item(self,code,old_id):
        if code:
            must(code in self.known,"物料 "+code+" 尚未同步，保留原 BOM。")
            other=self.ids[old_id]|self.claimed[old_id] if old_id else set()
            must(not other or other=={code},"ERP 物料 ID 对应不同料号，请核对后重试。")
            return code
        must(old_id,"缺少可识别的料号或其 ERP ID，保留原 BOM。")
        found=self.ids[old_id]|self.claimed[old_id]
        must(len(found)==1,"ERP 物料 ID "+old_id+" 尚无唯一料号映射，保留原 BOM。")
        return next(iter(found))

    def alternate(self,key):
        found=self.ids[key]|self.claimed[key]|({key} if key in self.known else set())
        must(len(found)==1,"替代料 "+key+" 尚无唯一料号映射，保留原 BOM。")
        return next(iter(found))


def _prepare(db,row):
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
    for c,pair,alt in zip(source,pairs,alts):
        code=reader.item(*pair)
        require(code!=parent,"BOM 子件不能是母件本身")
        child={"item":code,"quantity":qty(c.get("NUM")),"unit":value(c,"UNIT") or "pcs"}
        if pair[1]:child["item_id"]=pair[1]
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
        # Archived ImportBom groups by parent/child. Protect conflicting technical attributes
        # while permitting a duplicate with only a different usage (old logic takes MAX(NUM)).
        item=normalize_bom_components({"components":[child]})[1][0]
        old=children.get(code)
        if old is not None:
            must({k:v for k,v in old.items() if k!="quantity"}=={k:v for k,v in item.items() if k!="quantity"},
                 "同一子件含冲突的单位、替代料或属性，无法合并，保留原 BOM。")
            if Decimal(item["quantity"])<Decimal(old["quantity"]):continue
        children[code]=item
    return parent,details,[children[c] for c in sorted(children)]


def project_bom(db,row,user,sequence=None):
    try:
        return _apply_bom(db,row,user,sequence)
    except NeedMaster as exc:
        return {"status":"PENDING","reason":str(exc)}


def _apply_bom(db,row,user,sequence):
    require(sequence is None or type(sequence) is int and sequence>=0,"BOM 接收顺序无效")
    parent,details,components=_prepare(db,row)
    identity=(PROJECT,parent)
    job=value(row,"ID")
    signature=digest([details,components])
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
    if event:
        require(event["sha"]==signature,"同一母件和 ERP BOM 作业编号对应不同内容，未覆盖原版本")
        if not job and meta and meta["sha"]!=signature:
            raise NeedMaster("缺少作业编号且内容与历史旧快照一致，无法确认是重放还是恢复旧版。")
        return {"status":"SKIPPED","reason":"该母件快照已处理，未重复写入。"}
    sequence=sequence if sequence is not None else (meta.get("sequence",0)+1 if meta else 1)
    high=int(job) if job and job.isascii() and job.isdecimal() else None
    if meta and ((sequence<meta["sequence"]) or (high is not None and meta.get("numeric_job") is not None and high<meta["numeric_job"])):
        return {"status":"SKIPPED","reason":"旧的母件快照不会覆盖已接收的新快照。"}
    if meta and high is not None and high==meta.get("numeric_job") and meta["sha"]!=signature:
        raise NeedMaster("同一母件的相同作业序号对应不同内容，未覆盖现版本。")
    same=meta and meta["sha"]==signature
    version=meta["native_version"] if same else (latest["source_version"]+1 if latest else 1)
    if not same:
        bom_record(db,{"project":PROJECT,"bom":parent,"version":"旧 ERP 接收修订 "+str(version),
                    "source_version":version,"components":components,"details":details},user)
        latest=one(db,"select digest from erp_bom_snapshot where project=? and bom=?",*identity)
    store_reference(db,EVENT_KIND,event_key,{"sha":signature,"native_version":version,"sequence":sequence})
    store_reference(db,OWNER_KIND,identity,{"sha":signature,"native_digest":latest["digest"],"native_version":version,
                    "members_sha":digest(sorted(c["item"] for c in components)),"sequence":sequence,
                    "numeric_job":high if high is not None else (meta or {}).get("numeric_job"),
                    "parent_id":details.get("parent_item_id") or (meta or {}).get("parent_id",""),"job_id":job})
    return {"status":"SKIPPED" if same else "APPLIED","project":PROJECT,"bom":parent,"revision":version,
            "reason":"相同母件数据无需重复生成版本。" if same else "已同步母件 BOM 及子件用量。"}
