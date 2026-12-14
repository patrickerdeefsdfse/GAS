"""Verify explicit page-level consent and preserve conservative report semantics."""
import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from datetime import date
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions

from ai_review import AIUnavailable
from core import connect, one
from report_vision import PageRenderError, _merge_drafts, _render, _render_image, extract_automatically, validate_rows, validated_response
from test_supplier_draft import MSDS, text_pdf
from test_workflows import MATERIAL, WorkbenchCase


def protected_report(permissions, *, password="", pages=1):
    writer=PdfWriter()
    writer.append(PdfReader(BytesIO(text_pdf(["Report No.: TEXT-LAYER-ONLY-123"]))))
    for _ in range(pages-1):
        writer.add_blank_page(width=600,height=800)
    writer.encrypt(password,owner_password="fixture-owner",permissions_flag=permissions)
    output=BytesIO()
    writer.write(output)
    return output.getvalue()


class ReportVisionTests(WorkbenchCase):
    endpoint="/api/supplier/report-draft"

    def source(self, original=None):
        return {"kind":"MSDS","data":base64.b64encode(original or text_pdf(MSDS)).decode()}

    def test_supplier_templates_reach_the_model_on_each_laboratory_upload(self):
        from prompt_templates import supplier_report_guidance
        data=self.source(text_pdf([]))
        for kind in ("TEST","HALOGEN","REACH","MSDS"):
            with (self.subTest(kind=kind),
                  patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
                  patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
                  patch("report_vision._request_json",side_effect=lambda *args,**kwargs:args[3]({"rows":[]})) as model):
                source={**data,"kind":kind}
                local=self.post(self.endpoint,source,"vendor").json
                self.assertTrue(local["vision"]["auto_approved"])
                self.post(self.endpoint,{**source,"mode":"vision_auto","confirmed":True,"vision_token":local["vision"]["token"]},"vendor")
                model.assert_called_once()
                prompt=model.call_args.args[1]
                if kind=="MSDS":
                    self.assertNotIn("V1.5",prompt)
                else:
                    self.assertIn(supplier_report_guidance(kind),prompt)
                    self.assertIn("V1.5",prompt)
                    self.assertIn("仅返回以下本页 JSON 结构",prompt)
                self.assertTrue(model.call_args.kwargs["image"].startswith("data:image/"))

    def test_whole_report_job_waits_for_an_interactive_request(self):
        from report_vision import extract_vision
        with patch("report_vision._slot") as slot:
            slot.acquire.return_value=False
            for kind,automatic,timeout in [("TEST",True,30),("TEST",False,1),("MSDS",True,1)]:
                with self.assertRaisesRegex(AIUnavailable,"正忙"):
                    extract_vision(b"fixture",kind,1,automatic=automatic)
                slot.acquire.assert_called_with(timeout=timeout)

    def test_two_model_requests_can_wait_on_provider_after_page_render(self):
        import report_vision
        at_provider = Barrier(2, timeout=4)
        def render(*args, **kwargs):
            self.assertFalse(report_vision._render_slot.acquire(blocking=False))
            return "data:image/png;base64,cG5n"

        def provider(secret, prompt, feature, validate, **kwargs):
            self.assertEqual(kwargs["timeout"],15)
            at_provider.wait()
            return validate({"rows":[]})

        with (patch("report_vision._render_image",side_effect=render),
              patch("report_vision._credential",return_value="fixture"),
              patch("report_vision._request_json",side_effect=provider), ThreadPoolExecutor(2) as workers):
            results=[workers.submit(report_vision.extract_vision,b"synthetic","MSDS",page,automatic=True)
                     for page in (1,2)]
            self.assertEqual([f.result()["records"] for f in results],[[],[]])

    def test_actual_model_count_excludes_render_failures_and_includes_empty_answers(self):
        source=self.source(text_pdf([]))
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("ai_review.build_opener") as network):
            preview=self.post(self.endpoint,source,"vendor").get_json()
            payload={**source,"vision_token":preview["vision"]["token"],"confirmed":True}
            with patch("report_vision._render_image",side_effect=PageRenderError("合成页面无法准备")):
                auto=self.post(self.endpoint,{**payload,"mode":"vision_auto"},"vendor").get_json()
                manual=self.post(self.endpoint,{**payload,"mode":"vision","page":1},"vendor",400).get_json()
                self.assertEqual((auto["model_call_count"],manual["model_call_count"]),(0,0))
                network.assert_not_called()
            body=json.dumps({"model":"synthetic","usage":{"prompt_tokens":15,"completion_tokens":4,"total_tokens":19},
                             "choices":[{"finish_reason":"stop","message":{"content":json.dumps({"rows":[]})}}]}).encode()
            network.return_value.open.return_value=nullcontext(BytesIO(body))
            auto=self.post(self.endpoint,{**payload,"mode":"vision_auto"},"vendor").get_json()
            self.assertEqual((auto["model_call_count"],auto["model_status"]),(1,"NO_RELIABLE_ROWS"))
            network.return_value.open.assert_called_once()
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from ai_local_use where feature='report_vision' and mode='not_sent'")["n"],2)
            self.assertEqual(one(db,"select sum(total_tokens) n from ai_call_usage where feature='report_vision'")["n"],19)

    def test_disabled_route_leaves_pdf_inside_system(self):
        with patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"0"}), patch("report_vision._request_json") as remote:
            local=self.post(self.endpoint,self.source(),"vendor").get_json()
            self.assertTrue(local["records"])
            self.assertFalse(local["vision"]["available"])
            self.assertEqual(local["vision"]["block_reason"],"model_disabled")
            self.assertEqual(self.post(self.endpoint,self.source(),"review").get_json()["records"],local["records"])
            self.post(self.endpoint,{**self.source(),"mode":"vision","confirmed":True,"page":1},"vendor",403)
            remote.assert_not_called()

    def test_consent_is_bound_to_session_and_exact_pdf_and_only_renders_a_page(self):
        original=text_pdf(MSDS)
        source=self.source(original)
        answer={"rows":[{"name":"Lead","cas":"7439-92-1","content":"10% - 20%","mass_basis":True}]}
        def model(_secret,_prompt,_feature,validate,**options):
            image=base64.b64decode(options["image"].split(",",1)[1],validate=True)
            self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
            return validate(answer)

        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json",side_effect=model) as remote):
            preview=self.post(self.endpoint,source,"vendor").get_json()["vision"]
            self.assertEqual(preview["pages"],[1])
            request={**source,"mode":"vision","confirmed":True,"page":1,"vision_token":preview["token"]}
            self.post(self.endpoint,{**request,"confirmed":False},"vendor",400)
            self.post(self.endpoint,{**request,**self.source(text_pdf(MSDS+["Changed source"]))},"vendor",400)
            self.post(self.endpoint,request,"other",400)
            self.post(self.endpoint,request,"review",400)
            self.post(self.endpoint,{**request,"page":2},"vendor",400)
            remote.assert_not_called()
            result=self.post(self.endpoint,request,"vendor").get_json()
            remote.assert_called_once()
            self.assertEqual(result["read_source"],"vision")
            self.assertEqual(result["records"][0]["page"],1)
            self.assertEqual(result["records"][0]["content"],"10% - 20%")
            self.assertTrue(result["records"][0]["mass_basis"])

    def test_renderer_preserves_pdf_extraction_permissions(self):
        writer=PdfWriter()
        writer.append(PdfReader(BytesIO(text_pdf(MSDS))))
        writer.encrypt("",owner_password="synthetic-owner",permissions_flag=UserAccessPermissions.PRINT)
        output=BytesIO()
        writer.write(output)
        with self.assertRaisesRegex(ValueError,"原件权限"):
            _render_image(output.getvalue(),1)

    def test_printable_rohs_uses_authorized_low_resolution_pages_and_logs_usage(self):
        raw=protected_report(UserAccessPermissions.PRINT)
        source={**self.source(raw),"kind":"TEST"}
        answer={"fields":{"number":"MOCK-RESULT-999"},"rows":[{"key":"Pb","sample":"","raw":"0","unit":"ppm"}]}
        body=json.dumps({"model":"synthetic","usage":{"prompt_tokens":12,"completion_tokens":8,"total_tokens":20},
                         "choices":[{"finish_reason":"stop","message":{"content":json.dumps(answer)}}]}).encode()
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("ai_review.build_opener") as network):
            network.return_value.open.return_value=nullcontext(BytesIO(body))
            preview=self.post(self.endpoint,source,"vendor").json
            self.assertEqual((preview["read_status"],preview.get("fields",{}),preview["records"]),("TEXT_RESTRICTED",{},[]))
            self.assertEqual(preview["vision"]["recommended_pages"],[1])
            self.assertTrue(preview["vision"]["auto_approved"])
            network.assert_not_called()
            payload={**source,"confirmed":True,"vision_token":preview["vision"]["token"],"mode":"vision_auto"}
            response=self.post(self.endpoint,payload,"vendor").json
            self.assertEqual((response["model_call_count"],response["model_pages"],response["records"][0]["value"]),(1,[1],0))
            self.assertEqual(response["fields"]["number"]["value"],"MOCK-RESULT-999")
            request=network.return_value.open.call_args.args[0]
            messages=json.loads(request.data)["messages"]
            image=next(part["image_url"]["url"] for m in messages if isinstance(m["content"],list)
                       for part in m["content"] if part["type"]=="image_url")
            png=base64.b64decode(image.split(",",1)[1],validate=True)
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertLessEqual(int.from_bytes(png[16:20],"big"),1251)
            self.assertLessEqual(int.from_bytes(png[20:24],"big"),1667)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select sum(total_tokens) n from ai_call_usage where feature='report_vision'")["n"],20)

    def test_unavailable_rohs_pages_never_offer_or_render_model_input(self):
        from supplier_draft import extract_draft
        for permissions,password,pages,status,reason in (
            (0,"",1,"TEXT_RESTRICTED","原件权限"),
            (UserAccessPermissions.PRINT_TO_REPRESENTATION,"",1,"TEXT_RESTRICTED","原件权限"),
            (UserAccessPermissions.PRINT,"open-with-password",1,"PASSWORD_REQUIRED","密码"),
        ):
            with self.subTest(status=status,permissions=permissions),patch("report_vision.configured",return_value=True):
                raw=protected_report(permissions,password=password,pages=pages)
                source={**self.source(raw),"kind":"TEST"}
                preview=self.post(self.endpoint,source,"vendor").json
                self.assertEqual(preview["read_status"],status)
                self.assertFalse(preview["vision"]["available"])
                self.assertNotIn("token",preview["vision"])
                if status=="TEXT_RESTRICTED":
                    self.assertEqual(preview["vision"]["block_reason"],"page_permission")
                with self.assertRaisesRegex(ValueError,reason):
                    _render(1,raw,kind="TEST")
        raw=protected_report(UserAccessPermissions.EXTRACT)
        self.assertIn("number",extract_draft(raw,"TEST")["fields"])
        with self.assertRaisesRegex(ValueError,"原件权限"):
            _render(1,raw,kind="TEST")
        for kind in ("MSDS","HALOGEN","REACH"):
            self.assertFalse(extract_draft(protected_report(UserAccessPermissions.PRINT),kind)["vision_page_allowed"])

    def test_rohs_can_read_past_sixty_pages_with_or_without_copy_permission(self):
        from report_vision import recommended_pages
        from supplier_draft import extract_draft
        for permission in [UserAccessPermissions.PRINT,UserAccessPermissions.PRINT|UserAccessPermissions.EXTRACT]:
            raw=protected_report(permission,pages=62)
            local=extract_draft(raw,"TEST")
            self.assertEqual(recommended_pages(local,"TEST"),list(range(1,63)))
            self.assertTrue(_render(62,raw,kind="TEST").startswith(b"\x89PNG"))
            with self.assertRaisesRegex(ValueError,"页码"):
                _render(63,raw,kind="TEST")
            self.assertEqual(extract_draft(raw,"MSDS")["read_status"],"PAGE_LIMIT")

    def test_expensive_rohs_text_layer_still_probes_page_permissions(self):
        import subprocess
        from supplier_draft import extract_draft
        from report_vision import recommended_pages
        run=subprocess.run
        def limited(command,**options):
            if "--pages-only" not in command:
                raise subprocess.TimeoutExpired(command,14)
            return run(command,**options)
        with patch("supplier_draft.subprocess.run",side_effect=limited):
            for permissions,expected in [(UserAccessPermissions.PRINT,[1]),(UserAccessPermissions.EXTRACT,[])]:
                raw=protected_report(permissions)
                local=extract_draft(raw,"TEST")
                self.assertEqual(recommended_pages(local,"TEST"),expected)
                self.assertEqual(local["page_count"],1)

    def test_word_export_with_recovered_index_can_render_agreed_page(self):
        import pymupdf

        original=text_pdf(MSDS)
        recovered=re.sub(rb"/Size\s+\d+",b"/Size 1",original)
        with pymupdf.open(stream=recovered,filetype="pdf") as doc:
            self.assertTrue(doc.is_repaired)
        self.assertEqual(_render_image(recovered,1),_render_image(original,1))
        with patch.object(pymupdf.Document,"page_xref",return_value=99_999):
            with self.assertRaisesRegex(ValueError,"页面顺序"):
                _render(1,recovered)
        with self.assertRaisesRegex(ValueError,"页码超出"):
            _render_image(original,2)

    def test_one_unrenderable_page_does_not_discard_next_page(self):
        local={"vision_auto_allowed":True,"vision_candidates":[1,2],"page_count":2,
               "read_status":"MANUAL_REVIEW","fields":{},"records":[]}
        fields={"issued":{"value":"2026-01-01","page":2}}
        records=[{"name":"Lead","cas":"7439-92-1","content":"10%","mass_basis":True,"page":2}]
        with patch("report_vision.extract_vision",side_effect=[PageRenderError("不能生成预览"),{"fields":fields,"records":records}]) as read:
            result=extract_automatically(text_pdf(MSDS),"MSDS",local)
        self.assertEqual(read.call_count,2)
        self.assertEqual(result["model_unrendered_pages"],[1])
        self.assertEqual(result["model_status"],"PARTIAL")
        self.assertEqual(result["records"],records)

    def test_scanned_rohs_reads_all_pages_even_after_all_fields_are_filled(self):
        from ai_review import AIInvalidResponse
        from report_vision import recommended_pages
        from reports import ROHS_KEYS

        local={"vision_auto_allowed":True,"page_count":10,"read_status":"NO_TEXT_LAYER",
               "fields":{},"records":[]}
        fields={name:{"value":value,"page":1} for name,value in
                (("number","QA-001"),("issued","2026-01-02"),("issuer","Example lab"))}
        def page_result(page,keys=()):
            return {"fields":fields if page==1 else {},"records":[
                {"key":key,"sample":"001","raw":"ND","value":"ND","unit":"mg/kg","issue":"","page":page}
                for key in keys]}
        keys=list(ROHS_KEYS)
        for title,results in [
            ("split results on pages 4 and 5", {4:page_result(4,keys[:6]),5:page_result(5,keys[6:])}),
            ("all results on page 4", {4:page_result(4,keys)}),
            ("partial readings", {2:page_result(2,keys[:1])}),
            ("partial on page two and remainder on last page", {2:page_result(2,keys[:1]),10:page_result(10,keys[1:])}),
            ("no readings in report", {}),
            ("page error on fourth page", {4:PageRenderError("合成渲染失败")}),
            ("malformed answer for unrelated page", {3:AIInvalidResponse("格式错误"),4:page_result(4,keys[:3])}),
            ("remote failure on fourth page", {4:AIUnavailable("模型暂时无法连接")}),
        ]:
            with self.subTest(title=title):
                def read(original,kind,page,**opts):
                    value=results.get(page,page_result(page))
                    if isinstance(value,Exception):
                        raise value
                    return value
                with patch("report_vision.extract_vision",side_effect=read) as model:
                    actual=extract_automatically(b"synthetic","TEST",local)
                self.assertEqual(model.call_count,10)
                self.assertEqual(actual["model_pages"],list(range(1,11)))
                self.assertEqual(actual["model_failed_pages"],[page for page,v in results.items() if isinstance(v,Exception)])
                self.assertEqual(sorted(actual["model_completed_pages"]+actual["model_failed_pages"]),list(range(1,11)))
                self.assertEqual(actual["fields"],fields)
                if title=="split results on pages 4 and 5":
                    self.assertEqual({r["key"] for r in actual["records"]},set(ROHS_KEYS))
                    self.assertEqual({r["page"] for r in actual["records"]},{4,5})
                complete=title in ("split results on pages 4 and 5","all results on page 4","partial on page two and remainder on last page")
                self.assertEqual(actual["model_status"],"EXTRACTED" if complete else "PARTIAL")
        self.assertEqual(recommended_pages(local,"TEST"),list(range(1,11)))
        self.assertEqual(recommended_pages({**local,"read_status":"TEXT_RESTRICTED"},"TEST"),list(range(1,11)))
        self.assertEqual(recommended_pages({**local,"page_count":4},"TEST"),[1,2,3,4])
        self.assertEqual(recommended_pages({**local,"read_status":"MANUAL_REVIEW"},"TEST"),list(range(1,11)))
        self.assertEqual(recommended_pages(local,"MSDS"),[1,2,3])

    def test_rohs_partial_header_reads_cover_before_already_extracted_results(self):
        from report_vision import recommended_pages

        local={"vision_auto_allowed":True,"page_count":5,"read_status":"EXTRACTED","records":[],
               "vision_candidates":[4,3,2,1,5],"fields":{"number":{"value":"QA-0002","page":3}}}
        self.assertEqual(recommended_pages(local,"TEST"),[1,2,3,4,5])
        rows,fields=validated_response({"fields":{"issuer":"Synthetic Lab"}},"TEST",1)
        self.assertEqual((rows,fields["issuer"]["value"]),([],"Synthetic Lab"))

    def test_legacy_synchronous_rohs_is_bounded_and_can_finish_early(self):
        from reports import ROHS_KEYS
        from report_vision import recommended_pages
        local=dict(vision_auto_allowed=True,page_count=125,fields={},records=[],read_status="PAGE_IMAGES")
        empty={"records":[],"fields":{}}
        with patch("report_vision.extract_vision",return_value=empty) as read:
            limited=extract_automatically(b"fixture","TEST",local,legacy=True)
        self.assertEqual(limited["model_pages"],[1,2,3,4,5])
        self.assertTrue(all(call.kwargs=={"automatic":True,"legacy":True} for call in read.call_args_list))
        complete={"records":[{"key":k,"value":0,"issue":"","raw":"0","sample":"A","unit":"ppm","page":2} for k in ROHS_KEYS],
                  "fields":{k:{"value":v,"page":1} for k,v in [("issued","2026-11-25"),("number","QA-12345"),("issuer","Example Lab")]}}
        with patch("report_vision.extract_vision",side_effect=[empty,complete]):
            self.assertEqual(extract_automatically(b"fixture","TEST",local,legacy=True)["model_pages"],[1,2])
        self.assertEqual(recommended_pages({**local,**complete,"samples":["A"]},"TEST",legacy=True),[])
        self.assertEqual(recommended_pages({**local,"read_status":"MANUAL_REVIEW"},"TEST",legacy=True),[1,2,3])
        self.assertEqual(len(recommended_pages({**local,**complete},"TEST")),125)

    def test_late_samples_and_conflicts_across_batches_and_retry(self):
        from report_vision import summarize_rohs_pages
        def row(sample,value,page,unit="mg/kg"):
            return dict(key="Pb",sample=sample,raw=str(value),value=value,unit=unit,page=page,issue="")
        local=dict(records=[row("A",3,1)],samples=["A"],fields={},read_status="EXTRACTED",page_count=4)
        results={1:{"records":[row("A",3,1)],"fields":{}},2:{"records":[],"fields":{}},
                 4:{"records":[row("A",8,4),row("B",0,4)],"fields":{}}}
        errors={3:"原页渲染失败"}
        draft=summarize_rohs_pages(local,results,errors,unrendered=[3])
        self.assertEqual(draft["samples"],["A","B"])
        self.assertEqual([(r["raw"],r["page"]) for r in draft["records"] if r["value"] is None],[("8",4),("3",1)])
        self.assertEqual([r["value"] for r in draft["records"] if r["sample"]=="B"],[0])
        self.assertEqual((draft["model_page_errors"],draft["model_unrendered_pages"]),({3:"原页渲染失败"},[3]))
        results[3]={"records":[row("B",0,3,"ppm")],"fields":{}}
        rerun=summarize_rohs_pages(local,results,errors,unrendered=[3])
        self.assertEqual((rerun["model_failed_pages"],rerun["model_completed_pages"],rerun["model_error"]),([],[1,2,3,4],""))
        self.assertEqual([(r["value"],r["page"]) for r in rerun["records"] if r["sample"]=="B"],[(0,3)])
        empty=dict(records=[],fields={},read_status="NO_TEXT_LAYER",page_count=1)
        self.assertEqual(summarize_rohs_pages(empty,{1:{"records":[],"fields":{}}},{})["model_status"],"NO_RELIABLE_ROWS")
        self.assertEqual(summarize_rohs_pages(empty,{},{1:"error"})["model_status"],"UNAVAILABLE")

    def test_qualified_conflicted_and_missing_readings_and_cr6_area_units(self):
        rows=[dict(key=key,sample="A1",raw=raw,unit=unit) for key,raw,unit in
              (("Pb","<0.4","mg/kg"),("Cd","ND","mg/kg"),("Hg",None,"ppm"),("Cr6+","0.15","ug/cm2"),
               ("DIBP","2","ppm"),("DIBP","7","ppm"),("DBP","0.4","µg/cm²"))]
        rendered=validate_rows({"rows":rows},"TEST",9)
        self.assertEqual([row["value"] for row in rendered],[None,"ND",None,0.15,None,None,None])
        self.assertTrue(all(row["page"]==9 for row in rendered))
        rows=[dict(key="Cr(VI)",sample="001",raw="<0.10",unit="μg/cm²"),
              dict(key="Lead",sample="001",raw=20,unit="mg/kg"),
              dict(key="Bromine",sample="001",raw="ND",unit="ppm"),None,
              dict(key="Cd",sample=1,raw=20,unit="mg/kg")]
        results,fields=validated_response({"rows":rows,"fields":{"number":"QA-0082"}},"TEST",2)
        self.assertEqual([(r["key"],r["value"],r["unit"],r["sample"]) for r in results],
                         [("Cr6+",None,"μg/cm²","001"),("Pb",20,"mg/kg","001")])
        self.assertEqual(fields["number"]["value"],"QA-0082")

    def test_empty_repeated_cells_do_not_replace_another_pages_confirmed_reading(self):
        def page(number,entries):
            rows=[dict(key="Pb",sample=sample,raw=raw,unit=unit) for sample,raw,unit in entries]
            return {"records":validate_rows({"rows":rows},"TEST",number),"fields":{}}

        report={"read_status":"TEXT_RESTRICTED"}
        readings=page(2,[("A1","17","mg/kg"),("A2","0","mg/kg")])
        empty=page(4,[("A1","",""),("A2","",""),("A3","","")])
        for pages in ([readings,empty],[empty,readings]):
            merged,_=_merge_drafts(report,pages,"TEST")
            by_sample={row["sample"]:(row["value"],row["page"]) for row in merged["records"]}
            self.assertEqual(by_sample,{"A1":(17,2),"A2":(0,2),"A3":(None,4)})
        single_page=page(2,[("A1","",""),("A1","17","mg/kg")])
        self.assertEqual([r["value"] for r in single_page["records"]],[17])
        for raw,unit in (("18","mg/kg"),("<0.1","mg/kg"),("","mg/kg")):
            with self.subTest(raw=raw,unit=unit):
                merged,_=_merge_drafts(report,[readings,page(4,[("A1",raw,unit)])],"TEST")
                same_sample=[r for r in merged["records"] if r["sample"]=="A1"]
                self.assertEqual({(r["raw"],r["page"]) for r in same_sample},{("17",2),(raw,4)})
                self.assertTrue(all(r["value"] is None and "不一致" in r["issue"] for r in same_sample))

    def test_model_will_not_replace_congener_header_with_a_fabricated_total(self):
        from supplier_draft import _CTI_GROUP_ISSUE

        local={"samples":["001"],"records":[{"key":"PBB","sample":"001","raw":"","value":None,
               "unit":"mg/kg","issue":_CTI_GROUP_ISSUE,"page":2}]}
        rows,fields=validated_response({"rows":[dict(key="PBB",sample="001",raw="ND",unit="mg/kg")]},"TEST",2)
        result,changed=_merge_drafts(local,[{"records":rows,"fields":fields}],"TEST")
        self.assertFalse(changed)
        self.assertEqual(result["records"],local["records"])

    def test_group_rows_are_read_from_the_printed_sample_column_across_pages(self):
        headers=["Test Item(s)","Limit","Unit(s)","MDL","A1","A2"]
        label1="Polybromobiphenyl (PBB)"
        label2="Polybromodiphenyl ether(PBDE)"
        second={"headers":headers,"rows":[[label1,"1000","mg/kg","-","ND","1.2"],
                                          [label2,"1000","mg/kg","-","ND","0"]]}
        third={"headers":headers,"rows":[[name,"-","mg/kg","5","ND","ND"]
                                         for name in ("OctaBDE","NonaBDE","DecaBDE")]}
        legacy=[{"key":"PBDE","group_label":"DecaBDE","group_result":True,"raw":"5","unit":"mg/kg","sample":"A1"},
                {"key":"PBB","sample":"A1","raw":"N.D.","unit":"ppm"}]
        first=validate_rows({"rows":[],"group_tables":[second]},"TEST",2)
        continued=validate_rows({"rows":legacy,"group_tables":[third]},"TEST",3)
        merged,_=_merge_drafts({"page_count":3},[{"records":r,"fields":{}} for r in (first,continued)],
                               "TEST",whole_report=True)
        values={(r["key"],r["sample"]):(r["value"],r["page"],r["group_label"]) for r in merged["records"]}
        self.assertEqual(values,{("PBB","A1"):("ND",2,label1),("PBDE","A1"):("ND",2,label2),
                                 ("PBB","A2"):(1.2,2,label1),("PBDE","A2"):(0,2,label2)})
        self.assertEqual(validate_rows({"group_tables":[third]},"TEST",3),[])
        self.assertTrue(all(r["value"] is None for r in continued))
        # A second actual group line is evidence, even with a qualifier.
        for different in ("5","<5"):
            conflicting={"headers":headers,"rows":[[label2,"1000","mg/kg","-",different,""]]}
            more=validate_rows({"group_tables":[conflicting]},"TEST",4)
            merged,_=_merge_drafts({},[{"records":r,"fields":{}} for r in (first,more,continued)],
                                   "TEST",whole_report=True)
            affected=[r for r in merged["records"] if (r["key"],r["sample"])==("PBDE","A1")]
            self.assertEqual({(r["raw"],r["page"]) for r in affected},{("ND",2),(different,4)})
            self.assertTrue(all(r["value"] is None and "不一致" in r["issue"] for r in affected))

    def test_group_result_without_named_sample_never_reads_mdl_or_limit(self):
        table={"headers":["Test Item","Unit","MDL","Result(s)","Limit"],
               "rows":[["DecaBDE","mg/kg","5","ND","1000"],
                       ["Sum of PBDEs","mg/kg","5","","1000"],
                       ["Sum of PBBs","mg/kg","5","N.D.","1000"]]}
        bad_header={**table,"headers":["Test Item","Unit","MDL","Mdl","Limit"]}
        malformed={**table,"rows":[["Sum of PBDEs","mg/kg","5","1000"]]}
        rows=validate_rows({"group_tables":[table,bad_header,malformed]},"TEST",3)
        self.assertEqual([(r["key"],r["value"],r["sample"],r["page"]) for r in rows],[("PBB","ND","",3)])
        without_limit={"headers":["Test Item","Unit","MDL","A1"],
                       "rows":[["Polybrominated Diphenyl Ethers (PBDEs)","mg/kg","-","ND"]]}
        self.assertEqual(validate_rows({"group_tables":[without_limit]},"TEST",2)[0]["value"],"ND")

    def test_complete_named_or_bilingual_result_column_survives_unconfirmed_issuer(self):
        cols=["检测项目 Test Item(s)","单位 Unit","方法检出限 MDL","结果 Result(s)","限值 Limit"]
        label="多溴二苯醚 Polybrominated Diphenyl Ethers(PBDEs)"
        table={"headers":cols,"rows":[[label,"mg/kg","—","ND","1000"]]}
        rows=validate_rows({"test_tables":[table]},"TEST",3,whole_report=True)
        self.assertEqual([(r["key"],r["value"],r["result_column"]) for r in rows],[("PBDE","ND","结果 Result(s)")])
        scan={"read_status":"TEXT_RESTRICTED"}
        merged,_=_merge_drafts(scan,[{"fields":{},"records":rows}],"TEST",whole_report=True)
        self.assertEqual(merged["records"][0]["value"],"ND")
        invalid={**table,"headers":[*cols[:3],"限值 Result(s)",cols[4]]}
        self.assertFalse(validate_rows({"test_tables":[invalid]},"TEST",3))
        # The merged CTI heading still cannot be used to corroborate any congener's value.
        weak=validate_rows({"rows":[dict(key="PBDE",sample="003",raw="ND",unit="mg/kg",
                       group_result=True,group_label="Sum of PBDEs")]},"TEST",3)
        merged,_=_merge_drafts(scan,[{"fields":{},"records":weak}],"TEST",whole_report=True)
        self.assertIsNone(merged["records"][0]["value"])

    def test_scope_list_is_not_a_measurement_page_and_footnotes_preserve_chromium_units(self):
        labels=["Bis(2-ethylhexyl) phthalate (DEHP)","Butyl benzyl phthalate (BBP)","Dibutyl Phthalate (DBP)","Diisobutyl Phthalate (DIBP)"]
        keys=["DEHP","BBP","DBP","DIBP"]
        hallucinated=[dict(key=k,sample="A1",raw="ND",unit="mg/kg",mdl=None) for k in keys]
        scope=validate_rows({"rows":hallucinated},"TEST",2,whole_report=True)
        self.assertTrue(all(r["value"] is None for r in scope))
        actual={"headers":["Test Item(s)","Unit(s)","MDL","A1"],
                "rows":[[name,"mg/kg","50","ND"] for name in labels]}
        records=validate_rows({"test_tables":[actual],"rows":[]},"TEST",3,whole_report=True)
        merged,_=_merge_drafts({},[{"records":r,"fields":{}} for r in (scope,records)],"TEST",whole_report=True)
        self.assertEqual([(r["key"],r["value"],r["page"]) for r in merged["records"]],[(k,"ND",3) for k in keys])

        cti={"headers":["Tested Item(s)","003","MDL","Limit"],"rows":[
            ["Hexavalent Chromium (Cr(VI))","N.D. ▼","0.10 μg/cm² (LOQ)","1000 mg/kg"]]}
        sgs={"headers":["Test Item(s)","Limit","Unit(s)","MDL","A1"],"rows":[
            ["Hexavalent Chromium (Cr(VI))▼","-","µg/cm²","0.10","ND"]]}
        flat=dict(key="Cr6+",sample="003",raw="N.D.",unit="μg/cm² (LOQ)",mdl="0.10 μg/cm² (LOQ)")
        for response in ({"test_tables":[cti]},{"test_tables":[sgs]},{"rows":[flat]}):
            row=validate_rows(response,"TEST",3,whole_report=True)[0]
            self.assertEqual(row["value"],"ND")
            self.assertIn("cm",row["unit"])
        for modified in ({**flat,"unit":"mg/kg"},{**flat,"raw":"<0.10"}):
            self.assertIsNone(validate_rows({"rows":[modified]},"TEST",3,whole_report=True)[0]["value"])

    def test_chromium_vi_requires_the_printed_oxidation_state_and_preserves_area_units(self):
        headers = ["Test Item(s)", "Limit", "Unit(s)", "MDL", "B4"]
        for label in ("Chromium VI (Cr(VI))", "Chromium(VI)", "Chromium (VI)"):
            with self.subTest(label=label):
                table = {"headers": headers, "rows": [[label, "–", "ug/cm2", "0.12", "N.D."]]}
                row, = validate_rows({"test_tables": [table]}, "TEST", 1, whole_report=True)
                self.assertEqual((row["key"], row["sample"], row["value"], row["unit"], row["page"]),
                                 ("Cr6+", "B4", "ND", "ug/cm2", 1))
        for label in ("Total Chromium", "Chromium (III)", "Chromium VI (Cr(III))"):
            with self.subTest(label=label):
                table = {"headers": headers, "rows": [[label, "–", "ug/cm2", "0.12", "N.D."]]}
                self.assertEqual(validate_rows({"test_tables": [table]}, "TEST", 1, whole_report=True), [])

    def test_two_level_result_header_can_only_recover_a_corresponding_sample(self):
        line=["Hexavalent Chromium (Cr(VI))","N.D. ▼","0.10 μg/cm² (LOQ)","1000 mg/kg"]
        table={"headers":["Tested Item(s)","Result","MDL","Limit"],"rows":[line]}
        named={**table,"subheaders":["","003","",""]}
        for source in (named,{**table,"headers":["Tested Item(s)","Result 003","MDL","Limit"]}):
            row=validate_rows({"test_tables":[source]},"TEST",3,whole_report=True)[0]
            self.assertEqual((row["sample"],row["value"]),("003","ND"))
        unnamed=validate_rows({"test_tables":[table]},"TEST",3,whole_report=True)
        local_row=dict(key="Cr6+",sample="003",raw="",unit="",value=None,issue="待核对单位",page=3)
        def read(local):
            merged,_=_merge_drafts({"samples":["003"],"records":local},
                    [{"records":unnamed,"fields":{}}],"TEST",whole_report=True)
            return [(r["sample"],r["value"]) for r in merged["records"] if r.get("table_item")]
        self.assertEqual(read([local_row]),[("003","ND")])
        self.assertEqual(read([{**local_row,"page":2}]),[("",None)])
        self.assertEqual(read([local_row,{**local_row,"sample":"004"}]),[("",None)])
        self.assertEqual(read([local_row,{**local_row,"sample":"004","key":"Pb"}]),[("",None)])

    def test_cti_nd_uses_only_units_from_same_rows_printed_detection_limit(self):
        items=[dict(key="Pb",sample="001",raw="N.D.",mdl="2 mg/kg"),
               dict(key="Cd",sample="001",raw="N.D.",mdl="2"),
               dict(key="Cr6+",sample="001",raw="N.D.",mdl="0.10 μg/cm² (LOQ)"),
               dict(key="DBP",sample="001",raw="N.D.",unit="mg/kg"),
               dict(key="DBP",sample="001",raw="ND",unit="ppm"),
               dict(key="PBB",sample="001",raw="ND",unit="mg/kg",group_result=True,group_label="Decabromobiphenyl (PBBs)"),
               dict(key="PBDE",sample="001",raw="ND",unit="mg/kg",group_result=True,group_label="Polybrominated Diphenyl Ethers (PBDEs)")]
        rows=validate_rows({"rows":items},"TEST",4)
        self.assertEqual(len(rows),6)
        self.assertEqual([(r["key"],r["value"]) for r in rows],
                         [("Pb","ND"),("Cd","ND"),("Cr6+","ND"),("DBP","ND"),("PBB",None),("PBDE","ND")])
        self.assertEqual(rows[1]["unit"],"")
        self.assertEqual(rows[2]["unit"],"μg/cm2")

    def test_model_parent_company_alone_does_not_identify_issuing_branch(self):
        from report_vision import _merge_drafts
        draft,_=_merge_drafts({"read_status":"NO_TEXT_LAYER"},
            [{"fields":{"issuer":{"page":1,"value":"华测检测认证集团股份有限公司"}},"records":[]}],"TEST")
        self.assertNotIn("issuer",draft["fields"])

    def test_cti_scan_model_claim_of_group_result_requires_independent_review(self):
        data={"fields":{"issuer":"Centre Testing International"},"rows":[
              dict(key="PBB",sample="001",raw="N.D.",unit="mg/kg",group_result=True,group_label="Sum of PBBs"),
              dict(key="Cd",sample="001",raw="N.D.",unit="mg/kg")]}
        rows,fields=validated_response(data,"TEST",4)
        merged,_=_merge_drafts({"read_status":"NO_TEXT_LAYER"},[{"records":rows,"fields":fields}],"TEST")
        self.assertEqual([(r["key"],r["value"]) for r in merged["records"]],[("PBB",None),("Cd","ND")])
        self.assertFalse(merged["records"][0]["raw"])
        self.assertIn("华测",merged["records"][0]["issue"])

    def test_issuer_signature_needs_matching_quote_and_handles_conflicting_signatures(self):
        def page(number,name,quote=""):
            records,fields=validated_response({"fields":{"issuer":name,"issuer_quote":quote}},"TEST",number)
            return {"records":records,"fields":fields}
        branch="SGS-CSTC Standards Technical Services Co., Ltd. Guangzhou Branch"
        cover=page(1,branch,"Signed for and on behalf of "+branch)
        lab=page(3,"Example Chemical Testing Laboratory")
        footer=page(4,"Member of the SGS Group (SGS SA)")
        with_signature,_=_merge_drafts({},[cover,lab,footer],"TEST")
        self.assertEqual(with_signature["fields"]["issuer"]["value"],branch)
        self.assertEqual(with_signature["fields"]["issuer"]["page"],1)
        for sources in ([page(1,branch,"Signed for and on behalf of Some other firm"),lab],
                        [cover,page(2,"Independent Testing Lab","Issued by: Independent Testing Lab")]):
            merged,_=_merge_drafts({},sources,"TEST")
            self.assertNotIn("issuer",merged["fields"])

    def test_bilingual_issuer_requires_both_legal_names_on_a_single_label(self):
        from report_vision import _rohs_issuer
        cn="深圳市沃特虹彩检测技术有限公司"
        en="Waltek Testing Group HCT (Shenzhen) Co., Ltd."
        fields=[dict(page=i,value=name) for i,name in enumerate((cn,cn+" "+en,en),1)]
        self.assertEqual(_rohs_issuer(fields),fields[0])
        self.assertIsNone(_rohs_issuer([fields[0],fields[2]]))
        self.assertIsNone(_rohs_issuer([*fields,dict(page=4,value=en.replace("Shenzhen","Dongguan"))]))

    def test_rohs_scan_issuer_preserves_signed_entity_across_abbreviated_letterheads(self):
        def supplement(name,page):
            rows,fields=validated_response({"fields":{"issuer":name}}, "TEST",page)
            return {"records":rows,"fields":fields}
        for signed,short in (
            ("SGS-CSTC Standards Technical Services (Shanghai) Co., Ltd.","SGS"),
            ("SGS-CSTC Standards Technical Services Co., Ltd. Guangzhou Branch","SGS-CSTC Standards Technical Services Co., Ltd."),
            ("Centre Testing International Pinbiao(Shanghai) Co., Ltd.","上海华测品标检测技术有限公司"),
            ("SGS TAIWAN LTD.","SGS Taiwan Ltd. Chemical Laboratory - Taipei")):
            merged,_=_merge_drafts({"read_status":"NO_TEXT_LAYER"},[supplement(short,3),supplement(signed,1)],"TEST")
            self.assertEqual((merged["fields"]["issuer"]["value"],merged["fields"]["issuer"]["page"]),(signed,1))
        for alternative in ("Independent Laboratories Co., Ltd.","SGS-CSTC Standards Technical Services Co., Ltd. Guangzhou Branch"):
            options=[supplement("SGS-CSTC Standards Technical Services (Shanghai) Co., Ltd.",1),
                     supplement(alternative,2),supplement("SGS-CSTC",3)]
            result,_=_merge_drafts({"read_status":"NO_TEXT_LAYER"},options,"TEST")
            self.assertNotIn("issuer",result["fields"])

    def test_scan_without_confirmed_issuer_keeps_model_only_group_results_for_review(self):
        rows,fields=validated_response({"fields":{"issuer":"CTI"},"rows":[
            dict(key="PBDE",sample="001",raw="ND",unit="mg/kg",group_label="Sum of PBDEs",group_result=True),
            dict(key="Pb",sample="001",raw="41",unit="mg/kg")]}, "TEST",4)
        for status in ("NO_TEXT_LAYER","TEXT_RESTRICTED"):
            for source in (fields,{}):
                result,_=_merge_drafts({"read_status":status},[{"records":rows,"fields":source}],"TEST")
                self.assertNotIn("issuer",result["fields"])
                self.assertEqual([(r["key"],r["value"]) for r in result["records"]],[("PBDE",None),("Pb",41)])
        other,fields=validated_response({"fields":{"issuer":"SGS Taiwan Ltd."}}, "TEST",1)
        result,_=_merge_drafts({"read_status":"NO_TEXT_LAYER"},[{"records":rows,"fields":{}},{"records":other,"fields":fields}],"TEST")
        self.assertEqual(result["records"][0]["value"],"ND")

    def test_manual_model_page_of_unknown_scan_keeps_group_result_for_review(self):
        from report_vision import extract_vision
        cells={"rows":[dict(key="PBB",sample="001",raw="ND",unit="mg/kg",group_result=True,group_label="Sum of PBBs")]}
        def model(_secret,_prompt,_feature,validate,**kwargs):
            return validate(cells)
        with patch("report_vision._render_image",return_value="data:image/png;base64,AA=="), \
             patch("report_vision._credential",return_value="unused"),patch("report_vision._request_json",side_effect=model), \
             patch("supplier_draft.extract_draft",return_value={"read_status":"NO_TEXT_LAYER"}):
            read=extract_vision(b"fixture","TEST",4)
        self.assertIsNone(read["records"][0]["value"])
        self.assertIn("组别结果",read["records"][0]["issue"])

    def test_auto_report_model_preserves_local_fields_and_bounds_pages(self):
        pdf = PdfWriter()
        pdf.append(PdfReader(BytesIO(text_pdf(["Report No.: LOCAL-123", "Date of Issue: 2026-01-01"]))))
        for _ in range(4):
            pdf.add_blank_page(width=600,height=800)
        output = BytesIO()
        pdf.write(output)
        source = {**self.source(output.getvalue()),"kind":"HALOGEN"}
        calls = []

        def model(_secret,_prompt,_feature,validate,**options):
            calls.append(options["timeout"])
            result = {"fields":{"number":"MODEL-009","issued":"2026-02-01","issuer":"Synthetic Lab"}}
            return validate(result)

        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json",side_effect=model) as remote):
            overview=self.post(self.endpoint,source,"vendor").get_json()
            supported=overview["vision"]
            self.assertTrue(supported["auto_available"] and supported["auto_approved"])
            self.assertEqual(len(supported["recommended_pages"]),3)
            request={**source,"mode":"vision_auto","confirmed":True,"vision_token":supported["token"]}
            self.post(self.endpoint,{**request,"confirmed":False},"vendor",400)
            self.post(self.endpoint,request,"other",400)
            self.post(self.endpoint,{**request,**self.source(text_pdf(["Different attachment"])),"kind":"HALOGEN"},"vendor",400)
            remote.assert_not_called()
            outcome=self.post(self.endpoint,request,"vendor").get_json()
            self.assertEqual(outcome["model_status"],"EXTRACTED")
            self.assertEqual(outcome["model_pages"],supported["recommended_pages"])
            self.assertEqual(calls,[15,15,15])
            self.assertEqual(outcome["fields"]["number"]["value"],"LOCAL-123")
            self.assertEqual(outcome["fields"]["issued"]["value"],"2026-01-01")
            self.assertEqual(outcome["fields"]["issuer"]["read_source"],"MODEL")
            self.assertIn(outcome["fields"]["issuer"]["page"],outcome["model_pages"])
        with closing(connect(self.database)) as db:
            count = one(db,"select count(*) as n from ai_local_use where feature='supplier_draft' and mode='local'")
            self.assertGreater(count["n"],0)

    def test_scan_only_rohs_named_sample_needs_pdf_bound_model_proof(self):
        self.setup_material()
        original=text_pdf([])
        source={**self.source(original),"kind":"TEST"}
        readings={"rows":[{"key":"Pb","sample":"003","raw":"12","unit":"mg/kg"},
                           {"key":"Pb","sample":"004","raw":"25","unit":"ppm"}],
                  "fields":{"number":"QA-0123","issuer":"Synthetic Lab","issued":"2026-01-01"}}
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"0"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json",side_effect=lambda *args,**opts:args[3](readings)) as remote):
            local=self.post(self.endpoint,source,"vendor").get_json()
            self.assertTrue(local["vision"]["auto_available"])
            self.assertTrue(local["vision"]["auto_approved"])
            self.assertEqual(local["read_status"],"NO_TEXT_LAYER")
            remote.assert_not_called()
            outcome=self.post(self.endpoint,{**source,"mode":"vision_auto","confirmed":True,
                "vision_token":local["vision"]["token"]},"vendor").get_json()
            remote.assert_called_once()
        self.assertEqual((outcome["samples"],outcome["read_source"]),(["003","004"],"combined"))
        self.assertEqual((outcome["records"][0]["value"], outcome["records"][0]["read_source"]),(12,"MODEL"))
        document={**source,"material":MATERIAL,"number":"qa-scan","filename":"qa-scan.pdf",
                  "issued":date.today().isoformat(),"values":{"Pb":12},"sample":"003"}
        proof=outcome["sample_proofs"]["003"]
        self.act("evidence",document,"vendor",400)
        self.act("evidence",{**document,"sample_proof":"0"*64},"vendor",400)
        self.act("evidence",{**document,"sample":"004","sample_proof":proof},"vendor",400)
        self.act("evidence",{**document,"data":self.source(text_pdf(["Changed PDF"]))["data"],"sample_proof":proof},"vendor",400)
        self.act("evidence",{**document,"sample_proof":proof},"review",400)
        saved=self.act("evidence",{**document,"sample_proof":proof},"vendor")["id"]
        detail=self.post(self.endpoint,{"evidence_id":saved,"kind":"TEST"},"vendor").get_json()
        self.assertEqual(detail["selected_sample"],"003")
        with closing(connect(self.database)) as db:
            audit=one(db,"select detail from audit where action='evidence' order by id desc limit 1")
            self.assertNotIn("sample_proof",audit["detail"])

    def test_auto_model_skips_complete_local_and_encrypted_pdf(self):
        source=self.source(text_pdf(["Date of Issue: 2026-01-01",*(line.replace("Content (%)","Content (wt%)") for line in MSDS)]))
        pdf=PdfWriter()
        pdf.append(PdfReader(BytesIO(text_pdf(MSDS))))
        pdf.encrypt("",owner_password="synthetic-owner",permissions_flag=UserAccessPermissions.EXTRACT)
        output=BytesIO()
        pdf.write(output)
        protected=self.source(output.getvalue())
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json") as remote):
            local=self.post(self.endpoint,source,"review").get_json()
            self.assertFalse(local["vision"]["auto_available"])
            response=self.post(self.endpoint,{**source,"mode":"vision_auto","confirmed":True,
                "vision_token":local["vision"]["token"]},"review").get_json()
            self.assertEqual((response["model_status"],response["records"]),("NOT_NEEDED",local["records"]))
            protected_local=self.post(self.endpoint,protected,"review").get_json()
            self.assertFalse(protected_local["vision"]["auto_available"])
            self.post(self.endpoint,{**protected,"mode":"vision_auto","confirmed":True,
                "vision_token":protected_local["vision"]["token"]},"review",400)
            remote.assert_not_called()

    def test_model_failure_returns_local_draft_without_mutating_original(self):
        source=self.source()
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json",side_effect=AIUnavailable("DeepSeek 调用失败（HTTP 403）"))):
            local=self.post(self.endpoint,source,"review").get_json()
            outcome=self.post(self.endpoint,{**source,"mode":"vision_auto","confirmed":True,
                "vision_token":local["vision"]["token"]},"review").get_json()
            self.assertEqual((outcome["read_source"],outcome["model_status"],outcome["records"]),
                             ("local","UNAVAILABLE",local["records"]))
            self.assertIn("HTTP 403",outcome["model_error"])

    def test_automatic_merging_preserves_partial_msds_and_provenance(self):
        local = {"records":[{"cas":"7439-92-1","name":"原件铅名称","content":None,"page":2,
                             "read_source":"TEXT","issues":["含量待核对"]}]}
        model = {"rows":[{"name":"Lead","cas":"7439-92-1","content":"4% - 8%","mass_basis":True},
                          {"name":"Unlisted resin","cas":None,"content":"30% - 40%","mass_basis":True}]}
        records, fields = validated_response(model,"MSDS",3)
        merged, changed = _merge_drafts(local,[{"records":records,"fields":fields}],"MSDS")
        lead, resin = merged["records"]
        self.assertTrue(changed)
        self.assertEqual((lead["name"],lead["content"],lead["page"]),("原件铅名称","4% - 8%",2))
        self.assertEqual(lead["field_sources"]["content"],{"page":3,"read_source":"MODEL"})
        self.assertEqual((resin["name"],resin["cas"],resin["content"],resin["page"]),
                         ("Unlisted resin",None,"30% - 40%",3))

    def test_non_numeric_model_rohs_is_visible_for_manual_check(self):
        model = {"rows":[{"key":"Pb","sample":"A1","raw":"<0.12","unit":"mg/kg"}],
                 "fields":{"issued":{"value":"not a string"}}}
        records,fields = validated_response(model,"TEST",4)
        merged, changed = _merge_drafts({"records":[],"samples":[]},[{"records":records,"fields":fields}],"TEST")
        self.assertTrue(changed)
        self.assertFalse(merged["fields"])
        self.assertEqual(merged["samples"],["A1"])
        reading = merged["records"][0]
        self.assertEqual((reading["value"],reading["raw"],reading["page"]),(None,"<0.12",4))
        self.assertTrue(reading["issue"])

    def test_msds_incomplete_model_row_does_not_discard_readable_siblings(self):
        data={"rows":[{"name":None,"cas":"7440-50-8","content":"3~4%"},{"name":"Glass","cas":"65997-17-3","content":"5~10%"}],
              "fields":{"issued":"2021-11-08","issued_label":"REVISE DATE"}}
        rows,fields=validated_response(data,"MSDS",4)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["cas"],"7440-50-8")
        self.assertIn("物质名称未能确认",rows[0]["issues"])
        self.assertNotIn("issued",fields)
        data["fields"]["issued_label"]="Effective Date"
        self.assertEqual(validated_response(data,"MSDS",4)[1]["issued"]["value"],"2021-11-08")

    def test_msds_weight_basis_is_supplemented_only_for_matching_concentration(self):
        from report_vision import needs_supplement
        date_field={"issued":{"value":"2026-01-01","page":1}}
        row={"name":"Copper","cas":"7440-50-8","page":1,"content":"10 %","mass_basis":False,"read_source":"TEXT"}
        local={"fields":date_field,"records":[row]}
        self.assertTrue(needs_supplement(local,"MSDS"))
        model,_=validated_response({"rows":[dict(row,mass_basis=True,content="10%")]},"MSDS",1)
        merged,changed=_merge_drafts(local,[{"records":model,"fields":{}}],"MSDS")
        self.assertTrue(changed)
        self.assertFalse(needs_supplement(merged,"MSDS"))
        self.assertEqual(merged["records"][0]["field_sources"]["mass_basis"]["page"],1)
        model[0]["content"]="20%"
        merged,changed=_merge_drafts(local,[{"records":model,"fields":{}}],"MSDS")
        self.assertFalse(changed)
        self.assertTrue(needs_supplement(merged,"MSDS"))

    def test_same_page_named_ingredient_can_gain_cas_but_a_withheld_cas_is_preserved(self):
        row={"name":"Copper","cas":None,"page":1,"content":"10%","mass_basis":True,"read_source":"TEXT"}
        model,_=validated_response({"rows":[dict(row,cas="7440-50-8")]},"MSDS",1)
        for withheld in (False,True):
            merged,_=_merge_drafts({"records":[dict(row,cas_withheld=withheld)]},[{"records":model,"fields":{}}],"MSDS")
            self.assertEqual(len(merged["records"]),1)
            self.assertEqual(merged["records"][0]["cas"],None if withheld else "7440-50-8")
