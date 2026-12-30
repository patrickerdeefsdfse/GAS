"""Append-only evidence captured in the same transaction as each review event."""
import hashlib
import json

from core import COMPANY, js, one, require, rows
from history import utc_now
from iam_auth import attach_actor_names
from reports import effective_expiry


def _scope(record):
    return ("task" if "kind" in record else "material", str(record["id"]), record["supplier"])


def _pick(record, keys):
    return {key:record[key] for key in keys.split() if key in record}


def _batches(keys):
    keys = list(keys)
    for start in range(0, len(keys), 300):
        part = keys[start:start+300]
        yield ",".join("?" for _ in part), part


def _capture_verification(db, reports, marks, ids):
    # Same precedence as report_authenticity.verification_result, in one query per batch.
    # A seal confirmation is valid only for that particular pair of originals and version.
    for row in rows(db, f"""select f.id,p.status as comparison,p.version as comparison_version,
              s.actor as stamp_reviewer,s.confirmed_at as stamp_confirmed_at,s.official_sha,
              (select status from evidence_issuer_lookup u where u.evidence_id=f.id and u.sha=f.sha
               order by u.attempt desc limit 1) as lookup_result,
              exists(select 1 from evidence_issuer_lookup u where u.evidence_id=f.id and u.sha=f.sha
                     and u.status='PREVIEW_DIFFERENT') as preview_difference,
              (select status from evidence_verification v where v.evidence_id=f.id and v.sha=f.sha
               order by case when v.status='UNCONFIRMED' then 1 else 0 end,v.version desc limit 1) as verification,
              exists(select 1 from evidence_official_pending q where q.evidence_id=f.id and q.sha=f.sha) as pending
              from evidence f left join evidence_pdf_comparison p on p.evidence_id=f.id and p.sha=f.sha
              and p.version=(select c.version from evidence_pdf_comparison c
                 left join evidence_stamp_confirmation t on t.evidence_id=c.evidence_id and t.sha=c.sha
                  and t.version=c.version and t.official_sha=c.official_sha
                 where c.evidence_id=f.id and c.sha=f.sha
                 order by case when c.status='DIFFERENT' and t.confirmed_at is null then 1
                   when c.status='IDENTICAL' or t.confirmed_at is not null then 2 else 3 end,
                   c.version desc limit 1)
              left join evidence_stamp_confirmation s on s.evidence_id=p.evidence_id and s.sha=p.sha
                  and s.version=p.version and s.official_sha=p.official_sha
              where f.id in ({marks})""", *ids):
        report = reports[row.pop("id")]
        pending = row.pop("pending")
        manual, raw = row["verification"], row["comparison"]
        if row.pop("preview_difference"):
            status = "MISMATCH" if manual=="MISMATCH" else "DIFFERENT"
        elif manual == "MISMATCH" or raw == "DIFFERENT" and not row["stamp_confirmed_at"]:
            status = "MISMATCH" if manual == "MISMATCH" else "DIFFERENT"
        elif pending:
            status = "AWAITING_COMPARISON"
        elif row["stamp_confirmed_at"]:
            status = "STAMP_VERIFIED"
        elif raw == "IDENTICAL":
            status = raw
        else:
            status = manual or raw or (row["lookup_result"] if row["lookup_result"] in ("NO_CODE","PREVIEW_MATCH") else None)
        row.pop("lookup_result")
        # Preserve the raw outcome as well as the effective decision at capture time.
        report.update(row, verification_status=status)


