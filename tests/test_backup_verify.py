"""A complete backup must contain every immutable report from its DB snapshot."""
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

spec=importlib.util.spec_from_file_location('verify_originals',Path(__file__).parents[1]/'deploy/verify_originals.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BackupOriginalsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.original=b'%PDF-1.7\nSYNTHETIC-BACKUP-TEST\n%%EOF'
        self.sha=hashlib.sha256(self.original).hexdigest()
        self.target=self.root/self.sha[:2]/(self.sha+'.pdf')
        self.target.parent.mkdir()
        self.target.write_bytes(self.original)

    def snapshot(self,data='\\N',sha=None):
        return io.StringIO('COPY public.evidence (id, sha, data) FROM stdin;\n1\t'+(sha or self.sha)+'\t'+data+'\n\\.\n')

    def test_complete_file_and_legacy_inline_references_validate(self):
        self.assertEqual(module.verify(self.root,self.snapshot()),dict(report_references=1,verified_files=1,verified_inline=0))
        self.assertEqual(module.verify(self.root,self.snapshot('\\\\x'))['verified_inline'],0)
        self.target.unlink()
        result=module.verify(self.root,self.snapshot('\\\\x'+self.original.hex()))
        self.assertEqual(result,dict(report_references=1,verified_files=0,verified_inline=1))

    def test_missing_or_corrupt_original_cannot_report_complete(self):
        self.target.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError,'摘要'): module.verify(self.root,self.snapshot())
        self.target.unlink()
        with self.assertRaisesRegex(ValueError,'缺失'): module.verify(self.root,self.snapshot())

    def test_corrupt_inline_and_truncated_or_missing_snapshot_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'摘要'): module.verify(self.root,self.snapshot('\\\\x'+b'changed'.hex()))
        for dump in ('','COPY public.evidence (id, sha, data) FROM stdin;\n'):
            with self.assertRaises(ValueError): module.verify(self.root,io.StringIO(dump))

    def test_empty_snapshot_is_valid_without_reports(self):
        result=module.verify(self.root,io.StringIO('COPY public.evidence (id, sha, data) FROM stdin;\n\\.\n'))
        self.assertEqual(result['report_references'],0)

    def test_empty_report_index_does_not_hide_missing_attachment_directory(self):
        empty=io.StringIO('COPY public.evidence (id, sha, data) FROM stdin;\n\\.\n')
        with self.assertRaisesRegex(ValueError,'附件目录'):
            module.verify(self.root/'missing',empty)

    def indexes(self, *, exclude=None, data=None, drafts=None):
        blocks = {
            "evidence": self.snapshot(data or '\\N').read(),
            "material_file_version": 'COPY public.material_file_version (version, sha, filename) FROM stdin;\n'
                f'1\t{self.sha}\tfirst.pdf\n2\t\tfirst.pdf\n\\.\n',
            "material_staged_pdf": 'COPY "public"."material_staged_pdf" ("sha", actor) FROM stdin;\n'
                f'{self.sha}\tdemo\n\\.\n',
            "rohs_claim_review": 'COPY public.rohs_claim_review (basis_sha, substance) FROM stdin;\n'
                f'{self.sha}\tPb\n\tCd\n\\.\n',
            "rohs_clause_review_config": 'COPY public.rohs_clause_review_config (code, basis_sha) FROM stdin;\n'
                f'7(a)\t{self.sha}\n8\t\n\\.\n',
        }
        if drafts is not None:
            copy_text=json.dumps(drafts,ensure_ascii=False,indent=2).replace("\\","\\\\").replace("\n","\\n")
            blocks["material_draft_form"]=f'COPY public.material_draft_form (fields) FROM stdin;\n{copy_text}\n\\.\n'
        return ''.join(block for name,block in blocks.items() if name!=exclude)

    def test_all_file_indexes_accept_reused_content_and_removed_versions(self):
        dump=self.indexes()
        result=module.verify(self.root,io.StringIO(dump),strict=True)
        self.assertEqual(result["verified_files"],1)
        self.assertEqual(result["report_references"],1)
        self.assertEqual(result["references_by_table"],{
            "evidence":1,"material_file_version":1,"material_staged_pdf":1,
            "rohs_claim_review":1,"rohs_clause_review_config":1,
        })
        empty=''.join(line for line in dump.splitlines(keepends=True) if line.startswith(('COPY ','\\.')))
        result=module.verify(self.root,io.StringIO(empty),strict=True)
        self.assertEqual(sum(result["references_by_table"].values()),0)

    def test_each_independent_table_is_required_and_missing_hash_fails(self):
        for name in ("material_file_version","material_staged_pdf","rohs_claim_review","rohs_clause_review_config"):
            with self.subTest(table=name):
                dump=self.indexes(exclude=name)
                with self.assertRaisesRegex(ValueError,name):
                    module.verify(self.root,io.StringIO(dump),strict=True)
                block=next(part for part in self.indexes().split('\\.\n') if name in part)+'\\.\n'
                for change in (block.replace(self.sha,"0"*64),block.replace(self.sha,"not-a-sha"),block[:-3],
                               block.replace("sha","other"),block+block):
                    with self.assertRaisesRegex(ValueError,name):
                        module.verify(self.root,io.StringIO(dump+change),strict=True)

    def test_inline_report_does_not_mask_missing_supplement_or_staging_reference(self):
        self.target.unlink()
        dump=self.indexes(data='\\\\x'+self.original.hex())
        with self.assertRaisesRegex(ValueError,"material_file_version.*缺失"):
            module.verify(self.root,io.StringIO(dump),strict=True)
        self.target.with_suffix('.pending').write_bytes(self.original)
        with self.assertRaisesRegex(ValueError,"缺失"):
            module.verify(self.root,io.StringIO(dump),strict=True)

    def test_draft_file_index_checks_only_real_files_not_cached_metadata(self):
        record={"_files":{"MSDS":{"sha":self.sha,"filename":'报告 "Demo"\\test\n含制表\t.pdf'}},
                "components":[{"original_sha":"0"*64}],"reports":{"TEST":{"reading":{"source_sha":"1"*64}}}}
        dump=self.indexes(drafts=record)
        result=module.verify(self.root,io.StringIO(dump),strict=True,drafts=True)
        self.assertEqual(result["references_by_table"]["material_draft_form"],1)
        for bad in (self.indexes(),self.indexes(drafts={"_files":{"MSDS":{}}}),
                    self.indexes(drafts={"_files":{"TEST":{"sha":"0"*64}}})):
            with self.assertRaises(ValueError):
                module.verify(self.root,io.StringIO(bad),strict=True,drafts=True)

    def test_command_rejects_an_evidence_only_stream_in_strict_mode(self):
        args=[sys.executable,"-B","-X","utf8",module.__file__,"--strict","--drafts",str(self.root)]
        run=lambda text:subprocess.run(args,input=text,encoding="utf-8",capture_output=True)
        result=run(self.indexes(drafts={}))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)["references_by_table"]["material_draft_form"],0)
        result=run(self.snapshot().read())
        self.assertNotEqual(result.returncode,0)
        self.assertNotIn(self.sha,result.stderr)
