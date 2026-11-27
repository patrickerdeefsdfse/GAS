"""Match an attributed bilingual CAS release to the existing dictionary."""
import argparse
import csv
import gzip
import json
import os
import re

from workflow import cas_ok


def apply_labels(connection, path, apply, *, missing_chinese_only=False):
    with connection.transaction(), connection.cursor() as cur:
        cur.execute("select pg_advisory_xact_lock(27621118)")
        cur.execute("""create temporary table incoming_labels (
            cas text primary key, zh text not null, en text not null, source text not null) on commit drop""")
        total = 0
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream, cur.copy(
                "copy incoming_labels(cas,zh,en,source) from stdin") as copy:
            reader = csv.DictReader(stream, strict=True)
            if reader.fieldnames != ["cas", "zh", "en", "source"]:
                raise ValueError("Unexpected columns")
            for rec in reader:
                cas, zh, en, source = (rec[k] for k in reader.fieldnames)
                if (not cas.isascii() or not cas_ok(cas) or not re.search(r"[\u3400-\u9fff]", zh)
                        or not re.search("[A-Za-z]", en) or re.search(r"[\u3400-\u9fff]", en)
                        or not all(x and len(x) <= 500 and x.isprintable() for x in (zh,en,source))):
                    raise ValueError(f"Invalid label at line {reader.line_num}")
                copy.write_row((cas,zh,en,source))
                total += 1
        if not total:
            raise ValueError("Empty file")
        cur.execute("analyze incoming_labels")
        matched, protected = cur.execute("""select count(*),count(*) filter(where l.source='员工核对')
            from incoming_labels i join chemical c using(cas) left join chemical_labels l using(cas)""").fetchone()
        if missing_chinese_only:
            updated = fill_missing_chinese(cur)
        else:
            # Keep established internal names while adding the other language.
            updated = cur.execute("""insert into chemical_labels as old(cas,name_zh,name_en,source)
            select i.cas,
                case when (s.source is null or s.source='员工新增') and c.name ~ '[一-鿿]' and
                     c.name not like '待核对 CAS %%' then c.name else i.zh end,
                case when (s.source is null or s.source='员工新增') and c.name ~ '[A-Za-z]' and
                     c.name !~ '[一-鿿]' and c.name not like 'PubChem CAS %%' then c.name else i.en end,
                i.source from incoming_labels i join chemical c using(cas) left join chemical_source s using(cas)
            on conflict(cas) do update set name_zh=excluded.name_zh, name_en=excluded.name_en,source=excluded.source
            where old.source<>'员工核对' and (old.name_zh,old.name_en,old.source)
                  is distinct from (excluded.name_zh,excluded.name_en,excluded.source)""").rowcount
        report = {"public_rows":total,"matched":matched,"outside_existing_dictionary":total-matched,
                  "employee_reviewed":protected,"changed":updated,"committed":apply}
        if not apply:
            from psycopg import Rollback
            # psycopg suppresses Rollback on leaving the transaction. Preserve
            # counts so callers can compare dry-run and committed results.
            raise Rollback
    return report


def fill_missing_chinese(cursor):
    return cursor.execute("""insert into chemical_labels as old(cas,name_zh,name_en,source)
        select i.cas,i.zh,'',i.source from incoming_labels i
        join chemical c using(cas) left join chemical_labels l using(cas)
        where coalesce(btrim(l.name_zh),'')=''
          and (c.name !~ '[一-鿿㐀-䶿]' or c.name='待核对 CAS '||c.cas)
        on conflict(cas) do update set name_zh=excluded.name_zh,
            source=case when old.source=excluded.source or coalesce(btrim(old.source),'')=''
                        then excluded.source else excluded.source||' / '||old.source end
        where coalesce(btrim(old.name_zh),'')=''""").rowcount


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_gz")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--missing-chinese-only", action="store_true")
    args = parser.parse_args()
    import psycopg
    with psycopg.connect(os.environ["ENV_DATABASE_URL"]) as db:
        print(json.dumps(apply_labels(db, args.input_gz, args.apply,
                                     missing_chinese_only=args.missing_chinese_only), ensure_ascii=False))
