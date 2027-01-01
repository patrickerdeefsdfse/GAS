"""Pull complete MES listings outside write transactions. No orders, tasks or mail."""
import argparse
import json
import logging
import os
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone

from core import Problem, connect, one, rows
from erp_item_profile import _references
from erp_legacy_source import (LEGACY_IDENTITIES, MissingMapping, catalog_rows,
                               project_source, resolve_source)
from erp_record_details import reference_key
from erp_reference import reference_record, stored_reference
from history import utc_now
from mes_vendor_reader import VendorReadError, read_vendor
from mes_vendor_scope import formal_vendor
from vendor_identity import BASIC_ITEM, ITEM_STOP, MODEL_STOP, choose_model, model_label

ACTOR = "mes-vendor-sync"
WRITER = dict(name=ACTOR, role="integration", mes_vendor_sync=True)
LOG = logging.getLogger("mes.vendor")


def _company(db, code):
    vendor = one(db, """select name,source from supplier_master where active=1 and source in ('ERP','业务补录')
        and code=? and not exists(select 1 from gate where supplier=? and frozen=1)""", code, code)
    if not vendor or not formal_vendor(code, vendor["name"]):
        raise VendorReadError("供应商已停用、冻结或不在正式范围。")
    return vendor


def _evidence(snapshot):
    # Every row has already passed the exact CODE and distributor checks in
    # mes_vendor_reader. An old name does not create another company or site.
    groups = defaultdict(lambda: (set(),set()))
    for (c,m,label,_), sites in snapshot.groups.items():
        enabled,disabled = groups[c,m,model_label(label)]
        enabled.update(sites.enabled)
        disabled.update(sites.disabled)
    for key,(enabled,disabled) in groups.items():
        c, m, label = key
        if not c or not m or any(v.upper().startswith("QA-") for v in key):
            yield key, None, ()
        elif enabled and ("","") not in enabled:
            yield key, True, sorted(enabled)
        elif disabled and ("","") not in disabled and not enabled:
            yield key, False, sorted(disabled)
        else:
            yield key, None, ()


def _index(db, supplier):
    # Read in bulk. Anything that actually changes is rechecked under the
    # application's transaction lock. No locks are held during MES calls.
    index = defaultdict(list)
    known = rows(db,"select * from relation where supplier=?",supplier)
    for i in range(0,len(known),400):
        part = known[i:i+400]
        refs = _references(db,"sources",[(r["item"],supplier,r["mpn"],r["brand"]) for r in part])
        for r in part:
            d=refs.get((r["item"],supplier,r["mpn"],r["brand"]),{}).get("details",{})
            if d.get("manufacturer_code"):
                label=model_label(d.get("model_name"))
                if d.get("remark2","").startswith("MES 型号原文："):
                    label=model_label(d["remark2"].split("：",1)[1])
                index[r["item"],d["manufacturer_code"],label].append(dict(r,mid=d.get("model_id")))
    return index


def _actions(db, snapshot, counts):
    index = _index(db,snapshot.supplier)
    candidates = []
    unseen=set(index)
    evidence=list(_evidence(snapshot))
    variants=Counter(key[:2] for key,_,_ in evidence)
    for key, enabled, locations in evidence:
        unseen.discard(key)
        same = index.get(key,())
        if enabled is None or len(same)>1:
            counts["pending"]+=1
        elif same and bool(same[0]["active"]) == enabled:
            continue
        elif same or enabled:
            candidates.append((key,enabled,locations,bool(same),same[0].get("mid") if same else "",
                               not same and enabled and variants[key[:2]]==1))
    if unseen:
        owned={r["record_key"] for r in rows(db,
            "select record_key from mes_vendor_link where supplier=? and active=1",snapshot.supplier)}
        counts["pending"]+=sum(reference_key(tuple(r[k] for k in ("item","supplier","mpn","brand"))) in owned
                               for key in unseen for r in index[key] if r["active"])
    # Keep stopped material matches visible but unavailable for issuance.
    result=[]
    for pos in range(0,len(candidates),400):
        subset=candidates[pos:pos+400]
        codes={entry[0][0] for entry in subset if entry[1]}
        items=_references(db,"items",codes)
        basics=_references(db,BASIC_ITEM,codes-set(items))
        for entry in subset:
            key, enabled = entry[:2]
            if (enabled and key[0] not in basics
                    and items.get(key[0],{}).get("details",{}).get("status_code") not in ("1","2")):
                counts["pending"]+=1
            else:
                result.append(entry)
    return result


