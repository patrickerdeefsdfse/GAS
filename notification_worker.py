"""Generate due reminders and deliver queued supplier notifications."""
import hashlib
import logging
import os
import smtplib
import ssl
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage

from core import active_reports_due, business_mail_contacts, generate_reminders, notify, one, reminder_policy, rows
from database import connect


LOG = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))


class SendFailure(Exception):
    def __init__(self, message, *, permanent=False, uncertain=False, transport=False):
        super().__init__(message)
        self.permanent = permanent
        self.uncertain = uncertain
        self.transport = transport


def mailbox(address):
    if any(c in address for c in "\r\n"):
        raise ValueError("邮件地址格式无效")
    try:
        parsed = Address(addr_spec=address)
    except (HeaderParseError, ValueError):
        raise ValueError("邮件地址格式无效") from None
    if not parsed.username or not parsed.domain:
        raise ValueError("邮件地址格式无效")
    return parsed.addr_spec


class SmtpSender:
    def __init__(self, env):
        self.host = env["ENV_SMTP_HOST"]
        self.origin = mailbox(env["ENV_SMTP_FROM"])
        self.security = env.get("ENV_SMTP_SECURITY", "starttls")
        if self.security not in ("ssl", "starttls", "plain"):
            raise ValueError("ENV_SMTP_SECURITY 应为 starttls、ssl 或 plain")
        default_ports = {"ssl": 465, "plain": 25, "starttls": 587}
        self.port = int(env.get("ENV_SMTP_PORT", default_ports[self.security]))
        self.user = env.get("ENV_SMTP_USER")
        self.password = env.get("ENV_SMTP_PASSWORD")
        if not 1 <= self.port <= 65535 or bool(self.user) != bool(self.password):
            raise ValueError("请检查邮件端口与认证配置")
        if self.user and self.security == "plain":
            raise ValueError("邮件认证需要启用 TLS")

    def __call__(self, notice):
        try:
            recipient = mailbox(notice["recipient"])
        except ValueError as e:
            raise SendFailure(str(e), permanent=True) from e
        msg = EmailMessage()
        msg["From"], msg["To"] = self.origin, recipient
        msg["Subject"] = "环保工作台 · " + notice["kind"]
        key = "\x00".join((self.origin, recipient, notice["kind"], notice["ref"]))
        msg["Message-ID"] = "<" + hashlib.sha256(key.encode()).hexdigest() + "@" + self.origin.rsplit("@", 1)[1] + ">"
        msg.set_content(notice["body"])
        client = None
        sending = False
        try:
            if self.security == "ssl":
                client = smtplib.SMTP_SSL(self.host, self.port, timeout=15, context=ssl.create_default_context())
            else:
                client = smtplib.SMTP(self.host, self.port, timeout=15)
                if self.security == "starttls":
                    client.starttls(context=ssl.create_default_context())
            if self.user:
                client.login(self.user, self.password)
            sending = True
            client.send_message(msg, from_addr=self.origin, to_addrs=[recipient])
        except smtplib.SMTPRecipientsRefused as e:
            code = next(iter(e.recipients.values()))[0]
            raise SendFailure(f"SMTP 收件地址拒收 {code}", permanent=code >= 500) from e
        except smtplib.SMTPResponseException as e:
            # A negative SMTP response has a known outcome; auth/relay settings can be fixed.
            raise SendFailure(f"SMTP {type(e).__name__} {e.smtp_code}",
                              permanent=sending and e.smtp_code >= 500, transport=not sending) from e
        except (OSError, smtplib.SMTPException) as e:
            raise SendFailure(f"SMTP {type(e).__name__}", uncertain=sending, transport=not sending) from e
        finally:
            if client is not None:
                with suppress(OSError, smtplib.SMTPException):
                    client.quit()
                with suppress(OSError, smtplib.SMTPException):
                    client.close()

    def check(self):
        options={"timeout":6}
        cls=smtplib.SMTP
        if self.security=="ssl":
            cls=smtplib.SMTP_SSL
            options["context"]=ssl.create_default_context()
        with cls(self.host,self.port,**options) as client:
            if self.security=="starttls":
                client.starttls(context=ssl.create_default_context())
            if self.user:
                client.login(self.user,self.password)
            if client.noop()[0]!=250:
                raise ValueError("邮件服务器未通过连接自检")


def notice_owners(db,notices):
    """Resolve only the displayed batch. Report and task ids use different namespaces."""
    groups={"task":{},"evidence":{}}
    for notice in notices:
        key=notice["ref"].partition("@")[0]
        if key.isdecimal() and len(key)<=18:
            records=groups["evidence" if notice["kind"]=="报告更新" else "task"]
            records.setdefault(int(key),[]).append(notice)
    for table,targets in groups.items():
        if not targets:
            continue
        marks=",".join("?" for _ in targets)
        sql="select id,supplier from task where id in" if table=="task" else (
            "select e.id,m.supplier from evidence e join material m on m.id=e.material where e.id in")
        for found in rows(db,sql+" ("+marks+")",*targets):
            for notice in targets[found["id"]]:
                notice["supplier"]=found["supplier"]


