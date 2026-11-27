"""Prepare COPY CSV from the official PubChem Compound/Extras files."""

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import tempfile
from contextlib import closing
from itertools import groupby
from pathlib import Path

from workflow import cas_ok


CAS_SYNONYM_ROW = re.compile(rb"^([0-9]{1,15})\t([1-9][0-9]{1,6}-[0-9]{2}-[0-9])\r?$", re.MULTILINE)
SYNONYM_BLOCK_BYTES = 4 * (1 << 20)
TITLE_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def verify_md5(path, sidecar):
    """Match the upstream MD5 manifest for this public download."""
    fields = sidecar.read_text(encoding="ascii").split(maxsplit=1)
    if not fields or not re.fullmatch(r"[0-9a-fA-F]{32}", fields[0]):
        raise ValueError(f"Invalid official MD5 manifest: {sidecar.name}")
    expected = fields[0].lower()
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, lambda: hashlib.md5(usedforsecurity=False)).hexdigest()
    if actual != expected:
        raise ValueError(f"MD5 mismatch: {path.name}")
    return actual


def integer_cid(token, label, line):
    if not token.isdigit() or not (0 < len(token) <= 15):
        raise ValueError(f"Invalid CID in {label}:{line}")
    cid = int(token)
    if cid < 1:
        raise ValueError(f"Invalid CID in {label}:{line}")
    return cid


def annotation_rows(stream):
    for raw in stream:
        fields = raw.rstrip(b"\r\n").split(b"\t", maxsplit=2)
        if len(fields) == 3 and fields[2] == b"CAS":
            yield fields[0], fields[1]


def synonym_rows(stream):
    """Find bare CAS values without calling Python once for every synonym."""
    pending = b""
    while block := stream.read(SYNONYM_BLOCK_BYTES):
        data = pending + block
        end = data.rfind(b"\n") + 1
        pending = data[end:]
        if len(pending) > SYNONYM_BLOCK_BYTES:
            raise ValueError("Unusually long PubChem synonym row")
        for match in CAS_SYNONYM_ROW.finditer(data, 0, end):
            yield match.groups()
    if match := CAS_SYNONYM_ROW.fullmatch(pending):
        yield match.groups()


def identifiers(path, stats, filtered_synonyms):
    """Yield CAS annotations or bare depositor synonyms in numeric CID order."""
    previous = 0
    with gzip.open(path, "rb") as stream:
        records = synonym_rows(stream) if filtered_synonyms else annotation_rows(stream)
        for line, (token, candidate) in enumerate(records, 1):
            stats["source_cas_rows"] += 1
            cid = integer_cid(token, path.name, line)
            if cid < previous:
                raise ValueError(f"CAS identifiers are missing CID order in {path.name} near CID {cid}")
            previous = cid
            cas = candidate.decode("ascii", errors="replace")
            if not cas.isascii() or not cas_ok(cas):
                stats["rejected_cas_rows"] += 1
                continue
            yield cid, cas


def title_rows(stream, label):
    """Retain bytes until a title is needed for a matching CID."""
    previous = 0
    for line, raw in enumerate(stream, 1):
        token, separator, name = raw.partition(b"\t")
        if not separator:
            raise ValueError(f"Invalid title row in {label}:{line}")
        cid = integer_cid(token, label, line)
        if cid <= previous:
            raise ValueError(f"Titles are missing unique CID order in {label}:{line}")
        previous = cid
        yield cid, name.rstrip(b"\r\n")


def titles(path):
    if path is None:
        return
    with gzip.open(path, "rb") as stream:
        yield from title_rows(stream, path.name)


def usable_title(raw):
    try:
        title = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return title if len(title) <= 500 and not TITLE_CONTROL.search(title) and title.strip() else ""


