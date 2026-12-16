"""Validate immutable originals against the COPY rows of the exact pg_dump snapshot.

Use --strict for evidence + attachment versions + staged files + both exemption
tables. Add --drafts when restoring material_draft_form too. These checks never
consult the live database, which may already have advanced since pg_dump.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


_INDEXES = {
    "evidence": {"sha", "data"},
    "material_file_version": {"sha"},
    "material_staged_pdf": {"sha"},
    "rohs_claim_review": {"basis_sha"},
    "rohs_clause_review_config": {"basis_sha"},
}
_DRAFTS = "material_draft_form"
_HEADER = re.compile(r'COPY (?:"public"|public)\.(?:"(\w+)"|(\w+)) \(([^)]+)\) FROM stdin;')
_DIGEST = re.compile('[a-f0-9]{64}')
_COPY_ESCAPES = {"\\":"\\", "n":"\n", "r":"\r", "t":"\t", "b":"\b", "f":"\f", "v":"\v"}


def _draft_references(fields):
    # Undo only COPY's escaping layer. JSON's own escapes and UTF-8 names
    # must remain intact. Component lineage and AI cache hashes aren't files.
    text = re.sub(r"\\([\\nrtbfv])", lambda m: _COPY_ESCAPES[m[1]], fields)
    try:
        files = json.loads(text).get("_files", {})
        return [entry["sha"] for entry in files.values()]
    except (AttributeError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("草稿附件索引无法读取") from None


def verify(attachments, dump_lines, *, strict=False, drafts=False):
    root=Path(attachments)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("备份附件目录不存在或不是独立目录")
    available=set()
    for path in root.rglob('*.pdf'):
        digest=path.stem
        if (path.is_symlink() or path.parent.is_symlink() or not path.is_file() or not _DIGEST.fullmatch(digest)
                or path.relative_to(root).as_posix()!=digest[:2]+'/'+digest+'.pdf'):
            raise ValueError('备份包含不符合原件归档规则的文件')
        with path.open('rb') as stream:
            actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if actual!=digest:
            raise ValueError('备份原件内容与归档摘要不一致')
        available.add(digest)
    expected = dict(_INDEXES) if strict else {"evidence": _INDEXES["evidence"]}
    if drafts:
        expected[_DRAFTS] = {"fields"}
    counts = {}
    inline = 0
    table = None

    def check_file(source, digest):
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError(f"{source} 附件摘要无效")
        if digest not in available:
            raise ValueError(f"{source} 数据库备份引用的原件缺失")
        counts[source] += 1

    for raw in dump_lines:
        line=raw.rstrip('\r\n')
        if table is None:
            match=_HEADER.fullmatch(line)
            if match:
                name=match[1] or match[2]
                if name not in expected:
                    continue
                if name in counts:
                    raise ValueError(f"{name} 备份索引重复")
                columns=[part.strip().strip('"') for part in match[3].split(',')]
                if not expected[name] <= set(columns) or len(columns)!=len(set(columns)):
                    raise ValueError(f"{name} 备份索引字段不完整")
                table=name
                counts[name]=0
            continue
        if line=='\\.':
            table=None
            continue
        fields=line.split('\t')
        if len(fields)!=len(columns): raise ValueError('备份报告索引格式不完整')
        row=dict(zip(columns,fields))
        if table == _DRAFTS:
            for digest in _draft_references(row["fields"]):
                check_file(table, digest)
            continue
        if table != "evidence":
            digest=row["sha"] if "sha" in expected[table] else row["basis_sha"]
            # Removed file versions and exemptions without a document use ''.
            # Older versions with a digest must remain independently readable.
            if digest or table == "material_staged_pdf":
                check_file(table, digest)
            continue
        digest=row['sha']
        if not _DIGEST.fullmatch(digest): raise ValueError('备份报告摘要无效')
        data=row['data']
        original=None
        if data!='\\N':
            if not data.startswith('\\\\x'): raise ValueError('备份内嵌原件格式无效')
            try: original=bytes.fromhex(data[3:])
            except ValueError: raise ValueError('备份内嵌原件格式无效') from None
        if original:
            if hashlib.sha256(original).hexdigest()!=digest: raise ValueError('备份内嵌原件摘要不一致')
            inline+=1
        elif digest not in available:
            raise ValueError('数据库备份引用的报告原件缺失')
        counts[table]+=1
    missing=sorted(expected.keys()-counts.keys())
    if table is not None or missing:
        raise ValueError('未能读取完整的备份报告索引：'+(table or ', '.join(missing)))
    result=dict(report_references=counts["evidence"],verified_files=len(available),verified_inline=inline)
    if strict or drafts:
        result["references_by_table"]=counts
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict",action="store_true",help="require all five original indexes")
    parser.add_argument("--drafts",action="store_true",help="also check saved draft files")
    parser.add_argument("attachments")
    args=parser.parse_args()
    try:
        result=verify(args.attachments,sys.stdin,strict=args.strict,drafts=args.drafts)
    except (OSError,ValueError) as error:
        print(str(error),file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(result))