def source(db, notice, today):
    """Only send reminders still actionable for the supplier at delivery time."""
    kind = notice["kind"]
    ref, _, dated = notice["ref"].partition("@")
    if not ref.isdecimal() or (kind not in ("任务下发","任务退回") and dated != today.isoformat()
                               and notice["status"]!="待重试"):
        return None
    if kind in ("任务下发", "任务退回", "认证催办", "调查催办"):
        task = one(db, """select t.*,b.title as survey_title from task t left join survey_task s on s.task_id=t.id
                          left join survey_batch b on b.id=s.batch_id where t.id=? and t.state='OPEN'
                          and not exists(select 1 from supplier_master m where m.code=t.supplier and m.active=0)""", int(ref))
        if not task:
            return None
        if kind == "任务下发":
            if task["received"]:
                return None
            action = "请登录环保工作台签收任务。"
        elif kind == "任务退回":
            if one(db, """select 1 from notice where kind='任务退回'
                          and ref like ? and ref>? limit 1""", ref+"@%", notice["ref"]):
                return None
            action = "审核已退回，请登录环保工作台查看原因并补充反馈。"
        else:
            policy = reminder_policy(db,"task")
            cutoff = (today + timedelta(days=policy["lead_days"])).isoformat()
            if not policy["enabled"] or not task["due"] or task["due"] > cutoff or (task["issued"] and task["issued"] >= today.isoformat()):
                return None
            action = f"截止日期 {task['due']}。请在环保工作台办理任务。"
        subject = f"环保调查《{task['survey_title']}》" if task["survey_title"] else f"料号 {task['item']} 的{task['kind']}"
        return task["supplier"], f"{task['supplier']}，{subject}任务 #{ref}。{action}"
    if kind == "报告更新":
        policy = reminder_policy(db,"report")
        if not policy["enabled"]:
            return None
        cutoff = (today + timedelta(days=policy["lead_days"])).isoformat()
        reports = active_reports_due(db, today.isoformat(), cutoff, report_id=int(ref))
        if reports:
            report = reports[0]
            kind_name = "RoHS" if report["kind"] == "TEST" else report["kind"]
            body = (f"{report['supplier']}，材料 {report['material']} 的 {kind_name} 报告 "
                    f"{report['number']} 失效日期：{report['expires']}。请在环保工作台更新报告。")
            return report["supplier"], body
    return None


def demo_contact_pairs(value):
    contacts = set()
    for pair in value.split(",") if value.strip() else ():
        supplier, separator, recipient = pair.strip().partition("|")
        if not separator or not supplier.strip():
            raise ValueError("ENV_MAIL_DEMO_CONTACTS 需填写厂商代码和邮箱，用 | 连接")
        contacts.add((supplier.strip(), mailbox(recipient.strip()).casefold()))
    return contacts


