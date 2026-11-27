"""Validate original files against their names and the exact pg_dump snapshot."""
import hashlib
import json
import re
import sys
from pathlib import Path


def verify(attachments, dump_lines):
    root=Path(attachments)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("备份附件目录不存在或不是独立目录")
    available=set()
    for path in root.rglob('*.pdf'):
        digest=path.stem
        if (path.is_symlink() or path.parent.is_symlink() or not re.fullmatch('[a-f0-9]{64}',digest)
                or path.relative_to(root).as_posix()!=digest[:2]+'/'+digest+'.pdf'):
            raise ValueError('备份包含不符合原件归档规则的文件')
        with path.open('rb') as stream:
            actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if actual!=digest:
            raise ValueError('备份原件内容与归档摘要不一致')
        available.add(digest)
    columns=None
    found=False
    references=inline=0
    for raw in dump_lines:
        line=raw.rstrip('\r\n')
        if columns is None:
            match=re.fullmatch(r'COPY [\w".]+\."?evidence"? \(([^)]+)\) FROM stdin;',line)
            if match:
                columns=[part.strip().strip('"') for part in match[1].split(',')]
                if not {'sha','data'}<=set(columns): raise ValueError('备份报告索引字段不完整')
                found=True
            continue
        if line=='\\.':
            columns=None
            continue
        fields=line.split('\t')
        if len(fields)!=len(columns): raise ValueError('备份报告索引格式不完整')
        row=dict(zip(columns,fields))
        digest=row['sha']
        if not re.fullmatch('[a-f0-9]{64}',digest): raise ValueError('备份报告摘要无效')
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
        references+=1
    if not found or columns is not None: raise ValueError('未能读取完整的备份报告索引')
    return dict(report_references=references,verified_files=len(available),verified_inline=inline)


if __name__=='__main__':
    try:
        result=verify(sys.argv[1],sys.stdin)
    except (OSError,ValueError) as error:
        print(str(error),file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(result))
