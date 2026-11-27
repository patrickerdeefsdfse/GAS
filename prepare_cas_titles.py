"""Extract official PubChem compound titles for CAS snapshot compound IDs."""

import argparse
import csv
import gzip
import hashlib
import json
import os
import tempfile
from pathlib import Path

from prepare_cas_pubchem import titles, usable_title, verify_md5


def reference_cids(snapshots):
    cids = set()
    pairs = 0
    for snapshot in snapshots:
        with gzip.open(snapshot, "rt", encoding="utf-8", newline="") as stream:
            for line, record in enumerate(csv.reader(stream, strict=True), 1):
                if len(record) != 3:
                    raise ValueError(f"Invalid prepared CAS row in {snapshot.name}:{line}")
                cid = record[1]
                if not cid.isascii() or not cid.isdecimal() or len(cid) > 15 or int(cid) < 1:
                    raise ValueError(f"Invalid prepared CID in {snapshot.name}:{line}")
                cids.add(int(cid))
                pairs += 1
    if not cids:
        raise ValueError("No PubChem compound IDs in the supplied CAS snapshots")
    return cids, pairs


def prepare_titles(title_path, snapshots, output_path):
    protected = {title_path.resolve(), *(snapshot.resolve() for snapshot in snapshots)}
    if output_path.resolve() in protected:
        raise ValueError("The output must be separate from the source files")
    return write_reference_titles(titles(title_path), snapshots, output_path)


def write_reference_titles(source_rows, snapshots, output_path):
    """Write an atomic title supplement after consuming a checked source."""
    remaining, pairs = reference_cids(snapshots)
    referenced = len(remaining)
    unusable = 0
    descriptor, pending = tempfile.mkstemp(dir=output_path.parent, prefix=".pubchem-titles-", suffix=".csv.gz.tmp")
    os.close(descriptor)
    try:
        with gzip.open(pending, "wt", encoding="utf-8", newline="", compresslevel=3) as stream:
            writer = csv.writer(stream, quoting=csv.QUOTE_ALL, lineterminator="\n")
            for cid, raw in source_rows:
                if cid not in remaining:
                    continue
                title = usable_title(raw)
                if title:
                    writer.writerow((cid, title))
                    remaining.remove(cid)
                else:
                    unusable += 1
        named = referenced - len(remaining)
        if not named:
            raise ValueError("No usable official titles for the supplied CAS snapshots")
        os.replace(pending, output_path)
    finally:
        Path(pending).unlink(missing_ok=True)
    return {"cas_source_pairs": pairs, "referenced_cids": referenced, "named_cids": named,
            "missing_titles": len(remaining), "unusable_titles": unusable}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("titles", type=Path, help="Official CID-Title.gz")
    parser.add_argument("output", type=Path, help="Output CSV.gz without a header (cid,title)")
    parser.add_argument("snapshots", nargs="+", type=Path, help="Prepared CAS snapshots CSV.gz (cas,cid,title)")
    parser.add_argument("--title-md5", type=Path, required=True, help="Official title checksum sidecar")
    args = parser.parse_args()
    try:
        official_md5 = verify_md5(args.titles, args.title_md5)
        stats = prepare_titles(args.titles, args.snapshots, args.output)
        with args.output.open("rb") as stream:
            prepared_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    except (csv.Error, EOFError, OSError, ValueError) as error:
        parser.exit(1, f"PubChem title preparation failed: {error}\n")
    print(json.dumps({**stats, "title_md5": official_md5, "prepared_sha256": prepared_sha256,
                      "prepared_bytes": args.output.stat().st_size}, sort_keys=True))


if __name__ == "__main__":
    main()
