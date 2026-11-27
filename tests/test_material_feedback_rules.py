import test_packet
from test_workflows import WorkbenchCase, MATERIAL, CAS


class MaterialRulesFeedbackTest(WorkbenchCase):
    def test_four_required_overage_claim_and_frozen_limits(self):
        packet = test_packet.PacketTests.packet(self)
        self.standard(limit=50)
        clause = {"code":"QA-DEMO","description":"仅合成测试","substance":"Pb","active":True}
        self.post("/api/material-policy/clause",clause,"vendor",403)
        self.post("/api/material-policy/clause",clause)
        report = next(r for r in packet["reports"] if r["kind"]=="TEST")
        report["values"] = {key:80 if key=="Pb" else "ND" for key in ("Pb","Cd","Hg","Cr6+")}
        report["exemptions"]={"Pb":"QA-UNKNOWN"}
        self.act("material_packet",packet,"vendor",400)
        report["exemptions"]={"Pb":"QA-DEMO"}
        self.act("material_packet",{**packet,"class":"塑胶/油墨等"},"vendor",400)
        self.act("material_packet",{**packet,"class":"玻璃陶瓷"},"vendor")
        self.standard(limit=100,version="NEW")
        archived=self.get("/api/material",{"material":MATERIAL}).get_json()
        stored=next(r for r in archived["reports"] if r["kind"]=="TEST")
        self.assertEqual(stored["rohs_policy"]["limits"]["Pb"]["ppm"],50)
        self.assertEqual(stored["exemptions"]["Pb"]["code"],"QA-DEMO")
        self.assertEqual(len(stored["exemptions"]),1)
        self.assertEqual(archived["material"]["state"],"REVIEW")

    def test_total_and_renewal_lock_with_real_previous_expiry(self):
        packet = test_packet.PacketTests.packet(self)
        packet["components"]=[{"cas":CAS,"percent":"99.9999"}]
        self.act("material_packet",packet,"vendor",400)
        packet["components"].append({"cas":"/","percent":"0.0001"})
        self.act("material_packet",packet,"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("revise",{"material":MATERIAL,"revision":1,"report_kind":"TEST"},"vendor")
        archive=self.get("/api/material",{"material":MATERIAL}).get_json()
        self.assertEqual(archive["material"]["rohs_expiry_revision"],1)
        self.assertTrue(archive["material"]["rohs_expires"])
        altered={key:packet[key] for key in ("material","supplier","class","model","maker","name")}
        altered["name"]="测试变更后名称"
        self.act("material",altered,"vendor",400)
        self.act("material",{**altered,"raw_material_change":True},"vendor")
