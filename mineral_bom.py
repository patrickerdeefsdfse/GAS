"""Product BOM lines, their declared manufacturers, and current submitted smelter lists."""
from collections import defaultdict
from datetime import datetime
import json
import re
import unicodedata
from zoneinfo import ZoneInfo

from bom_export_rows import export_rows
from core import one, require, rows
from display_labels import display_label, display_model
from erp_legacy_bom import PROJECT as LEGACY
from mineral_excel import CID, export_rows as workbook, parse_report
from mineral_manufacturers import _field
from mineral_survey import _policy, _ref


MISSING = "未获取"
PRODUCT = "产品 BOM"
LARGE = 5000
FACILITIES = [("metal", "金属分类"), ("cid", "CID"), ("name", "冶炼厂名称"), ("status", "RMAP 状态"),
              ("item_count", "涉及物料数"), ("factory_count", "涉及原厂数"), ("source", "数据来源"), ("note", "备注")]
STRUCTURE = [("item", "物料编码"), ("description", "名称"), ("factory", "原厂"), ("match", "匹配状态"),
             ("manufacturer_model", "厂家型号"), ("origin", "原厂来源"), ("kind", "报告类型"),
             ("version", "报告版本"), ("sent_date", "提交日期"), ("seq", "展开序号"), ("level", "层级"),
             ("parent", "直接母件"), ("project", "项目"), ("bom", "所属 BOM"), ("line_id", "行号"),
             ("quantity", "单层用量"), ("unit", "单位"), ("note", "备注")]
# Do not infer aliases by legal suffix, common place names or substring matching.
ALIASES = {"维安": "上海维安", "上海维安": "上海维安"}


def _key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _factory(text):
    name = text.strip()
    key = _key(name)
    if key in ("", "-", "/", "未知", "未获取", "无", "n/a", "unknown"):
        return ""
    return ALIASES.get(key, name)


def _join(values):
    return "、".join(dict.fromkeys(v for v in values if v)) or MISSING


def _batches(values):
    codes = sorted(set(values))
    for start in range(0, len(codes), 400):
        group = codes[start:start+400]
        yield ",".join("?" for _ in group), group


def extra_product(db, code):
    """Exact formal product only. A component or fuzzy search hit is insufficient."""
    from product_bom import supplement
    return supplement(db, code, scope="formal")


def resolve_bom(db, project, bom):
    # The large legacy project is indexed by (project, bom, item). Keep the
    # two small named-project ranges separate from that exact lookup.
    matches = []
    for sign in (("=",) if project else ("=", "<", ">")):
        matches.extend(rows(db, f"""select distinct project,bom from bom
            where project{sign}? and bom=? limit 2""", project or LEGACY, bom))
    if not matches and project in ("", PRODUCT):
        product = extra_product(db, bom)
        if product:
            return PRODUCT, product["code"]
    require(matches, "项目或 BOM 无物料，请核对完整 BOM 编号")
    require(len(matches) == 1, "多个项目使用这个 BOM 编号，请先查询并选择项目")
    return matches[0]["project"], matches[0]["bom"]


def _expanded(db, project, bom):
    return export_rows(db, project=project, bom=bom, scope="formal" if project == PRODUCT else "all",
                       include_sources=False)[1:]


def product_option(db, code):
    product = extra_product(db, code)
    if product:
        key = product["code"]
        return dict(project=PRODUCT, bom=key, item_count=len(_expanded(db, PRODUCT, key)))


def product_members(db, project, bom):
    """Never join supply relationships. An explicit BOM manufacturer overrides item defaults."""
    items = _expanded(db, project, bom)
    names, models = {}, defaultdict(set)
    for marks, group in _batches(r["item"] for r in items):
        names.update((r["code"], r["description"]) for r in db.execute(
            f"select code,description from item where code in ({marks})", group))
    # Older BOM revisions carry no inline model. SyncPartMpnRel is the exact
    # manufacturer/model field on the item, independent of any supplier.
    for marks, group in _batches(r["item"] for r in items if not r.get("manufacturer_model")):
        for row in db.execute(f"""select e.payload from erp_reference e
                where e.kind='manufacturers' and {_field(db, 'e', 'item')} in ({marks})""", group):
            maker = json.loads(row["payload"])
            name = (maker.get("manufacturer_name") or "").strip()
            # A keyed manufacturer still qualifies for report matching when the
            # only model value is a private record ID. Show just its name.
            has_model = (maker.get("model_name") or maker.get("model_code") or "").strip()
            if maker.get("active") is True and name and has_model and maker["item"] in names:
                model = display_model(maker.get("model_name"), maker.get("model_code"), maker.get("model_id"))
                models[maker["item"]].add((name, model))
    for seq, line in enumerate(items, 1):
        item, model = line["item"], (line.get("manufacturer_model") or "").strip()
        if model:
            labels = [s.strip() for s in re.split(r"[;；、\n]+", model) if s.strip()]
            choices = [_factory(re.split(r"[（(]", s, maxsplit=1)[0]) for s in labels]
            origin = "BOM 行"
        else:
            pairs = sorted(models[item])
            labels = [f"{n}({m})" if m else n for n, m in pairs]
            choices = [_factory(n) for n, _ in pairs]
            origin = "物料主档厂家型号" if pairs else MISSING
        factories = {_key(n): n for n in choices if n}
        line.update(seq=seq, description=names.get(item) or line.get("fallback_description") or MISSING,
                    manufacturer_model=_join(map(display_label, labels)), origin=origin,
                    factories=factories, factory=_join(map(display_label, factories.values())))
    return items


