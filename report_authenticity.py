"""Issuer verification tied to each exact submitted original."""
import hashlib
import json
from datetime import datetime, timezone

from core import audit, js, one, require, rows


PORTALS = [
    {"label":"SGS 环保测试报告查询","url":"https://eecloud.sgs.com/CheckReport.aspx?lan=zh-CN",
     "hint":"适用范围以页面列出的报告编号前缀为准。按要求人工核对报告号、日期、样品及检查码。"},
    {"label":"华测 MyCTI","url":"https://mycti.cti-cert.com/",
     "hint":"华测出具的报告可按原件上的核验说明操作，部分报告需要首页验证码。"},
]


def report_state(db, report_id):
    report=one(db,"""select e.id,e.number,e.kind,e.issued,e.sha,coalesce(i.issuer,'') as lab
                     from evidence e left join report_metadata i on i.evidence_id=e.id where e.id=?""",report_id)
    require(report and report["sha"],"原件不存在或尚无文件指纹")
    history=rows(db,"""select version,status,source,reference,note,actor,created_at from evidence_verification
                      where evidence_id=? and sha=? order by version desc""",report_id,report["sha"])
    latest = latest_comparison(db, report)
    previous = rows(db, """select p.version,p.status,p.reference,p.actor,p.created_at,
                           s.actor as stamp_reviewer,s.confirmed_at as stamp_confirmed_at,
                           s.confirmed_at is not null as stamp_confirmed from evidence_pdf_comparison p
                           left join evidence_stamp_confirmation s on s.evidence_id=p.evidence_id
                           and s.sha=p.sha and s.version=p.version and s.official_sha=p.official_sha
                           where p.evidence_id=? and p.sha=? order by p.version desc limit 12""",report_id,report["sha"])
    automatic=last_lookup(db,report)
    if automatic:
        automatic["can_open"]=bool(automatic.pop("link_digest"))
    if latest:
        latest["has_original"]=bool(latest["official_sha"] and one(db,
            "select 1 from evidence_issuer_pdf where official_sha=?",latest["official_sha"]))
        # This reviewer-only response uses the confirmation of this exact comparison.
        # Never infer the reviewer from the operator who obtained the issuer copy.
        stamp=next((row for row in previous if row["version"]==latest["version"]),{})
        latest.update(stamp_confirmed=bool(stamp.get("stamp_confirmed")),
                      stamp_reviewer=stamp.get("stamp_reviewer"),stamp_confirmed_at=stamp.get("stamp_confirmed_at"))
    return dict(report=report,portals=PORTALS,history=history,status=history[0]["status"] if history else "PENDING",
                verification_result=verification_result(db,report),automatic=automatic,
                version=history[0]["version"] if history else 0,
                comparison={**json.loads(latest["details"]), **{k:v for k,v in latest.items() if k!="details"}} if latest else None,
                comparison_version=latest["version"] if latest else 0, comparison_history=previous)


def rohs_report(db, report_id):
    report=one(db,"select id,sha,kind from evidence where id=?",report_id)
    require(report and report["sha"] and report["kind"] in ("TEST","ROHS","REACH","HALOGEN"),"请选择有原件的 RoHS、卤素或 REACH 报告")
    return report


def latest_comparison(db, report):
    return one(db, """select version,status,official_sha,reference,details,actor,created_at from evidence_pdf_comparison
                     where evidence_id=? and sha=? order by version desc limit 1""",report["id"],report["sha"])


NO_CODE_LABEL = "无二维码，需人工核验"
NO_CODE_NOTE = "未识别到可用的机构二维码，无法自动下载机构原档。其余审核项继续检查，请人工核验报告。"
AUTO_STAMP_REVIEWER = "GPM自动审核"


# Keep the stored audit message intact. Earlier scans checked only for
# a downloadable PDF, so they cannot describe today's online preview.
_PREVIEW_NOTES = {
    "机构返回在线页面，未直接提供 PDF。请在官网核对并登记回执或提交原件。":
        "上次扫码只读到查询页，尚未比对报告正文。可重新扫码核对在线预览。",
    "机构要求登录或人工验证，请在官网继续。":
        "上次扫码遇到访问限制，未核实报告正文，请打开扫码页人工核验。",
}