def prepare(db, notice, today, demo_contacts=()):
    current = source(db, notice, today)
    if not current:
        status = "已失效"
    else:
        supplier, body = current
        contacts=business_mail_contacts(db,supplier)
        notify(db, notice["kind"], notice["ref"], supplier,contacts=contacts)
        recipient = (notice["recipient"] or "").strip().casefold()
        if (supplier, recipient) in demo_contacts:
            status = "仅站内演练"
        elif any(c["enabled"] and c["email"].casefold()==recipient for c in contacts):
            return {**notice, "body": body}
        elif notice["recipient"]:
            status = "联系人已变更"
        elif any(c["enabled"] for c in contacts):
            status = "已补联系人"
        else:
            return None
    db.execute("update notice set status=? where id=?", (status, notice["id"]))
    return None


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def run_once(db, sender=None, clock=None, batch=100, *, demo_contacts=()):
    from communications import expire_announcements
    clock = clock or (lambda: datetime.now(timezone.utc))
    now = clock()
    today = now.astimezone(SHANGHAI).date()
    with db:
        db.execute("begin immediate")
        expire_announcements(db, now)
        generate_reminders(db, today)
        # A crash after acceptance by the relay leaves the final outcome unknown.
        db.execute("""update notice set status='待核实' where status='投递中' and id in
                      (select notice_id from notice_delivery where claimed_at<?)""",
                   (stamp(now - timedelta(minutes=30)),))
        db.execute("""update notice set status='已失效' where kind in ('认证催办','调查催办','报告更新')
                      and status in ('缺联系人','已关闭邮件推送','待投递') and substr(ref,length(ref)-9,10)<>?""",
                   (today.isoformat(),))
        for missing in rows(db, "select * from notice where status in ('缺联系人','已关闭邮件推送') and recipient=''"):
            prepare(db, missing, today)
        candidates = rows(db, """select n.* from notice n left join notice_delivery d on n.id=d.notice_id
                              where n.status='待投递' or (n.status='待重试' and d.retry_at<=?)
                              order by n.id limit ?""", stamp(now), batch) if sender or demo_contacts else []
        if isinstance(sender,SmtpSender) or demo_contacts:
            # Screen out expired tasks and in-site demo notices before checking the relay.
            candidates = [n for n in candidates if prepare(db,n,today,demo_contacts)]
    totals = {"sent": 0, "failed": 0}
    if not sender or not candidates:
        return totals
    if isinstance(sender,SmtpSender):
        try:
            sender.check()
        except (OSError,smtplib.SMTPException,ValueError) as exc:
            LOG.warning("邮件通道自检失败 %s，队列将在下轮继续",type(exc).__name__)
            return {**totals,"channel_unavailable":True}
    for candidate in candidates:
        notice_id = candidate["id"]
        with db:
            db.execute("begin immediate")
            notice = one(db, """select n.*,d.attempts,d.claimed_at,d.retry_at,d.last_error from notice n
                             left join notice_delivery d on n.id=d.notice_id
                             where n.id=? and (n.status='待投递' or (n.status='待重试' and d.retry_at<=?))""",
                         notice_id, stamp(clock()))
            if not notice:
                continue
            message = prepare(db, notice, today, demo_contacts)
            if not message:
                continue
            attempts = (notice["attempts"] or 0) + 1
            db.execute("update notice set status='投递中' where id=?", (notice_id,))
            db.execute("""insert into notice_delivery(notice_id,attempts,claimed_at) values(?,?,?)
                          on conflict(notice_id) do update set attempts=excluded.attempts,
                          claimed_at=excluded.claimed_at,retry_at=null,last_error=null""",
                       (notice_id, attempts, stamp(clock())))
        try:
            sender(message)
        except SendFailure as e:
            if e.transport:
                # The relay disconnected before the message was submitted. Restore
                # the claim and keep the original recipient attempt budget and schedule.
                with db:
                    db.execute("begin immediate")
                    restored = db.execute("update notice set status=? where id=? and status='投递中'",
                                          (notice["status"],notice_id)).rowcount
                    if restored and notice["attempts"] is None:
                        db.execute("delete from notice_delivery where notice_id=?",(notice_id,))
                    elif restored:
                        db.execute("""update notice_delivery set attempts=?,claimed_at=?,retry_at=?,last_error=?
                                     where notice_id=?""",(notice["attempts"],notice["claimed_at"],notice["retry_at"],
                                                         notice["last_error"],notice_id))
                LOG.warning("邮件通道中断 %s，队列将在下轮继续",e)
                return {**totals,"channel_unavailable":True}
            if e.uncertain:
                status = "待核实"
            elif e.permanent or attempts >= 8:
                status = "投递失败"
            else:
                status = "待重试"
            error = str(e)
        else:
            status, error = "已投递", None
        completed = clock()
        retry = stamp(completed + timedelta(minutes=15 * 2 ** (attempts - 1))) if status == "待重试" else None
        with db:
            db.execute("begin immediate")
            db.execute("update notice set status=? where id=?", (status, notice_id))
            db.execute("update notice_delivery set retry_at=?,sent_at=?,last_error=? where notice_id=?",
                       (retry, stamp(completed) if status == "已投递" else None, error, notice_id))
        if error:
            totals["failed"] += 1
            LOG.warning("通知 %s %s %s", notice_id, status, error)
        else:
            totals["sent"] += 1
    return totals


def configured_sender(env):
    if not any(v for k, v in env.items() if k.startswith("ENV_SMTP_")):
        return None
    if not env.get("ENV_SMTP_HOST") or not env.get("ENV_SMTP_FROM"):
        raise ValueError("需同时配置 ENV_SMTP_HOST 和 ENV_SMTP_FROM")
    return SmtpSender(env)


def main():
    logging.basicConfig(level=logging.INFO)
    config_error = False
    demo_contacts = set()
    try:
        demo_contacts = demo_contact_pairs(os.environ.get("ENV_MAIL_DEMO_CONTACTS",""))
        sender = configured_sender(os.environ)
    except ValueError as e:
        LOG.error("邮件配置无效 %s", e)
        sender, config_error = None, True
    with closing(connect(os.environ["ENV_DATABASE_URL"])) as db:
        counts = run_once(db, sender, demo_contacts=demo_contacts)
    if not sender:
        LOG.info("提醒已生成，待投递通知保留在工作台内")
    else:
        LOG.info("本轮邮件成功 %s，异常 %s", counts["sent"], counts["failed"])
    return int(config_error or bool(counts["failed"]) or bool(counts.get("channel_unavailable")))


if __name__ == "__main__":
    raise SystemExit(main())
