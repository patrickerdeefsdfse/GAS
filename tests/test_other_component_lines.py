from contextlib import closing

from core import certification_basis, connect, latest, one
from customer_layouts import delivery_material, material_rows
from delivery import impact
from flow_review import material_fields
import test_packet
from test_workflows import CAS, MATERIAL, RELATION, WorkbenchCase
from workflow import material_review_token


class OtherComponentLinesTests(WorkbenchCase):
    def test_draft_submit_revision_history_and_customer_rows(self):
        packet=test_packet.PacketTests.packet(self)
        parts=[dict(cas="/",name="Other resin",percent="35",remark="Resin A"),
               dict(cas=CAS,percent="20"),
               dict(cas="/",name="Other resin",percent="45",remark="Resin B")]
        raw=[dict(cas=r["cas"],name=r.get("name",""),percent=r["percent"],remark=r.get("remark","")) for r in parts]
        self.act("material_packet",{**packet,"submit":False,"request_id":"SAVE-MULTI","reports":[],
                                   "components":parts,"draft_fields":{"components":raw}},"vendor")
        query={"material":MATERIAL}
        detail=self.get("/api/material",query,"vendor").json
        self.assertEqual(detail["draft_fields"]["components"],raw)
        self.act("material_packet",{**packet,"components":[parts[1],parts[1]],"request_id":"DUPLICATE"},"vendor",400)
        self.assertEqual(self.act("material_packet",{**packet,"components":parts},"vendor")["state"],"REVIEW")
        self.act("approve",query)
        with closing(connect(self.database)) as db:
            mat=one(db,"select * from material where id=?",MATERIAL)
            fields=material_fields(db,mat)
            self.assertEqual(fields["无 CAS 成分 2 / 备注"],"Resin B")
            key=[RELATION[k] for k in ("item","supplier","mpn","brand")]
            basis=certification_basis(db,key,"公司")
            self.assertEqual(len(basis["links"][0]["other_components"]),2)
            self.assertEqual(next(r["ppm"] for r in basis["links"][0]["composition"] if r["cas"]=="/"),800000)
            matched=impact(db,"other resin")
            self.assertEqual([(r["line_no"],r["ppm"]) for r in matched],[(1,350000),(2,450000)])
            link={**basis["links"][0],"grams":1.0}
            published=delivery_material(db,{"description":"sample"},link,latest(db,MATERIAL,1),[])
            exported=list(material_rows(published,{"cas","substance","percent"},1))
            self.assertEqual([(r["substance"],r["percent"]) for r in exported if r["cas"] is None],
                             [("Other resin",35),("Other resin",45)])
            token=material_review_token(db,mat)
            db.execute("update composition_other_line set remark='changed' where material=? and line_no=2",(MATERIAL,))
            self.assertNotEqual(token,material_review_token(db,mat))
            self.assertNotEqual(basis,certification_basis(db,key,"公司"))
            db.rollback()
        self.act("revise",{**query,"revision":1,"report_kind":"TEST"},"vendor")
        expected=[(1,"Other resin",350000,"Resin A"),(2,"Other resin",450000,"Resin B")]
        detail=self.get("/api/material",query,"vendor").json
        for rev in (1,2):
            self.assertEqual([(r["line_no"],r["name"],r["ppm"],r["remark"]) for r in detail["composition"]
                              if r["revision"]==rev and r["cas"]=="/"],expected)
        self.act("composition",{**query,"cas":"/","ppm":200000,"remark":"ambiguous"},"vendor",400)
        self.act("composition",{**query,"cas":"/","line_no":2,"ppm":400000,"remark":"Corrected B"},"vendor")
        self.act("composition",{**query,"cas":"/","line_no":3,"ppm":50000,"name":"wax","remark":"C"},"vendor")
        detail=self.get("/api/material",query,"vendor").json
        self.assertEqual([r["remark"] for r in detail["composition"] if r["cas"]=="/" and r["revision"]==2],
                         ["Resin A","Corrected B","C"])
        self.act("composition",{**query,"cas":"/","line_no":1,"ppm":350000,"name":"New blend"},"vendor")
        self.act("composition",{**query,"cas":"/","line_no":2,"ppm":400000,"name":"New resin"},"vendor")
        with closing(connect(self.database)) as db:
            prior=impact(db,"Other resin")
            self.assertEqual([(r["line_no"],r["revision"],r["composition_source"]) for r in prior],
                             [(1,1,"previous_revision_fallback"),(2,1,"previous_revision_fallback")])

    def test_legacy_single_slash_has_no_impact_on_preexisting_certification_shape(self):
        self.setup_material()
        query={"material":MATERIAL}
        self.act("composition",{**query,"cas":"/","ppm":400000,"remark":"single old row"},"vendor")
        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db,"select 1 from composition_other_line where material=?",MATERIAL))
        detail=self.get("/api/material",query,"vendor").json
        row=detail["composition"][0]
        self.assertEqual((row["line_no"],row["remark"],row["other_name"]),(1,"single old row",""))
        self.act("composition",{**query,"cas":"/","ppm":450000},"vendor")
        row=self.get("/api/material",query,"vendor").json["composition"][0]
        self.assertEqual((row["ppm"],row["remark"]),(450000,"single old row"))