def last_lookup(db,report):
    lookup=one(db,"""select status,message,issuer,checked_at,link_digest,attempt from evidence_issuer_lookup
        where evidence_id=? and sha=? order by attempt desc limit 1""",report["id"],report["sha"])
    if lookup and lookup["status"]=="NO_CODE":
        lookup["message"]=NO_CODE_NOTE
    elif lookup and lookup["status"]=="MANUAL" and lookup["link_digest"]:
        lookup["message"]=_PREVIEW_NOTES.get(lookup["message"],lookup["message"])
    return lookup


def verification_result(db, report):
    """Use issuer evidence for this exact original only. A failed retrieval cannot undo a known difference."""
    key=(report["id"],report["sha"])
    comparison=one(db,"""select p.version,p.status,p.official_sha,p.reference,p.details,
        s.confirmed_at,s.actor as stamp_actor from evidence_pdf_comparison p left join evidence_stamp_confirmation s
        on s.evidence_id=p.evidence_id and s.sha=p.sha and s.version=p.version and s.official_sha=p.official_sha
        where p.evidence_id=? and p.sha=? order by case
            when p.status='DIFFERENT' and s.confirmed_at is null then 1
            when p.status='IDENTICAL' or s.confirmed_at is not null then 2 else 3 end,
        p.version desc limit 1""",*key) or {}
    manual=one(db,"""select version,status,reference,note from evidence_verification where evidence_id=? and sha=?
        order by case when status='UNCONFIRMED' then 1 else 0 end,version desc limit 1""",*key) or {}
    pending=rows(db,"""select official_sha,reference from evidence_official_pending where evidence_id=? and sha=?
        order by official_sha""",*key)
    details=json.loads(comparison.get("details") or "{}")
    c,m=comparison.get("status"),manual.get("status")
    reference=""
    reason_code=""
    can_open=False
    differing=c=="DIFFERENT" and not comparison.get("confirmed_at")
    if differing or m=="MISMATCH":
        status="DIFFERENT"
        reason=details.get("summary") if differing else manual.get("note")
        label="机构原件有差异" if differing else "与出具机构记录不一致"
        reference=comparison.get("reference") if differing else manual.get("reference")
    elif one(db,"""select 1 from evidence_issuer_lookup where evidence_id=? and sha=?
                    and status='PREVIEW_DIFFERENT'""",*key):
        status,label,reason="DIFFERENT","在线预览有差异","在线预览与提交件有差异，请复核原文及版本。"
        reason_code="PREVIEW_DIFFERENT"
    elif pending:
        status,label,reason="AWAITING_COMPARISON","已取得机构原件，待完成比对","请重新提交已取得的机构件完成比对。"
        reference="；".join(dict.fromkeys(row["reference"] for row in pending if row["reference"]))
    elif comparison.get("confirmed_at"):
        status,label,reason="STAMP_VERIFIED","验真通过（仅加盖章）","员工已确认仅加盖章，原文可辨认，报告内容一致。"
        if comparison.get("stamp_actor")==AUTO_STAMP_REVIEWER:
            reason="已自动逐页核对。仅增加红章，原文可辨认，文字与检测数据一致。"
        reference=comparison.get("reference")
    elif c=="IDENTICAL":
        status,label,reason="IDENTICAL","与机构原件完全一致",details.get("summary")
        reference=comparison.get("reference")
    elif not c and not m and (lookup:=last_lookup(db,report)) and lookup["status"]=="PREVIEW_MATCH":
        status,label,reason="PREVIEW_MATCH","机构在线预览一致",lookup["message"]
        reason_code=status
    elif m=="MATCH":
        status,label,reason="ISSUER_MATCH","机构回执一致，尚未比对原件","机构回执已登记，未取得可比对的机构原件。"
        reference=manual.get("reference")
    elif c=="NOT_OBTAINED" or m=="UNCONFIRMED":
        status,label="UNVERIFIABLE","机构原始报告无法获取"
        reason=details.get("summary") if c=="NOT_OBTAINED" else manual.get("note")
        reference=comparison.get("reference") if c=="NOT_OBTAINED" else manual.get("reference")
    else:
        lookup=last_lookup(db,report)
        if lookup:
            status,label,reason="UNVERIFIABLE","尚未取得机构原件",lookup["message"]
            reason_code=lookup["status"]
            can_open=bool(lookup["link_digest"] and reason_code in ("MANUAL","UNAVAILABLE"))
            if can_open:
                label="在线预览待核验"
            if reason_code=="NO_CODE":
                label=NO_CODE_LABEL
        else:
            status,label,reason="NOT_CHECKED","尚无机构核验记录","尚未登记机构原件或官方回执。"
    return dict(status=status,label=label,note=reason or "",reason_code=reason_code,
                **({"can_open":True} if can_open else {}),
                blocking=status in ("DIFFERENT","AWAITING_COMPARISON"),
                reference=reference or "",
                manual_reference=manual.get("reference") or "", manual_note=manual.get("note") or "",
                comparison_version=comparison.get("version",0), manual_version=manual.get("version",0),pending=pending)