class StopIndex:
    """Incrementally append new ERP source messages without rescanning historical payloads."""
    def __init__(self):
        self.head=0
        self.stops=set()

    def refresh(self, db):
        head=one(db,"select coalesce(max(id),0) n from erp_legacy_message where kind='syncpartsupplierrel'")["n"]
        if self.head==head:
            return
        if head < self.head:
            self.head = 0
            self.stops = set()
        for row in db.execute(
            "select id,raw_payload from erp_legacy_message where kind='syncpartsupplierrel' and id>? order by id",
            (self.head,),
        ):
            for r in json.loads(row["raw_payload"].lstrip(chr(65279)))["REQUESTS"]:
                if isinstance(r,dict) and str(r.get("SUPPLIER_STATUS")).strip()!="1":
                    self.stops.add(tuple(str(r.get(k) or "").strip() for k in ("PART","SUPPLIER","MPN")))
        self.head = head


def _change(db, snapshot, entry, stops, write):
    (c,m,label), enabled, locations, was_known, known_id, allow_variant = entry
    s=snapshot.supplier
    if (one(db,"select 1 from qa_fixture_source where item=? and supplier=?",c,s)
        or one(db,"select 1 from task where item=? and supplier=? and account_hold=1",c,s)):
        return "pending"
    if enabled and ((c,s,m) in stops or (c,s,"") in stops):
        return "pending"
    item=reference_record(db,"items",dict(item=c))
    d=item["record"].get("details",{}) if item else {}
    if not item:
        basic=stored_reference(db,BASIC_ITEM,reference_key(c))
        local=one(db,"select description from item where code=?",c)
        if not (basic and local and basic["record"].get("description")==local["description"]):
            return "pending"
        d={"erp_id":basic["record"].get("part_id")}
    if not d.get("erp_id") or (item and enabled and d.get("status_code") not in ("1","2")):
        return "pending"
    models=catalog_rows(db,"manufacturers",[("item",c),("manufacturer_code",m)])
    v=choose_model(models,label,known_id=known_id,allow_variant=allow_variant or bool(known_id))
    if not v or type(v.get("active")) is not bool:
        return "pending"
    # A positive distributor record can coexist with a stopped item/model.
    # Do not re-enable either master or bypass a supplier/ERP stop.
    hold = ""
    if enabled:
        if d.get("status_code")=="2":
            hold=ITEM_STOP
        elif not v["active"]:
            hold=MODEL_STOP
    if hold:
        enabled=False
    mid=v.get("model_id")
    if (not mid or not v.get("model_code") or not v.get("manufacturer_id") or v.get("brand")
        or v.get("part_id")!=d["erp_id"] or (enabled and v.get("active") is not True)
        or sum((r.get("model_id") or r.get("model_code"))==mid for r in models)!=1):
        return "pending"
    req=dict(PART=c, SUPPLIER=s, MPN=m, MPN_MODEL=v.get("model_name") or "",
             MPN_MODEL_ID=mid, MPN_ID=v["manufacturer_id"], PART_ID=d["erp_id"],
             SUPPLIER_STATUS=str(int(enabled)))
    if model_label(v.get("model_name"))!=label:
        req["REMARK2"]="MES 型号原文："+label
    if hold:
        req["REMARK1"]=hold
    native,rel,_=resolve_source(db,req)
    key=reference_key(tuple(native[k] for k in ("item","supplier","mpn","brand")))
    owner=one(db,"select * from mes_vendor_link where record_key=? and supplier=?",key,s)
    src=stored_reference(db,"sources",key)
    ident=stored_reference(db,LEGACY_IDENTITIES,key)
    if rel:
        if bool(rel["active"])==enabled:
            return "same"
        if (not was_known or not owner or rel["exempt"] or not src or not ident
            or owner["source_stamp"]!=src["updated_at"] or owner["identity_stamp"]!=ident["updated_at"]
            or owner["active"]!=rel["active"] or src["record"].get("active")!=bool(rel["active"])
            or src["record"].get("exempt") or ident["record"].get("archive_id")!=0
            or ident["record"].get("model_id")!=mid or ident["record"].get("manufacturer_code")!=m):
            return "pending"
        details=src["record"].get("details",{})
        if (details.get("item_id")!=d["erp_id"] or details.get("manufacturer_id")!=v["manufacturer_id"]
            or details.get("model_id")!=mid or details.get("manufacturer_code")!=m):
            return "pending"
        action="resumed" if enabled else "disabled"
    else:
        if ((not enabled and not hold) or was_known or owner or src or ident or
            one(db,"select 1 from relation where item=? and supplier=? and (active<>1 or exempt<>'')",c,s)):
            return "pending"
        # A missing or aliased source identity must not become a duplicate.
        for old in rows(db,"select * from relation where item=? and supplier=?",c,s):
            record=reference_record(db,"sources",old)
            prior=record["record"].get("details",{}) if record else {}
            if not prior.get("manufacturer_code"):
                return "pending"
            if prior["manufacturer_code"]==m or prior.get("manufacturer_id")==v["manufacturer_id"]:
                if (not prior.get("model_id") or prior["model_id"]==mid
                    or model_label(prior.get("model_name")) in (label,model_label(v.get("model_name")))):
                    return "pending"
        action="held" if hold else "added"
    if not write:
        return action
    # Store the site evidence and the actual relation in one transactional audit event.
    event=dict(action=action,key=key,maker=m,model=label,sites=locations,
               snapshot=snapshot.digest,erp_model=v.get("model_name"),erp_model_id=mid,hold=hold)
    result=project_source(db,req,{**WRITER,"mes_change":event})
    if result["status"]!="APPLIED":
        return "pending"
    after=stored_reference(db,"sources",key)
    marker=stored_reference(db,LEGACY_IDENTITIES,key)
    if not after or not marker or after["record"]["active"]!=enabled:
        raise RuntimeError("MES write verification failed")
    db.execute("""insert into mes_vendor_link(record_key,supplier,source_stamp,identity_stamp,active)
        values(?,?,?,?,?) on conflict(record_key) do update set source_stamp=excluded.source_stamp,
        identity_stamp=excluded.identity_stamp,active=excluded.active""",
        (key,s,after["updated_at"],marker["updated_at"],int(enabled)))
    return action


