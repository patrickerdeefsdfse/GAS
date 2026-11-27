"""Role-specific learning plans and recorded first-order onboarding."""
import secrets

from flask import g, jsonify, request

from core import audit, one, require, rows
from history import utc_now


COURSES = {
    "supplier": {
        "id":"supplier-v1","title":"供应商填报员 · 完成首份环保认证","plan":"首次提交物料环保认证前完成三节微课并通过测验。",
        "lessons":[
            ["维护联系方式","从「厂商资料 → 账户信息」创建环保负责人、业务负责人、环保部门负责人，再确认当前联系方式。邮箱或负责人发生变化时更新，并每三个月重新确认。"],
            ["签收与填报","在「待办任务」选择本厂任务并签收。进入「创建均质材料」，上传本材料的 MSDS、RoHS 等原件，核对报告有效期、样品与每条成分。确认成分合计 100%，保存并提交材料审核。"],
            ["送审与整改","返回物料环保认证任务，关联本厂均质材料，填写使用位置和该位置的均质材料使用总重量后提交。若收到驳回，请对照处理意见修改资料，说明整改后再次提交。"]
        ],
        "quiz":[["首单提交前应先完成什么？",["完成培训并通过测验","删除历史材料","忽略所有待办"],0],
                ["AI 生成了成分草稿后应如何处理？",["直接作为最终报告","对照原件核对并修订","删除报告原件"],1],
                ["主管驳回任务后应如何处理？",["新建重复任务","修改厂商代码","对照意见整改后重新提交"],2]]
    },
    "staff": {
        "id":"staff-v1","title":"环保专员 · 核对依据与审核留痕","plan":"参与首次审核前完成学习，可随时查阅教材和历次测验记录。",
        "lessons":[
            ["供应商与任务","在「供应商管理」核对有效档案、账号、联系方式与培训进度。补发认证时按 ERP 有效供货关系选择准确的料号、品牌与厂家型号。"],
            ["核对证据","打开待审核流程，确认供应商、关联材料、证据版本、样品、读数、单位和报告有效期。比较公司及客户生效标准，核对豁免依据。"],
            ["处理与交付","发现问题时明确驳回对象、原因与待补项。复核时检查整改差异。记录有效的判定依据后按发布的客户模板交付，保留办理记录。"]
        ],
        "quiz":[["物料认证的候选供应商由什么决定？",["所有登录账号","该物料有效供货关系","最近访问记录"],1],
                ["审核时首先要核对哪组信息？",["浏览器版本","登录次数","证据版本和适用标准"],2],
                ["驳回时怎样便于复核？",["列出对象、原因及待补项","只写数字","仅口头通知"],0]]
    }
}


def first_order_submitted(db,supplier):
    return bool(one(db,"""select 1 from task t where t.supplier=? and t.kind<>'环保调查'
        and (exists(select 1 from task_submission s where s.task_id=t.id and s.submitted_at<>'')
        or exists(select 1 from task_activity a where a.task_id=t.id and a.action='提交认证审核')
        or exists(select 1 from task_certification c where c.task_id=t.id)) limit 1""",supplier))


def first_order_training_required(db,user):
    return not first_order_submitted(db,user["supplier"]) and not one(
        db,"select 1 from learning_attendance where name=? and course=? and passed_at is not null",
        user["name"],COURSES["supplier"]["id"])


def require_first_order_training(db,user):
    require(not first_order_training_required(db,user),"首单提交前，请先到「培训与知识库」完成供应商填报员测验。")


def guide(db,user):
    supplier=user["supplier"]
    return {"seen":bool(one(db,"select 1 from supplier_guide_seen where name=?",user["name"])),
            "contact":bool(one(db,"select 1 from supplier_contact_check where supplier=? and (select count(*) from supplier_role_contact where supplier=?)=3",supplier,supplier)),
            "task":bool(one(db,"select 1 from task where supplier=? and received is not null and received<>'' limit 1",supplier)),
            "material":bool(one(db,"select 1 from material where supplier=? limit 1",supplier))}


