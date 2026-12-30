"""Weighing evidence is scoped to an accepted item task and frozen on submission."""
from contextlib import closing
import hashlib
import io
import json
import struct
from unittest.mock import patch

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
        for invalid,name in [(b"fake","fake.jpg"),(raw[:30],"bad.png"),(raw,"bad.pdf")]:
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

    def test_identify_and_convert_phone_and_desktop_photos(self):
        from pillow_heif import from_pillow
        task=self.ready()
        url=f"/api/tasks/{task}/weighing-photo"
        raw=picture()
        for name in ("称重.webp","称重","称重.jpeg"):
            result=self.upload_photo(task,raw,name)
            self.assertTrue(result["photo_adjusted"])
            proof=result["weighing_photo"]
            self.assertEqual((proof["filename"],proof["version"]),("称重.png",1))
            self.assertEqual(self.get(url).data,raw)
        output=io.BytesIO()
        with Image.new("RGB",(128,64),"green") as phone:
            from_pillow(phone).save(output)
        for ext,data in [("heic",output.getvalue()),("heif",output.getvalue()),
                         *((fmt.lower(),picture(fmt)) for fmt in ("AVIF","TIFF","BMP","GIF"))]:
            result=self.upload_photo(task,data,"scale."+ext)
            self.assertTrue(result["photo_adjusted"])
            proof=result["weighing_photo"]
            self.assertEqual(proof["filename"],"scale.jpg")
            download=self.get(url,{"sha":proof["sha"]},user="vendor")
            self.assertEqual(download.mimetype,"image/jpeg")
            self.assertEqual(hashlib.sha256(download.data).hexdigest(),proof["sha"])
            with Image.open(io.BytesIO(download.data)) as im:
                self.assertEqual(im.format,"JPEG")
                self.assertEqual(im.width,2*im.height)
        self.assertEqual(self.get(url,{"sha":hashlib.sha256(raw).hexdigest()}).data,raw)

    def test_compress_rotate_and_verify_actual_archived_version(self):
        task=self.ready()
        output=io.BytesIO()
        with Image.new("RGB",(4000,1200),"red") as im:
            im.paste("blue",(2000,0,4000,1200))
            exif=im.getexif()
            exif[274]=6
            im.save(output,format="PNG",compress_level=0,exif=exif)
        raw=output.getvalue()
        self.assertGreater(len(raw),10*1024*1024)
        result=self.upload_photo(task,raw)
        self.assertTrue(result["photo_adjusted"])
        proof=result["weighing_photo"]
        self.assertEqual(proof["filename"],"称重.jpg")
        data=self.get(f"/api/tasks/{task}/weighing-photo").data
        self.assertEqual(len(data),proof["size"])
        self.assertLess(len(data),1024*1024)
        self.assertEqual(proof["sha"],hashlib.sha256(data).hexdigest())
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.size,(960,3200))
            self.assertGreater(im.getpixel((480,50))[0],230)
            self.assertGreater(im.getpixel((480,3000))[2],230)
            self.assertNotIn(274,im.getexif())
        self.assertEqual(self.upload_photo(task,raw)["weighing_photo"],proof)
        self.assertEqual(self.submit(task,weighing_photo_sha=proof["sha"]).status_code,200)

    def test_rejected_replacement_does_not_change_evidence(self):
        task=self.ready()
        raw=picture()
        first=self.upload_photo(task,raw)
        self.assertFalse(first["photo_adjusted"])
        for fmt in ("GIF","TIFF","PNG","WEBP"):
            data=io.BytesIO()
            with Image.new("RGB",(64,32),"red") as a, Image.new("RGB",(64,32),"green") as b:
                a.save(data,fmt,save_all=True,append_images=[b])
            result=self.upload_photo(task,data.getvalue(),"animation."+fmt.lower(),status=400)
            self.assertIn("单张静态",result["error"])
        with patch("weighing_photo._PHOTO_PIXELS",48*24-1):
            self.assertIn("6400 万",self.upload_photo(task,raw,status=400)["error"])
        with patch("weighing_photo._PHOTO_BYTES",len(raw)-1):
            self.assertIn("30 MB",self.upload_photo(task,raw,status=400)["error"])
        self.assertIn("另存为",self.upload_photo(task,b"bad data","pic.heic",status=400)["error"])
        self.assertEqual(self.get(f"/api/tasks/{task}/weighing-photo").data,raw)
        self.assertEqual(self.get(f"/api/tasks/{task}").json["weighing_photo"],first["weighing_photo"])

    def test_scanner_grayscale_keeps_contrast(self):
        task=self.ready()
        scan=io.BytesIO()
        pixels=struct.pack("<H",6000)*4096 + struct.pack("<H",57500)*4096
        with Image.frombytes("I;16",(128,64),pixels) as image:
            image.save(scan,format="TIFF")
        self.upload_photo(task,scan.getvalue(),"scale.tif")
        with Image.open(io.BytesIO(self.get(f"/api/tasks/{task}/weighing-photo").data)) as stored:
            self.assertLess(stored.getpixel((10,10))[0],30)
            self.assertGreater(stored.getpixel((10,50))[0],215)

    def test_unreceived_and_survey_are_excluded(self):
        t=self.make_order()
        self.upload_photo(t,picture(),status=400)
        self.act("receive",{"task":t},"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("update task set kind='环保调查' where id=?",(t,))
        self.upload_photo(t,picture(),status=404)
        self.get(f"/api/tasks/{t}/weighing-photo",status=404)
