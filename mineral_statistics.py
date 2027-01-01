"""Employee-only smelter statistics. No supplier drafts or inferred brand matches."""
from io import BytesIO
import json
import re
from unicodedata import normalize

from flask import g, jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core import one, require, rows
from erp_catalog import literal_search
from bom_export_rows import member_counts
from erp_item_profile import project_parents
from erp_legacy_bom import PROJECT as LEGACY
from mineral_bom import MISSING, product_option
from mineral_product_exports import register_product_exports
from mineral_excel import export_rows
from mineral_survey import KINDS, VERDICT_TEXT, _eval, _policy, _ref, _text, latest_submissions


PAGE_SIZE = 30
DETAIL = [("kind","报告类型"),("cid","冶炼厂 CID"),("metal","金属分类"),("name","冶炼厂名称"),
          ("status","RMAP 状态"),("verdict_text","合规判定")]
CORRECTIONS = [("supplier","供应商编码"),("supplier_name","供应商名称"),("factory","原厂"),
               *DETAIL,("year","调查年度"),("list_version","清单版本")]


def _key(value):
    return normalize("NFKC", value or "").strip().casefold()


def _filters():
    year = request.args.get("year","")
    require(not year or re.fullmatch("[1-9][0-9]{3}",year), "请检查调查年度")
    q = _text(request.args.get("q",""),"关键词",200,optional=True)
    fields = {}
    for key, title in (("supplier","供应商"),("factory","原厂"),("name","冶炼厂名称"),("cid","冶炼厂 CID")):
        value = _key(_text(request.args.get(key,""),title,200,optional=True))
        mode = request.args.get(key+"_mode", "exact" if key=="cid" else "contains")
        require(mode in ("exact","contains"), "请检查"+title+"的匹配方式")
        if value:
            fields[key] = (value,mode)
    metal = _key(_text(request.args.get("metal",""),"金属",200,optional=True))
    if metal:
        fields["metal"] = (metal,"exact")
    status = request.args.get("rmap","")
    require(status in ("","unavailable","compliant","noncompliant","unlisted","pending"), "请检查 RMAP 状态")
    return int(year) if year else None, q.casefold(), fields, status


def _matches(record, fields, status):
    if status and record["kind"] == "CMRT":
        verdict = record["verdict"]
        if verdict=="pending" and not record["status"]:
            verdict = "unavailable"
        if verdict!=status:
            return False
    for key, (value,mode) in fields.items():
        names = ("supplier","supplier_name") if key=="supplier" else (key,)
        if not any((_key(record[k])==value if mode=="exact" else value in _key(record[k])) for k in names):
            return False
    return True


def _records(db, reference, year=None, term="",fields=None,status="",*,metals=None):
    query = latest_submissions(year) + """
        select l.year,l.supplier,s.name supplier_name,l.factory,f.kind,f.evaluated
        from latest l join supplier_master s on s.code=l.supplier
        join mineral_file f on f.task=l.id and f.factory=l.factory
        where f.submitted=1 and f.kind in ('CMRT','EMRT')"""
    args = [year] if year else []
    query += " order by l.supplier,l.factory,f.kind,f.created,f.id"
    group = None
    seen = set()
    for report in db.execute(query,args):
        base = dict(report)
        entries = json.loads(base.pop("evaluated"))
        key = base["supplier"],base["factory"],base["kind"]
        if key != group:
            group = key
            seen.clear()
        matched = not term or any(term in base[k].casefold() for k in ("supplier","supplier_name","factory"))
        for row in _eval(entries,base["kind"],*reference):
            identity = row["cid"] or (row.get("name"),row.get("country")),row.get("metal")
            if identity in seen:
                continue
            seen.add(identity)
            if not matched and not any(term in (row.get(k) or "").casefold() for k in ("cid","metal","name")):
                continue
            record = dict(base, **{k:row.get(k,"") for k in ("cid","name","metal","status","verdict","list_version")},
                          verdict_text=VERDICT_TEXT[row["verdict"]])
            if metals is not None and row.get("metal"):
                metals.setdefault(_key(row["metal"]),row["metal"].strip())
            if _matches(record,fields or {},status):
                yield record


