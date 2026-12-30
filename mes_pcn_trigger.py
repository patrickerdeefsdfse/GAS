"""MES status is evidence for an internal assessment, never an instruction to mail a vendor."""
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from core import js, one, production_source_sql, rows
from erp_item_profile import _references
from erp_legacy_source import MODEL_LABEL, labeled


SHANGHAI = timezone(timedelta(hours=8))
START = datetime(2026, 12, 1, tzinfo=SHANGHAI)
ACTOR = "系统 · MES PCN"
SUPPLIER_FIELDS = ("供应商编码", "供应商代码", "厂商代码", "厂商编码")
APPROVAL_FIELDS = ("进入流程审批中时间", "流程审批中进入时间", "流程审批中时间", "进入审批时间")
CLOSED_STATUSES = ("已删除","已撤回","已取消","已作废","已终止","已驳回","已结案","已关闭","已完成")


def is_closed(row):
    return row["flow_status"] in CLOSED_STATUSES or row["closure_status"] not in ("","未结案")


def _timestamp(text):
    # A date without a time, application time or last update is not a node-entry timestamp.
    if not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?",text):
        return None
    try:
        value = datetime.fromisoformat(text)
        return value.astimezone(SHANGHAI) if value.tzinfo else value.replace(tzinfo=SHANGHAI)
    except (ValueError, OverflowError):
        return None


def _unique(detail, keys):
    values={detail[k] for k in keys if detail.get(k)}
    return next(iter(values)) if len(values)==1 else ""


def workflow(detail):
    approval=_timestamp(_unique(detail, APPROVAL_FIELDS))
    return dict(flow_status=detail.get("流程状态",""), supplier_code=_unique(detail, SUPPLIER_FIELDS),
                approval_at=approval.isoformat() if approval else "", closure_status=detail.get("结案状态",""))


def historical_approval(row):
    """Only a verified entry timestamp can place an approval outside assessment scope."""
    return bool(row.get("approval_at") and datetime.fromisoformat(row["approval_at"]) < START)


def eligibility(row, now):
    """Do not infer a transition from a snapshot's creation time, or a vendor from a name."""
    if any(row[k].upper().startswith(("QA-", "TEST-")) for k in ("code","item","supplier_code")):
        return "测试记录不自动转入"
    if row["closure_status"] not in ("","未结案"):
        return "已结案或结案状态待确认"
    if is_closed(row):
        return "MES 流程已终止或结束，仅供查阅"
    if not row["flow_status"]:
        return "MES 尚未提供流程状态"
    if row["flow_status"]!="流程审批中":
        return "当前不在流程审批中"
    if not row["approval_at"]:
        return "缺少或无法核实进入流程审批中的时间"
    event=datetime.fromisoformat(row["approval_at"])
    if historical_approval(row):
        return "2026-12-01 前进入审批的历史单不纳入环保评估，仅供查阅"
    if event>now or event<datetime.fromisoformat(row["applied_at"]):
        return "进入审批时间早于申请时间或晚于本次同步，请核实"
    if not row["supplier_code"]:
        return "需 MES 提供唯一的供应商编码"
    return ""


def sources_for(db, items):
    """Fetch all eligible sources in bounded batches. A second brand is a second source."""
    result=defaultdict(list)
    ordered=sorted(set(items))
    for start in range(0,len(ordered),300):
        batch=ordered[start:start+300]
        marks=",".join("?" for _ in batch)
        entries=rows(db,f"""select r.item,r.supplier,r.brand,r.mpn,s.name from relation r
                     join supplier_master s on s.code=r.supplier and s.active=1 and s.source='ERP'
                     where r.active=1 and coalesce(trim(r.exempt),'')='' and r.item in ({marks})
                     and trim(r.mpn)<>'' and trim(r.brand)<>'' and {production_source_sql('r')}
                     and not exists(select 1 from gate g where g.supplier=r.supplier and g.frozen=1)
                     order by r.item,r.supplier,r.brand,r.mpn""",*batch)
        # A generated MPN contains an ERP ID to distinguish same-name models.
        # Compare the recorded model only when its own ID reproduces this key.
        # Keep the native MPN for scope validation, audit and later issuance.
        decorated={}
        for src in entries:
            src["model_name"]=src["mpn"]
            if MODEL_LABEL in src["mpn"]:
                src["model_name"]=""
                decorated[(src["item"],src["supplier"],src["mpn"],src["brand"])]=src
            result[(src["item"],src["supplier"])].append(src)
        keys=list(decorated)
        for pos in range(0,len(keys),400):
            for key,ref in _references(db,"sources",keys[pos:pos+400]).items():
                details=ref.get("details",{})
                name,mid=details.get("model_name"),details.get("model_id")
                if name and mid and labeled("",name+" · "+MODEL_LABEL+mid)==key[2]:
                    decorated[key]["model_name"]=name
    return result


