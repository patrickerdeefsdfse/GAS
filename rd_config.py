"""Editable category routing for supplier certification submissions."""
from collections import defaultdict
from bisect import bisect_right
from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import uuid4

from flask import abort, g, jsonify, request, send_file

from core import audit, js, require, rows
from erp_record_details import reference_key
from iam_auth import active_employees


def _directory(db):
    return {key[4:]:name for key,name in active_employees(db).items() if key.startswith("iam:")}


def _owners(db, directory):
    return {r["employee"]:directory.get(r["employee"]) or r["display_name"]
            for r in db.execute("select employee,display_name from rd_owner order by employee")}


def eligible_owners(db):
    """The registered team, once per person regardless of their number of rules."""
    team = {r["employee"] for r in db.execute("select employee from rd_owner")}
    return sorted("iam:"+code for code in team.intersection(_directory(db))) if team else []


def rotate_reviewers(db, team, count):
    """Advance only for actual fallback assignments, inside the application write lock."""
    if not team or not count:
        return []
    previous = db.execute("select last_reviewer from rd_review_rotation where singleton=1").fetchone()
    start = bisect_right(team, previous["last_reviewer"]) if previous else 0
    selected = [team[(start+i) % len(team)] for i in range(count)]
    db.execute("""insert into rd_review_rotation(singleton,last_reviewer) values(1,?)
                  on conflict(singleton) do update set last_reviewer=excluded.last_reviewer""", (selected[-1],))
    return selected


def _erp_category(details, item, rules):
    raw = str(details.get("category_code") or "").strip()
    name = str(details.get("category_name") or "").strip()
    if raw:
        # Legacy SyncPart can send either "2607" or "2607晶体振荡器".
        code = raw[:-len(name)].strip() if name and raw.endswith(name) else raw
        if not re.fullmatch("[0-9]{4,5}",code):
            match = re.match(r"^([0-9]{4,5})(?![0-9])(.*)$",raw)
            if not match:
                return "",name,"ERP 分类格式待核对"
            code = match[1]
            suffix = match[2].strip(" -./·")
            if name and suffix and name != suffix:
                return "",name,"ERP 分类代码与名称不一致"
            name = name or suffix
        return code,name,"ERP 分类"
    match = re.match(r"^[A-Za-z]*([0-9]{4,})",item)
    if not match:
        return "",name,"未找到分类代码"
    digits = match[1]
    return (digits[:5] if digits[:5] in rules else digits[:4]),name,"料号前缀"


def _matches(db, items):
    items = list(dict.fromkeys(item for item in items if item))
    if not items:
        return {}
    rules = defaultdict(dict)
    for rule in db.execute("select code,category,owner from rd_category"):
        rules[rule["code"]][rule["category"]] = rule["owner"] or ""
    directory = _directory(db)
    owners = _owners(db,directory)
    fallback = "送审时由可用负责人轮流办理" if owners.keys() & directory.keys() else "暂无可用负责人，保留在公共待办"
    meta = {}
    for start in range(0,len(items),400):
        keys = {reference_key(i):i for i in items[start:start+400]}
        marks = ",".join("?" for _ in keys)
        for r in db.execute("select record_key,payload from erp_reference where kind='items' and record_key in ("+marks+")",tuple(keys)):
            meta[keys[r["record_key"]]] = json.loads(r["payload"]).get("details") or {}
    result = {}
    for item in items:
        code,category,source = _erp_category(meta.get(item,{}),item,rules)
        group = rules.get(code,{})
        person = ""
        if not group:
            message = "没有对应分工，"+fallback
        elif category in group:
            person = group[category]
            message = "分类代码和名称匹配"
        elif len(set(group.values())) == 1:
            person = next(iter(group.values()))
            if not category and len(group)==1:
                category = next(iter(group))
            message = "该分类代码的负责人唯一"
        else:
            message = "同一代码有多项分工，分类名称未匹配，"+fallback
        if group and not person and (category in group or len(set(group.values()))==1):
            message = "该类别尚未分配负责人，"+fallback
        if person and person not in directory:
            message = "负责人账号未启用，"+fallback
        result[item] = dict(item=item,code=code,category=category,source=source,message=message,
                            owner=person,display_name=owners.get(person,""),assigned=bool(person and person in directory))
    return result


def reviewers_for_items(db, items):
    return {item:("iam:"+m["owner"] if m["assigned"] else None) for item,m in _matches(db,items).items()}


def reviewer_for_item(db, item):
    return reviewers_for_items(db,[item]).get(item)