def prepare(identifier_path, output_path, title_path=None, filtered_synonyms=False):
    sources = [identifier_path.resolve()]
    if title_path:
        sources.append(title_path.resolve())
    if output_path.resolve() in sources:
        raise ValueError("The output must be separate from the official source files")
    stats = {"source_cas_rows": 0, "rejected_cas_rows": 0, "duplicate_rows": 0, "pairs": 0,
             "unique_cas": 0, "ambiguous_cas": 0, "pairs_missing_title": 0}
    # Track the first CID per CAS as compact integers; zero marks a conflict.
    first_cid = {}
    descriptor, pending = tempfile.mkstemp(dir=output_path.parent, prefix=".pubchem-cas-", suffix=".csv.gz.tmp")
    os.close(descriptor)
    try:
        with gzip.open(pending, "wt", encoding="utf-8", newline="", compresslevel=3) as stream, \
                closing(titles(title_path)) as title_rows:
            writer = csv.writer(stream, quoting=csv.QUOTE_ALL, lineterminator="\n")
            current = next(title_rows, None)
            for cid, rows in groupby(identifiers(identifier_path, stats, filtered_synonyms), key=lambda row: row[0]):
                while current and current[0] < cid:
                    current = next(title_rows, None)
                title = usable_title(current[1]) if current and current[0] == cid else ""
                seen = set()
                for _, cas in rows:
                    if cas in seen:
                        stats["duplicate_rows"] += 1
                        continue
                    seen.add(cas)
                    writer.writerow((cas, cid, title))
                    stats["pairs"] += 1
                    stats["pairs_missing_title"] += int(not title)
                    cas_number = int(cas.replace("-", ""))
                    prior = first_cid.setdefault(cas_number, cid)
                    if prior not in (0, cid):
                        first_cid[cas_number] = 0
                        stats["ambiguous_cas"] += 1
            # Drain remaining rows to catch a truncated or unordered title file.
            for _ in title_rows:
                pass
        stats["unique_cas"] = len(first_cid)
        if not stats["pairs"]:
            raise ValueError("No valid PubChem CAS mappings were found")
        os.replace(pending, output_path)
    finally:
        Path(pending).unlink(missing_ok=True)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identifiers", type=Path, help="Official CID-Identifiers.tsv.gz, or CID-Synonym-filtered.gz in synonym mode")
    parser.add_argument("output", type=Path, help="Output CSV.gz without a header (cas,cid,title)")
    parser.add_argument("--titles", type=Path, help="Official CID-Title.gz; omit to keep titles empty")
    parser.add_argument("--filtered-synonyms", action="store_true", help="Prepare a separate CAS snapshot from filtered depositor synonyms")
    checksums = parser.add_mutually_exclusive_group()
    checksums.add_argument("--identifier-md5", type=Path, help="Official checksum sidecar for identifiers")
    checksums.add_argument("--synonym-md5", type=Path, help="Official checksum sidecar for filtered synonyms")
    parser.add_argument("--title-md5", type=Path, help="Official checksum sidecar for titles")
    args = parser.parse_args()
    if args.title_md5 and not args.titles:
        parser.error("--title-md5 requires --titles")
    if args.identifier_md5 and args.filtered_synonyms:
        parser.error("use --synonym-md5 with --filtered-synonyms")
    if args.synonym_md5 and not args.filtered_synonyms:
        parser.error("--synonym-md5 requires --filtered-synonyms")
    try:
        hashes = {key: verify_md5(path, md5) for key, path, md5 in (
            ("identifier_md5", args.identifiers, args.identifier_md5),
            ("synonym_md5", args.identifiers, args.synonym_md5),
            ("title_md5", args.titles, args.title_md5),
        ) if md5}
        stats = prepare(args.identifiers, args.output, args.titles, args.filtered_synonyms)
    except (EOFError, OSError, ValueError) as error:
        parser.exit(1, f"PubChem preparation failed: {error}\n")
    print(json.dumps({**stats, **hashes,
                      "source_kind": "filtered_depositor_synonyms" if args.filtered_synonyms else "cas_annotations"},
                     sort_keys=True))


if __name__ == "__main__":
    main()