def select_source(record, sources):
    matching=sources.get((record["item"],record["supplier_code"]),[])
    if not matching:
        return [],"没有对应的有效 ERP 供货来源，或该来源已免认证"
    if record["supplier_name"] and record["supplier_name"] not in (matching[0]["name"],record["supplier_code"]):
        return [],"MES 供应商名称与 ERP 编码对应的名称不一致"
    if record["model"] in ("","/") and (record.get("flow_status") or record.get("approval_at")):
        return [],"MES 未提供明确的厂家型号，请核实"
    if record["model"]:
        matching=[s for s in matching if s["model_name"]==record["model"]]
    if not matching:
        return [],"MES 厂家型号与 ERP 有效供货来源不一致"
    if len(matching)!=1:
        return [],"匹配多个供货来源，需人工确认"
    return [{k:matching[0][k] for k in ("item","supplier","brand","mpn")}],""


def open_assessments(db, snapshot, finished):
    """Re-evaluate unlinked rows after every complete sync, including ERP catch-up."""
    now=datetime.fromisoformat(finished)
    linked={(r["code"],r["item"]) for r in rows(db,"select code,item from mes_pcn_link")}
    candidates=[]
    for key,values in snapshot.items():
        if key in linked:
            continue
        code,item,applied_at,name,model,_,_,details,signature=values
        record=dict(code=code,item=item,applied_at=applied_at,supplier_name=name,model=model,
                    fingerprint=signature,**workflow(json.loads(details)))
        if not eligibility(record,now):
            candidates.append(record)
    notices,links,events=[],[],[]
    sources=sources_for(db,(r["item"] for r in candidates))
    for row in candidates:
        matched,warning=select_source(row,sources)
        if warning:
            continue
        ident="PCN-"+uuid4().hex[:14].upper()
        code,item=row["code"],row["item"]
        info=dict(source_kind="MES_PCN",mes_auto=True)
        notices.append((ident,item,row["supplier_code"],"MES PCN "+code+" · 待核对变更内容",ACTOR,finished,js(info)))
        links.append((code,item,ident))
        events.append((ACTOR,js(dict(id=ident,code=code,approval_at=row["approval_at"],
                                    source=matched[0],fingerprint=row["fingerprint"]))))
    if notices:
        db.executemany("""insert into product_change_notice
                  (id,kind,item,material,supplier,effective,reason,customer_plan,state,actor,updated,assessment)
                  values(?,'其他变更',?,'',?,'',?,'','待评估',?,?,?)""",notices)
        db.executemany("insert into mes_pcn_link(code,item,pcn_id) values(?,?,?)",links)
        db.executemany("insert into audit(actor,action,detail) values(?,'MES PCN 转入评估',?)",events)
    return len(notices)


def mes_scope(db, pcn, auto):
    """Bind review and issue to the current snapshot and supplier, never all suppliers of this item."""
    row=one(db,"""select m.* from mes_pcn_link l join mes_pcn_record m on m.code=l.code and m.item=l.item
                  where l.pcn_id=?""",pcn["id"])
    if not row:
        return None
    detail=json.loads(row["details"])
    row.update(workflow(detail))
    summary="\n".join(label+"："+value for label,value in (
        ("变更前",detail.get("变更申请描述(详述变更前差别)")),("变更后",detail.get("变更申请描述(详述变更后差别)")),
        ("潜在影响",row["impact"])) if value)
    scope=dict(mes_code=row["code"],mes_fingerprint=row["fingerprint"],mes_summary=summary,
               mes_warning="",sources=[])
    if not row["is_current"] or row["item"]!=pcn["item"]:
        scope["mes_warning"]="原 MES 记录已失效，请核对来源"
    elif not pcn["supplier"] or (any(detail.get(k) for k in SUPPLIER_FIELDS) and row["supplier_code"]!=pcn["supplier"]):
        scope["mes_warning"]="MES 供应商与已转入的供应商不一致，请核实"
    elif is_closed(row):
        scope["mes_warning"]="MES 已结案或终止，请先核对变更状态"
    elif historical_approval(row):
        scope["mes_warning"]="历史单不纳入环保评估"
    elif auto and (warning:=eligibility(row,datetime.now(timezone.utc))):
        scope["mes_warning"]=warning
    else:
        if not auto:
            # Existing manual assessments explicitly selected a vendor. Keep their
            # human-confirmed scope even when legacy MES omitted the vendor code.
            row["supplier_code"]=pcn["supplier"]
            if not _unique(detail,SUPPLIER_FIELDS) and not row["flow_status"] and not row["approval_at"]:
                row["model"]=""
        scope["sources"],scope["mes_warning"]=select_source(row,sources_for(db,[row["item"]]))
    return scope
