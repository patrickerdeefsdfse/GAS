"""Allocate the next homogeneous material identifier inside the material save transaction."""
from datetime import datetime, timezone
import re
from zoneinfo import ZoneInfo

from core import require

DAILY_NUMBER=re.compile(r"MAT-[0-9]{12}\Z")


def next_material_number(db, instant=None):
    current=instant if instant is not None else datetime.now(timezone.utc)
    day=current.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    prefix="MAT-"+day
    created=db.execute("""insert into material_daily_counter(business_day,last_number) values(?,0)
                          on conflict(business_day) do nothing""",(day,)).rowcount
    if created:
        # Retain any preexisting identifiers supplied by older clients or imports.
        existing=db.execute("select id from material where id>=? and id<=? and length(id)=?",
                            (prefix+"0000",prefix+"9999",len(prefix)+4))
        largest=max((int(row[0][-4:]) for row in existing if DAILY_NUMBER.fullmatch(row[0])),default=0)
        if largest:
            db.execute("update material_daily_counter set last_number=? where business_day=?",(largest,day))
    result=db.execute("""update material_daily_counter set last_number=last_number+1
                         where business_day=? and last_number<9999 returning last_number""",(day,)).fetchone()
    require(result is not None,"北京时间当天的 9999 个均质材料编号已全部用完，请次日再保存。")
    return f"{prefix}{result[0]:04d}"
