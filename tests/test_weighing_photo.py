"""Weighing evidence is scoped to an accepted item task and frozen on submission."""
from contextlib import closing
import hashlib
import io
import json

from PIL import Image
from core import connect, one
from test_workflows import WorkbenchCase, HEADERS


def picture(fmt="PNG", color="blue"):
    out=io.BytesIO()
    with Image.new("RGB",(48,24),color) as im:
        im.save(out,format=fmt)
    return out.getvalue()


class WeighingPhotoTest(WorkbenchCase):
    def upload_photo(self, task, data, name="称重.png", actor="vendor", status=200):
        response=self.clients[actor].post(f"/api/tasks/{task}/weighing-photo",
            data={"file":(io.BytesIO(data),name)}, headers=HEADERS)
        self.assertEqual(response.status_code,status,response.get_json(silent=True))
        return response.get_json()

    def ready(self):
        t=self.setup_material()
        self.publish()
        self.act("link",self.link(weight=4,unit="g"),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        return t

    def submit(self,task,**extra):
        return self.clients["vendor"].post("/api/action/task_submit",json={"task_id":task,**extra},headers=HEADERS)

    def test_submission_and_round_specific_evidence(self):
        t=self.ready()
        url=f"/api/tasks/{t}"
        info=self.get(url,user="vendor").json
        self.assertTrue(info["weighing_photo_required"])
        self.assertIsNone(info["weighing_photo"])
        rejected=self.submit(t,weighing_photo_sha="1"*64)
        self.assertEqual(rejected.status_code,400)
        self.assertIn("称重照片",rejected.json["error"])
        self.assertEqual(self.get(url,user="vendor").json["task"]["state"],"OPEN")
        raw=picture()
        original=self.upload_photo(t,raw)["weighing_photo"]
        self.assertEqual(original["sha"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.get(url).json["weighing_photo"],original)
        self.assertEqual(self.submit(t,weighing_photo_sha="0"*64).status_code,400)
        self.assertEqual(self.submit(t,weighing_photo_sha=original["sha"]).status_code,200)
        self.assertEqual(self.submit(t).status_code,200)
        self.upload_photo(t,picture("PNG","red"),status=400)
        self.act("task_edit",{"task_id":t},"vendor")
        replacement=picture("JPEG","red")
        new=self.upload_photo(t,replacement,"test.jpg")["weighing_photo"]
        self.assertNotEqual(original["sha"],new["sha"])
        self.assertEqual(self.submit(t,weighing_photo_sha=original["sha"]).status_code,400)
        self.assertEqual(self.submit(t,weighing_photo_sha=new["sha"]).status_code,200)
        with closing(connect(self.database)) as db:
            proofs=[json.loads(r["snapshot"])["record"]["weighing_photo"] for r in db.execute(
                "select snapshot from flow_review_archive where subject='task' and ref=? and action='submit' order by id",(str(t),))]
            self.assertEqual(proofs,[original,new])
        path=url+"/weighing-photo"
        self.assertEqual(self.get(path).data,replacement)
        self.assertEqual(self.get(path,{"sha":original["sha"]}).data,raw)
        self.get(path,{"sha":"a"*64},status=404)
        self.assertEqual(self.get(path,user="vendor").mimetype,"image/jpeg")
        self.get(path,user="other",status=404)
        self.get(path,user="erp",status=403)

    def test_access_image_content_and_submission_integrity(self):
        t=self.ready()
        raw=picture()
        self.upload_photo(t,raw,actor="review",status=403)
        self.upload_photo(t,raw,actor="other",status=404)
        self.upload_photo(t,b"%TSD-Header-###%encrypted",status=422)
        for invalid,name in [(b"fake","fake.jpg"),(raw,"mismatch.webp"),(raw[:30],"bad.png"),(raw,"bad.pdf")]:
            self.upload_photo(t,invalid,name,status=400)
        path=f"/api/tasks/{t}/weighing-photo"
        self.assertEqual(self.clients["vendor"].post(path,data={"file":(io.BytesIO(raw),"file.png")}).status_code,403)
        self.get(path,status=404)
        self.upload_photo(t,picture("WEBP"),"image.webp")
        with closing(connect(self.database)) as db,db:
            db.execute("update task_weighing_photo set content=? where task_id=?",(b"damaged",t))
        self.get(path,status=409)
        self.assertEqual(self.submit(t).status_code,400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select state from task where id=?",t)["state"],"OPEN")

    def test_unreceived_and_survey_are_excluded(self):
        t=self.make_order()
        self.upload_photo(t,picture(),status=400)
        self.act("receive",{"task":t},"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("update task set kind='环保调查' where id=?",(t,))
        self.upload_photo(t,picture(),status=404)
        self.get(f"/api/tasks/{t}/weighing-photo",status=404)