def _save(db, code, counts, failure=""):
    now=utc_now()
    db.execute("""insert into mes_vendor_sync_state(supplier,attempted_at,success_at,status,row_count,
        added,disabled,resumed,pending,message) values(?,?,?,?,?,?,?,?,?,?)
        on conflict(supplier) do update set attempted_at=excluded.attempted_at,
        success_at=coalesce(nullif(excluded.success_at,''),mes_vendor_sync_state.success_at),
        status=excluded.status,row_count=excluded.row_count,added=excluded.added,disabled=excluded.disabled,
        resumed=excluded.resumed,pending=excluded.pending,message=excluded.message""",
        (code,now,"" if failure else now,"failed" if failure else "success",counts["rows"],
         counts["added"],counts["disabled"],counts["resumed"],counts["pending"],failure))
    db.commit()


def reconcile(db, snapshot, *, apply=False, stop_index=None):
    """Operate only on a fully validated vendor snapshot. Short commits make retries idempotent."""
    counts=Counter(rows=snapshot.total)
    s=snapshot.supplier
    _company(db,s)
    db.rollback()
    actions=_actions(db,snapshot,counts)
    db.rollback()
    cache=stop_index or StopIndex()
    if actions:
        cache.refresh(db)
        db.rollback()
    for pos in range(0,len(actions),30):
        # Refresh incrementally before taking the writer lock.
        cache.refresh(db)
        db.rollback()
        # Re-resolve after acquiring the same lock used by ERP writers, bounded by lock_timeout.
        if apply:
            for attempt in range(4):
                try:
                    if not isinstance(db, sqlite3.Connection):
                        db.execute("set local lock_timeout='2500ms'")
                    db.execute("begin immediate")
                    break
                except Exception as exc:
                    db.rollback()
                    if getattr(exc, "sqlstate", None) == "55P03" and attempt < 3:
                        time.sleep(0.5)
                        continue
                    raise
        supplier=reference_record(db,"suppliers",dict(code=s))
        r=supplier["record"] if supplier else {}
        d=r.get("details",{})
        company=_company(db,s)
        # A confirmed roster entry can supply the CODE without inventing an
        # ERP identifier. Never use that exception for a conflicting ERP record.
        supplemental = company["source"]=="业务补录" and supplier is None
        if not supplemental and (r.get("code")!=s or not r.get("active")
                                 or d.get("status_code")!="1" or not d.get("erp_id")):
            raise VendorReadError("供应商主档不一致，暂缓写入。")
        cache.refresh(db)
        for entry in actions[pos:pos+30]:
            db.execute("savepoint mes_source")
            try:
                state=_change(db,snapshot,entry,cache.stops,apply)
            except (MissingMapping,Problem):
                db.execute("rollback to mes_source")
                state="pending"
            db.execute("release mes_source")
            counts[state]+=1
            if state=="held":
                counts["pending"]+=1
        if apply:
            db.commit()
        else:
            db.rollback()
    if apply:
        _save(db,s,counts)
    return counts


