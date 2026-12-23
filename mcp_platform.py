"""Employee workflow summaries exposed through a stateless MCP server."""
import json
import re
import sqlite3

from core import Problem, ReportChecks, one, production_source_sql, rows
from erp import certification_status, workflow_state


SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18")
EMPLOYEE_ROLES = ("reader", "reviewer")


def text_arg(description):
    return {"type": "string", "description": description, "minLength": 1, "maxLength": 1000}


def int_arg(description, maximum=2**53-1):
    return {"type": "integer", "description": description, "minimum": 1, "maximum": maximum}


TASK_FIELDS = "id,item,order_no,line,supplier,mpn,brand,kind,state,issued,received,due"


def summarize_task(task):
    return {**task, "workflow_state": workflow_state(task)}


def find_tasks(db, args):
    limit = args.get("limit", 10)
    params = [args["value"]]
    if args["by"] == "item":
        sql = f"select {TASK_FIELDS} from task where item=?"
    else:
        # Several orders can share a pending task or reuse an approved certification.
        task_ref = ("json_extract(result,'$.task')" if isinstance(db, sqlite3.Connection)
                    else "(result::jsonb ->> 'task')::bigint")
        sql = (f"select {TASK_FIELDS} from task where (order_no=? or id in "
               f"(select {task_ref} from order_line where order_no=?))")
        params.append(args["value"])
    if "before_id" in args:
        sql += " and id<?"
        params.append(args["before_id"])
    tasks = rows(db, sql + " order by id desc limit ?", *params, limit + 1)
    return {"matched_by": args["by"], "matched_value": args["value"],
            "tasks": [summarize_task(t) for t in tasks[:limit]],
            "next_before_id": tasks[limit-1]["id"] if len(tasks) > limit else None}


def task_status(db, args):
    task = one(db, f"select {TASK_FIELDS} from task where id=?", args["task_id"])
    if task is None:
        raise Problem("未找到该任务，请核对任务编号")
    return summarize_task(task)


def certificate(db, args):
    # Bound source enumeration before running the ERP validity checks per source.
    filters = [key for key in ("item", "supplier", "brand", "mpn") if key in args]
    where = " and ".join(f"r.{key}=?" for key in filters)
    sql = f"select 1 from relation r where {where} and {production_source_sql('r')} limit 26"
    if len(rows(db, sql, *(args[k] for k in filters))) > 25:
        raise Problem("符合条件的供货来源超过 25 个，请补充品牌或制造商型号")
    result = certification_status(db, args, for_erp=True, checked=ReportChecks())
    # The ERP response may gain additional fields without changing what DSH can read.
    fields = ("mpn", "brand", "active", "task_id", "workflow_state", "certification_state",
              "approved_at", "report_valid_until", "issued_on", "received_on", "due_on")
    return {"item": result["item"], "supplier": result["supplier"],
            "sources": [{key: row[key] for key in fields} for row in result["sources"]]}


def material_status(db, args):
    material = one(db, "select id,revision,state from material where id=? and state<>'DELETED'", args["material"])
    if material is None:
        raise Problem("未找到该均质材料，请核对材料编码")
    counts = rows(db, """select kind,count(*) as count from evidence
                        where material=? and revision=? and kind in ('MSDS','TEST','ROHS') group by kind""",
                  material["id"], material["revision"])
    evidence = {"msds": 0, "rohs": 0}
    for row in counts:
        evidence["msds" if row["kind"] == "MSDS" else "rohs"] += row["count"]
    return {**material, "report_counts": evidence}


# Single source for tool discovery, parameter validation, and execution.
TOOLS = {
    "env_workflow_tasks": (
        "查找流程任务", "按完整料号或采购订单号查询关联任务、进度和到期日。复用任务的 order_no 是其原始订单。按任务号倒序翻页。",
        {"by": {"type": "string", "enum": ["item", "order_no"], "description": "item 是料号，order_no 是采购订单号"},
         "value": text_arg("完整料号或采购订单号"), "limit": int_arg("每页条数，默认 10", 25),
         "before_id": int_arg("续查时填写上一页返回的 next_before_id")}, ["by", "value"], find_tasks),
    "env_task_status": (
        "查看任务节点", "按任务编号查看流程节点、签收日期和截止日期。",
        {"task_id": int_arg("环保工作台的任务编号")}, ["task_id"], task_status),
    "env_certification_status": (
        "查询认证状态", "按料号与供货来源查询 ERP 同口径的认证状态、有效期和关联任务。",
        {"item": text_arg("料号"), "supplier": text_arg("供应商代码"), "mpn": text_arg("制造商型号"),
         "brand": text_arg("品牌")}, ["item", "supplier"], certificate),
    "env_material_status": (
        "查看材料版本", "按均质材料编码查询当前版本、审核状态和本版本已上传的 MSDS、RoHS 报告份数。",
        {"material": text_arg("均质材料编码")}, ["material"], material_status),
}


