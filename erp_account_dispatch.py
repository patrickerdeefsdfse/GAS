"""Keep an ERP task's identity but start its SLA only when the supplier can act."""
import argparse
import json
import os
from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from core import audit, connect, notify, one, production_source_sql, rows
from erp_catalog import business_supplier_filter
from history import utc_now


ACTOR = "erp-account-dispatch"
# Same completion evidence as supplier_access.activation_available. A newly
# provisioned account that has never set its password cannot work on a task.
READY = """exists(select 1 from account a where a.supplier=t.supplier and a.role='supplier' and a.enabled=1
    and (exists(select 1 from supplier_login_device d where d.name=a.name)
      or exists(select 1 from audit h where h.actor=a.name and h.action in ('供应商邮箱激活','供应商找回密码'))))"""
PENDING = """t.kind='首次认证' and t.state='OPEN' and t.received is null
    and t.reason in ('ERP 自动发起物料认证','订单触发')
    and not exists(select 1 from task_submission b where b.task_id=t.id)
    and not exists(select 1 from task_activity a where a.task_id=t.id)"""
UNSENT = """not exists(select 1 from notice n where n.kind='任务下发' and n.ref=cast(t.id as text)
    and (n.recipient<>'' or n.status not in ('缺联系人','已关闭邮件推送')))"""


def enabled(db):
    return bool(one(db,"select 1 from erp_account_gate where singleton=1 and enabled=1"))


def candidates(db, where, *args):
    return rows(db,f"""select t.id,t.issued,t.due from task t where t.account_hold=0
        and {PENDING} and {production_source_sql('t')} and not {READY} and {UNSENT}
        and {where} order by t.id""",*args)


def hold(db, task):
    key=task["id"]
    blank=one(db,"select status from notice where kind='任务下发' and ref=? and recipient=''",str(key))
    db.execute("update task set account_hold=1,issued=null,due=null where id=?",(key,))
    if blank:
        db.execute("update notice set status='暂存待激活' where kind='任务下发' and ref=? and recipient=''",(str(key),))
    audit(db,ACTOR,"暂存自动认证",dict(task=key,issued=task["issued"],due=task["due"],
                                    notice=blank["status"] if blank else None))


def defer_if_needed(db, task_id):
    if not enabled(db):
        return False
    for task in candidates(db,"t.id=?",task_id):
        hold(db,task)
        return True
    return False


def enable(db, day):
    """Opt in atomically. Only reclaim untouched automatic requests from the specified day."""
    with db:
        db.execute("begin immediate")
        if enabled(db):
            return 0
        tasks=candidates(db,"t.issued=? and t.reason='ERP 自动发起物料认证'",day.isoformat())
        db.execute("""insert into erp_account_gate(singleton,enabled,enabled_at) values(1,1,?)
            on conflict(singleton) do update set enabled=1,enabled_at=excluded.enabled_at""",(utc_now(),))
        for task in tasks:
            hold(db,task)
        audit(db,ACTOR,"启用自动认证暂存",dict(day=day.isoformat(),count=len(tasks)))
        return len(tasks)


def release(db):
    """One bounded, serialized transaction for date changes and the normal notice outbox."""
    with db:
        db.execute("begin immediate")
        if not enabled(db):
            return 0
        tasks=rows(db,f"""select t.id,t.supplier,s.days from task t join sla s on s.kind=t.kind
            join supplier_master m on m.code=t.supplier
            join relation r on r.supplier=t.supplier and r.item=t.item and r.brand=t.brand and r.mpn=t.mpn
            where t.account_hold=1 and {PENDING} and {READY} and {production_source_sql('t')}
            and {business_supplier_filter('m',db)} and r.active=1 and coalesce(r.exempt,'')=''
            and not exists(select 1 from task x where x.id<>t.id and x.item=t.item and x.supplier=t.supplier
              and x.mpn=t.mpn and x.brand=t.brand and x.kind<>'环保调查'
              and (x.state in ('OPEN','REVIEW') or x.id>t.id))
            order by t.id limit 200""")
        today=datetime.now(ZoneInfo("Asia/Shanghai")).date()
        for task in tasks:
            key=task["id"]
            due=today+timedelta(days=task["days"])
            db.execute("update task set account_hold=0,issued=?,due=? where id=?",
                       (today.isoformat(),due.isoformat(),key))
            db.execute("""update notice set status='已补联系人' where kind='任务下发' and ref=?
                       and recipient='' and status='暂存待激活'""",(str(key),))
            notify(db,"任务下发",key,task["supplier"])
            audit(db,ACTOR,"自动认证正式下发",dict(task=key,issued=today.isoformat(),due=due.isoformat()))
        return len(tasks)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-for",type=date.fromisoformat,required=True)
    args=parser.parse_args()
    with closing(connect(os.environ["ENV_DATABASE_URL"])) as db:
        print(json.dumps({"held":enable(db,args.enable_for)}))
