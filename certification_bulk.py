"""Stream workbook preflight in bounded, set-based lookups. No side effects until execute()."""
from collections import defaultdict
from hashlib import sha256
from itertools import islice
import json
import sqlite3

import erp_manual_batch as manual
from certification_adjustments import corrected_item
from core import one, production_source_sql, require
from display_labels import display_label
from erp_item_profile import _references
from mineral_excel import _workbook
from vendor_identity import ITEM_STOP, MODEL_STOP

SHEET = "半年内交易的物料"
COLUMNS = (("item", "物料编码"), ("description", "物料名称"), ("supplier", "供应商编码"),
           ("name", "供应商名称"), ("brand", "品牌"), ("mpn", "品牌型号"))
LIMIT = 100_000
WAIT_ACCOUNT = "供应商账号未启用或未激活"
KEY = ("item", "supplier", "mpn", "brand")


def _yellow(cell):
    fill = getattr(cell, "fill", None)
    if not fill or fill.patternType != "solid":
        return False
    color = fill.fgColor
    return ((color.type == "rgb" and color.rgb[-6:].upper() == "FFFF00") or
            (color.type == "indexed" and color.indexed in (5, 13)))


def _read_rows(data, reason):
    reason = (reason or "").strip()
    require(len(reason) <= 1000 and "\x00" not in reason, "请填写有效的补发原因")
    digest = sha256(data).hexdigest()
    with _workbook(data, formulas=True) as book:
        original = SHEET in book.sheetnames
        require(original or len(book.worksheets) == 1, "请选择含「半年内交易的物料」的原表或单表补发模板")
        sheet = book[SHEET] if original else book.worksheets[0]
        fields = COLUMNS if original else manual.COLUMNS
        sheet.reset_dimensions()
        lines = sheet.iter_rows(max_col=len(fields) + 1)
        header = [c.value for c in next(lines, ())]
        require(header == [label for _, label in fields] + [None],
                "请核对表头并按顺序填写" + "、".join(label for _, label in fields))
        require(not original or reason, "请填写本批补发原因")
        count = 0
        for line, cells in enumerate(lines, 2):
            if not any(c.value is not None for c in (cells[:-1] if original else cells)):
                continue
            count += 1
            require(count <= LIMIT, "单批最多 10 万条明细，请拆分文件")
            row = dict(line=line, numeric=[], note="", error="", name="", reason=reason)
            if not original and cells[-1].value is not None:
                row["error"] = "请按模板的五列填写"
            for (key, label), cell in zip(fields, cells):
                if key == "description":  # never use descriptions as identifiers
                    continue
                value = cell.value
                if cell.data_type in ("e", "f"):
                    row["error"] = "含公式或错误值，请粘贴为值"
                    value = None
                if key not in ("name", "reason") and value is not None and not isinstance(value, str):
                    if (cell.data_type == "n" and type(value) in (int, float)
                            and 0 <= value < 10**15 and value == int(value)
                            and cell.number_format in ("General", "0", "@")):
                        value = int(value)
                        row["numeric"].append(key)
                    else:
                        row["error"] = label + "可能失真，请按文本格式填写，保留前导零"
                text = "" if value is None else str(value).strip()
                if len(text) > 1000 or "\x00" in text:
                    row["error"] = label + "过长或格式无效"
                    text = ""
                if key != "reason" or text:
                    row[key] = text
            if original and any(_yellow(c) for c in cells[:-1]):
                row["error"] = "原表标黄，跳过"
            if not row["error"]:
                item = corrected_item(digest, row)
                if item != row["item"]:
                    row["note"] = f"已按确认内容将原表料号「{row['item']}」更正为 {item}"
                    row["item"] = item
                if not (row["item"] and row["supplier"] and row["reason"]):
                    row["error"] = "请填写物料编码、供应商编码和补发原因"
            yield row
        require(count, "请先填写补发明细")