def catalogue(user):
    if not user or user.get("role") not in EMPLOYEE_ROLES:
        return []
    return [{"name": name, "title": title, "description": desc,
             "inputSchema": {"type": "object", "properties": properties, "required": required,
                             "additionalProperties": False},
             "annotations": {"title": title, "readOnlyHint": True, "openWorldHint": False,
                             "destructiveHint": False, "idempotentHint": True}}
            for name, (title, desc, properties, required, _) in TOOLS.items()]


def validate(schema, args):
    if not isinstance(args, dict) or set(args) - schema["properties"].keys():
        raise Problem("工具参数必须是对象且只能包含已列出的字段")
    args = args.copy()
    for key in schema["required"]:
        if key not in args:
            raise Problem(f"请填写参数 {key}")
    for key, value in args.items():
        spec = schema["properties"][key]
        if spec["type"] == "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                raise Problem(f"请核对整数参数 {key} 的范围")
        elif not isinstance(value, str) or not value.isprintable() or not value.strip():
            raise Problem(f"请填写有效的 {key}")
        elif ("enum" in spec and value not in spec["enum"]) or len(value) > spec.get("maxLength", 1000):
            raise Problem(f"请核对参数 {key}")
        else:
            args[key] = value.strip()
    return args


def audit_target(tool, fields):
    """Keep only bounded business identifiers, even when displaying an older log."""
    keys = {"env_workflow_tasks": ("item","order_no"), "env_task_status": ("task_id",),
            "env_certification_status": ("item","supplier","mpn","brand"), "env_material_status": ("material",)}
    if not isinstance(fields, dict) or not isinstance(tool, str):
        return {}
    target = {}
    for key in keys.get(tool, ()):
        value = fields.get(key)
        if key == "task_id":
            if type(value) is int and 0 < value <= 2**53-1:
                target[key] = value
        elif (isinstance(value, str) and re.fullmatch(r"[\w./()（） +#-]{1,120}", value)
              and not re.search(r"gas_mcp_|bearer\s|\beyJ[\w-]+\.", value, re.I)):
            target[key] = value
    return target


def dispatch(db, user, payload, *, activity=None):
    """Handle one decoded Streamable HTTP message; caller authenticates and checks its HTTP envelope."""
    ident = payload.get("id") if isinstance(payload, dict) else None
    valid_id = type(ident) is int and abs(ident) <= 2**53-1 or isinstance(ident, str) and len(ident) <= 256
    response = {"jsonrpc": "2.0", "id": ident if valid_id else None}

    def error(code, message, status=200):
        return {**response, "error": {"code": code, "message": message}}, status

    if not user or user.get("role") not in EMPLOYEE_ROLES:
        return error(-32001, "需要员工工具访问权限", 403)
    if (not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or
            not isinstance(payload.get("method"), str) or "id" in payload and not valid_id):
        return error(-32600, "无效的 JSON-RPC 请求", 400)
    method = payload["method"]
    params = payload.get("params", {})
    if "id" not in payload:
        if not method.startswith("notifications/") or not isinstance(params, dict):
            return error(-32600, "此方法需要请求编号", 400)
        return None, 202
    if not isinstance(params, dict):
        return error(-32602, "params 须为对象")
    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str) or not version:
            return error(-32602, "请提供 MCP 协议版本")
        result = {"protocolVersion": version if version in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0],
                  "serverInfo": {"name": "gas-workflows", "version": "1.0"},
                  "capabilities": {"tools": {}}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        if params.get("cursor") is not None:
            return error(-32602, "工具目录已一次返回，无续页游标")
        result = {"tools": catalogue(user)}
    elif method == "tools/call":
        name = params.get("name")
        spec = next((s for s in catalogue(user) if s["name"] == name), None)
        if spec is None:
            return error(-32602, "未知工具")
        try:
            args = validate(spec["inputSchema"], params.get("arguments", {}))
            if activity is not None:
                fields = {args["by"]:args["value"]} if name == "env_workflow_tasks" else args
                if target := audit_target(name, fields):
                    activity["target"] = target
            data = TOOLS[name][-1](db, args)
        except Problem as exc:
            result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        else:
            result = {"isError": False, "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
    else:
        return error(-32601, "不支持此 MCP 方法")
    return {**response, "result": result}, 200