def _capture_files(db, materials):
    # Keep only the selected report for each kind, in the order used by core.latest.
    # Binary originals remain in the evidence store. Never fetch their data column.
    reports = {}
    for marks, ids in _batches(materials):
        def selected(fields, table, extra, order):
            return rows(db, f"""select f.material,{fields} from {table} f
                join material m on m.id=f.material and m.revision=f.revision {extra}
                where f.material in ({marks}) order by f.material,{order}""", *ids)

        for row in selected("f.cas,c.name,f.ppm", "composition", "left join chemical c on c.cas=f.cas", "f.cas"):
            materials[row.pop("material")]["composition"].append(row)
        for row in selected("f.line_no,f.name,f.ppm,f.remark", "composition_other_line", "", "f.line_no"):
            materials[row.pop("material")]["other_components"].append(row)
        for row in selected("f.remark", "draft_other_detail", "", "f.remark"):
            materials[row["material"]]["other_remark"] = row["remark"]
        for row in selected("f.name", "survey", "", "f.name"):
            materials[row["material"]]["surveys"].append(row["name"])
        for row in selected("f.kind,f.slot,f.version,f.sha,f.filename", "material_file_version", "",
                            "f.kind,f.slot,f.version desc"):
            key = (row["kind"],row["slot"])
            slots = materials[row.pop("material")]["attachments"]
            slots.setdefault(key,row)
        for row in selected("""f.id,f.kind,f.number,f.filename,f.sha,f.issued,f.expires,f.values_json,
                    a.sample,b.issuer,b.conclusion,r.supplier_note,l.limits_json""", "evidence",
                    """left join evidence_sample a on a.evidence_id=f.id
                       left join report_metadata b on b.evidence_id=f.id
                       left join supplier_report_reading r on r.evidence_id=f.id
                       left join evidence_rohs_limits l on l.evidence_id=f.id""",
                    "f.issued desc nulls last,f.id desc"):
            current = materials[row.pop("material")]["reports"]
            if row["kind"] in current:
                continue
            row["stated_expiry"] = row["expires"]
            row["expires"] = effective_expiry(row)
            row["exemptions"] = []
            reports[row["id"]] = current[row["kind"]] = row
    for mat in materials.values():
        mat["attachments"] = [a for a in mat["attachments"].values() if a["sha"]]
    from supplemental_results import attach_use_notes
    attach_use_notes(db,reports.values())
    for marks, ids in _batches(reports):
        _capture_verification(db, reports, marks, ids)
        for claim in rows(db, f"""select e.evidence_id,e.substance,e.code,e.description,
                     c.basis_sha,c.basis_filename,c.rationale,c.expires,c.customer,c.customer_acceptance,c.approved_by
                     from evidence_exemption e left join rohs_claim_review c
                     on c.evidence_id=e.evidence_id and c.substance=e.substance
                     where e.evidence_id in ({marks}) order by e.evidence_id,e.substance""", *ids):
            reports[claim.pop("evidence_id")]["exemptions"].append(claim)


def _contents(db, record):
    info = _pick(record,"id supplier")
    if "kind" in record:
        from weighing_photo import photo
        if proof := photo(db,record["id"]):
            info["weighing_photo"]=proof
        info.update(_pick(record,"item kind mpn brand issued received due reason"))
        item = one(db, "select description from item where code=?",record["item"])
        info["description"] = item and item["description"]
        submission = one(db,"select feedback,submitted_at from task_submission where task_id=?",record["id"])
        if submission:
            info.update(submission)
        where, args = "l.item=? and m.supplier=?", (record["item"],record["supplier"])
    else:
        info["revision"] = record["revision"]
        where, args = "m.id=? and m.supplier=? and m.revision=?", (record["id"],record["supplier"],record["revision"])
    supplier = one(db, "select name from supplier_master where code=?", record["supplier"])
    info["supplier_name"] = supplier and supplier["name"]
    links, materials = [], {}
    for row in rows(db,f"""select m.id as material,m.name,m.class,m.model,m.maker,m.color,m.revision,m.state,
                    l.id,l.item,l.path,l.weight,l.quantity,l.unit,l.valid_revision
                    from material m left join link l on l.material=m.id where {where} order by l.id""", *args):
        mid = row["material"]
        if mid not in materials:
            materials[mid] = dict(_pick(row,"name class model maker color revision state"),
                                  id=mid,supplier=record["supplier"],reports={},attachments={},
                                  composition=[],other_components=[],surveys=[])
        if row["id"] is not None:
            links.append(_pick(row,"id material item path weight unit quantity valid_revision"))
    _capture_files(db,materials)
    standard = one(db,"select version,anchor from standard where customer=? and active=1", COMPANY)
    return dict(record=info,links=links,materials=materials,company_standard=standard)


