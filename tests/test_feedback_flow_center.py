from contextlib import closing
import json
from datetime import date,timedelta

import a18_policy
from core import connect
from reports import ROHS_KEYS
from test_workflows import WorkbenchCase, CAS, ITEM, MATERIAL, ORDER, RELATION, SUPPLIER, sign_in_fixture, HEADERS


class FlowCenterTest(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")

    def test_homogeneous_review_lists_current_revision_submission_time(self):
        self.setup_material()
        self.act("composition", {"material":MATERIAL,"cas":CAS,"ppm":1_000_000}, "vendor")
        self.upload("MSDS", "MSDS-1")
        self.upload("TEST", "TEST-1", {"Pb":1})
        self.act("submit", {"material":MATERIAL}, "vendor")
        with closing(connect(self.database)) as db, db:
            db.execute("update audit set created=? where action='submit'", ("2026-11-19 06:15:00",))
            db.execute("insert into audit(action,actor,detail) values('submit','vendor',?)",
                       (json.dumps({"material":MATERIAL,"revision":2}),))
        overview = self.get("/api/overview").get_json()
        self.assertEqual(overview["materials"][0]["submitted_at"], "2026-11-19T06:15:00+00:00")
        self.act("reject", {"material":MATERIAL,"reason":"请补充"}, "review")
        self.assertNotIn("submitted_at", self.get("/api/overview").get_json()["materials"][0])

    def test_supplier_can_edit_totals_while_material_pending_without_changing_its_revision(self):
        tid = self.setup_material()
        self.act("composition", {"material":MATERIAL,"cas":CAS,"ppm":1_000_000}, "vendor")
        self.upload("MSDS", "MSDS-1")
        self.upload("TEST", "TEST-1", {"Pb":1})
        self.act("submit", {"material":MATERIAL}, "vendor")
        for position,multiple,unit in (("电容器",2,"g"),("外壳",1,"mg")):
            self.act("link",{**self.link([{"name":position,"qty":multiple}],unit=unit,quantity=3,weight=2),"task":tid},"vendor")
        def detail():
            return self.get(f"/api/tasks/{tid}",user="vendor").get_json()
        before = detail()
        a,b = before["links"]
        self.assertEqual(a["state"],"REVIEW")
        changes = [{"link_id":r["id"],"weight_version":r["weight_version"],"total":n}
                   for r,n in ((a,"0.2759"),(b,34.5))]
        body = {"task_id":tid,"changes":changes}
        for user in ("review","other"):
            self.act("task_material_weights",body,user,400)
        for bad in (None,0,-1,"nan","Infinity",True,1e13,{},[1]):
            self.act("task_material_weights",{**body,"changes":[changes[0],{**changes[1],"total":bad}]},"vendor",400)
        for wrong in ({"link_id":a["id"]},{"link_id":99999},{"weight_version":"old"},{"unit":"kg"}):
            self.act("task_material_weights",{**body,"changes":[changes[0],{**changes[1],**wrong}]},"vendor",400)
        self.assertEqual(before["links"],detail()["links"])
        saved = self.act("task_material_weights",body,"vendor")
        after = detail()
        self.assertEqual(saved["updated"],2)
        self.assertEqual(saved["links"],after["links"])
        self.assertAlmostEqual(after["item_weight_g"],0.3104)
        x,y = after["links"]
        self.assertAlmostEqual(x["weight"],0.2759/6)
        self.assertEqual(y["weight"],11.5)
        for key in ("id","path","quantity","unit","material","revision","valid_revision","state"):
            self.assertEqual(a[key],x[key])
        self.act("task_material_weights",body,"vendor",400)
        history = self.get("/api/material",{"material":MATERIAL},"vendor").get_json()["link_history"]
        self.assertEqual(len([h for h in history if h["action"]=="修改使用重量"]),2)
        with closing(connect(self.database)) as db,db:
            db.execute("update task set state='REVIEW' where id=?",(tid,))
        self.assertNotIn("weight_version",detail()["links"][0])
        self.act("task_material_weights",{"task_id":tid,"changes":[{**changes[0],"weight_version":x["weight_version"]}]},"vendor",400)

    def test_weight_change_preserves_closed_snapshot_and_requires_link_review(self):
        initial = self.setup_material()
        self.publish()
        self.standard()
        self.act("link",{**self.link(weight=3,unit="g")},"vendor")
        self.upload_test_weight(initial)
        self.act("task_submit",{"task_id":initial},"vendor")
        self.confirm_task_materials(initial)
        self.act("close",{"task":initial},"review")
        with closing(connect(self.database)) as db,db:
            tid = db.execute("insert into task(item,supplier,kind,received) values(?,?,'首次认证',?)",
                             (ITEM,SUPPLIER,date.today().isoformat())).lastrowid
        entry = self.get(f"/api/tasks/{tid}",user="vendor").get_json()["links"][0]
        body = {"task_id":tid,"changes":[{"link_id":entry["id"],"weight_version":entry["weight_version"],"total":2.31}]}
        with closing(connect(self.database)) as db,db:
            review = db.execute("insert into task(item,supplier,kind,state) values(?,?,'首次认证','REVIEW')",
                                (ITEM,SUPPLIER)).lastrowid
        self.act("task_material_weights",body,"vendor",400)
        with closing(connect(self.database)) as db,db:
            db.execute("update task set state='CANCELLED' where id=?",(review,))
        updated = self.act("task_material_weights",body,"vendor")
        self.assertEqual(updated["links"][0]["valid_revision"],0)
        self.assertEqual(updated["item_weight_g"],2.31)
        self.assertEqual(self.get(f"/api/tasks/{initial}",user="vendor").get_json()["item_weight_g"],3)

    def test_detaching_shared_material_is_scoped_and_keeps_certification_snapshot(self):
        initial = self.setup_material()
        self.publish()
        self.standard()
        link = {**self.link([{"name":"外壳","qty":2}], weight=3, unit="g"), "task":initial}
        ident = self.act("link", link, "vendor")["link_id"]
        self.upload_test_weight(initial)
        self.act("task_submit", {"task_id":initial}, "vendor")
        self.confirm_task_materials(initial)
        self.act("close", {"task":initial}, "review")
        with closing(connect(self.database)) as db, db:
            pending = db.execute("insert into task(item,supplier,kind,received) values(?,?,'首次认证',?)",
                                 (ITEM, SUPPLIER, date.today().isoformat())).lastrowid
            reviewing = db.execute("insert into task(item,supplier,kind,state) values(?,?,'首次认证','REVIEW')",
                                   (ITEM, SUPPLIER)).lastrowid
        detach = {"task_id":pending,"link_id":ident}
        self.assertFalse(self.get(f"/api/tasks/{pending}",user="vendor").get_json()["can_unlink"])
        self.act("task_material_detach", detach, "vendor", 400)
        self.act("task_material_detach", detach, "other", 400)
        self.act("task_material_detach", detach, "review", 400)
        with closing(connect(self.database)) as db, db:
            db.execute("update task set state='CANCELLED' where id=?", (reviewing,))
        self.assertTrue(self.get(f"/api/tasks/{pending}",user="vendor").get_json()["can_unlink"])
        self.assertTrue(self.act("task_material_detach", detach, "vendor")["removed"])
        self.assertFalse(self.act("task_material_detach", detach, "vendor")["removed"])
        live = self.get(f"/api/tasks/{pending}",user="vendor").get_json()
        self.assertFalse(live["links"])
        self.assertIsNone(live["item_weight_g"])
        stored = self.get(f"/api/tasks/{initial}",user="vendor").get_json()
        self.assertEqual(stored["links"][0]["grams"], 6)
        self.assertEqual(stored["item_weight_g"], 6)
        self.assertEqual((stored["flow_records"][-1]["node"],stored["flow_records"][-1]["result"]),("环保审核","通过"))
        self.assertNotEqual(ident, self.act("link", {**link,"task":pending}, "vendor")["link_id"])
        history = self.get("/api/material", {"material":MATERIAL}, "vendor").get_json()["link_history"]
        detached = next(row for row in history if row["action"] == "删除材料关联")
        self.assertEqual(detached["before"]["id"], ident)
        self.assertIsNone(detached["after"])

    def test_parallel_open_variant_cannot_change_associations_in_review(self):
        first=self.setup_material()
        with closing(connect(self.database)) as db,db:
            db.execute("update material set state='PUBLISHED' where id=?",(MATERIAL,))
        alternate={**RELATION,"mpn":"SYNTHETIC-PARALLEL-MPN","active":True}
        self.act("relation",alternate,"erp")
        second=self.act("order",{**ORDER,**alternate,"event_id":"SYNTHETIC-PARALLEL-EVENT",
                                 "order_no":"SYNTHETIC-PARALLEL-ORDER"},"erp")["task"]
        self.act("receive",{"task":second},"vendor")
        link={**self.link([{"name":"外壳","qty":2}],weight=3,unit="g"),"task":first}
        existing=self.act("link",link,"vendor")
        self.upload_test_weight(first)
        self.act("task_submit",{"task_id":first},"vendor")
        self.assertEqual(self.act("link",{**link,"task":second},"vendor"),existing)
        self.act("link",{**link,"task":second,"weight":5},"vendor",400)
        new={**self.link([{"name":"支架","qty":2}],weight=2000,unit="mg"),"task":second}
        self.act("link",new,"vendor",400)
        review=self.get(f"/api/tasks/{first}").get_json()
        self.assertEqual((review["task"]["state"],review["item_weight_g"]),("REVIEW",6))
        self.post("/api/admin/task_return",{"task_id":first,"reason":"复核用量"})
        self.act("link",new,"vendor")
        self.assertEqual(self.get(f"/api/tasks/{second}").get_json()["item_weight_g"],10)

    def test_material_amounts_are_decimal_sums_in_live_and_certified_views(self):
        task=self.setup_material()
        self.publish()
        self.standard()
        for n,weight in enumerate((9.29,.42,.21,.89)):
            self.act("link",{**self.link([{"name":str(n),"qty":1}],weight=weight,unit="g"),"task":task},"vendor")
        def check_total(user):
            record=self.get(f"/api/tasks/{task}",user=user).get_json()
            self.assertEqual(record["item_weight_g"],10.81)
            self.assertEqual([r["grams"] for r in record["links"]],[9.29,.42,.21,.89])
        check_total("vendor")
        check_total("review")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        self.confirm_task_materials(task)
        self.act("close",{"task":task},"review")
        check_total("review")
        check_total("vendor")

    def test_weight_conversions_keep_small_amounts_and_missing_values(self):
        from core import _link_usage, _weight_total
        def grams(weight,unit,quantity=1):
            return _link_usage(dict(weight=weight,unit=unit,quantity=quantity,
                                    path=json.dumps([dict(name="螺钉",qty=3)])))[1]
        self.assertEqual(grams(0.1,"g"),0.3)
        self.assertEqual(grams(.001,"mg"),.000003)
        self.assertEqual(_weight_total([grams(.004,"kg"),grams(.21,"g",2),grams(.001,"mg")]),13.260003)
        self.assertIsNone(_weight_total([.3,None]))
        self.assertIsNone(_weight_total([1e308,1e308]))

    def test_completed_use_weight_does_not_mask_an_unsubmitted_linked_material(self):
        task = self.setup_material()
        self.act("link", self.link(weight=3000, unit="mg"), "vendor")
        self.assertEqual(self.get(f"/api/tasks/{task}",user="vendor").get_json()["item_weight_g"],3)
        self.upload_test_weight(task)
        error = self.act("task_submit", {"task_id":task}, "vendor", 400)["error"]
        self.assertIn("均质材料尚未提交审核或已被驳回",error)
        self.assertIn(MATERIAL,error)
        self.assertNotIn("重量",error)
        self.publish()
        self.act("task_submit", {"task_id":task}, "vendor")

    def test_supplier_reopens_pending_review_relinks_and_reviewer_must_reload(self):
        task = self.setup_material()
        self.publish()
        self.standard()
        link = {**self.link([{"name":"支架","qty":1}]), "task":task}
        link_id = self.act("link", link, "vendor")["link_id"]
        self.upload_test_weight(task)
        self.act("task_submit", {"task_id":task,"response":"初次送审"}, "vendor")
        prior = self.get(f"/api/tasks/{task}").get_json()["task"]["submitted_at"]
        self.act("task_edit", {"task_id":task}, "other", 400)
        self.act("task_edit", {"task_id":task}, "review", 400)
        self.act("task_edit", {"task_id":task}, "vendor")
        detail = self.get(f"/api/tasks/{task}",user="vendor").get_json()
        self.assertEqual((detail["task"]["state"],detail["task"]["submitted_at"],detail["can_unlink"]),("OPEN",None,True))
        self.assertEqual(detail["flow_records"][-1]["result"],"撤回")
        self.act("task_material_detach", {"task_id":task,"link_id":link_id}, "vendor")
        self.act("link", {**link,"path":[{"name":"外壳","qty":1}],"weight":5,"unit":"g"}, "vendor")
        self.act("task_submit", {"task_id":task,"response":"更正送审"}, "vendor")
        self.assertIn("重新提交",self.act("close", {"task":task,"expected_submission":prior}, "review", 400)["error"])
        self.post("/api/admin/task_return", {"task_id":task,"reason":"复核","expected_submission":prior}, status=400)
        latest = self.get(f"/api/tasks/{task}").get_json()["task"]["submitted_at"]
        self.confirm_task_materials(task)
        self.assertTrue(self.act("close", {"task":task,"expected_submission":latest}, "review")["reusable"])
        self.assertEqual(self.get(f"/api/tasks/{task}").get_json()["item_weight_g"],5)

    def test_iam_close_requires_task_submission_even_when_all_materials_already_pass(self):
        task = self.setup_material()
        self.act('chemical',{'cas':'7732-18-5','name':'合成测试用水'})
        self.act('composition',{'material':MATERIAL,'cas':'7732-18-5','ppm':1_000_000},'vendor')
        self.upload('MSDS','SUBMISSION-MSDS')
        self.upload('TEST','SUBMISSION-ROHS',dict.fromkeys(ROHS_KEYS,1))
        self.act('submit',{'material':MATERIAL},'vendor')
        self.act('approve',{'material':MATERIAL})
        self.act('link',self.link(),'vendor')
        self.standard()
        self.assertEqual(self.judge()['verdict'],'PASS')
        reviewer = self.app.test_client()
        self.app.config['AUTH_MODE']='iam_supplier'
        sign_in_fixture(reviewer,self.database,'review')
        def close(expected):
            response=reviewer.post('/api/action/close',json={'task':task},headers=HEADERS)
            self.assertEqual(response.status_code,expected,response.get_json())
            return response.get_json()
        self.assertIn('提交', close(400)['error'])
        self.app.config['AUTH_MODE']='local'
        self.upload_test_weight(task)
        self.act('task_submit',{'task_id':task},'vendor')
        self.post('/api/admin/task_return',{'task_id':task,'reason':'请补充说明'})
        self.app.config['AUTH_MODE']='iam_supplier'
        self.assertIn('提交', close(400)['error'])
        self.app.config['AUTH_MODE']='local'
        self.act('task_submit',{'task_id':task,'response':'已补充'},'vendor')
        self.app.config['AUTH_MODE']='iam_supplier'
        self.clients['iam_reviewer']=reviewer
        self.assertIn('A18',close(400)['error'])
        path=f'/api/tasks/{task}/certification-review'
        without_standard=self.get(path,user='iam_reviewer').json
        self.assertTrue(without_standard['can_approve'])
        self.assertTrue(any('A18' in reason for reason in without_standard['blocking_reasons']))
        self.app.config['AUTH_MODE']='local'
        self.act('standard',a18_policy.company_standard())
        self.app.config['AUTH_MODE']='iam_supplier'
        review=self.get(path,user='iam_reviewer').json
        self.assertTrue(review['can_approve'],review)
        approved=self.act('certification_decision',{'task':task,'decision':'approve',
            'expected_round':review['round_token'],'basis':review['decision_token']},'iam_reviewer')
        self.assertEqual((approved['state'],approved['versions'],approved['reusable']),('CLOSED',{'公司':'A18'},True))

    def test_certification_flow_keeps_original_feedback_on_each_submission(self):
        task = self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.upload_test_weight(task)
        self.act("task_submit", {"task_id": task, "response": "首次上传"}, "vendor")
        self.post("/api/admin/task_return", {"task_id": task, "reason": "请补充使用位置"})
        self.act("task_submit", {"task_id": task, "response": "已补充使用位置"}, "vendor")

        def get_records(user):
            return self.get(f"/api/tasks/{task}", user=user).get_json()["flow_records"]

        records = get_records("review")
        self.assertEqual(get_records("vendor"),[{**row,"actor":None} if row["node"]=="环保审核" else row for row in records])
        self.assertEqual([(row["node"], row["result"], row["note"]) for row in records], [
            ("下发任务", "发起", "订单触发"),
            ("供应商填写", "提交", "首次上传"),
            ("环保审核", "驳回", "请补充使用位置"),
            ("供应商填写", "提交", "已补充使用位置"),
        ])
        self.assertEqual(records[0]["actor"], "系统自动下发")
        self.get(f"/api/tasks/{task}", user="other", status=404)

    def test_legacy_certification_return_without_submission_stores_review_note(self):
        task = self.setup_material()
        with closing(connect(self.database)) as db, db:
            db.execute("update task set state='REVIEW' where id=?", (task,))
        reason = "请补充原始报告"
        self.post("/api/admin/task_return", {"task_id": task, "reason": reason})
        for user in ("vendor", "review"):
            overview = self.get("/api/overview", user=user).get_json()
            row = next(record for record in overview["tasks"] if record["id"] == task)
            self.assertEqual((row["state"], row["review_note"], row["submitted_at"]), ("OPEN", reason, None))
            detail = self.get(f"/api/tasks/{task}", user=user).get_json()
            self.assertEqual(detail["task"]["review_note"], reason)
            last = detail["flow_records"][-1]
            self.assertEqual((last["result"], last["note"]), ("驳回", reason))
        self.get(f"/api/tasks/{task}", user="other", status=404)

    def test_legacy_survey_feedback_is_shown_only_on_last_submission(self):
        self.act("supplier_sync", {"code": SUPPLIER, "name": "合成供应商"}, "erp")
        self.post("/api/admin/survey", {"title": "合成反馈调查", "prompt": "请填写说明",
                                       "due": date.today().isoformat(), "suppliers": [SUPPLIER]})
        task = self.get("/api/overview", user="vendor").get_json()["tasks"][0]["id"]
        self.act("receive", {"task": task}, "vendor")
        self.act("survey_reply", {"task_id": task, "response": "旧的反馈"}, "vendor")
        self.post("/api/admin/survey_review", {"task_id": task, "approve": False, "reason": "请重填"})
        self.act("survey_reply", {"task_id": task, "response": "现在的反馈"}, "vendor")
        self.post("/api/admin/survey_review", {"task_id": task, "approve": True, "reason": "已确认"})
        with closing(connect(self.database)) as db, db:
            db.execute("update audit set detail=? where action='提交调查反馈'", (json.dumps({"task_id": task}),))
        records = self.get(f"/api/tasks/{task}").get_json()["flow_records"]
        self.assertEqual([(row["result"], row["note"]) for row in records], [
            ("发起", "合成反馈调查"), ("提交", ""), ("驳回", "请重填"), ("提交", "现在的反馈"), ("通过", "已确认"),
        ])

    def test_survey_submission_time_follows_each_round_and_withdrawal(self):
        self.act("supplier_sync", {"code":SUPPLIER,"name":"合成供方"}, "erp")
        self.post("/api/admin/survey", {"title":"时间核对","prompt":"填写反馈","due":date.today().isoformat(),
                                       "suppliers":[SUPPLIER]})
        task=self.get("/api/overview",user="vendor").get_json()["tasks"][0]["id"]
        self.act("receive", {"task":task}, "vendor")

        def assert_current(state, current, history):
            for who in ("vendor","review"):
                listing=next(row for row in self.get("/api/overview",user=who).get_json()["tasks"] if row["id"]==task)
                detail=self.get(f"/api/tasks/{task}",user=who).get_json()
                for row in (listing,detail["task"]):
                    self.assertEqual((row["state"],row["submitted_at"]),(state,current))
                self.assertEqual([r["occurred_at"] for r in detail["flow_records"] if r["result"]=="提交"],history)
            self.get(f"/api/tasks/{task}",user="other",status=404)

        def submit(label, stamp):
            saved=self.act("survey_reply",{"task_id":task,"response":label,"correction_note":label},"vendor")
            with closing(connect(self.database)) as db,db:
                db.execute("update survey_reply_submission set submitted_at=? where task_id=? and round_number=?",
                           (stamp,task,saved["round"]))
            return self.get(f"/api/tasks/{task}",user="vendor").get_json()["task"]["round_token"]

        stamps=["2026-11-20T15:59:00+00:00","2026-11-20T16:01:00+00:00","2026-11-22T16:10:00+00:00"]
        assert_current("OPEN",None,[])
        first=submit("首次",stamps[0])
        assert_current("REVIEW",stamps[0],stamps[:1])
        self.post("/api/reviews/withdraw",{"task_id":task,"expected_round":first},"vendor")
        assert_current("OPEN",None,stamps[:1])
        second=submit("撤回后提交",stamps[1])
        self.post("/api/reviews/withdraw",{"task_id":task,"expected_round":first},"vendor",400)
        self.post("/api/admin/survey_review",{"task_id":task,"approve":False,"reason":"请补充","expected_round":second})
        assert_current("OPEN",stamps[1],stamps[:2])
        third=submit("驳回后重提",stamps[2])
        self.post("/api/reviews/start",{"task_id":task,"expected_round":third})
        self.post("/api/reviews/withdraw",{"task_id":task,"expected_round":third},"vendor",400)
        assert_current("REVIEW",stamps[2],stamps)
        self.post("/api/admin/survey_review",{"task_id":task,"approve":True,"expected_round":third})
        assert_current("CLOSED",stamps[2],stamps)

    def test_undated_historical_attachment_does_not_replace_dated_report(self):
        self.setup_material()
        self.publish()
        self.act('link',self.link(),'vendor')
        self.standard()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into evidence(material,revision,kind,number,issued) values(?,1,'TEST','undated-legacy',null)",(MATERIAL,))
        detail=self.get('/api/material',{'material':MATERIAL},'vendor').get_json()
        reports=[r['number'] for r in detail['reports'] if r['kind']=='TEST']
        self.assertEqual(reports,['TEST-1','undated-legacy'])
        self.assertEqual(self.judge()['verdict'],'PASS')

    def test_library_shows_published_report_dates_until_approval_even_after_replacement(self):
        self.setup_material()
        self.act("composition", {"material":MATERIAL,"cas":CAS,"ppm":1_000_000}, "vendor")
        old_rohs = str(date.today()+timedelta(days=30))
        new_rohs = str(date.today()+timedelta(days=160))
        self.upload("MSDS", "MSDS-1", life=90)
        self.upload("TEST", "TEST-1", {"Pb":1}, life=30)

        def confirm(status, expiry, revision, returned=False):
            for user in ("vendor","review"):
                row=self.get("/api/overview",user=user).get_json()["materials"][0]
                self.assertEqual((row["library_status"],row["rohs_expires"],row["rohs_expiry_revision"],bool(row.get("returned"))),
                                 (status,expiry,revision,returned))

        confirm("DRAFT",old_rohs,1)
        self.act("submit",{"material":MATERIAL},"vendor")
        confirm("UNDER_REVIEW",old_rohs,1)
        self.act("approve",{"material":MATERIAL})
        confirm("VALID",old_rohs,1)
        self.act("revise",{"material":MATERIAL,"revision":1,"report_kind":"TEST"},"vendor")
        self.upload("TEST", "TEST-2", {"Pb":2}, life=160)
        confirm("PENDING_UPDATE",old_rohs,1)
        self.act("submit",{"material":MATERIAL},"vendor")
        confirm("UNDER_REVIEW",old_rohs,1)
        self.act("reject",{"material":MATERIAL,"reason":"请复核测试项目"})
        confirm("PENDING_UPDATE",old_rohs,1,True)
        self.act("submit",{"material":MATERIAL},"vendor")
        confirm("UNDER_REVIEW",old_rohs,1)
        self.act("approve",{"material":MATERIAL})
        confirm("VALID",new_rohs,2)

    def test_material_archive_keeps_original_revision_through_renewal(self):
        self.setup_material()
        self.publish()
        previous=self.get("/api/material",{"material":MATERIAL},"vendor").get_json()
        approved=next(r for r in previous["review_events"] if r["action"]=="审核通过")
        self.assertEqual(approved["revision"],1)
        self.act("revise",{"material":MATERIAL,"revision":1},"vendor")
        new={"material":MATERIAL,"name":"第二版名称","class":"metal","model":"第二版型号","maker":"第二版厂商",
             "supplier":SUPPLIER,"raw_material_change":True}
        self.act("material",new,"vendor")
        self.upload("TEST","R2-DIFFERENT",{"Pb":8})
        result=self.get("/api/material",{"material":MATERIAL},"vendor").get_json()
        self.assertEqual(result["material"]["name"],new["name"])
        snapshot=next(row for row in result["revisions"] if row["revision"]==1)
        self.assertEqual(snapshot["snapshot"]["material"]["name"],previous["material"]["name"])
        self.assertEqual(next(row for row in result["review_events"] if row["action"]=="发起更新")["revision"],1)
        original=next(row for row in previous["reports"] if row["kind"]=="TEST")
        self.assertEqual(next(row for row in result["reports"] if row["revision"]==1 and row["kind"]=="TEST"),original)
        source=f"/api/evidence/{original['id']}"
        self.assertTrue(self.get(source,user="vendor").data.startswith(b"%PDF"))
        self.get(source,user="other",status=400)

    def test_supplier_can_associate_pending_material_and_query_its_review(self):
        task=self.setup_material()
        with closing(connect(self.database)) as db,db:
            db.execute("update material set state='REVIEW' where id=?",(MATERIAL,))
            db.execute("insert into supplier_master(code,name,address,source,synced_at) values(?,?,?,'ERP',?)",
                       (SUPPLIER,SUPPLIER,"",date.today().isoformat()))
        link={**self.link([{"name":"外壳","qty":2}],weight=3,unit="g"),"task":task}
        self.act("link",{**link,"path":[]},"vendor",400)
        first=self.act("link",link,"vendor")
        self.assertEqual(first,self.act("link",link,"vendor"))
        self.act("link",{**link,"weight":7},"vendor",400)
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        detail=self.get(f"/api/tasks/{task}",user="vendor").get_json()
        self.assertEqual(detail["links"][0]["grams"],6)
        self.assertEqual(detail["item_weight_g"],6)
        self.assertEqual([node["action"] for node in detail["nodes"]],["下发任务","供应商签收","提交认证审核"])
        self.assertTrue(detail["controls"]["purchase"]["allowed"])
        self.get(f"/api/tasks/{task}",user="other",status=404)
        overview=self.get("/api/overview",user="vendor").get_json()
        self.assertEqual(overview["materials"][0]["linked_items"][0]["code"],ITEM)
        self.assertEqual(overview["tasks"][0]["item_name"],overview["materials"][0]["linked_items"][0]["description"])
        self.assertFalse(self.get("/api/overview",user="other").get_json()["materials"])

    def test_closed_flow_preserves_report_ids_and_material_return_history(self):
        task=self.setup_material()
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into evidence(material,kind,number,filename,revision,issued,expires)
                       values(?,'TEST','A','original.pdf',1,?,?)""",(MATERIAL,str(date.today()),str(date.today()+timedelta(days=3))))
            report=dict(db.execute("select id,kind,number,filename from evidence where material=?",(MATERIAL,)).fetchone())
            basis={"basis":{"links":[{"material":MATERIAL,"revision":1,"reports":{"TEST":report}}]}}
            db.execute("""insert into task_certification(task_id,item,supplier,mpn,brand,approved_at,fingerprint,snapshot)
                          values(?,?,?,'M','B',?,'fixture',?)""",(task,ITEM,SUPPLIER,str(date.today()),json.dumps(basis)))
            db.execute("update task set state='CLOSED' where id=?",(task,))
            old={"material":{"id":MATERIAL,"name":"旧材料名","model":"R1"},"links":[{"item":ITEM}]}
            db.execute("""insert into material_revision(material,revision,snapshot,actor,action)
                          values(?,1,?,'qa','审核发布')""",(MATERIAL,json.dumps(old)))
            db.execute("update material set revision=2,state='DRAFT' where id=?",(MATERIAL,))
            db.execute("insert into audit(action,actor,detail) values('reject','reviewer',?)",(json.dumps({"material":MATERIAL,"reason":"复核成分"}),))
        result=self.get(f"/api/tasks/{task}",user="vendor").get_json()
        self.assertEqual(result["report_caption"],"认证结案时的报告")
        self.assertEqual([row["filename"] for row in result["reports"]],["original.pdf"])
        current=self.get("/api/overview",user="vendor").get_json()["materials"][0]
        self.assertTrue(current["returned"])
        self.assertEqual(current["published_flows"],[{"revision":1,"name":"旧材料名","model":"R1","items":[ITEM]}])
        for user in ("vendor", "review"):
            archive=self.get("/api/material",{"material":MATERIAL},user).get_json()
            self.assertTrue(archive["material"]["returned"])
            self.assertEqual(archive["review_events"][-1]["note"],"复核成分")