def _snapshot(db):
    directory = _directory(db)
    owners = _owners(db,directory)
    categories = rows(db,"select id,code,category,coalesce(owner,'') owner from rd_category order by code,category,id")
    # Keep only employee accounts here. Directory synchronization can also carry supplier records.
    people = [dict(employee=k,display_name=v,available=True) for k,v in sorted(directory.items())]
    team = [dict(employee=k,display_name=v,available=k in directory) for k,v in owners.items()]
    revision = sha256(js([categories,team]).encode()).hexdigest()
    return dict(categories=categories,owners=team,employees=people,revision=revision)


def _text(value, label, size, *, optional=False):
    require(isinstance(value,str) and len(value.strip())<=size and
            (optional or value.strip()) and value.strip().isprintable(),"请检查"+label)
    return value.strip()


def _employee(value):
    employee = _text(value,"工号",40).upper()
    require(re.fullmatch(r"[A-Z][A-Z0-9_-]{1,39}",employee),"请填写员工工号，不含 iam: 前缀")
    return employee


def _code(value):
    require(isinstance(value,str) and re.fullmatch("[0-9]{4,5}",value.strip()),"分类代码应为 4 或 5 位数字")
    return value.strip()


def _named(existing, employee, name):
    person = next((r for r in existing["employees"] if r["employee"]==employee),None)
    if person and person["display_name"]:
        require(not name or name.strip()==person["display_name"],"工号 "+employee+" 与 IAM 姓名不一致，请核对后再保存")
        return person["display_name"]
    return _text(name,"负责人姓名",80)


def _edit(db, data, snapshot):
    action = data.get("action")
    team = {r["employee"]:r for r in snapshot["owners"]}
    records = {r["id"]:r for r in snapshot["categories"]}
    def target(key):
        value = data.get(key)
        require(isinstance(value,str) and (not value or value in team),"请选择已登记的负责人或待分配")
        return value or None
    if action=="save_owner":
        employee = _employee(data.get("employee"))
        name = _named(snapshot,employee,_text(data.get("display_name"),"姓名",80))
        db.execute("""insert into rd_owner(employee,display_name) values(?,?)
                   on conflict(employee) do update set display_name=excluded.display_name""",(employee,name))
        return dict(action=action,employee=employee)
    if action=="delete_owner":
        employee = _employee(data.get("employee"))
        owner = target("transfer_to")
        require(employee in team and employee!=owner,"请检查移除和接手人员")
        db.execute("update rd_category set owner=? where owner=?",(owner,employee))
        db.execute("delete from rd_owner where employee=?",(employee,))
        return dict(action=action,employee=employee,transfer_to=owner)
    if action=="assign":
        ids = data.get("ids")
        require(isinstance(ids,list) and 1<=len(ids)<=len(records) and
                all(isinstance(i,str) and i in records for i in ids) and len(set(ids))==len(ids),"请重新选择要调整的类别")
        owner = target("owner")
        db.executemany("update rd_category set owner=? where id=?",[(owner,i) for i in ids])
        return dict(action=action,ids=ids,owner=owner)
    ident = _text(data.get("id",""),"记录编号",80,optional=True)
    require(not ident or ident in records,"类别已变更，请刷新后操作")
    if action=="delete_category":
        require(ident,"请指定要移除的类别")
        db.execute("delete from rd_category where id=?",(ident,))
        return dict(action=action,previous=records[ident])
    require(action=="save_category","分工操作无效")
    category = _text(data.get("category"),"分类名称",200)
    code,owner = _code(data.get("code")),target("owner")
    require(not any(r["id"]!=ident and r["code"]==code and r["category"]==category
                    for r in records.values()),"分类代码和分类名称已存在，请直接修改已有分工")
    db.execute("""insert into rd_category(id,code,category,owner) values(?,?,?,?)
               on conflict(id) do update set code=excluded.code,category=excluded.category,owner=excluded.owner""",
               (ident or uuid4().hex,code,category,owner))
    return dict(action=action,previous=records.get(ident),code=code,category=category,owner=owner)

