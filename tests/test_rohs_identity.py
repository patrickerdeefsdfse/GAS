from contextlib import closing
import json
from unittest.mock import patch

from core import connect
from report_vision import validated_response
from rohs_identity import _cache, text_identity, values
from test_workflows import WorkbenchCase


class IdentityTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        _cache.clear()
        self.addCleanup(_cache.clear)

    def test_text_and_model_fields_are_scoped_to_the_cover(self):
        page="申请单位：样本电子有限公司\nSample Name: Tin\n原材料名称：锡\nModel No.: A-2\nTesting Laboratory: Lab"
        fields=text_identity([(1,"",page),(2,"","Model No.: B-1")])
        self.assertEqual(values(fields),{"supplier_name":"样本电子有限公司","material_name":"锡",
                                        "sample_name":"Tin","sample_model":"A-2"})
        self.assertNotIn("sample_name",text_identity([(1,"",page+"\nSample Name: Other")]))
        response={"fields":{"supplier_name":"Example Co","sample_name":"Sample","sample_model":None,
                            "material_name":"-","issuer":"Different Lab"},"rows":[]}
        _,a=validated_response(response,"TEST",1)
        _,b=validated_response(response,"TEST",2)
        self.assertEqual(values(a),{"supplier_name":"Example Co","sample_name":"Sample"})
        self.assertEqual(values(b),{})

    def test_saved_identity_is_bound_to_original_even_on_role_change(self):
        self.setup_material()
        eid=self.upload("TEST","EXAMPLE",{"Pb":12})
        fields=text_identity([(1,"","委托单位：原件申请方\n型号：Q52")])
        with closing(connect(self.database)) as db,db:
            sha=db.execute("select sha from evidence where id=?",(eid,)).fetchone()[0]
            db.execute("insert into supplier_report_reading(evidence_id,summary_json,supplier_note) values(?,?,?)",
                       (eid,json.dumps({"source_sha":sha,"fields":fields}),""))
        with patch("rohs_identity.evidence_bytes",side_effect=AssertionError):
            url=f"/api/report-identity/{eid}"
            for user in ("vendor","review"):
                self.assertEqual(self.post(url,{},user).json,{"fields":{"supplier_name":"原件申请方","sample_model":"Q52"}})
            self.post(url,{},"other",400)

    def test_older_cover_is_read_on_demand_and_does_not_mix_owners(self):
        self.setup_material()
        url="/api/report-identity/"+str(self.upload("TEST","HISTORY",{"Pb":30}))
        data={"supplier_name":"Applicant","sample_name":"Test product"}
        with patch("supplier_draft.extract_draft",return_value={"vision_page_allowed":True}), \
                patch("report_vision.configured",return_value=True), \
                patch("report_vision.read_identity_cover",return_value=data) as read:
            for user in ("vendor","review"):
                self.assertEqual(self.post(url,{},user).json,{"fields":data})
            self.post(url,{},"other",400)
            read.assert_called_once()

    def test_no_inferred_supplier_or_material_when_pdf_unreadable(self):
        self.setup_material()
        url="/api/report-identity/"+str(self.upload("TEST","INCOMPLETE",{"Pb":30}))
        with patch("supplier_draft.extract_draft",return_value={"vision_page_allowed":False}), \
                patch("report_vision.read_identity_cover",side_effect=AssertionError):
            self.assertEqual(self.post(url,{},"vendor").json,{"fields":{}})