def _ambiguous_codes(db, records):
    # An integer in General format might have lost a zero when pasted.
    padded = set()
    for key, table in (("item", "item"), ("supplier", "supplier_master")):
        codes = {r[key].lstrip("0") for r in records if key in r["numeric"]}
        if codes:
            marks = ",".join("?" for _ in codes)
            sql = f"""select code from {table} where code>='0' and code<'1' and code like ?
                      and code<>'0' and ltrim(code,'0') in ({marks})"""
            padded.update((key, r["code"].lstrip("0")) for r in db.execute(sql, ("0%", *codes)))
    return padded


def _sources(db, pairs):
    # Bound the SQL by this block of item codes, never by the size of the
    # entire directory. For a single confirmation these are indexed reads.
    active, inactive, models = (defaultdict(list) for _ in range(3))
    latest, pending = {}, defaultdict(list)
    codes = tuple({item for item, supplier in pairs})
    marks = ",".join("?" for _ in codes)
    for row in db.execute(f"""select r.item,r.supplier,r.brand,r.mpn,r.active,r.exempt from relation r
                              join item i on i.code=r.item where r.item in ({marks})
                              and {production_source_sql('r')}""", codes):
        pair = row["item"], row["supplier"]
        if pair in pairs:
            (active if row["active"] else inactive)[pair].append(dict(row))
    # Look up the specific reason recorded on an inactive source (e.g. ERP
    # status 2) without fetching unrelated task history for the item.
    keys = (tuple(r[k] for k in KEY) for pair, records in inactive.items()
            if pair not in active for r in records)
    while chunk := list(islice(keys, 400)):
        refs = _references(db, "sources", chunk)
        for key, value in refs.items():
            hold = value.get("details", {}).get("remark1")
            if hold in (ITEM_STOP, MODEL_STOP):
                for record in inactive[key[:2]]:
                    if (record["mpn"], record["brand"]) == key[2:]:
                        record["hold"] = hold
    extractor = ("json_extract(payload,'$.item')" if isinstance(db, sqlite3.Connection)
                 else "(payload::jsonb ->> 'item')")
    for row in db.execute(f"""select payload from erp_reference where kind='manufacturers'
                              and {extractor} in ({marks})""", codes):
        model = json.loads(row["payload"])
        models[model["item"]].append(model)
    for row in db.execute(f"""select id,item,supplier,mpn,brand,kind,state from task
                              where item in ({marks})""", codes):
        pair = row["item"], row["supplier"]
        if pair not in pairs:
            continue
        key = pair + (row["mpn"], row["brand"])
        latest[key] = max(row["id"], latest.get(key, 0))
        if row["state"] in ("OPEN", "REVIEW") and row["kind"] != "环保调查":
            pending[pair].append(tuple((v or "").strip(" ") for v in key[2:]))
    return active, inactive, models, latest, pending


def _evaluate(row, vendor, active, stopped, models, latest, pending, padded):
    supplier = row["supplier"]
    entered = dict(brand=row["brand"], mpn=row["mpn"])
    for key, label in manual.COLUMNS[:-1]:
        if key in row["numeric"]:
            code = row[key].lstrip("0")
            if key in entered:
                choices = (display_label(r[key]) or "" for r in active + stopped)
                if any(v.startswith("0") and v != "0" and v.lstrip("0") == code for v in choices):
                    return label + "存在前导零歧义，请按文本格式填写"
            elif (key, code) in padded:
                return label + "存在前导零歧义，请按文本格式填写"
    if manual.excluded_brand(supplier, row["brand"]):
        return "飞玥为代理商，不能填写飞玥自有品牌"
    if not vendor:
        return "缺少供应商主档"
    row["name"] = vendor["name"]
    if not vendor["formal"]:
        return "供应商已停用或非正式供应商"
    if not active and stopped:
        flags = {r.get("hold") for r in stopped}
        return next((hold for hold in (ITEM_STOP, MODEL_STOP) if hold in flags), "供货关系已停用")
    if row["brand"] and row["mpn"]:
        if manual.original_stopped(row["brand"], row["mpn"], models):
            return "原表厂家型号已停用"
        def matches(r):
            return all(manual._matches(k, v, r[k]) for k, v in entered.items())
        if any(map(matches, stopped)) and not any(map(matches, active)):
            return "原表供货关系已停用"
    source, note = manual.select_source(active, entered)
    if source is None:
        return note
    error = manual.apply_source(row, entered, dict(source, name=row["name"]), note, len(active) == 1)
    if error:
        return error
    # Include both the sheet variant and the exact catalogue source. A new
    # task that closes before confirmation still invalidates the old plan.
    keys = [tuple(row[k] for k in KEY)]
    if row.get("matched_source"):
        keys.append(tuple(source[k] for k in KEY))
    if any((not mpn or mpn == k[2]) and (not brand or brand == k[3])
           for k in keys for mpn, brand in pending):
        return "已有在办流程，暂存或办理中"
    row["previous"] = [latest.get(key) for key in keys]
    error = manual.delivery_error(vendor)
    if error:
        return error
    row["recipient"] = vendor["recipient"]
    return ""


