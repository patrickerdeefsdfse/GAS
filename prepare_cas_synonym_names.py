"""Select exact PubChem depositor names for CAS-linked CIDs as a title fallback."""

import argparse
import csv
import gzip
import hashlib
import heapq
import json
import os
import re
import tempfile
import time
from itertools import groupby
from pathlib import Path

from prepare_cas_pubchem import integer_cid, verify_md5


_ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr
Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os
Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv
Ts Og D T""".split())
_FORMULA_TOKEN = re.compile(r"[A-Z][a-z]?|[0-9₀-₉₊₋]+|[.·()\[\]{}+−⁺⁻-]")
_PREFIXES = re.compile(
    r"^(?:CAS(?:RN)?|CID|SID|PUBCHEM|CHEBI|CHEMBL|SCHEMBL|DTXSID|DTXCID|UNII|EINECS|EC|EPA|MFCD|MOLPORT|"
    r"ZINC|AKOS|NCGC|NSC|DSSTOX|BRN|FEMA|CASWELL|MDL|QID|WIKIDATA|ENA|MCULE|ENAMINE|"
    r"BDBM|HMS|MLS|Tox21|FCH|STL|AID|HY|BIM|DT|AI3|AA|GTPL|SPECS|IDI|BBL|SRD)[ :_#./-]*(?:No\.?\s*)?[A-Z]?\d",
    re.IGNORECASE,
)
_TOKEN_CODE = re.compile(r"(?=.*[A-Z])(?=.*\d)[A-Z0-9./_:+-]+")
_NAME_LETTERS = re.compile(r"[^\W\d_]{4,}")
_LONG_NUMBER = re.compile(r"\d{4,}")
_REFERENCE = re.compile(r"https?://|www\.|inchikey|inchi=|catalog[ -]?(?:no|number)|tracking[ -]?number", re.IGNORECASE)
_GENERIC = {"unknown", "unnamed", "none", "null", "n/a", "organic", "compound", "chemical", "substance", "molecule", "mixture", "sample"}


def is_formula(name):
    compact = "".join(name.split())
    tokens = _FORMULA_TOKEN.findall(compact)
    return bool(tokens and "".join(tokens) == compact and all(not token[0].isalpha() or token in _ELEMENTS for token in tokens))


def candidate_name(raw):
    """Accept conservative name-shaped strings and retain the source text exactly."""
    try:
        name = raw.rstrip(b"\r\n").decode("utf-8")
    except UnicodeDecodeError:
        return None
    if (not 0 < len(name) <= 500 or name != name.strip() or not name.isprintable()
            or name.casefold() in _GENERIC or _REFERENCE.search(name) or _PREFIXES.match(name)
            or _TOKEN_CODE.fullmatch(name) or _LONG_NUMBER.search(name) or is_formula(name)):
        return None
    if _NAME_LETTERS.search(name) or sum("\u3400" <= character <= "\u9fff" for character in name) >= 2:
        return name
    return None


def target_cids(path):
    previous = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as source:
        for index, row in enumerate(csv.reader(source, strict=True), 1):
            if len(row) != 3:
                raise ValueError(f"Incorrect CAS input fields in {path.name}:{index}")
            cid = integer_cid(row[1], path, index)
            if cid < previous:
                raise ValueError(f"CAS input is missing CID order in {path.name}:{index}")
            if cid != previous:
                yield cid
                previous = cid


def prepare(source_path, output_path, cas_paths):
    if output_path.resolve() in {path.resolve() for path in (source_path, *cas_paths)}:
        raise ValueError("Output must not replace an input")
    requested = 0
    written = 0
    started = time.monotonic()
    primary = heapq.merge(*(target_cids(path) for path in cas_paths))
    targets = (cid for cid, _ in groupby(primary))

    def next_target():
        nonlocal requested
        cid = next(targets, None)
        requested += int(cid is not None)
        return cid

    descriptor, pending = tempfile.mkstemp(dir=output_path.parent, prefix=".pubchem-names-", suffix=".csv.gz.tmp")
    os.close(descriptor)
    try:
        with gzip.open(source_path, "rb") as source, gzip.open(pending, "wt", encoding="utf-8", newline="", compresslevel=3) as output:
            writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator="\n")
            desired = next_target()
            previous_token = b""
            previous_cid = 0
            accept = False
            for line, raw in enumerate(source, 1):
                token, separator, name = raw.partition(b"\t")
                if not separator:
                    raise ValueError(f"Invalid synonym record in {source_path.name}:{line}")
                if token != previous_token:
                    cid = integer_cid(token, source_path, line)
                    if cid <= previous_cid:
                        raise ValueError(f"Synonyms are missing CID order near CID {cid}")
                    previous_token, previous_cid = token, cid
                    while desired is not None and desired < cid:
                        desired = next_target()
                    if desired is None:
                        while source.read(4 * (1 << 20)):
                            pass
                        break
                    accept = desired == cid
                if accept and (title := candidate_name(name)):
                    writer.writerow((previous_cid, title))
                    written += 1
                    accept = False
                    desired = next_target()
            while desired is not None:
                desired = next_target()
        if not written:
            raise ValueError("No eligible PubChem depositor names were found")
        os.replace(pending, output_path)
    finally:
        Path(pending).unlink(missing_ok=True)
    with output_path.open("rb") as persisted:
        digest = hashlib.file_digest(persisted, "sha256").hexdigest()
    return {"source_kind": "filtered_depositor_names", "target_cids": requested, "named_cids": written,
            "untitled_cids": requested-written, "output_sha256": digest, "seconds": round(time.monotonic()-started, 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Official CID-Synonym-filtered.gz")
    parser.add_argument("output", type=Path, help="Output headerless CID,title CSV.gz")
    parser.add_argument("--source-md5", type=Path, required=True)
    parser.add_argument("--cas-csv", dest="cas_paths", type=Path, action="append", required=True,
                        help="CID-ordered CAS/CID/title CSV.gz from prepare_cas_pubchem.py")
    args = parser.parse_args()
    if args.output.resolve() == args.source_md5.resolve():
        parser.error("Output must not replace the official checksum")
    try:
        checksum = verify_md5(args.source, args.source_md5)
        result = prepare(args.source, args.output, args.cas_paths)
    except (EOFError, OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"PubChem synonym name preparation failed: {error}\n")
    print(json.dumps({**result, "source_md5": checksum}, sort_keys=True))


if __name__ == "__main__":
    main()