def due_suppliers(db, requested=(), now=None):
    """Retry failures hourly. Last attempt ordering prevents starvation on long runs."""
    now=now or datetime.now(timezone.utc)
    success=(now-timedelta(hours=24)).isoformat(timespec="microseconds")
    failure=(now-timedelta(hours=1)).isoformat(timespec="microseconds")
    if requested:
        for code in requested:
            _company(db, code)
        return list(dict.fromkeys(requested))
    records=rows(db, """select s.code,s.name from supplier_master s
        left join mes_vendor_sync_state t on s.code=t.supplier
        where s.active=1 and s.source in ('ERP','业务补录') and not exists
        (select 1 from gate where supplier=s.code and frozen=1)
        and (t.attempted_at is null or t.attempted_at<=case when t.status='success' then ? else ? end)
        order by coalesce(t.attempted_at,''),s.code""", success, failure)
    return [r["code"] for r in records if formal_vendor(r["code"],r["name"])]


def run(db, *, requested=(), minutes=40, apply=False, reader=read_vendor):
    end=time.monotonic()+minutes*60
    postgres=not isinstance(db,sqlite3.Connection)
    if postgres:
        locked=one(db,"select pg_try_advisory_lock(27621230) as acquired")["acquired"]
        db.rollback()
        if not locked:
            return {"busy":True}
    try:
        queue=due_suppliers(db,requested)
        db.rollback()
        result=Counter(eligible=len(queue))
        errors=0
        stops=StopIndex()
        for code in queue:
            if time.monotonic()>=end or errors>=5:
                break
            try:
                snapshot=reader(code)
                if snapshot.supplier!=code:
                    raise VendorReadError("供应商代码不一致。")
                counts=reconcile(db,snapshot,apply=apply,stop_index=stops)
                result.update(counts)
                result["success"]+=1
                errors=0
            except Exception as exc:
                db.rollback()
                result["failed"]+=1
                errors+=1
                # Never send remote response text or connection details to the journal.
                kind=type(exc).__name__
                LOG.warning("MES vendor sync deferred vendor=%s error=%s", code, kind)
                if apply:
                    _save(db,code,Counter(),"未完成，将自动重试。"+kind)
            finally:
                db.rollback()
        result["remaining"]=len(queue)-result["success"]-result["failed"]
        return dict(result)
    finally:
        db.rollback()
        if postgres:
            db.execute("select pg_advisory_unlock(27621230)")
            db.rollback()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true",help="Write verified MES changes")
    parser.add_argument("--supplier",action="append",default=[],help="Check specific active vendor CODE")
    parser.add_argument("--minutes",type=int,default=40,choices=range(1,61),metavar="1-60")
    args=parser.parse_args()
    url=os.environ.get("ENV_DATABASE_URL")
    if not url or not os.environ.get("ENV_MES_PCN_USER_CODE","").strip():
        parser.error("缺少数据库或 MES 查询配置。")
    with closing(connect(url)) as db:
        result=run(db,requested=args.supplier,minutes=args.minutes,apply=args.apply)
    print(json.dumps(result,ensure_ascii=False))
    return int(bool(result.get("failed") and not result.get("success")))


if __name__=="__main__":
    raise SystemExit(main())