def _download(data,title):
    return send_file(BytesIO(data),as_attachment=True,download_name=title+".xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _text_cell(sheet,value,*,header=False):
    if not isinstance(value,str):
        return value
    cell = WriteOnlyCell(sheet,value=re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]","",value))
    cell.data_type = "s"
    if header:
        cell.font = Font(bold=True,color="103654",size=11)
        cell.fill = PatternFill("solid",fgColor="C4E5FA")
        cell.alignment = Alignment(horizontal="center",vertical="center",wrap_text=True)
    return cell


def _statistics_book(records):
    book = Workbook(write_only=True)
    sheets = {}
    counts = dict.fromkeys(KINDS,0)
    for kind in KINDS:
        sheet = book.create_sheet(kind)
        sheet.freeze_panes = "D4"
        columns = [("seq","序号","No.",9),("supplier","供应商代码","Supplier Code",18),
                   ("supplier_name","供应商（代理）","Supplier (Agent)",34),("factory","原厂","Original Manufacturer",32),
                   ("cid","冶炼厂 ID（CID）","Facility ID",18),
                   ("metal","3TG 金属分类" if kind=="CMRT" else "扩展矿产分类",
                    "3TG Metals Classification" if kind=="CMRT" else "Extended Minerals",24),
                   ("name","冶炼厂","Smelter",38),("status","是否合规","Due Diligence Assessment Program Status",34),
                   ("verdict_text","合规判定","Assessment",17),("year","调查年度","Year",13),
                   ("list_version","清单版本","List Version",20)]
        if kind=="EMRT":
            columns=[c for c in columns if c[0] not in {"status","verdict_text","list_version"}]
        for i,(_,_,_,width) in enumerate(columns,1):
            sheet.column_dimensions[get_column_letter(i)].width = width
        sheet.merged_cells.add("A1:"+get_column_letter(len(columns))+"2")
        title = _text_cell(sheet,"无冲突矿产金属调查表 · "+kind+"\nConflict-Free Minerals Survey Form",header=True)
        title.font = Font(bold=True,color="123F62",size=15)
        sheet.row_dimensions[1].height = 25
        sheet.row_dimensions[2].height = 23
        sheet.row_dimensions[3].height = 54
        sheet.append([title])
        sheet.append([])
        sheet.append([_text_cell(sheet,cn+"\n"+en,header=True) for _,cn,en,_ in columns])
        sheets[kind] = sheet,[col[0] for col in columns]
    for row in records:
        kind = row["kind"]
        sheet,keys = sheets[kind]
        counts[kind] += 1
        require(counts[kind]<=1048573,"导出明细过多，请按年度或供应商分别导出")
        row = dict(row,seq=counts[kind])
        sheet.append([_text_cell(sheet,row.get(key) or MISSING) for key in keys])
    for kind,(sheet,keys) in sheets.items():
        sheet.auto_filter.ref = f"A3:{get_column_letter(len(keys))}{counts[kind]+3}"
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def register_mineral_statistics(app,staff):
    def reference():
        return (*_ref(g.db),_policy(g.db)[0])

    @app.get("/api/minerals/statistics")
    def mineral_statistics():
        staff()
        kind = request.args.get("kind","CMRT")
        counts = dict.fromkeys((*KINDS,"corrections"),0)
        require(kind in counts,"请选择 CMRT、EMRT 或整改清单")
        page = request.args.get("page","1")
        require(re.fullmatch("[1-9][0-9]{0,7}",page),"请检查页码")
        page = int(page)
        ref = reference()
        items = []
        metals = {}
        for row in _records(g.db,ref,*_filters(),metals=metals):
            counts[row["kind"]] += 1
            correction = row["verdict"]=="noncompliant"
            if correction:
                counts["corrections"] += 1
            if kind==row["kind"] or (kind=="corrections" and correction):
                if (page-1)*PAGE_SIZE < counts[kind] <= page*PAGE_SIZE:
                    items.append(row)
        years = [r["year"] for r in g.db.execute("""select distinct t.year from mineral_task t
                 join mineral_file f on f.task=t.id where f.submitted=1 and f.kind in ('CMRT','EMRT')
                 order by t.year desc""")]
        return jsonify(items=items,total=counts[kind],page=page,page_size=PAGE_SIZE,years=years,
                       counts=counts,version=ref[1],metals=sorted(metals.values(),key=_key))

    @app.get("/api/minerals/reminders.xlsx")
    def mineral_third_reminders():
        staff()
        from mineral_mail import PENDING_COLUMNS, third_reminder_pending
        from mineral_survey import _today
        year = _filters()[0]
        outstanding = third_reminder_pending(g.db,_today(),year=year)
        response=_download(export_rows("三次催办未提交",PENDING_COLUMNS,outstanding),"矿产调查三次催办未提交名单")
        response.cache_control.no_store=True
        return response

    @app.get("/api/minerals/statistics.xlsx")
    def mineral_statistics_excel():
        staff()
        return _download(_statistics_book(_records(g.db,reference(),*_filters())),"冶炼厂统计表")

    @app.get("/api/minerals/corrections.xlsx")
    def mineral_corrections_excel():
        staff()
        records = _records(g.db,reference(),*_filters())
        issues = (r for r in records if r["verdict"]=="noncompliant")
        return _download(export_rows("整改清单",CORRECTIONS,issues),"不合规冶炼厂整改清单")

    @app.get("/api/minerals/boms")
    def mineral_boms():
        staff()
        search=_text(request.args.get("q",""),"项目或 BOM",200)
        term=literal_search(search)
        exact=search.lower()
        parents = project_parents(g.db,LEGACY,"1=1")
        named = [(p,b) for code,p,b in parents if code.lower()==exact]
        # First use the parent key and the reverse item index. Applying lower()
        # to every member of a multi-million-line BOM makes exact lookups time out.
        codes=(search,search.upper(),exact)
        direct=rows(g.db,"""select distinct project,bom from bom where project=?
                             and bom in (?,?,?)""",LEGACY,*codes)
        reverse=rows(g.db,"""select distinct project,bom from bom where item in (?,?,?)
                              order by project,bom limit 50""",*codes)
        matches=[]
        for sign in ("<",">"):
            matches.extend(rows(g.db,f"""select distinct project,bom from bom where project{sign}?
                and (lower(project) like ? escape '!' or lower(bom) like ? escape '!' or lower(item)=?)
                order by project,bom limit 50""",LEGACY,term,term,exact))
        # Search each old ERP parent once, not once per component. A snapshot
        # without current members is not an exportable BOM.
        if not direct:
            matches.extend(rows(g.db,"""select s.project,s.bom from erp_bom_snapshot s where s.project=?
                and (lower(s.bom) like ? escape '!' or lower(s.project) like ? escape '!')
                and exists(select 1 from bom b where b.project=s.project and b.bom=s.bom)
                order by s.bom limit 50""",LEGACY,term,term))
        options={(r["project"],r["bom"]) for r in direct+reverse+matches}
        roots=list(dict.fromkeys([*sorted(named),*sorted(options,key=lambda k:(k[1].lower()!=exact,k))]))[:50]
        counts = member_counts(g.db,roots,parents)
        items = [dict(project=p,bom=b,item_count=counts[p,b]) for p,b in roots]
        if not named and not any(b.lower()==exact for _,b in options):
            product = product_option(g.db,search)
            if product:
                items = [product,*items[:49]]
        known=not items and bool(one(g.db,"select code from item where code in (?,?) limit 1",search,search.upper()))
        return jsonify(items=items,item_only=known)

    register_product_exports(app, staff)
