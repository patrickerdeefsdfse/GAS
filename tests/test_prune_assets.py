"""Exercise only synthetic release trees. Production paths must never be used."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploy import prune_assets as tool
from deploy import release_inventory as inventory


class AssetPreview(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.now=time.time()+45*inventory.DAY
        static=self.root/"static"
        self.bundle=static/"bundle"
        self.bundle.mkdir(parents=True)
        self.enterContext(patch.object(inventory,"OWNER_UID",self.root.stat().st_uid))
        self.enterContext(patch.object(inventory,"STATIC",static))
        self.enterContext(patch.object(inventory,"STAGING",self.root))
        self.stage=self.root/"gpm-system-release-ABCDEFGH"
        self.stage.mkdir()
        current=self.make("current",{"index-aaaaaaaa.js":"current"})
        previous=self.make("previous",{"index-bbbbbbbb.js":"previous"})
        old=self.make("old",{"index-cccccccc.js":"old","lazy-dddddddd.css":"lazy",
            "recent-eeeeeeee.js":"import './lazy-dddddddd.css'","style-ffffffff.css":"stale"})
        recent=self.bundle/"recent-eeeeeeee.js"
        os.utime(recent,(self.now-inventory.DAY,)*2)
        (self.bundle/"own-gggggggg.js").write_bytes(b"unowned")
        self.args=SimpleNamespace(current=current,previous=previous,retired=[old],days=30)

    def make(self,label,files):
        html=('/assets/bundle/'+next(iter(files))).encode()
        if label=="current":
            (self.bundle.parent/"index.html").write_bytes(html)
        for name,text in files.items():
            (self.bundle/name).write_bytes(text.encode())
        record=self.root/(label+".json")
        record.write_text(json.dumps(dict(format=1,index=tool.sha(html),
                          assets={n:tool.sha(v.encode()) for n,v in files.items()})))
        return record

    def test_preview_only_retired_and_unchanged_files_keep_lazy_chunks(self):
        with patch.object(inventory,"mounts",return_value=set()),patch.object(tool.time,"time",return_value=self.now), \
                patch.object(tool,"apply") as apply, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tool.main(["--current",str(self.args.current),"--previous",str(self.args.previous),
                                        "--retired",str(self.args.retired[0])]),0)
            apply.assert_not_called()
        preview=json.loads(out.getvalue())
        self.assertEqual(preview["mode"],"dry-run")
        self.assertEqual(preview["staging_report_only"],[self.stage.name])
        self.assertEqual(preview["assets"]["eligible"],["index-cccccccc.js","style-ffffffff.css"])
        self.assertTrue(self.stage.exists() and (self.bundle/"style-ffffffff.css").exists())
        (self.bundle/"style-ffffffff.css").write_text("modified")
        updated=tool.plan(self.args,set(),self.now)
        self.assertNotEqual(preview["assets"]["fingerprint"],updated["fingerprint"])
        self.assertEqual(updated["eligible"],["index-cccccccc.js"])
        self.args.retired=[]
        self.assertEqual(tool.plan(self.args,set(),self.now)["eligible"],[])

    def test_bad_or_missing_manifests_mount_and_stale_entry_skip(self):
        for path in (self.bundle,self.bundle/"style-ffffffff.css",self.args.previous):
            with self.assertRaises(inventory.Uncertain):
                tool.plan(self.args,{path},self.now)
        for key,value in (("previous",None),("previous",self.args.current),("days",6)):
            with patch.object(self.args,key,value),self.assertRaises(inventory.Uncertain):
                tool.plan(self.args,set(),self.now)
        (self.bundle.parent/"index.html").write_text("changed")
        with self.assertRaises(inventory.Uncertain):
            tool.plan(self.args,set(),self.now)

    def test_linked_or_incomplete_assets_rejected(self):
        alias=self.bundle/"alias-hhhhhhhh.js"
        try:
            os.link(self.bundle/"index-cccccccc.js",alias)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(inventory.Uncertain):
            tool.plan(self.args,set(),self.now)


@unittest.skipUnless(shutil.which("node"),"Node unavailable")
class OfflineLocalBuild(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.front=self.tmp/"repo/frontend"
        self.static=self.tmp/"repo/static"
        self.modules=self.front/"node_modules/vite"
        self.modules.mkdir(parents=True)
        shutil.copyfile(Path(__file__).resolve().parents[1]/"frontend/build.js",self.front/"build.js")
        (self.front/"package.json").write_text('{"type":"module"}')
        (self.modules/"package.json").write_text('{"type":"module","exports":"./index.js"}')
        (self.modules/"index.js").write_text("""
            import {mkdirSync,writeFileSync} from 'node:fs';
            export function build({build:{outDir,emptyOutDir}}) {
              if(emptyOutDir!==false)throw Error('unexpected emptyOutDir');
              const name='index-'+process.env.GPM_BUILD_TEST_KEY+'.js';
              mkdirSync(outDir+'/bundle',{recursive:true});
              writeFileSync(outDir+'/index.html','/assets/bundle/'+name);
              writeFileSync(outDir+'/bundle/'+name,'compiled');
            }
        """)

    def build(self,key,*arguments,ok=True):
        run=subprocess.run(["node","build.js",*arguments],cwd=self.front,capture_output=True,
                           env={**os.environ,"GPM_BUILD_TEST_KEY":key},timeout=15)
        self.assertEqual(run.returncode==0,ok,run.stderr[:250])
        return run.stdout

    def test_only_previous_graph_cleaned_and_isolated_outdir_never_cleaned(self):
        self.build("aaaaaaaa")
        self.assertEqual(json.loads(self.build("", "--manifest-only",str(self.static))),
                         json.loads((self.front/"bundle-manifest.json").read_text()))
        own=self.static/"bundle/notes-cccccccc.js"
        own.write_bytes(b"mine")
        self.build("bbbbbbbb")
        self.assertFalse((self.static/"bundle/index-aaaaaaaa.js").exists())
        self.assertEqual(own.read_bytes(),b"mine")
        edited=self.static/"bundle/index-bbbbbbbb.js"
        edited.write_bytes(b"changed")
        self.build("dddddddd")
        self.assertEqual(edited.read_bytes(),b"changed")
        before=(self.front/"bundle-manifest.json").read_bytes()
        output=self.tmp/"outside"
        self.build("eeeeeeee","--outDir",str(output))
        self.build("ffffffff","--outDir",str(output),ok=False)
        self.build("ffffffff","--outDir",str(self.static),ok=False)
        self.assertTrue((output/"bundle/index-eeeeeeee.js").exists())
        self.assertTrue((output/"bundle-manifest.json").exists())
        self.assertEqual(before,(self.front/"bundle-manifest.json").read_bytes())
