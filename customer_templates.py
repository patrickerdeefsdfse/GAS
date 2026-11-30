"""Reusable template designs, field-coverage checks and an explicit trial before publication."""
import io
import json
import re
from pathlib import Path

from flask import g, jsonify, request, send_file

from core import one, require, rows, string
from delivery import spreadsheet
from workflow import MAPPING
from customer_layouts import VERSION, blank_layout_workbook, boss_declaration, layout_presets, layouts, layout_workbook, trial_material
from template_original import HUAWEI_BLANK, WORKBOOK_MIME

PRESETS = {
    "综合环保资料": {"title":"RoHS + REACH + 无卤", "surveys":["REACH","HF"],
                "mapping":{"料号":"item","均质材料":"name","RoHS 报告":"report","实测值":"test_values","符合性调查":"surveys","环保结论":"verdict"}},
    "PFAS问卷": {"title":"PFAS 问卷","surveys":["PFAS"],
                "mapping":{"料号":"item","均质材料":"name","是否已登记 PFAS 调查":"pfas_survey",
                           "申报成分的 CAS 号":"cas","申报成分及含量":"composition","依据 MSDS 编号":"msds","适用标准的判定结果":"verdict"}},
    "客户专用": {"title":"客户专用","surveys":[],
                "mapping":{"客户":"customer","物料编码":"item","环保结论":"verdict"}},
}
EXAMPLES = {"item":"示例料号","description":"示例物料","project":"示例项目","bom":"示例 BOM","customer":"示例客户",
            "version":"试生成","verdict":"示例结论","material":"示例编码","name":"示例材料","supplier":"示例供应商",
            "material_revision":1,"unit":"g","weight":1,"quantity":1,"grams":1,"report":"示例报告号","msds":"示例 MSDS",
            "model":"示例型号","maker":"示例制造商","cas":"示例 CAS","composition":"示例成分及含量","test_values":"示例检测值",
            "pfas_survey":"示例：已登记 PFAS 调查"}


def checked(db, data):
    name=string(data,"preset")
    preset = PRESETS.get(name) or layout_presets().get(name)
    require(preset,"请选择模板类型")
    customer,version = string(data,"customer"),string(data,"version")
    require(not preset.get("customer") or customer==preset["customer"],"请使用本客户对应的样表")
    mapping,surveys = data.get("mapping"),data.get("surveys",[])
    require(isinstance(mapping,dict) and 0<len(mapping)<=120 and all(
        isinstance(k,str) and 0<len(k.strip())<=140 and k==k.strip() and isinstance(v,str) and v in MAPPING for k,v in mapping.items()),
        "模板列名或字段映射无效")
    fields = set(mapping.values())
    missing = [k for k,v in preset["mapping"].items() if v not in fields]
    require(not missing,"必填字段未覆盖："+"、".join(missing))
    require(isinstance(surveys,list) and len(surveys)<=100 and all(isinstance(s,str) and one(db,"select 1 from survey_type where name=?",s)
            for s in surveys) and set(preset["surveys"])<=set(surveys),"缺少模板要求的符合性调查或调查项未登记")
    return customer,version,data["preset"],json.dumps(mapping,ensure_ascii=False),json.dumps(sorted(set(surveys)),ensure_ascii=False)


def check_trial(db, actor, data):
    values = checked(db,data)
    trial = one(db,"select preset,mapping,surveys from template_trial where actor=? and customer=? and version=?",actor,*values[:2])
    require(trial and tuple(trial[k] for k in ("preset","mapping","surveys"))==values[2:],"请先按当前字段及顺序试生成，核对后再发布")
    require(not one(db,"select 1 from template where customer=? and version=?",*values[:2]),"该客户的此版本已发布，请填写新版本")


def blank_source(template):
    if template["blank_filename"]:
        return "uploaded-original"
    if template["layout"]=="华为" and template["customer"]=="华为" and template["version"]==VERSION:
        return "original-layout"
    return "reviewed-layout" if template["layout"] else "published-columns"


def published_templates(db):
    items=rows(db,"""select t.*,l.layout,o.filename as blank_filename from template t
        left join customer_template_layout l on l.customer=t.customer and l.version=t.version
        left join customer_template_original o on o.customer=t.customer and o.version=t.version
        order by t.active desc,t.customer,t.version""")
    for item in items:
        item["blank_source"]=blank_source(item)
    return items