def note_official_received(db, report, official_sha, reference, actor):
    db.execute("""insert into evidence_official_pending(evidence_id,sha,official_sha,reference,actor,created_at)
                  values(?,?,?,?,?,?) on conflict(evidence_id,sha,official_sha) do nothing""",
               (report["id"],report["sha"],official_sha,reference,actor,datetime.now(timezone.utc).isoformat(timespec="seconds")))


def field(data, key, maximum, label, *, multiline=False):
    message=f"请填写{label}，限 {maximum} 字"
    value=data.get(key)
    require(isinstance(value,str),message)
    if multiline:
        value=value.replace("\r\n","\n").replace("\r","\n")
    value=value.strip()
    require(0<len(value)<=maximum and all(char.isprintable() or multiline and char=="\n" for char in value),message)
    return value


def comparison_submission(data):
    version=data.get("version")
    require(type(version) is int and version>=0,"请重新打开核验记录后再保存")
    if "reason" in data:
        require("official_pdf" not in data,"请在提交机构原件和登记未取得原因中选择一项")
        reason=field(data,"reason",300,"未获取原因",multiline=True)
        return version,None,"",reason
    from supplier_draft import decode_pdf
    reference=field(data,"reference",200,"机构来源或回执编号")
    return version,decode_pdf(data.get("official_pdf")),reference,None


def comparison_preflight(db, report, version, official_sha, reference, reason, actor):
    """Resolve already saved submissions and stale versions before starting the worker."""
    latest=latest_comparison(db,report)
    if latest and (latest["official_sha"],latest["reference"],latest["actor"])==(official_sha,reference,actor):
        if official_sha is not None or reason==json.loads(latest["details"])["summary"]:
            return report_state(db,report["id"]),200
    if version!=(latest["version"] if latest else 0):
        return {"error":"该报告已有新的比对记录，请重新读取后操作"},409
    return None


def save_comparison(db, report_id, sha, version, details, official_sha, reference, actor, official=None):
    report=rohs_report(db,report_id)
    if report["sha"]!=sha:
        return {"error":"原件已更新，请重新打开核验记录"},409
    reason=details["summary"] if official_sha is None else None
    existing=comparison_preflight(db,report,version,official_sha,reference,reason,actor)
    if existing is not None:
        return existing
    result=details["status"]
    if official is not None:
        require(hashlib.sha256(official).hexdigest()==official_sha,"机构文件指纹不匹配，请重新核对")
        db.execute("""insert into evidence_issuer_pdf(official_sha,data) values(?,?)
            on conflict(official_sha) do nothing""",(official_sha,official))
    db.execute("""insert into evidence_pdf_comparison(evidence_id,sha,version,status,official_sha,reference,details,actor,created_at)
                  values(?,?,?,?,?,?,?,?,?)""",(report_id,sha,version+1,result,official_sha,reference,js(details),actor,
                                               datetime.now(timezone.utc).isoformat(timespec="seconds")))
    if official_sha:
        db.execute("delete from evidence_official_pending where evidence_id=? and sha=? and official_sha=?",
                   (report_id,sha,official_sha))
    audit(db,actor,"机构原件比对",{"evidence_id":report_id,"status":result,"version":version+1})
    fields=details.get("stamp_fields")
    if fields and details.get("stamp_candidate") and details.get("detail_complete") and report["kind"] in ("TEST","ROHS"):
        identity=one(db,"select number,issued from evidence where id=? and sha=?",report_id,sha)
        if (identity and fields["number"].casefold()==(identity["number"] or "").strip().casefold()
                and identity["issued"] in fields["dates"]):
            # Keep the raw DIFFERENT result. The separate confirmation binds both
            # digests and does not supersede a different unresolved comparison.
            return confirm_stamp(db,report_id,dict(confirmed=True,sha=sha,version=version+1,
                                                  official_sha=official_sha),AUTO_STAMP_REVIEWER)
    return report_state(db,report_id),200


