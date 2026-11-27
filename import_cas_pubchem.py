"""Load a verified, prepared PubChem CAS snapshot into PostgreSQL."""

import argparse
import gzip
import json
import os
import re
from datetime import datetime, timezone

from database import postgres


def load_snapshot(connection, path, snapshot, origin="annotations"):
    """Publish atomically. Existing employee/controlled records and aliases win."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("select pg_advisory_xact_lock(27621118)")
        cursor.execute("set local work_mem='96MB'")
        cursor.execute("""create table if not exists chemical_pubchem_mapping(
            cas text not null,cid bigint not null,title text,origin text not null,primary key(cas,cid))""")
        cursor.execute("""create table if not exists chemical_pubchem_snapshot(
            snapshot text primary key, imported_at timestamptz not null, counts jsonb not null)""")
        previous = cursor.execute("select counts from chemical_pubchem_snapshot where snapshot=%s", (snapshot,)).fetchone()
        if previous:
            return {**previous[0], "replayed": True}
        cursor.execute("""create temp table pubchem_batch(cas text not null,cid bigint not null,title text)
                          on commit drop""")
        with gzip.open(path, "rb") as reader, cursor.copy(
            "copy pubchem_batch(cas,cid,title) from stdin with (format csv, force_null(title))"
        ) as copy:
            while data := reader.read(2 * 1024 * 1024):
                copy.write(data)
        invalid = cursor.execute("""select 1 from pubchem_batch where cid < 1
            or cas !~ '^[1-9][0-9]{1,6}-[0-9]{2}-[0-9]$'
            or length(title)>500 limit 1""").fetchone()
        if invalid:
            raise ValueError("Prepared PubChem file contains an invalid CAS, CID, or title")
        cursor.execute("analyze pubchem_batch")
        cursor.execute("""create temp table pubchem_selected on commit drop as
            select cas, count(distinct cid) as hits,min(cid) as cid,min(nullif(title,'')) as title
            from pubchem_batch group by cas""")
        cas_count, ambiguous, with_title = cursor.execute("""select count(*),count(*) filter (where hits>1),
            count(*) filter (where hits=1 and title is not null) from pubchem_selected""").fetchone()
        if not cas_count:
            raise ValueError("Prepared PubChem file contains no CAS records")
        cursor.execute("create unique index on pubchem_selected(cas)")
        cursor.execute("analyze pubchem_selected")
        mappings = cursor.execute("""insert into chemical_pubchem_mapping(cas,cid,title,origin)
            select cas,cid,nullif(title,''),%s from pubchem_batch on conflict(cas,cid) do nothing""",(origin,)).rowcount
        if with_title:
            cursor.execute("""update chemical_pubchem_mapping m set title=b.title from pubchem_batch b
                where m.cas=b.cas and m.cid=b.cid and nullif(m.title,'') is null and b.title is not null""")
        added = insert_catalog(cursor, origin, """case when hits>1 then '待核对 CAS '||cas
            when title is null then 'PubChem CAS '||cas else title end""")
        # If two different CAS records share a deposited title, preserve the CAS
        # identity and reserve the original title in the raw mapping table.
        added += insert_catalog(cursor, origin, "'PubChem CAS '||cas")
        missing = cursor.execute("""select count(*) from pubchem_selected p
            where not exists(select 1 from chemical c where c.cas=p.cas)""").fetchone()[0]
        if missing:
            raise ValueError(f"{missing} CAS rows could not be represented without a name conflict")
        enriched = 0
        if with_title:
            enriched = cursor.execute("""update chemical c set name=left(p.title,478)||' [CAS '||p.cas||']'
                from pubchem_selected p join chemical_source s on s.cas=p.cas
                where c.cas=p.cas and p.hits=1 and p.title is not null
                and s.source in ('PubChem','PubChem（提交方同义词）')
                and c.name='PubChem CAS '||p.cas and not exists(select 1 from chemical other
                    where other.name=left(p.title,478)||' [CAS '||p.cas||']' and other.cas<>p.cas)""").rowcount
        count = cursor.execute("select count(*) from chemical where cas <> '/'").fetchone()[0]
        report = dict(snapshot=snapshot, origin=origin, distinct_cas=cas_count, ambiguous_cas=ambiguous, titled_cas=with_title,
                      new_mappings=mappings, inserted=added, existing=cas_count-added, names_enriched=enriched,
                      catalog_count=count, replayed=False)
        cursor.execute("insert into chemical_pubchem_snapshot values(%s,%s,%s::jsonb)",
                       (snapshot, datetime.now(timezone.utc), json.dumps(report)))
    return report


def insert_catalog(cursor, origin, names):
    # names is one of the two literal SQL expressions in load_snapshot.
    return cursor.execute(f"""with inserted as (
        insert into chemical(cas,name) select cas,{names} from pubchem_selected p
        where not exists(select 1 from chemical c where c.cas=p.cas)
        order by cas on conflict do nothing returning cas
    ) insert into chemical_source(cas,source,source_ref)
        select c.cas,case when p.hits>1 then 'PubChem（多条映射待核对）' else %s end,
               case when p.hits>1 then '' else p.cid::text end
        from inserted c join pubchem_selected p using(cas)""",
        ("PubChem（提交方同义词）" if origin=="synonyms" else "PubChem",)).rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared_gzip_csv")
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--origin", choices=("annotations","synonyms"), default="annotations")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,150}", args.snapshot):
        parser.error("Invalid snapshot identifier")
    url = os.environ.get("ENV_DATABASE_URL", "")
    if not postgres(url):
        parser.error("Set ENV_DATABASE_URL to the workbench PostgreSQL database")
    import psycopg

    with psycopg.connect(url) as connection:
        report = load_snapshot(connection, args.prepared_gzip_csv, args.snapshot, args.origin)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