def register_learning(app,employee):
    def course():
        require(g.user["role"]=="supplier" or employee(),"当前账号不能访问培训资料")
        return COURSES["supplier" if g.user["role"]=="supplier" else "staff"]

    @app.get("/api/learning")
    def learning_plan():
        from help_center import manual_sections
        c=course()
        record=one(g.db,"select signed_at,passed_at from learning_attendance where name=? and course=?",g.user["name"],c["id"])
        attempts=rows(g.db,"select at_time,score,passed from learning_attempt where name=? and course=? order by at_time desc,id desc limit 20",g.user["name"],c["id"])
        return jsonify(course={"id":c["id"],"title":c["title"],"plan":c["plan"],"lessons":c["lessons"],
                        "quiz":[{"question":q,"options":options} for q,options,_ in c["quiz"]]},
                       record=record,attempts=attempts,
                       knowledge=[{"id":s.anchor,"title":s.title,"text":s.text} for s in
                                  manual_sections("supplier" if g.user["role"]=="supplier" else "employee",
                                                  "en" if request.args.get("lang")=="en" else "zh")])

    @app.post("/api/learning/attend")
    def learning_attend():
        c=course()
        g.db.execute("""insert into learning_attendance(name,course,supplier,signed_at) values(?,?,?,?)
                     on conflict(name,course) do nothing""",(g.user["name"],c["id"],g.user["supplier"],utc_now()))
        return jsonify(saved=True)

    @app.post("/api/learning/quiz")
    def learning_quiz():
        c=course()
        quiz=c["quiz"]
        answers=request.get_json().get("answers")
        require(isinstance(answers,list) and len(answers)==len(quiz) and all(type(a) is int and 0<=a<len(q[1]) for a,q in zip(answers,quiz)),
                "请完成每道题再提交")
        record=one(g.db,"select signed_at from learning_attendance where name=? and course=?",g.user["name"],c["id"])
        require(record,"请先签到并阅读课程")
        now=utc_now()
        correct=sum(a==q[2] for a,q in zip(answers,quiz))
        score=round(100*correct/len(quiz))
        passed=correct==len(quiz)
        g.db.execute("insert into learning_attempt(id,name,course,at_time,score,passed) values(?,?,?,?,?,?)",
                     (secrets.token_hex(12),g.user["name"],c["id"],now,score,int(passed)))
        if passed:
            g.db.execute("update learning_attendance set passed_at=coalesce(passed_at,?) where name=? and course=?",(now,g.user["name"],c["id"]))
        audit(g.db,g.user["name"],"培训测验",{"course":c["id"],"score":score,"passed":passed})
        return jsonify(score=score,passed=passed)

    @app.get("/api/supplier/guide")
    def supplier_guide():
        require(g.user["role"]=="supplier","仅供应商可使用新手指引")
        return jsonify(guide(g.db,g.user))

    @app.post("/api/supplier/guide/seen")
    def supplier_guide_seen():
        require(g.user["role"]=="supplier","仅供应商可使用新手指引")
        g.db.execute("insert into supplier_guide_seen(name,seen_at) values(?,?) on conflict(name) do nothing",(g.user["name"],utc_now()))
        return jsonify(saved=True)

    @app.get("/api/learning/supplier")
    def supplier_file_learning():
        if not employee():
            return jsonify(error="仅员工可查看供应商培训档案"),403
        supplier=request.args.get("supplier","")
        require(supplier and one(g.db,"select 1 from supplier_master where code=?",supplier),"请选择已登记的供应商")
        records=rows(g.db,"""select a.name,a.signed_at,a.passed_at from learning_attendance a
                              where a.supplier=? and a.course=? order by a.name""",supplier,COURSES["supplier"]["id"])
        attempts=rows(g.db,"""select x.name,x.at_time,x.score,x.passed from learning_attempt x
                    join learning_attendance a on a.name=x.name and a.course=x.course
                    where a.supplier=? order by x.at_time desc,x.id desc limit 30""",supplier)
        return jsonify(guide=guide(g.db,{"supplier":supplier,"name":supplier}),records=records,attempts=attempts)