def _block(db, records):
    valid = [r for r in records if not r["error"]]
    if valid:
        padded = _ambiguous_codes(db, valid)
        vendors = manual.delivery_targets(db, tuple({r["supplier"] for r in valid}))
        pairs = {(r["item"], r["supplier"]) for r in valid}
        active, stopped, models, latest, pending = _sources(db, pairs)
    for raw in records:
        row = dict(raw)
        if not row["error"]:
            pair = row["item"], row["supplier"]
            row["error"] = _evaluate(row, vendors.get(pair[1]), active.get(pair, []),
                                     stopped.get(pair, []), models.get(pair[0], []), latest,
                                     pending.get(pair, ()), padded)
            row["note"] = "；".join(filter(None, (row["note"], row.get("source_note"))))
        yield row


def preview(db, data, reason, *, on_activation=False):
    """Yield JSON-ready entries. Raw source keys stay in the private plan only."""
    source = _read_rows(data, reason)
    size = 400 if isinstance(db, sqlite3.Connection) else 2000
    seen = set()
    roster = {r["code"] for r in db.execute("select code from supplier_onboarding_reference")} if on_activation else set()
    while records := list(islice(source, size)):
        for row in _block(db, records):
            # Defer only the last gate. Source selection, exclusions, duplicate and
            # prior-task checks must already have passed for this roster supplier.
            if (row["error"] == WAIT_ACCOUNT and row["supplier"] in roster and
                    "previous" in row and "entered" in row):
                row.update(error="",after_activation=True,
                           note="等待账号激活，激活后复核并下发"+("；"+row["note"] if row["note"] else ""))
            key = tuple(row[k] for k in KEY)
            if not row["error"]:
                if key in seen:
                    row["error"] = "表内供货来源重复"
                else:
                    seen.add(key)
            entry = dict(line=row["line"], name=row["name"], supplier=row["supplier"], item=row["item"],
                         brand=display_label(row["brand"]), mpn=display_label(row["mpn"]),
                         note=row["note"], error=row["error"], action="跳过" if row["error"] else "补发认证")
            if not row["error"]:
                entry["plan"] = row
                if row.get("after_activation"):
                    entry["action"] = "激活后补发"
            yield entry


def execute(db, entry, actor):
    """Caller owns the write transaction and rolls back on any business failure."""
    plan = entry.get("plan")
    require(entry.get("error") == "" and plan and not plan["error"], "该行未通过预检，不能下发")
    raw = dict(line=plan["line"], item=plan["item"], supplier=plan["supplier"], reason=plan["reason"],
               numeric=plan["numeric"], name="", error="", note="", **plan["entered"])
    current = next(_block(db, [raw]))
    require(not current["error"], current["error"])
    keys = ("brand", "mpn", "matched_source", "previous")
    if plan.get("after_activation"):
        # Account recipients become known at activation. Bind the company and
        # source to the approved plan, then use only current opted-in contacts.
        require(entry["supplier"] == current["supplier"] and one(db,
                "select code from supplier_onboarding_reference where code=?", current["supplier"]),
                "通知名单已变化，请重新预检")
    else:
        keys += ("recipient",)
    for field in keys:
        require(current.get(field) == plan.get(field), "供货来源、流程、账号或收件邮箱已变化，请重新预检")
    task_id = manual.issue_checked(db, current, actor)
    result = one(db, "select flow_no from task_flow_number where task_id=?", task_id)
    require(result and result["flow_no"], "流程编号生成失败")
    return result["flow_no"]