def register_templates(app,employee):
    @app.get("/api/templates/presets")
    def template_presets():
        if not employee():
            return jsonify(error="需要员工身份"),403
        return jsonify(presets=PRESETS,layouts=layout_presets())

    @app.get("/api/templates/blank")
    def blank_customer_template():
        if not employee():
            return jsonify(error="仅员工可下载客户模板"),403
        customer=string(request.args,"customer")
        version=string(request.args,"version")
        template=one(g.db,"""select t.customer,t.version,t.mapping,l.layout,o.filename as blank_filename
            from template t left join customer_template_layout l on l.customer=t.customer and l.version=t.version
            left join customer_template_original o on o.customer=t.customer and o.version=t.version
            where t.customer=? and t.version=?""",customer,version)
        if not template:
            return jsonify(error="找不到此客户的模板版本"),404
        source=blank_source(template)
        layout=template["layout"]
        ext=(Path(template["blank_filename"]).suffix.lower()[1:] if source=="uploaded-original"
             else "xls" if source=="original-layout" else "xlsx")
        format=request.args.get("format",ext)
        if source!="uploaded-original" and layout and (layout!=customer or not layouts().get(layout)):
            return jsonify(error="客户样表配置与此版本不一致，请联系模板维护人"),409
        name=re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]',"_",f"{customer} {version}")[:100].strip(" .")
        if format=="docx" and layout=="老板":
            path=Path(__file__).parent/"references"/"customer-boss-blank.docx"
            if not path.is_file():
                return jsonify(error="本版本的空白声明文件尚未就绪"),404
            result,source=path,"reviewed-form"
            filename=f"{name} 空白声明（按客户格式重建）.docx"
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        elif format!=ext:
            return jsonify(error=f"此版本提供 .{ext} 格式的空白模板。"),400
        elif source=="uploaded-original":
            record=one(g.db,"select content from customer_template_original where customer=? and version=?",customer,version)
            result=io.BytesIO(bytes(record["content"]))
            filename=template["blank_filename"]
            mime=WORKBOOK_MIME[ext]
        elif source=="original-layout":
            if not HUAWEI_BLANK.is_file():
                return jsonify(error="此版本的华为空白模板尚未就绪。"),404
            result=HUAWEI_BLANK
            filename="华为 MCD V3.9 空白模板.xls"
            mime=WORKBOOK_MIME[ext]
        else:
            if layout:
                result=io.BytesIO(blank_layout_workbook(layout))
                kind="空白填报表（按客户表头重建）"
            else:
                mapping=json.loads(template["mapping"])
                require(isinstance(mapping,dict) and mapping and all(isinstance(k,str) and k.strip() for k in mapping),
                        "此版本没有可下载的模板列")
                result=io.BytesIO(spreadsheet(list(mapping),[]))
                kind="空白列头表"
            filename=f"{name} {kind}.xlsx"
            mime=WORKBOOK_MIME[ext]
        response=send_file(result,mimetype=mime,as_attachment=True,download_name=filename)
        response.headers["X-Template-Source"]=source
        response.cache_control.no_store=True
        return response

    @app.post("/api/templates/trial")
    def template_trial():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="需要模板维护权限"),403
        data=request.get_json()
        values=checked(g.db,data)
        g.db.execute("""insert into template_trial(actor,customer,version,preset,mapping,surveys) values(?,?,?,?,?,?)
            on conflict(actor,customer,version) do update set preset=excluded.preset,mapping=excluded.mapping,surveys=excluded.surveys""",
            (g.user["name"],*values))
        return jsonify(coverage=100,columns=list(data["mapping"]),sample=example_row(data["mapping"],data.get("surveys",[])))

    @app.get("/api/templates/trial-file")
    def template_trial_file():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="需要模板维护权限"),403
        trial=one(g.db,"select preset,mapping,surveys from template_trial where actor=? and customer=? and version=?",
                  g.user["name"],request.args.get("customer"),request.args.get("version"))
        require(trial,"请先试生成模板")
        if request.args.get("format")=="docx":
            require(trial["preset"]=="老板","此模板没有 Word 声明")
            return send_file(io.BytesIO(boss_declaration([trial_material()],trial=True)),as_attachment=True,
                             download_name="有害物质声明（未签示例）.docx")
        if trial["preset"] in layout_presets():
            return send_file(io.BytesIO(layout_workbook(trial["preset"],[trial_material()],trial=True)),as_attachment=True,
                             download_name=trial["preset"]+"客户样表（示例数据）.xlsx")
        mapping=json.loads(trial["mapping"])
        return send_file(io.BytesIO(spreadsheet(list(mapping),[example_row(mapping,json.loads(trial["surveys"]))])),
                         as_attachment=True,download_name="客户模板试生成（示例数据）.xlsx")


def example_row(mapping,surveys):
    result={**EXAMPLES,"surveys":"、".join(surveys)}
    return [result[field] for field in mapping.values()]
