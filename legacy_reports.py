"""Employee-only historical GPCM report archive, separate from certification evidence."""
import hashlib
import io
import re
from pathlib import PureWindowsPath

from flask import abort, g, jsonify, request, send_file, session

from core import one, rows
from erp_catalog import column_filters, literal_search


CATEGORY_LABELS = {"R":"RoHS","MSDS":"MSDS 成分表","HF":"卤素","SVHC":"SVHC","B":"其他","G":"过程管控声明"}
REPORT_FIELDS = ("r.id","r.report_number","r.registration","r.sample","r.filename")
OWNER_FIELDS = ("r.owner_code","r.owner_name")
PART_MATCH = """exists(select 1 from legacy_report_part p where p.report_id=r.id
                 and lower(p.part_code) like ? escape '!')"""
FILENAME_CODE = re.compile(r"(?<![A-Z0-9])R[A-Z0-9]{7,10}(?![A-Z0-9])",re.I|re.ASCII)


def filename_candidates(db, records):
    """Keep hints separate from the immutable source links and approved evidence."""
    indexed={r["id"]:sorted(set(FILENAME_CODE.findall((r["filename"] or "").upper()))) for r in records}
    indexed={k:v for k,v in indexed.items() if v}
    if not indexed:
        return {}
    def batches(values):
        seq=list(values)
        for pos in range(0,len(seq),350):
            chunk=seq[pos:pos+350]
            yield chunk,",".join("?" for _ in chunk)
    linked=set()
    for chunk,marks in batches(indexed):
        linked.update(r["report_id"] for r in rows(db,f"""select p.report_id from legacy_report_part p
              join item i on i.code=p.part_code where p.report_id in ({marks})""",*chunk))
    codes={c for k,v in indexed.items() if k not in linked for c in v}
    names,sources={},set()
    for chunk,marks in batches(codes):
        names.update((r["code"],r["description"]) for r in rows(db,
                     f"select code,description from item where code in ({marks})",*chunk))
        sources.update((r["item"],r["supplier"]) for r in rows(db,f"""select distinct item,supplier
                       from relation where active=1 and item in ({marks})""",*chunk))
    matches={}
    for r in records:
        if r["id"] in linked:
            continue
        hints=[dict(code=c,name=names[c],supply_match=(c,r["owner_code"]) in sources)
               for c in indexed.get(r["id"],()) if c in names]
        if hints:
            matches[r["id"]]=hints
    return matches


def download_name(name, identifier, media_type):
    """Legacy paths and presentation characters never become response headers."""
    name = PureWindowsPath(str(name or "")).name.strip(" .")
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*\u202a-\u202e\u2066-\u2069]', "_", name)[:200]
    if not name:
        name = identifier + (".pdf" if media_type == "application/pdf" else ".bin")
    return name


def register(app):
    def employee():
        if (getattr(g, "erp_scope", None) or g.user["role"] not in ("reader", "reviewer")
                or g.user["supplier"] or session.get("auth_method") not in ("iam", "local")):
            abort(403)

    @app.get("/api/legacy-reports")
    def legacy_report_list():
        employee()
        query = request.args.get("q", "").strip()
        verified = request.args.get("verified", "all")
        page = request.args.get("page", 1, type=int)
        if len(query) > 220 or page is None or not 1 <= page <= 1000000 or verified not in ("all", "yes", "no"):
            return jsonify(error="查询条件或页码无效"), 400
        clauses, params = [], []
        if verified != "all":
            clauses.append("r.original_sha is " + ("not null" if verified == "yes" else "null"))
        def text_match(fields, term):
            params.extend([literal_search(term)] * len(fields))
            return "(" + " or ".join("lower("+f+") like ? escape '!'" for f in fields) + ")"
        if query:
            clauses.append("("+text_match(REPORT_FIELDS+OWNER_FIELDS,query)+" or "+PART_MATCH+")")
            params.append(literal_search(query))
        if "columns" in request.args:
            groups={"owner":OWNER_FIELDS,"report":REPORT_FIELDS,"expiry":("substr(r.expiry,1,10)",),
                    "original":("case when r.original_sha is null then '待回传核验' else '可下载原件' end",)}
            for key,value in column_filters(request.args["columns"],set(groups)|{"category","parts"}).items():
                if key=="category":
                    codes=[code for code,label in CATEGORY_LABELS.items() if value.casefold() in label.casefold()]
                    clause=text_match(("r.category",),value)
                    if codes:
                        clause="("+clause+" or r.category in ("+",".join("?" for _ in codes)+"))"
                        params.extend(codes)
                    clauses.append(clause)
                elif key=="parts":
                    clauses.append(PART_MATCH)
                    params.append(literal_search(value))
                else:
                    clauses.append(text_match(groups[key],value))
        where = " where " + " and ".join(clauses) if clauses else ""
        candidates=None
        if request.args.get("candidates")=="yes":
            candidates=filename_candidates(g.db,rows(g.db,
                "select r.id,r.filename,r.owner_code from legacy_report r"+where,*params))
            # Filter before pagination. Pass the IDs as one parameter to keep
            # the database placeholder count bounded for large archives.
            import json
            import sqlite3
            ids_sql=("select value from json_each(?)" if isinstance(g.db,sqlite3.Connection)
                     else "select value from jsonb_array_elements_text(cast(? as jsonb))")
            where+=(" and " if where else " where ")+f"r.id in ({ids_sql})"
            params.append(json.dumps(list(candidates)))
        total = one(g.db, "select count(*) n from legacy_report r" + where, *params)["n"]
        page_size = 25
        entries = rows(g.db, """select r.id,r.category,r.owner_code,r.owner_name,r.expiry,
            r.report_number,r.registration,r.sample,r.filename,r.original_sha
            from legacy_report r""" + where + " order by r.expiry desc,r.id limit ? offset ?",
                       *params, page_size, (page - 1) * page_size)
        links = {}
        if entries:
            ids = [r["id"] for r in entries]
            for link in rows(g.db, "select report_id,part_code from legacy_report_part where report_id in ("
                             + ",".join("?" for _ in ids) + ") order by part_code", *ids):
                links.setdefault(link["report_id"], []).append(link["part_code"])
        if candidates is None:
            candidates=filename_candidates(g.db,entries)
        for item in entries:
            item["candidate_parts"]=candidates.get(item["id"],[])
            item["parts"] = links.get(item["id"], [])
            item["category_label"] = CATEGORY_LABELS.get(item["category"],item["category"])
            item["verified"] = bool(item.pop("original_sha"))
        response = jsonify(rows=entries, total=total, page=page, page_size=page_size)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.get("/api/legacy-reports/<uuid:identifier>/original")
    def legacy_report_original(identifier):
        employee()
        item = one(g.db, """select r.filename,r.media_type,b.sha,b.content,b.byte_size
            from legacy_report r join legacy_report_blob b on b.sha=r.original_sha where r.id=?""", str(identifier))
        if not item:
            abort(404)
        data = bytes(item["content"])
        if len(data) != item["byte_size"] or hashlib.sha256(data).hexdigest() != item["sha"]:
            return jsonify(error="历史原件校验失败，请联系管理员。"), 409
        response = send_file(io.BytesIO(data), mimetype=item["media_type"], as_attachment=True,
                             download_name=download_name(item["filename"], str(identifier), item["media_type"]),
                             etag=item["sha"], max_age=0)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