def _reports(db, wanted):
    """Latest submitted batch per canonical factory and kind, including all its files.

    submitted is the published snapshot. active can change while a supplier
    edits a replacement draft. File revisions are independent of template versions.
    """
    if not wanted:
        return
    current, selected = {}, {}
    for r in db.execute("""select f.id,f.task,f.factory,f.kind,f.version,
           coalesce((select max(e.at) from mineral_event e where e.task=t.id
             and e.action in ('供应商送审','整改资料复验后送审')),t.created) sent_at
           from mineral_file f join mineral_task t on t.id=f.task
           where f.submitted=1 and f.kind in ('CMRT','EMRT')
           order by sent_at desc,f.task desc,f.kind,f.created desc,f.id"""):
        factory = _key(_factory(r["factory"]))
        if factory not in wanted or current.setdefault((factory, r["kind"]), r["task"]) != r["task"]:
            continue
        try:
            stamp = datetime.fromisoformat(r["sent_at"])
            if stamp.tzinfo:
                stamp = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
            sent_date = stamp.date().isoformat()
        except ValueError:
            sent_date = MISSING
        selected[r["id"]] = dict(factory=factory, kind=r["kind"], version=r["version"] or MISSING,
                                 sent_date=sent_date)
    for marks, group in _batches(selected):
        for r in db.execute(f"""select id,evaluated,sha from mineral_file
                              where id in ({marks}) order by kind,created,id""", group):
            info = selected[r["id"]]
            try:
                if r["evaluated"]:
                    entries = json.loads(r["evaluated"])
                else:
                    raw = one(db, "select data from mineral_blob where sha=?", r["sha"])
                    entries = parse_report(bytes(raw["data"]), info["kind"]) if raw else []
                if not isinstance(entries, list) or not all(
                        isinstance(e, dict)
                        and all(isinstance(e.get(k, ""), str) for k in ("cid", "name", "country", "metal"))
                        and (e.get("name", "").strip() or CID.fullmatch(e.get("cid", "").strip().upper()))
                        for e in entries):
                    entries = []
            except (ValueError, KeyError, TypeError, OSError):
                entries = []
            yield info, entries


def _status(cid, kind, reference):
    lookup, version, policy = reference
    if kind != "CMRT" or not version or not cid:
        return MISSING, ""
    if cid not in lookup:
        return "未收录", ""
    state = policy.get(lookup[cid].strip().casefold())
    if state == "compliant":
        return "合规", ""
    # The three-state workbook must never turn a failed assessment into a pass.
    return MISSING, "清单判定不合规" if state == "noncompliant" else "清单状态待核对"


def _facilities(db, factories, reports):
    lookup, version = _ref(db)
    policy = {k.strip().casefold(): v for k, v in _policy(db)[0].items()}
    reference = lookup, version, policy
    found = {}
    for info, entries in _reports(db, factories):
        key = info["factory"]
        reports[key].append(dict(info, match="已匹配" if entries else "报告解析失败"))
        source = f'{factories[key]["name"]} {info["kind"]} V{info["version"]} {info["sent_date"]}'
        for entry in entries:
            cid = entry.get("cid", "").strip().upper()
            name = entry.get("name", "").strip()
            metal = entry.get("metal", "").strip()
            if not CID.fullmatch(cid):
                cid = ""
            identity = cid or (_key(name), _key(entry.get("country", "")), _key(metal))
            status, note = _status(cid, info["kind"], reference)
            result = found.setdefault(identity, dict(cid=cid or MISSING, names=set(), metals=set(),
                                      status=MISSING, sources=set(), factories=set(), notes=set()))
            result["factories"].add(key)
            result["sources"].add(source)
            if name:
                result["names"].add(name)
            if metal:
                result["metals"].add(metal)
            if status != MISSING:
                result["status"] = status
            if note:
                result["notes"].add(note)
    output, item_counts = [], {}
    for row in found.values():
        keys = frozenset(row["factories"])
        if keys not in item_counts:
            item_counts[keys] = len(set().union(*(factories[k]["items"] for k in keys)))
        output.append(dict(cid=row["cid"], name=_join(sorted(row["names"])), metal=_join(sorted(row["metals"])),
                           status=row["status"], item_count=item_counts[keys], factory_count=len(keys),
                           source=_join(sorted(row["sources"])), note="、".join(sorted(row["notes"]))))
    return sorted(output, key=lambda r: (r["metal"], r["cid"], r["name"]))


def product_rows(db, project, bom, *, on_large=None):
    members = product_members(db, project, bom)
    if len(members) > LARGE and on_large:
        on_large()
    factories, reports = {}, defaultdict(list)
    for row in members:
        for key, name in row["factories"].items():
            factories.setdefault(key, dict(name=name, items=set()))["items"].add(row["item"])
    facilities = _facilities(db, factories, reports)
    if len(facilities) > LARGE and on_large:
        on_large()
    for row in members:
        names = row.pop("factories")
        metadata = []
        for key, name in names.items():
            entries = reports[key] or [dict(match="未提交报告")]
            for entry in entries:
                prefix = name + " " if len(names) > 1 else ""
                metadata.append({k: prefix + entry.get(k, MISSING) for k in ("match", "kind", "version", "sent_date")})
        for field in ("match", "kind", "version", "sent_date"):
            row[field] = _join(r[field] for r in metadata)
        if not names:
            row["match"] = "原厂缺失"
        row["project"] = display_label(row["project"])
    return facilities, members


def product_workbook(facilities, members):
    return workbook("产品冶炼厂清单", FACILITIES, facilities, extra=[("BOM 展开", STRUCTURE, members)])
