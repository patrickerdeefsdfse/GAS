"""Filter title export to the known reference CID union."""

import csv
import gzip
import tempfile
import unittest
from pathlib import Path

from prepare_cas_titles import prepare_titles


class PrepareCasTitlesTest(unittest.TestCase):
    def test_titles_are_sorted_and_in_scope_and_skip_unusable(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            first, second = folder / "annotations.gz", folder / "synonyms.gz"
            source, output = folder / "titles.gz", folder / "names.csv.gz"
            first.write_bytes(gzip.compress(
                b'"50-00-0","1",""\n"71-43-2","5",""\n"64-17-5","9",""\n"64-17-5","10",""\n"64-17-5","11",""\n'
            ))
            second.write_bytes(gzip.compress(b'"50-00-0","1",""\n"67-64-1","3",""\n'))
            source.write_bytes(gzip.compress(
                b'1\t One, "name" \n2\tUnreferenced\n3\t\xff\n5\tFive\n10\t'
                + 'Word\u2028separator\n'.encode("utf-8") + b'11\t\tControl\n'
            ))
            result = prepare_titles(source, [first, second], output)
            self.assertEqual(result, {"cas_source_pairs": 7, "referenced_cids": 6, "named_cids": 2,
                                      "missing_titles": 4, "unusable_titles": 3})
            with gzip.open(output, "rt", encoding="utf-8", newline="") as stream:
                self.assertEqual(list(csv.reader(stream)), [["1", ' One, "name" '], ["5", "Five"]])

    def test_invalid_official_order_keeps_existing_prepared_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            first = folder / "annotations.gz"
            source, output = folder / "titles.gz", folder / "names.csv.gz"
            first.write_bytes(gzip.compress(b'"50-00-0","1",""\n'))
            source.write_bytes(gzip.compress(b'1\tOne\n1\tAnother name\n'))
            output.write_bytes(b"previous")
            with self.assertRaisesRegex(ValueError, "missing unique CID order"):
                prepare_titles(source, [first], output)
            self.assertEqual(output.read_bytes(), b"previous")
