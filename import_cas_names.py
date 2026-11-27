"""Apply PubChem title or synonym names by the already established CAS–CID mapping."""

import argparse
import gzip
import json
import os
import re
from datetime import datetime, timezone

from database import postgres


TITLE_SOURCE = "PubChem 官方标题"
SYNONYM_SOURCE = "PubChem 提交方同义名称"


def load_names(connection, prepared, snapshot, origin):
    label = TITLE_SOURCE if origin == "titles" else SYNONYM_SOURCE
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("select pg_advisory_xact_lock(27621118)")
        cursor.execute("set local work_mem='96MB'")
        cursor.execute("""create table if not exists chemical_pubchem_cid_name(
                           cid bigint primary key,title text not null,source text not null)""")
        cursor.execute("""create table if not exists chemical_pubchem_name_snapshot(
                           snapshot text primary key, imported_at timestamptz not null,counts jsonb not null)""")
        prior = cursor.execute("select counts from chemical_pubchem_name_snapshot where snapshot=%s",(snapshot,)).fetchone()
        if prior:
            return {**prior[0], "replayed": True}
        cursor.execute("""create temp table incoming_pubchem_names(cid bigint primary key,title text not null)
                          on commit drop""")
        with gzip.open(prepared,"rb") as stream, cursor.copy("copy incoming_pubchem_names from stdin with (format csv)") as copy:
            while block := stream.read(2 * 1024 * 1024):
                copy.write(block)
        count = cursor.execute("select count(*) from incoming_pubchem_names").fetchone()[0]
        if not count or cursor.execute("""select 1 from incoming_pubchem_names where cid<1
             or length(title) not between 1 and 500 or title ~ '[[:cntrl:]]' limit 1""").fetchone():
            raise ValueError("Prepared name file is empty or has invalid fields")
        cursor.execute("analyze incoming_pubchem_names")
        # The two PubChem snapshots can each be internally unambiguous while
        # disagreeing with each other. Check the union before naming any CAS.
        cursor.execute("""create temp table cas_bulk_ambiguous on commit drop as
            select cas from chemical_pubchem_mapping group by cas having count(*)>1""")
        cursor.execute("create unique index on cas_bulk_ambiguous(cas)")
        cursor.execute("analyze cas_bulk_ambiguous")
        marked = cursor.execute("""update chemical c set name='待核对 CAS '||c.cas
            from cas_bulk_ambiguous a,chemical_source s where c.cas=a.cas and c.cas=s.cas
            and s.source in ('PubChem','PubChem（提交方同义词）') and (c.name='PubChem CAS '||c.cas
            or exists(select 1 from chemical_name_source n where n.cas=c.cas and n.source in (%s,%s)))""",
            (TITLE_SOURCE,SYNONYM_SOURCE)).rowcount
        cursor.execute("""update chemical_source s set source='PubChem（多条映射待核对）',source_ref=''
            from cas_bulk_ambiguous a,chemical c where s.cas=a.cas and c.cas=a.cas
            and c.name='待核对 CAS '||c.cas and s.source in ('PubChem','PubChem（提交方同义词）')""")
        cursor.execute("""delete from chemical_name_source n using cas_bulk_ambiguous a,chemical c
            where n.cas=a.cas and c.cas=a.cas and c.name='待核对 CAS '||c.cas and n.source in (%s,%s)""",
            (TITLE_SOURCE,SYNONYM_SOURCE))
        cursor.execute("""insert into chemical_pubchem_cid_name as existing(cid,title,source)
            select cid,title,%s from incoming_pubchem_names on conflict(cid) do update
            set title=excluded.title,source=excluded.source
            where existing.source<>%s and excluded.source=%s""",(label,TITLE_SOURCE,TITLE_SOURCE))
        # Only the CID bound to the published CAS row may supply its display name.
        # Confirmed employee/imported names and multi-CID CAS stay separate.
        cursor.execute("""create temp table chosen_pubchem_names on commit drop as
            select c.cas,b.title,count(*) over (partition by lower(b.title)) as duplicates
            from chemical c join chemical_source s using(cas)
            join incoming_pubchem_names b on s.source_ref=b.cid::text
            left join chemical_name_source n using(cas)
            left join cas_bulk_ambiguous a on a.cas=c.cas
            where a.cas is null and s.source in ('PubChem','PubChem（提交方同义词）') and (
                (n.cas is null and c.name='PubChem CAS '||c.cas) or (n.source=%s and %s))""",
            (SYNONYM_SOURCE,origin=="titles"))
        cursor.execute("analyze chosen_pubchem_names")
        cursor.execute("""create temp table display_pubchem_names on commit drop as
            select c.cas,case when c.duplicates>1 or exists(
                select 1 from chemical e where lower(e.name)=lower(c.title) and e.cas<>c.cas
            ) then left(c.title,478)||' [CAS '||c.cas||']' else c.title end as display
            from chosen_pubchem_names c""")
        cursor.execute("analyze display_pubchem_names")
        updated = cursor.execute("""with changed as (
            update chemical c set name=p.display from display_pubchem_names p where p.cas=c.cas
            and c.name<>p.display
            and not exists(select 1 from chemical other where other.name=p.display and other.cas<>p.cas)
            returning c.cas
        ), confirmed as (
            select cas from changed union all
            select c.cas from chemical c join display_pubchem_names p on p.cas=c.cas and p.display=c.name
        ) insert into chemical_name_source(cas,source) select cas,%s from confirmed
            on conflict(cas) do update set source=excluded.source""",(label,)).rowcount
        report = dict(snapshot=snapshot, source=label, cids_loaded=count, names_updated=updated,
                      possibly_conflicting_names_marked=marked,replayed=False)
        cursor.execute("insert into chemical_pubchem_name_snapshot values(%s,%s,%s::jsonb)",
                       (snapshot,datetime.now(timezone.utc),json.dumps(report)))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared_gzip_csv")
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--origin", choices=("titles","synonyms"), required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,150}", args.snapshot):
        parser.error("Invalid snapshot identifier")
    url = os.environ.get("ENV_DATABASE_URL", "")
    if not postgres(url):
        parser.error("Set ENV_DATABASE_URL to the workbench PostgreSQL database")
    import psycopg

    with psycopg.connect(url) as connection:
        status = load_names(connection,args.prepared_gzip_csv,args.snapshot,args.origin)
    print(json.dumps(status,ensure_ascii=False))


if __name__ == "__main__":
    main()