def read_assignment_file(data):
    """Accept either the division-of-work workbook or an exported four-column table."""
    from mineral_excel import _workbook
    with _workbook(data) as book:
        sheet = book["配置表"] if "配置表" in book.sheetnames else book.active
        require(sheet is not None and (sheet.max_row or 0)<=10020,"请选用不超过一万条类别的分工表")
        lines = sheet.iter_rows(max_col=20,values_only=True)
        fields = {}
        labels = {"分类代码":"code","分类名称":"category","姓名":"display_name","负责人":"display_name",
                  "负责人姓名":"display_name","负责人工号":"employee","工号":"employee"}
        for number,line in enumerate(lines,1):
            if number>10:
                break
            fields = {labels[label]:i for i,cell in enumerate(line)
                      if (label:=str(cell or "").partition("[")[0].strip()) in labels}
            if len(fields)==4:
                break
        require(len(fields)==4,"请使用配置表，需包含分类代码、分类名称、姓名和工号")
        entries,people = {},{}
        for line_no,line in enumerate(lines,number+1):
            require(line_no<=10010,"导入文件行数过多，请分批导入")
            row = {key:str(line[i]).strip() if line[i] is not None else "" for key,i in fields.items()}
            if not any(row.values()):
                continue
            code = _code(row["code"])
            category = _text(row["category"],"第 "+str(line_no)+" 行分类名称",200)
            key = (code,category)
            require(key not in entries,f"第 {line_no} 行的分类代码和名称重复，请保留一条分工")
            owner = ""
            if row["employee"] or row["display_name"]:
                owner = _employee(row["employee"])
                name = _text(row["display_name"],"第 "+str(line_no)+" 行负责人姓名",80)
                require(people.setdefault(owner,name)==name,f"第 {line_no} 行的工号对应多个姓名，请核对")
            entries[key] = owner
        require(0<len(entries)<=10000,"请上传包含 1 至 10000 条类别的分工表")
        return entries,people


def import_assignments(db, parsed, snapshot, apply):
    entries,people = parsed
    current = {(r["code"],r["category"]):r for r in snapshot["categories"]}
    team = {r["employee"]:r["display_name"] for r in snapshot["owners"]}
    additions = []
    for owner,name in people.items():
        label = _named(snapshot,owner,name)
        if owner in team:
            require(label==team[owner],"请先核对工号 "+owner+" 的负责人姓名")
        else:
            additions.append((owner,label))
    changes = []
    added = 0
    for key,owner in entries.items():
        old = current.get(key)
        if old and owner==old["owner"]:
            continue
        added += int(not old)
        changes.append((old["id"] if old else uuid4().hex,*key,owner or None))
    if apply:
        if additions:
            db.executemany("insert into rd_owner(employee,display_name) values(?,?)",additions)
        if changes:
            db.executemany("""insert into rd_category(id,code,category,owner) values(?,?,?,?)
                            on conflict(code,category) do update set owner=excluded.owner""",changes)
    return dict(added=added,updated=len(changes)-added,unchanged=len(entries)-len(changes),owners_added=len(additions))


def register_rd_config(app,role_admin,authorize_account):
    from flow_review import assign_pending_reviewers
    prefix = "/api/admin/rd-config"

    def staff():
        if not role_admin():
            abort(403)

    def checked(revision):
        snapshot = _snapshot(g.db)
        require(revision==snapshot["revision"],"分工已被其他人修改，请刷新后重试")
        return snapshot

    @app.route(prefix,methods=["GET","POST"])
    def rd_config():
        staff()
        if request.method=="POST":
            data = request.get_json()
            detail = _edit(g.db,data,checked(data.get("revision")))
            audit(g.db,g.user["name"],"维护研发配置表",detail)
            assign_pending_reviewers(g.db)
        return jsonify(_snapshot(g.db))

    @app.get(prefix+"/match")
    def rd_match():
        staff()
        item = _text(request.args.get("item"),"物料编码",160)
        return jsonify(_matches(g.db,[item])[item])

    @app.get(prefix+"/export.xlsx")
    def rd_export():
        staff()
        from mineral_excel import export_rows
        config = _snapshot(g.db)
        owners = {r["employee"]:r["display_name"] for r in config["owners"]}
        records = (dict(r,display_name=owners.get(r["owner"],"")) for r in config["categories"])
        data = export_rows("配置表",[("code","分类代码"),("category","分类名称"),("display_name","姓名"),("owner","工号")],records)
        return send_file(BytesIO(data),as_attachment=True,download_name="研发配置表.xlsx")

    @app.post(prefix+"/import")
    def rd_import():
        staff()
        from mineral_resources import read_mineral_upload
        _,data = read_mineral_upload(request.files.get("file"))
        parsed = read_assignment_file(data)
        apply = request.form.get("apply")
        require(apply in ("0","1"),"请选择预览或确认导入")
        if apply=="1":
            # Parse outside the application write lock and recheck access and revision inside.
            g.db.commit()
            g.db.execute("begin immediate")
            denied = authorize_account()
            if denied is not None:
                return denied
            staff()
        summary = import_assignments(g.db,parsed,checked(request.form.get("revision")),apply=="1")
        if apply=="0":
            return jsonify(summary)
        audit(g.db,g.user["name"],"导入研发配置表",summary)
        assign_pending_reviewers(g.db)
        return jsonify(_snapshot(g.db))
