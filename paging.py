"""Numbered pages for append-only logs, preserving existing cursor clients."""
from core import one, require, rows


def page_number(raw, cursor):
    if raw is None:
        return 1
    require(not cursor and isinstance(raw,str) and raw.isascii() and raw.isdecimal()
            and len(raw)<=9 and 1<=int(raw)<=100_000_000, "页码无效")
    return int(raw)


def log_page(db, columns, source, key, conditions, params, limit, page, through, cursor):
    """Anchor later pages to the first page's largest ID so new events cannot shift rows.

    columns, source, key, and conditions are internal SQL fragments; query values are bound.
    Existing unnumbered reads (including exports) skip the count.
    """
    number=page_number(page,cursor)
    where=" where "+" and ".join(conditions) if conditions else ""
    args=list(params)
    extra={}
    if through is not None:
        require(page is not None and isinstance(through,str) and through.isascii() and through.isdecimal()
                and len(through)<=19 and 0<int(through)<2**63,"翻页范围无效")
    if page is not None:
        if through is None:
            through=one(db,f"select max({key}) as id from {source}")["id"]
        if through is not None:
            where+=(" and " if where else " where ")+key+"<=?"
            args.append(int(through))
        total=one(db,f"select count(*) as n from {source}"+where,*args)["n"]
        number=min(number,max(1,(total+limit-1)//limit))
        extra=dict(page=number,page_size=limit,total=total,through=str(through) if through is not None else None)
    sql=f"select {columns} from {source}"+where+f" order by {key} desc limit ? offset ?"
    return rows(db,sql,*args,limit+1,(number-1)*limit),extra