def confirm_stamp(db,report_id,data,actor):
    report=rohs_report(db,report_id)
    current=latest_comparison(db,report)
    if (not current or data.get("sha")!=report["sha"] or type(data.get("version")) is not int
            or data["version"]!=current["version"] or data.get("official_sha")!=current["official_sha"]):
        return {"error":"核验依据已变化，请重新核对两份原件"},409
    detail=json.loads(current["details"])
    require(data.get("confirmed") is True and current["status"]=="DIFFERENT"
            and detail.get("stamp_candidate") is True and detail.get("detail_complete") is True
            and detail.get("stamp_pages") and detail.get("official_sha")==current["official_sha"]
            and detail.get("submitted_sha")==report["sha"],"请核实系统标出的附加盖章，其他差异不可按盖章确认")
    key=(report_id,report["sha"],current["version"],current["official_sha"])
    original=one(db,"select data from evidence_issuer_pdf where official_sha=?",key[3])
    require(original and hashlib.sha256(original["data"]).hexdigest()==key[3],"机构原件不可用，请重新核对")
    if not one(db,"select 1 from evidence_stamp_confirmation where evidence_id=? and sha=? and version=?",*key[:3]):
        db.execute("""insert into evidence_stamp_confirmation(evidence_id,sha,version,official_sha,actor,confirmed_at)
            values(?,?,?,?,?,?)""",(*key,actor,datetime.now(timezone.utc).isoformat(timespec="seconds")))
        audit(db,actor,"核实报告仅加盖章",{"evidence_id":report_id,"version":key[2],"pages":detail["stamp_pages"]})
    return report_state(db,report_id),200


def record(db,report_id,data,actor):
    result=report_state(db,report_id)
    if data.get("sha")!=result["report"]["sha"]:
        return {"error":"原件已更新，请重新打开核验记录"},409
    source,status=data.get("source"),data.get("status")
    require(source in ("agency_portal","issuer_reply") and status in ("MATCH","MISMATCH","UNCONFIRMED"),"请选择核验来源与结果")
    reference,note=data.get("reference",""),data.get("note","")
    require(isinstance(reference,str) and len(reference)<=200 and isinstance(note,str) and len(note)<=600,
            "回执依据最多 200 字，说明最多 600 字")
    reference,note=reference.strip(),note.strip()
    require(status=="UNCONFIRMED" or reference,"请填写能复查的机构查询回执、工单号或正式回复依据")
    require(status=="MATCH" or note,"请说明不一致之处或未能核实的原因")
    version=data.get("version")
    require(type(version) is int and version>=0,"请重新打开核验记录后再保存")
    entry=dict(status=status,source=source,reference=reference,note=note,actor=actor)
    latest=result["history"][0] if result["history"] else {}
    if all(latest.get(k)==v for k,v in entry.items()):
        return result,200
    if result["version"]!=version:
        return {"error":"另一位审核员已更新记录，请重新读取后核对"},409
    db.execute("""insert into evidence_verification(evidence_id,sha,version,status,source,reference,note,actor,created_at)
                  values(?,?,?,?,?,?,?,?,?)""",(report_id,result["report"]["sha"],version+1,status,source,reference,note,actor,
                                               datetime.now(timezone.utc).isoformat(timespec="seconds")))
    audit(db,actor,"登记报告机构核验",{"evidence_id":report_id,"version":version+1,"status":status,"source":source})
    return report_state(db,report_id),200
