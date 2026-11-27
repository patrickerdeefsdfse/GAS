"""Supplement unlabelled PubChem CAS with traceable English names; retain source CID conflicts."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

from prepare_cas_synonym_names import candidate_name
from substances import CATALOG_IDENTIFIER
from workflow import cas_ok


# Mirror the workbench's display check, including historical CAS-disambiguation suffixes.
REGISTRY = (r'^([0-9-]+|(CID|CHEMBL|DTXSID|DTXCID|NSC|SCHEMBL|CHEBI|CHEMIDPLUS|UNII|EINECS|EC|MFCD|AKOS|ZINC|CHEMSPIDER|BRN)'
            r'[[:space:]:#_-]*[0-9-]+|[A-Z]{14}-[A-Z]{10}-[A-Z]|CAS[[:space:]]*[0-9-]+|UNII-[A-Z0-9]{10})( \[CAS [0-9-]+\])?$')
ELIGIBLE = """s.source in ('PubChem','PubChem（提交方同义词）','PubChem（多条映射待核对）') and
    (c.name='待核对 CAS '||c.cas or c.name='PubChem CAS '||c.cas or c.name ~* %s)"""
EPA = 'US EPA DSSTox 2021r1'
EPA_DECEMBER = 'US EPA DSSTox 2025-12'
EPA_DECEMBER_TABLE = 'DSSTox_CCD_dump_12092025/DSSToxCCDdump.csv'
TSCA = 'US EPA TSCA 2026-07'
TSCA_TABLE = 'TSCAINV_072026.csv'
SYNONYM = 'PubChem 提交方同义名称'
DSSTOX = re.compile(r'DTXSID[0-9]{7,10}')
CHEBI = 'EMBL-EBI ChEBI (CC BY 4.0)'
CHEBI_ID = re.compile(r'CHEBI:[1-9][0-9]+')


def export_targets(connection, dest):
    with connection.transaction(), connection.cursor() as cur:
        cur.execute('set transaction read only')
        # Retain only public catalog identifiers. Suppress CID inference for ambiguous rows.
        sql = """select c.cas,case when s.source_ref ~ '^[1-9][0-9]{0,14}$' then s.source_ref else '' end
                 from chemical c join chemical_source s using(cas) where """ + ELIGIBLE
        with dest.open('wb') as out, cur.copy('copy (' + sql + ') to stdout with (format csv)', (REGISTRY,)) as copy:
            for block in copy:
                out.write(block)


def valid_english(name):
    return (0 < len(name) <= 500 and name == name.strip() and name.isprintable()
            and re.search(r'[A-Za-z]{2}', name) and not re.search(r'[\u3400-\u9fff\ufffd]', name)
            and not CATALOG_IDENTIFIER.fullmatch(name) and not re.fullmatch('UNII-[A-Z0-9]{10}', name, re.I))


def tsca_names(path, targets):
    names, conflicts = {}, set()
    with ZipFile(path) as archive, archive.open(TSCA_TABLE) as source:
        reader = csv.DictReader(io.TextIOWrapper(source, encoding='ascii', newline=''), strict=True)
        if not {'CASRN','casregno','ChemName'}.issubset(reader.fieldnames or ()):
            raise ValueError('Missing TSCA CAS or chemical name columns')
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError('Malformed TSCA source row')
            cas, name = row['CASRN'].strip(), row['ChemName'].strip()
            if cas not in targets or cas.replace('-','') != row['casregno'].strip():
                continue
            if names.setdefault(cas, name) != name:
                conflicts.add(cas)
    return {cas:(name,TSCA,cas) for cas,name in names.items()
            if cas not in conflicts and valid_english(name)}, len(conflicts)


def dsstox_december(path, targets):
    names, conflicts = {}, set()
    row_count = 0
    with ZipFile(path) as archive, archive.open(EPA_DECEMBER_TABLE) as source:
        reader = csv.DictReader(io.TextIOWrapper(source, encoding='utf-8-sig', newline=''), strict=True)
        if not {'CASRN','DTXSID','PREFERRED_NAME','IUPAC_NAME'}.issubset(reader.fieldnames or ()):
            raise ValueError('Missing DSSTox CAS, DTXSID or name columns')
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError('Malformed DSSTox source row')
            row_count += 1
            cas = row['CASRN'].strip()
            if cas not in targets:
                continue
            name = row['PREFERRED_NAME'].strip()
            if not valid_english(name):
                name = row['IUPAC_NAME'].strip()
            candidate = (name, EPA_DECEMBER, row['DTXSID'].strip())
            if names.setdefault(cas,candidate) != candidate:
                conflicts.add(cas)
    return {cas:value for cas,value in names.items()
            if cas not in conflicts and valid_english(value[0]) and DSSTOX.fullmatch(value[2])}, row_count, conflicts


def write_prepared(names, output):
    descriptor, pending = tempfile.mkstemp(dir=output.parent, prefix='.english-', suffix='.tmp')
    os.close(descriptor)
    try:
        with gzip.open(pending,'wt',encoding='utf-8',newline='') as dest:
            writer = csv.writer(dest, quoting=csv.QUOTE_ALL, lineterminator='\n')
            for cas in sorted(names):
                writer.writerow((cas,*names[cas]))
        os.replace(pending,output)
    finally:
        Path(pending).unlink(missing_ok=True)


def build_chebi_delta(target_path, prepared, accessions, compounds, output):
    if output.resolve() in {path.resolve() for path in (target_path,prepared,accessions,compounds)}:
        raise ValueError('Output must not replace an input')
    with target_path.open(encoding='utf-8-sig', newline='') as source:
        targets = {cas for cas,_ in csv.reader(source,strict=True) if cas.isascii() and cas_ok(cas)}
    with gzip.open(prepared,'rt',encoding='utf-8',newline='') as source:
        targets.difference_update(row[0] for row in csv.reader(source,strict=True))
    matches, checked = defaultdict(set), defaultdict(set)
    with gzip.open(accessions,'rt',encoding='utf-8',newline='') as source:
        for row in csv.DictReader(source,delimiter='\t',strict=True):
            cas, compound = row['accession_number'], row['compound_id']
            if row['type']=='CAS' and row['status_id']!='7' and cas in targets:
                matches[cas].add(compound)
                if row['status_id']=='1':
                    checked[cas].add(compound)
    by_compound = defaultdict(list)
    for cas, compounds_matched in matches.items():
        if len(compounds_matched)==1 and compounds_matched==checked[cas]:
            by_compound[next(iter(compounds_matched))].append(cas)
    chosen = {}
    with gzip.open(compounds,'rt',encoding='utf-8',newline='') as source:
        for row in csv.DictReader(source,delimiter='\t',strict=True):
            name, accession = row['ascii_name'].strip() or row['name'].strip(), row['chebi_accession']
            if (row['id'] in by_compound and row['status_id'] in ('1','3') and row['stars']=='3'
                    and not row['parent_id'] and valid_english(name) and CHEBI_ID.fullmatch(accession)):
                for cas in by_compound[row['id']]:
                    chosen[cas] = (name, CHEBI, accession)
    write_prepared(chosen,output)
    return {'remaining_targets':len(targets),'cross_reference_hits':len(matches),'additional_english':len(chosen)}


def build_delta(target_path, prepared, dsstox, output):
    if output.resolve() in {path.resolve() for path in (target_path,prepared,dsstox)}:
        raise ValueError('Output must not replace an input')
    with target_path.open(encoding='utf-8-sig', newline='') as source:
        targets = {cas for cas,_ in csv.reader(source,strict=True) if cas.isascii() and cas_ok(cas)}
    with gzip.open(prepared,'rt',encoding='utf-8',newline='') as source:
        prior = {cas: (name,origin) for cas,name,origin,_ in csv.reader(source,strict=True)}
    december_names, rows, conflicts = dsstox_december(dsstox,targets)
    delta = {cas:value for cas,value in december_names.items() if cas not in prior}
    write_prepared(delta,output)
    return dict(targets=len(targets), source_catalog_rows=rows, source_target_matches=len(december_names),
                source_conflicts=len(conflicts), additional_english=len(delta),
                prior_dsstox_absent=sum(cas not in december_names for cas,(_,origin) in prior.items() if origin==EPA))


def prepare(target_path, dsstox_path, synonyms_path, output, tsca_path=None):
    if output.resolve() in {path.resolve() for path in (target_path, dsstox_path, synonyms_path, tsca_path) if path}:
        raise ValueError('Output must not replace an input')
    with target_path.open(encoding='utf-8-sig', newline='') as src:
        targets = {}
        for cas, cid in csv.reader(src, strict=True):
            if not cas.isascii() or not cas_ok(cas) or cas in targets or (cid and not re.fullmatch(r'[1-9][0-9]{0,14}', cid)):
                raise ValueError('Invalid or duplicate CAS target')
            targets[cas] = cid
    if not targets:
        raise ValueError('No CAS targets')
    chosen = {}
    conflicted = set()
    source_rows = 0
    # DSSTox sometimes publishes NOCAS identifiers. Exact matching to the checksummed targets excludes these.
    # Multiple DTXSIDs or different preferred names for a CAS require review, even if one name looks usable.
    with dsstox_path.open(encoding='utf-8-sig', newline='') as src:
        reader = csv.DictReader(src, strict=True)
        if not {'dtxsid','casrn','preferredName'}.issubset(reader.fieldnames or ()):
            raise ValueError('Missing DSSTox identifiers or preferred-name columns')
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError('Malformed DSSTox source row')
            source_rows += 1
            cas = row['casrn'].strip()
            if cas in targets:
                candidate = (row['preferredName'].strip(), EPA, row['dtxsid'].strip())
                if chosen.setdefault(cas,candidate) != candidate:
                    conflicted.add(cas)
    for cas in list(chosen):
        name, _, sid = chosen[cas]
        if cas in conflicted or not DSSTOX.fullmatch(sid) or not valid_english(name):
            del chosen[cas]
    epa_count = len(chosen)
    tsca_count, tsca_conflicts = 0, 0
    if tsca_path:
        tsca, tsca_conflicts = tsca_names(tsca_path, targets)
        for cas, candidate in tsca.items():
            if cas not in chosen:
                chosen[cas] = candidate
                tsca_count += 1
    by_cid = {}
    for cas,cid in targets.items():
        if cid and cas not in chosen and cas not in conflicted:
            by_cid.setdefault(cid, []).append(cas)
    with gzip.open(synonyms_path, 'rt', encoding='utf-8', newline='') as src:
        previous = 0
        for cid,name in csv.reader(src,strict=True):
            current = int(cid)
            if current <= previous:
                raise ValueError('Expected unique, increasing CIDs in prepared PubChem names')
            previous = current
            if cid in by_cid and valid_english(name) and candidate_name(name.encode('utf-8')):
                for cas in by_cid[cid]:
                    chosen[cas] = (name, SYNONYM, cid)
    write_prepared(chosen,output)
    return dict(targets=len(targets), epa_source_rows=source_rows, epa_exact_names=epa_count,
                tsca_exact_names=tsca_count, pubchem_synonyms=len(chosen)-epa_count-tsca_count,
                unresolved=len(targets)-len(chosen), epa_conflicts=len(conflicted), tsca_conflicts=tsca_conflicts)


def apply(connection, prepared):
    with connection.transaction(), connection.cursor() as cur:
        cur.execute('select pg_advisory_xact_lock(27621118)')
        cur.execute('create temp table incoming_english(cas text primary key, name text not null, source text not null, ref text not null) on commit drop')
        with gzip.open(prepared,'rt',encoding='utf-8',newline='') as src, cur.copy('copy incoming_english from stdin') as copy:
            for cas,name,source,ref in csv.reader(src,strict=True):
                if not (cas.isascii() and cas_ok(cas) and valid_english(name) and (
                    (source in (EPA,EPA_DECEMBER) and DSSTOX.fullmatch(ref)) or (source==TSCA and ref==cas) or
                    (source==SYNONYM and re.fullmatch(r'[1-9][0-9]{0,14}',ref)) or
                    (source==CHEBI and CHEBI_ID.fullmatch(ref)))):
                    raise ValueError('Prepared English name or source identifier is invalid')
                copy.write_row((cas,name,source,ref))
        cur.execute('analyze incoming_english')
        # No edit of the canonical names, the CID mapping, or any existing explicit employee/official labels.
        # Re-check the live dictionary and the full mapping at commit time, in case a snapshot changed after export.
        result = cur.execute("""insert into chemical_labels(cas,name_zh,name_en,source)
            select i.cas,'',i.name,i.source||' · '||i.ref from incoming_english i
            join chemical c on c.cas=i.cas join chemical_source s on s.cas=i.cas
            where """ + ELIGIBLE + """ and (i.source in (%s,%s,%s,%s) or (
                i.source=%s and s.source_ref=i.ref
                and exists(select 1 from chemical_pubchem_mapping m where m.cas=i.cas and m.cid::text=i.ref)
                and not exists(select 1 from chemical_pubchem_mapping m where m.cas=i.cas and m.cid::text<>i.ref)))
            on conflict(cas) do nothing""", (REGISTRY,EPA,EPA_DECEMBER,TSCA,CHEBI,SYNONYM)).rowcount
        return {'inserted':result,'prepared':cur.execute('select count(*) from incoming_english').fetchone()[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cli = parser.add_subparsers(dest='op',required=True)
    cli.add_parser('targets').add_argument('csv',type=Path)
    build = cli.add_parser('prepare')
    for arg in ('targets','dsstox','synonyms','output'):
        build.add_argument(arg,type=Path)
    build.add_argument('--tsca',type=Path)
    delta = cli.add_parser('prepare-delta')
    for arg in ('targets','prepared','dsstox','output'):
        delta.add_argument(arg,type=Path)
    chebi = cli.add_parser('prepare-chebi')
    for arg in ('targets','prepared','accessions','compounds','output'):
        chebi.add_argument(arg,type=Path)
    publish = cli.add_parser('apply')
    publish.add_argument('prepared',type=Path)
    publish.add_argument('--sha256',required=True)
    args = parser.parse_args()
    if args.op=='prepare':
        print(json.dumps(prepare(args.targets,args.dsstox,args.synonyms,args.output,args.tsca)))
        return
    if args.op=='prepare-delta':
        print(json.dumps(build_delta(args.targets,args.prepared,args.dsstox,args.output)))
        return
    if args.op=='prepare-chebi':
        print(json.dumps(build_chebi_delta(args.targets,args.prepared,args.accessions,args.compounds,args.output)))
        return
    import psycopg
    with psycopg.connect(os.environ['ENV_DATABASE_URL']) as conn:
        if args.op=='targets':
            export_targets(conn,args.csv)
        else:
            with args.prepared.open('rb') as src:
                if hashlib.file_digest(src,'sha256').hexdigest()!=args.sha256.lower():
                    raise ValueError('Prepared name bundle checksum mismatch')
            print(json.dumps(apply(conn,args.prepared)))


if __name__=='__main__':
    main()