def _digest(event):
    fields = _pick(event,"subject ref supplier revision action actor captured_at snapshot")
    return hashlib.sha256(js(fields).encode()).hexdigest()


def capture(db, record, action, actor, *, note="", rectification=None, assessment=None, reusable=None):
    if record.get("kind") == "环保调查":
        return  # survey_reply_submission already maintains its own submission history
    subject, ref, supplier = _scope(record)
    event = dict(subject=subject,ref=ref,supplier=supplier,revision=record.get("revision"),
                 action=action,actor=actor,captured_at=utc_now())
    snapshot = _contents(db,record)
    # Explicit allowlists only. Do not persist the request, session, round or review tokens.
    snapshot["note"] = note.strip() if isinstance(note,str) else ""
    if rectification:
        snapshot["rectification"] = _pick(rectification,"target category checklist")
    if assessment:
        snapshot["assessment"] = _pick(assessment,"assessment customer versions gaps verdict automated_verdict")
        snapshot["decision"] = _pick(assessment.get("employee_decision",{}),
                                      "decision decided_at override blocking_reasons review_points")
        snapshot["reusable"] = reusable
    event["snapshot"] = js(snapshot)
    db.execute("""insert into flow_review_archive(subject,ref,supplier,revision,action,actor,captured_at,snapshot,digest)
                  values(?,?,?,?,?,?,?,?,?)""", (*event.values(),_digest(event)))


_FIELDS = "id,subject,ref,supplier,revision,action,actor,captured_at,digest"
_LOOKUP = " from flow_review_archive where subject=? and ref=? and supplier=?"


def _verified(event):
    require(event and _digest(event)==event["digest"], "未找到对应归档或归档校验未通过，请联系管理员核实")
    event["snapshot"] = json.loads(event["snapshot"])
    return event


def history(db, record, user, *, archive_id=None):
    require(user["role"]=="reviewer" and not user.get("supplier"), "仅内部审核员可查看审核归档")
    scope = _scope(record)
    if archive_id is None:
        events=rows(db,"select "+_FIELDS+_LOOKUP+" order by id desc",*scope)
    else:
        require(type(archive_id) is int and 0 < archive_id < 2**63, "归档编号无效")
        events=[_verified(one(db,"select "+_FIELDS+",snapshot"+_LOOKUP+" and id=?",*scope,archive_id))]
    for event in events:
        if event["action"]=="approve" and event["actor"]=="GPM自动审核":
            event["automatic"]=True
    attach_actor_names(db,events)
    return dict(events=events) if archive_id is None else events[0]


def submitted_material_versions(db, task):
    """Bind every placement to the supplier's latest signed task submission."""
    event = one(db, "select "+_FIELDS+",snapshot"+_LOOKUP+" and action='submit' order by id desc limit 1",
                *_scope(task))
    snapshot = _verified(event)["snapshot"]
    record = snapshot["record"]
    submission = one(db, "select submitted_at from task_submission where task_id=?", task["id"])
    require(submission and submission["submitted_at"] and record.get("submitted_at")==submission["submitted_at"]
            and record["id"]==task["id"] and record["item"]==task["item"]
            and record["supplier"]==task["supplier"], "归档与本轮送审记录不一致")
    versions = {}
    for link in snapshot["links"]:
        material = snapshot["materials"][link["material"]]
        require(link["item"]==task["item"] and material["supplier"]==task["supplier"]
                and material["id"]==link["material"], "归档与本轮均质材料不一致")
        versions[(link["id"],link["material"])] = material["revision"]
    return versions


def closed_links(db, task):
    """Return frozen evidence for a sign-off which did not create a reusable certificate."""
    event = one(db,"select "+_FIELDS+",snapshot"+_LOOKUP+" and action='approve' order by id desc limit 1",
                *_scope(task))
    if not event:
        return None
    snapshot = _verified(event)["snapshot"]
    links = []
    for link in snapshot["links"]:
        material = snapshot["materials"][link["material"]]
        require(material["supplier"]==task["supplier"] and link["item"]==task["item"],"归档与认证任务不一致")
        links.append({**material,**link})
    return links
