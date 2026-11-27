"""PubChem preparation does not infer incomplete mappings or mask conflicts."""

import csv
import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from prepare_cas_pubchem import prepare, verify_md5


class PreparePubChemTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.identifiers = folder / "CID-Identifiers.tsv.gz"
        self.titles = folder / "CID-Title.gz"
        self.output = folder / "cas.csv.gz"

    def test_valid_ascii_pairs_join_titles_and_keep_multiple_cids(self):
        self.identifiers.write_bytes(gzip.compress(
            b"1\t50-00-0\tCAS\n1\t50-00-0\tCAS\n1\t71-43-2\tCAS\n"
            b"2\t50-00-0\tCAS\n2\t67-64-2\tCAS\n3\t64-17-5\tCAS\n"
            b"3\t67-64-1\tOther ID\n" + "3\t６７-６４-１\tCAS\n".encode("utf-8")
        ))
        self.titles.write_bytes(gzip.compress('1\tA, "quoted" name\n2\t物质二\n4\tOther\n'.encode("utf-8")))
        stats = prepare(self.identifiers, self.output, self.titles)
        self.assertEqual(stats, {
            "source_cas_rows": 7, "rejected_cas_rows": 2, "duplicate_rows": 1, "pairs": 4,
            "unique_cas": 3, "ambiguous_cas": 1, "pairs_missing_title": 1,
        })
        with gzip.open(self.output, "rt", encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), [
                ["50-00-0", "1", 'A, "quoted" name'], ["71-43-2", "1", 'A, "quoted" name'],
                ["50-00-0", "2", "物质二"], ["64-17-5", "3", ""],
            ])

    def test_preserves_prior_output_when_upstream_order_changes(self):
        self.identifiers.write_bytes(gzip.compress(b"1\t50-00-0\tCAS\n"))
        self.titles.write_bytes(gzip.compress(b"2\tTwo\n1\tOne\n"))
        self.output.write_bytes(b"previous result")
        with self.assertRaisesRegex(ValueError, "missing unique CID order"):
            prepare(self.identifiers, self.output, self.titles)
        self.assertEqual(self.output.read_bytes(), b"previous result")

    def test_invalid_or_overlong_titles_keep_the_reference_number(self):
        self.identifiers.write_bytes(gzip.compress(b"1\t50-00-0\tCAS\n2\t71-43-2\tCAS\n3\t64-17-5\tCAS\n"))
        self.titles.write_bytes(gzip.compress(b"1\t\xff\n2\t" + "字".encode("utf-8")*501 + b"\n3\t" + b"T"*500 + b"\n"))
        stats = prepare(self.identifiers, self.output, self.titles)
        self.assertEqual((stats["pairs"], stats["pairs_missing_title"]), (3, 2))
        with gzip.open(self.output, "rt", encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), [
                ["50-00-0", "1", ""], ["71-43-2", "2", ""], ["64-17-5", "3", "T"*500],
            ])

    def test_filtered_synonyms_are_bare_and_deduplicated_inside_cid(self):
        self.identifiers.write_bytes(gzip.compress(
            b"1\tName One\n1\t50-00-0\n1\t71-43-2\n1\tAnother name\n1\t50-00-0\n"
            b"1\tCAS 67-64-1\n1\t67-64-1 (CAS)\n1\t67-64-2\n"
            b"2\t50-00-0\r\n2\t 67-64-1 \n" + "2\t６７-６４-１\n".encode("utf-8") + b"2\t64-17-5"
        ))
        with patch("prepare_cas_pubchem.SYNONYM_BLOCK_BYTES", 17):
            stats = prepare(self.identifiers, self.output, filtered_synonyms=True)
        self.assertEqual(stats, {
            "source_cas_rows": 6, "rejected_cas_rows": 1, "duplicate_rows": 1, "pairs": 4,
            "unique_cas": 3, "ambiguous_cas": 1, "pairs_missing_title": 4,
        })
        with gzip.open(self.output, "rt", encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), [
                ["50-00-0", "1", ""], ["71-43-2", "1", ""], ["50-00-0", "2", ""], ["64-17-5", "2", ""],
            ])

    def test_official_checksum_must_match(self):
        self.identifiers.write_bytes(gzip.compress(b"1\t50-00-0\tCAS\n"))
        sidecar = self.identifiers.with_suffix(".gz.md5")
        checksum = hashlib.md5(self.identifiers.read_bytes(), usedforsecurity=False).hexdigest()
        sidecar.write_text(f"{checksum}  {self.identifiers.name}\n", encoding="ascii")
        self.assertEqual(verify_md5(self.identifiers, sidecar), checksum)
        sidecar.write_text(f"{'0'*32}  {self.identifiers.name}\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "MD5 mismatch"):
            verify_md5(self.identifiers, sidecar)
