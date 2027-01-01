"""Generate due reminders and deliver queued supplier notifications."""
import hashlib
import logging
import os
import smtplib
import sqlite3
import ssl
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import datetime, timedelta, timezone
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage

from core import task_reminder_page, certification_reminder_day, active_reports_due, business_mail_contacts, business_mail_contacts_for, generate_reminders, notify, one, reminder_policy, rows
from database import connect
import mineral_mail
from supplier_digest import render_digest


LOG = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
PLATFORM_NAME = "麦格米特绿色产品GPM管理平台"
# Recovery links still respect installations without a separate supplier entry.
SUPPLIER_PORTAL_URL = (mineral_mail.SUPPLIER_ENTRY if os.environ.get("ENV_GPM_SPLIT_PORTS")=="1"
                       else "https://gpm.megmeet.com:7443/")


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
    MESSAGES_PER_CONNECTION = 12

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
        self._client = None
        self._batch = False
        self._sent_on_connection = 0

    def _open_client(self):
        if self.security == "ssl":
            client = smtplib.SMTP_SSL(self.host, self.port, timeout=15, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(self.host, self.port, timeout=15)
        try:
            if self.security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if self.user:
                client.login(self.user, self.password)
        except Exception:
            self._close_client(client)
            raise
        return client

    @staticmethod
    def _close_client(client):
        if client is not None:
            with suppress(OSError, smtplib.SMTPException):
                client.quit()
            with suppress(OSError, smtplib.SMTPException):
                client.close()

    @contextmanager
    def batch_session(self):
        """Reuse a single authenticated SMTP session across a delivery batch."""
        self._batch = True
        try:
            yield
        finally:
            self._batch = False
            client, self._client = self._client, None
            self._close_client(client)

    def _delivery_client(self):
        if not self._batch:
            return self._open_client()
        if self._client is not None:
            if self._sent_on_connection < self.MESSAGES_PER_CONNECTION:
                try:
                    if self._client.noop()[0] == 250:
                        return self._client
                except (OSError, smtplib.SMTPException):
                    pass
            self._close_client(self._client)
            self._client = None
        self._client = self._open_client()
        self._sent_on_connection = 0
        return self._client

    def __call__(self, notice):
        try:
            recipient = mailbox(notice["recipient"])
        except ValueError as e:
            raise SendFailure(str(e), permanent=True) from e
        msg = EmailMessage()
        msg["From"] = Address(display_name=PLATFORM_NAME, addr_spec=self.origin)
        msg["To"] = recipient
        subject = notice.get("subject") or f"【{PLATFORM_NAME}】{notice['kind']}"
        if any(ch in subject for ch in "\r\n"):
            raise SendFailure("邮件主题含无效换行", permanent=True)
        msg["Subject"] = subject
        key = "\x00".join((self.origin, recipient, notice["kind"], notice["ref"]))
        msg["Message-ID"] = "<" + hashlib.sha256(key.encode()).hexdigest() + "@" + self.origin.rsplit("@", 1)[1] + ">"
        msg.set_content(notice["body"])
        if notice.get("html"):
            msg.add_alternative(notice["html"], subtype="html")
        for document in notice.get("attachments", ()):
            msg.add_attachment(document["data"], maintype="application", subtype=document["subtype"],
                               filename=document["filename"])
        client = None
        sending = False
        try:
            client = self._delivery_client()
            sending = True
            client.send_message(msg, from_addr=self.origin, to_addrs=[recipient])
        except smtplib.SMTPRecipientsRefused as e:
            if self._batch:
                self._client = None
            self._close_client(client)
            code = next(iter(e.recipients.values()))[0]
            raise SendFailure(f"SMTP 收件地址拒收 {code}", permanent=code >= 500) from e
        except smtplib.SMTPResponseException as e:
            if self._batch:
                self._client = None
            self._close_client(client)
            # A negative SMTP response has a known outcome; auth/relay settings can be fixed.
            raise SendFailure(f"SMTP {type(e).__name__} {e.smtp_code}",
                              permanent=sending and e.smtp_code >= 500, transport=not sending) from e
        except (OSError, smtplib.SMTPException) as e:
            if self._batch:
                self._client = None
            self._close_client(client)
            raise SendFailure(f"SMTP {type(e).__name__}", uncertain=sending, transport=not sending) from e
        else:
            if self._batch:
                self._sent_on_connection += 1
            else:
                self._close_client(client)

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
    groups={"task":{},"evidence":{},"mineral_task":{}}
    for notice in notices:
        key,_,supplier=notice["ref"].partition("@")
        if notice["kind"] in mineral_mail.KINDS:
            groups["mineral_task"].setdefault(key,[]).append(notice)
            continue
        if notice["kind"]=="新公告":
            if notice_ref_id(key.partition(":")[0]) is not None and supplier:
                notice["supplier"]=supplier
            continue
        if key.isdecimal() and len(key)<=18:
            records=groups["evidence" if notice["kind"]=="报告更新" else "task"]
            records.setdefault(int(key),[]).append(notice)
    for table,targets in groups.items():
        if not targets:
            continue
        marks=",".join("?" for _ in targets)
        sql=("select e.id,m.supplier from evidence e join material m on m.id=e.material where e.id in"
             if table=="evidence" else "select id,supplier,year,state from mineral_task where id in"
             if table=="mineral_task" else f"select id,supplier from {table} where id in")
        for found in rows(db,sql+" ("+marks+")",*targets):
            for notice in targets[found["id"]]:
                notice["supplier"]=found["supplier"]
                if table=="mineral_task":
                    # Keep the dedicated mineral email and its attachments together,
                    # separate from the general digest and other reminder cycles.
                    notice["letter_group"]=(notice["kind"],found["year"],found["state"],
                        mineral_mail.reminder_number(notice["kind"],notice["ref"]))


OPEN_TASK_SQL = """select t.*,n.flow_no,b.title as survey_title from task t left join survey_task s on s.task_id=t.id
                   left join task_flow_number n on n.task_id=t.id
                   left join survey_batch b on b.id=s.batch_id where t.state='OPEN' and t.account_hold=0
                   and not exists(select 1 from supplier_master m where m.code=t.supplier and m.active=0)"""
TASK_NOTICES = ("任务下发", "任务退回", "认证催办", "调查催办")


def notice_ref_id(ref):
    if ref.isdecimal() and len(ref)<=19:
        number = int(ref)
        if number <= 2**63 - 1:
            return number
    return None


def source(db, notice, today, *, tasks=None, reports=None, task_policy=None, mineral_tasks=None):
    """Only send reminders still actionable for the supplier at delivery time."""
    kind = notice["kind"]
    if kind in mineral_mail.KINDS:
        return mineral_mail.source(db,notice,today,mineral_tasks)
    ref, _, dated = notice["ref"].partition("@")
    key = notice_ref_id(ref)
    if kind=="新公告":
        key=notice_ref_id(ref.partition(":")[0])
        if key is None or not dated:
            return None
        from communications import announcement_deadline, announcement_mail_key, announcement_months
        note=one(db,"""select n.title,n.published_at,
            (select count(*) from announcement_archive a where a.announcement_id=n.id and a.reason='撤下') withdrawals
            from announcement n
            join supplier_master s on s.code=? and s.active=1
            where n.id=? and n.published_at is not null and exists(
              select 1 from account a where a.supplier=s.code and a.role='supplier' and a.enabled=1)
            and not exists(select 1 from announcement_receipt r join account a on a.name=r.account_name
              where r.announcement_id=n.id and a.supplier=s.code and a.role='supplier'
              and r.revision=n.updated_at)""",dated,key)
        if (note and ref==announcement_mail_key(key,note["withdrawals"]) and
                announcement_deadline(note["published_at"],announcement_months(db))>datetime.now(timezone.utc)):
            return dated, f"新公告《{note['title']}》已发布，请登录平台查看。"
        return None
    if key is None or (kind not in ("任务下发","任务退回") and dated != today.isoformat()
                               and notice["status"]!="待重试"):
        return None
    if kind in TASK_NOTICES:
        task = tasks.get(key) if tasks is not None else one(db, OPEN_TASK_SQL+" and t.id=?", key)
        if not task:
            return None
        if kind == "任务下发":
            if task["received"]:
                return None
            action = "请登录平台签收任务。"
        elif kind == "任务退回":
            if one(db, """select 1 from notice where kind='任务退回'
                          and ref like ? and ref>? limit 1""", ref+"@%", notice["ref"]):
                return None
            action = "审核已退回，请登录平台查看原因并补充反馈。"
        else:
            policy = task_policy if task_policy is not None else reminder_policy(db,"task")
            cutoff = (today + timedelta(days=policy["lead_days"])).isoformat()
            if not policy["enabled"] or not task["due"] or task["due"] > cutoff or (task["issued"] and task["issued"] >= today.isoformat()):
                return None
            if kind=="认证催办":
                if dated!=today.isoformat() or not certification_reminder_day(task["due"],today):
                    return None
                timing = "今日截止" if task["due"]==today.isoformat() else "已逾期"
                action = f"{timing}，截止日期 {task['due']}。请在平台办理任务。"
            else:
                action = f"截止日期 {task['due']}。请在平台办理任务。"
        subject = f"环保调查《{task['survey_title']}》" if task["survey_title"] else f"料号 {task['item']} 的{task['kind']}"
        notice["task_kind"] = task["kind"]
        flow = f"流程编号 {task['flow_no']}。" if task.get("flow_no") else ""
        return task["supplier"], f"{task['supplier']}，{subject}任务 #{ref}。{flow}{action}"
    if kind == "报告更新":
        if reports is None:
            policy = reminder_policy(db,"report")
            if not policy["enabled"]:
                return None
            cutoff = (today + timedelta(days=policy["lead_days"])).isoformat()
            found = active_reports_due(db, today.isoformat(), cutoff, report_id=key)
            report = found[0] if found else None
        else:
            report = reports.get(key)
        if report:
            notice["report_material"] = report["material"]
            kind_name = "RoHS" if report["kind"] == "TEST" else report["kind"]
            body = (f"{report['supplier']}，材料 {report['material']} 的 {kind_name} 报告 "
                    f"{report['number']} 失效日期：{report['expires']}。请在平台更新报告。")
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


def fixture_notice(db, kind, ref, supplier):
    if kind in mineral_mail.KINDS:
        return supplier=="QA-GPCM-SUPPLIER"
    ident = notice_ref_id(ref.partition("@")[0])
    if kind == "报告更新":
        # Keep ordinary and shared reports on their existing delivery policy.
        return one(db,"""select 1 from evidence e join material m on m.id=e.material
            where e.id=? and m.supplier=? and exists(select 1 from link l
              join qa_fixture_source q on q.item=l.item and q.supplier=m.supplier where l.material=m.id)
              and not exists(select 1 from link l where l.material=m.id and not exists(
                select 1 from qa_fixture_source q where q.item=l.item and q.supplier=m.supplier))""",ident,supplier)
    return one(db,"""select 1 from task t join qa_fixture_source q on q.item=t.item and q.supplier=t.supplier
        where t.id=? and t.supplier=? and t.kind<>'环保调查'""",ident,supplier)


def prepare(db, notice, today, demo_contacts=()):
    current = source(db, notice, today)
    if not current:
        status = "已失效"
    else:
        supplier, body = current
        contacts=business_mail_contacts(db,supplier)
        if notice["kind"] in mineral_mail.KINDS:
            contacts=mineral_mail.task_contacts(db,notice["ref"].partition("@")[0],supplier,contacts)
        if notice["kind"]!="新公告" and contacts and fixture_notice(db, notice["kind"], notice["ref"], supplier):
            db.execute("update notice set status='仅站内演练' where id=?", (notice["id"],))
            return None
        if notice["kind"]!="新公告":
            notify(db, notice["kind"], notice["ref"], supplier,contacts=contacts)
        recipient = (notice["recipient"] or "").strip().casefold()
        if (supplier, recipient) in demo_contacts:
            status = "仅站内演练"
        elif any(c["enabled"] and c["email"].casefold()==recipient for c in contacts):
            return {**notice, "supplier": supplier, "body": body}
        elif notice["recipient"]:
            status = "联系人已变更"
        elif any(c["enabled"] for c in contacts):
            status = "已补联系人"
        else:
            return None
    db.execute("update notice set status=? where id=?", (status, notice["id"]))
    return None


_DEFAULT_PREPARE = prepare


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _source_batch(db, page, today):
    """Load the current owners, deadlines and statuses once per bounded page."""
    task_ids, report_ids, mineral_ids = set(), set(), set()
    for n in page:
        if n["kind"] in mineral_mail.KINDS:
            mineral_ids.add(n["ref"].partition("@")[0])
            continue
        key = notice_ref_id(n["ref"].partition("@")[0])
        if key is not None:
            (report_ids if n["kind"]=="报告更新" else task_ids).add(key)
    marks = ",".join("?" for _ in task_ids)
    tasks = {r["id"]:r for r in rows(db, OPEN_TASK_SQL+f" and t.id in ({marks})",*task_ids)} if task_ids else {}
    report_policy = reminder_policy(db,"report")
    cutoff = (today + timedelta(days=report_policy["lead_days"])).isoformat()
    reports = {r["id"]:r for r in active_reports_due(db,today.isoformat(),cutoff,report_ids=report_ids)} if report_policy["enabled"] else {}
    policy = reminder_policy(db,"task")
    mineral_tasks = mineral_mail.live_tasks(db,mineral_ids)
    return dict(tasks=tasks, reports=reports, task_policy=policy, mineral_tasks=mineral_tasks)


def reconcile_missing_notices(db, today):
    """Find changed placeholders in bounded read snapshots. Recheck those rows under the writer lock."""
    with db:
        ceiling = one(db,"select max(id) as id from notice")["id"] or 0
    cursor = 0
    waiting = "recipient='' and status in ('缺联系人','已关闭邮件推送')"
    while cursor < ceiling:
        with db:
            db.execute("begin")
            page = rows(db, f"select * from notice where {waiting} and id>? and id<=? order by id limit 200",cursor,ceiling)
            if not page:
                break
            cursor = page[-1]["id"]
            live = _source_batch(db,page,today)
            contacts = business_mail_contacts_for(db, {r["supplier"] for kind in ("tasks","reports","mineral_tasks")
                                                         for r in live[kind].values()})
            changed = []
            for n in page:
                current = source(db,n,today,**live)
                emails = contacts.get(current[0],[]) if current else []
                if current and n["kind"] in mineral_mail.KINDS:
                    emails=mineral_mail.task_contacts(db,n["ref"].partition("@")[0],current[0],emails)
                expected = "已关闭邮件推送" if emails else "缺联系人"
                if not current or any(e["enabled"] for e in emails) or expected!=n["status"]:
                    changed.append(n["id"])
        if changed:
            with db:
                db.execute("begin immediate")
                marks = ",".join("?" for _ in changed)
                for n in rows(db, f"select * from notice where {waiting} and id in ({marks}) order by id",*changed):
                    prepare(db,n,today)


DUE_NOTICE = "n.status='待投递' or (n.status='待重试' and d.retry_at<=?)"


def delivery_groups(db, cutoff, batch):
    # Limit distinct mailboxes per run so a large supplier's digest never straddles a page.
    with db:
        db.execute("begin")
        notices = rows(db, f"""with ready as (
            select n.id,n.kind,n.ref,n.recipient,lower(trim(n.recipient)) as mailbox
            from notice n left join notice_delivery d on n.id=d.notice_id where {DUE_NOTICE}
        ), selected as (select mailbox from ready group by mailbox order by min(id) limit ?)
        select r.* from ready r join selected s on s.mailbox=r.mailbox order by r.id""", cutoff, batch)
        for start in range(0,len(notices),400):
            notice_owners(db,notices[start:start+400])
    groups = {}
    for notice in notices:
        groups.setdefault((notice.get("supplier"),notice["recipient"].strip().casefold(),
                           notice.get("letter_group")),[]).append(notice["id"])
    return groups


def digest_message(owner, notices, *, db=None, today=None, snapshot=None):
    if snapshot is not None or today is None:
        snapshot = snapshot.astimezone(SHANGHAI) if snapshot else datetime.now(SHANGHAI)
        today = snapshot.date()
    if all("mineral_letter" in n for n in notices):
        letters=[n["mineral_letter"] for n in notices]
        recipient=notices[0]["recipient"]
        if any(n["supplier"]!=owner or n["recipient"].strip().casefold()!=recipient.strip().casefold()
               for n in notices):
            raise ValueError("矿产邮件必须属于同一供应商及收件人")
        subjects=list(dict.fromkeys(letter["subject"] for letter in letters))
        body,html=mineral_mail.render_letters(letters)
        attachment=mineral_mail.correction_attachment(letters)
        ids=",".join(str(n["id"]) for n in notices)
        return dict(subject=" / ".join(subjects),kind=notices[0]["kind"],recipient=recipient,
                    ref=notices[0]["ref"] if len(notices)==1 else hashlib.sha256(ids.encode()).hexdigest(),
                    body=body,html=html,attachments=[attachment] if attachment else [])
    count, body, html = render_digest(db, owner, notices, today, PLATFORM_NAME, snapshot=snapshot)
    if len(notices) == 1:
        message = dict(notices[0])
    else:
        ids = ",".join(str(n["id"]) for n in notices)
        message = {"kind":f"待办与提醒（{count} 项）","ref":hashlib.sha256(ids.encode()).hexdigest(),
                   "recipient":notices[0]["recipient"],
                   "attachments":[a for n in notices for a in n.get("attachments",())]}
    message.update(body=body, html=html, subject=message.get("subject") or f"【{PLATFORM_NAME}】{message['kind']}")
    return message


def _release_claim(db, n):
    """Nothing was sent. Return the notice to the queue with its original retry budget."""
    restored = db.execute("update notice set status=? where id=? and status='投递中'",
                          (n["status"],n["id"])).rowcount
    if restored and n["attempts"] is None:
        db.execute("delete from notice_delivery where notice_id=?",(n["id"],))
    elif restored:
        db.execute("""update notice_delivery set attempts=?,claimed_at=?,retry_at=?,last_error=?
                      where notice_id=?""",(n["attempts"],n["claimed_at"],n["retry_at"],n["last_error"],n["id"]))


def current_task_notices(db, owner, claimed, today):
    """Recheck each notification under the digest snapshot's write lock."""
    # Preserve contact-only suppliers and suppliers with another enabled login.
    disabled = one(db, "select max(enabled) active from account where role='supplier' and supplier=?", owner)["active"] == 0
    registered = business_mail_contacts(db, owner)
    current = []
    for start in range(0,len(claimed),400):
        batch = claimed[start:start+400]
        marks = ",".join("?" for _ in batch)
        queued = {n["id"] for n in rows(db,f"select id from notice where status='投递中' and id in ({marks})",
                                       *(n["id"] for n in batch))}
        live = _source_batch(db,batch,today)
        for notice in batch:
            if notice["id"] not in queued:
                continue
            letter=None
            if notice["kind"] in mineral_mail.KINDS:
                letter=mineral_mail.delivery(db,notice,today,live["mineral_tasks"])
                result=(letter["supplier"],letter["body"]) if letter else None
            else:
                result = source(db,notice,today,**live)
            if result and result[0] != owner:
                # Regroup under the new supplier even when the two mailboxes coincide.
                _release_claim(db,notice)
                continue
            if not result or disabled:
                db.execute("update notice set status='已失效' where id=? and status='投递中'",(notice["id"],))
                continue
            contacts = registered
            if notice["kind"] in mineral_mail.KINDS:
                contacts = mineral_mail.task_contacts(db,notice["ref"].partition("@")[0],owner,registered)
            recipient = notice["recipient"].strip().casefold()
            if not any(c["enabled"] and c["email"].strip().casefold()==recipient for c in contacts):
                if notice["kind"] != "新公告":
                    notify(db,notice["kind"],notice["ref"],owner,contacts=contacts)
                db.execute("update notice set status='联系人已变更' where id=? and status='投递中'",(notice["id"],))
                continue
            current.append({**notice,"body":result[1],**(letter or {})})
    return current


def _release_claim_batch(db, notices):
    """Restore a batch of claimed notices to their pre-claim state without single-row lock loops."""
    for pos in range(0, len(notices), 400):
        chunk = notices[pos:pos + 400]
        marks = ",".join("?" for _ in chunk)
        active = {r["id"] for r in rows(db, f"select id from notice where status='投递中' and id in ({marks})",
                                        *(n["id"] for n in chunk))}
        if not active:
            continue
        restoring = [n for n in chunk if n["id"] in active]
        db.executemany("update notice set status=? where id=? and status='投递中'",
                       [(n["status"], n["id"]) for n in restoring])
        fresh_ids = [n["id"] for n in restoring if n["attempts"] is None]
        if fresh_ids:
            fmarks = ",".join("?" for _ in fresh_ids)
            db.execute(f"delete from notice_delivery where notice_id in ({fmarks})", tuple(fresh_ids))
        retried = [(n["attempts"], n["claimed_at"], n["retry_at"], n["last_error"], n["id"])
                   for n in restoring if n["attempts"] is not None]
        if retried:
            db.executemany("""update notice_delivery set attempts=?,claimed_at=?,retry_at=?,last_error=?
                              where notice_id=?""", retried)


def restore_unsent(db, claimed, delivery_id, completed):
    from mail_ledger import finish_delivery
    # Connection failed before submission to the relay. Preserve each original retry budget.
    # Release the corresponding attempt key in the same transaction as the notices.
    with db:
        db.execute("begin immediate")
        _release_claim_batch(db, claimed)
        finish_delivery(db, delivery_id, stamp(completed), "未投递")


def _begin_locked(db, timeout="3s"):
    if timeout and not isinstance(db, sqlite3.Connection):
        db.execute(f"set local lock_timeout='{timeout}'")
    db.execute("begin immediate")


def _is_lock_timeout(exc):
    return getattr(exc, "sqlstate", None) == "55P03"


def _fixture_task_ids(db, task_ids, supplier_by_id):
    if not task_ids:
        return set()
    marks = ",".join("?" for _ in task_ids)
    found = rows(db, f"""select t.id,t.supplier from task t join qa_fixture_source q
        on q.item=t.item and q.supplier=t.supplier
        where t.id in ({marks}) and t.kind<>'环保调查'""", *task_ids)
    return {r["id"] for r in found if supplier_by_id.get(r["id"]) == r["supplier"]}


def claim_notices(db, owner, notice_ids, now, clock, demo_contacts, *, preview=False):
    claimed = []
    try:
        for pos in range(0, len(notice_ids), 400):
            ids = notice_ids[pos:pos+400]
            marks = ",".join("?" for _ in ids)
            with db:
                _begin_locked(db, "3s")
                candidates = rows(db, f"""select n.*,d.attempts,d.claimed_at,d.retry_at,d.last_error
                    from notice n left join notice_delivery d on n.id=d.notice_id
                    where n.id in ({marks}) and ({DUE_NOTICE}) order by n.id""", *ids, stamp(now))
                if not candidates:
                    continue
                today = clock().astimezone(SHANGHAI).date()
                if prepare is not _DEFAULT_PREPARE:
                    chunk_claimed = []
                    for notice in candidates:
                        message = prepare(db, notice, today, demo_contacts)
                        if message and message["supplier"] == owner:
                            chunk_claimed.append(message)
                    if not preview and chunk_claimed:
                        claimed_stamp = stamp(clock())
                        cmarks = ",".join("?" for _ in chunk_claimed)
                        db.execute(f"update notice set status='投递中' where id in ({cmarks})",
                                   tuple(n["id"] for n in chunk_claimed))
                        db.executemany("""insert into notice_delivery(notice_id,attempts,claimed_at) values(?,?,?)
                            on conflict(notice_id) do update set attempts=excluded.attempts,
                            claimed_at=excluded.claimed_at,retry_at=null,last_error=null""",
                            [(n["id"], (n["attempts"] or 0)+1, claimed_stamp) for n in chunk_claimed])
                    claimed.extend(chunk_claimed)
                    continue
                live = _source_batch(db, candidates, today)
                resolved = {n["id"]: source(db, n, today, **live) for n in candidates}
                suppliers = {pair[0] for pair in resolved.values() if pair}
                contacts_map = business_mail_contacts_for(db, suppliers) if suppliers else {}
                task_supplier = {}
                for n in candidates:
                    pair = resolved[n["id"]]
                    if pair and n["kind"] in TASK_NOTICES:
                        key = notice_ref_id(n["ref"].partition("@")[0])
                        if key is not None:
                            task_supplier[key] = pair[0]
                fixture_tasks = _fixture_task_ids(db, list(task_supplier), task_supplier)
                status_updates = []
                chunk_claimed = []
                claimed_stamp = stamp(clock())
                for notice in candidates:
                    current = resolved[notice["id"]]
                    if not current:
                        status_updates.append(("已失效", notice["id"]))
                        continue
                    supplier, body = current
                    contacts = contacts_map.get(supplier, [])
                    if notice["kind"] in mineral_mail.KINDS:
                        contacts = mineral_mail.task_contacts(db, notice["ref"].partition("@")[0], supplier, contacts)
                    if notice["kind"] != "新公告" and contacts:
                        if notice["kind"] in TASK_NOTICES:
                            tid = notice_ref_id(notice["ref"].partition("@")[0])
                            is_fixture = tid in fixture_tasks
                        else:
                            is_fixture = bool(fixture_notice(db, notice["kind"], notice["ref"], supplier))
                        if is_fixture:
                            status_updates.append(("仅站内演练", notice["id"]))
                            continue
                    recipient = (notice["recipient"] or "").strip().casefold()
                    enabled_emails = {c["email"].strip().casefold() for c in contacts if c["enabled"]}
                    if notice["kind"] != "新公告" and (not recipient or enabled_emails != {recipient}):
                        notify(db, notice["kind"], notice["ref"], supplier, contacts=contacts)
                    if (supplier, recipient) in demo_contacts:
                        status_updates.append(("仅站内演练", notice["id"]))
                        continue
                    if recipient and recipient in enabled_emails:
                        if supplier == owner:
                            chunk_claimed.append({**notice, "supplier": supplier, "body": body})
                        continue
                    if notice["recipient"]:
                        status_updates.append(("联系人已变更", notice["id"]))
                    elif enabled_emails:
                        status_updates.append(("已补联系人", notice["id"]))
                if status_updates:
                    db.executemany("update notice set status=? where id=?", status_updates)
                if not preview and chunk_claimed:
                    cmarks = ",".join("?" for _ in chunk_claimed)
                    db.execute(f"update notice set status='投递中' where id in ({cmarks})",
                               tuple(n["id"] for n in chunk_claimed))
                    db.executemany("""insert into notice_delivery(notice_id,attempts,claimed_at) values(?,?,?)
                        on conflict(notice_id) do update set attempts=excluded.attempts,
                        claimed_at=excluded.claimed_at,retry_at=null,last_error=null""",
                        [(n["id"], (n["attempts"] or 0)+1, claimed_stamp) for n in chunk_claimed])
                claimed.extend(chunk_claimed)
    except Exception:
        if not preview and claimed:
            try:
                with db:
                    db.execute("begin immediate")
                    _release_claim_batch(db, claimed)
            except Exception:
                LOG.warning("释放已分块抢占的 %d 条通知失败，将在超时后核实", len(claimed))
        raise
    return claimed


def defer_group(db, notice_ids, now):
    """Preparation rolled back before SMTP. Back off only notices still due."""
    for pos in range(0, len(notice_ids), 400):
        ids = notice_ids[pos:pos+400]
        marks = ",".join("?" for _ in ids)
        with db:
            db.execute("begin immediate")
            pending = rows(db, f"""select n.id,coalesce(d.attempts,0)+1 attempts from notice n
                left join notice_delivery d on d.notice_id=n.id where n.id in ({marks}) and ({DUE_NOTICE})""",
                *ids, stamp(now))
            if not pending:
                continue
            notice_updates = []
            delivery_updates = []
            for notice in pending:
                attempts = notice["attempts"]
                retry = stamp(now+timedelta(minutes=15*2**(attempts-1))) if attempts<8 else None
                notice_updates.append(("待重试" if retry else "投递失败", notice["id"]))
                delivery_updates.append((notice["id"], attempts, retry))
            db.executemany("update notice set status=? where id=?", notice_updates)
            db.executemany("""insert into notice_delivery(notice_id,attempts,retry_at,last_error)
                values(?,?,?,'邮件内容准备失败') on conflict(notice_id) do update set
                attempts=excluded.attempts,retry_at=excluded.retry_at,last_error=excluded.last_error""",
                delivery_updates)


def run_once(db, sender=None, clock=None, batch=100, *, demo_contacts=()):
    from communications import expire_announcements
    from mail_ledger import begin_delivery, finish_delivery, reconcile_deliveries
    clock = clock or (lambda: datetime.now(timezone.utc))
    now = clock()
    today = now.astimezone(SHANGHAI).date()
    with db:
        db.execute("begin immediate")
        expire_announcements(db, now)
        # Yesterday's unaccepted reminder must not consume the next Monday slot.
        db.execute("""update notice set status='已失效' where kind='认证催办' and status='待重试'
                      and substr(ref,length(ref)-9,10)<?""",(today.isoformat(),))
        generate_reminders(db, today, include_tasks=False)
        mineral_mail.generate(db,today)
        if now.astimezone(SHANGHAI).hour>=9:
            mineral_mail.generate_plans(db,today)
        # A crash after acceptance by the relay leaves the final outcome unknown.
        db.execute("""update notice set status='待核实' where status='投递中' and id in
                      (select notice_id from notice_delivery where claimed_at<?)""",
                   (stamp(now - timedelta(minutes=30)),))
        reconcile_deliveries(db, stamp(now - timedelta(minutes=30)))
        db.execute("""update notice set status='已失效' where kind in ('认证催办','调查催办','报告更新')
                      and status in ('缺联系人','已关闭邮件推送','待投递') and substr(ref,length(ref)-9,10)<>?""",
                   (today.isoformat(),))
    after = 0
    while after is not None:
        with db:
            db.execute("begin immediate")
            after = task_reminder_page(db,today,after)
    reconcile_missing_notices(db,today)
    totals = {"sent": 0, "failed": 0}
    if not sender and not demo_contacts:
        return totals
    groups = delivery_groups(db, stamp(now), batch)
    needs_check = isinstance(sender, SmtpSender)
    with (sender.batch_session() if needs_check else nullcontext()):
        for (owner, _, _), notice_ids in groups.items():
            try:
                if needs_check:
                    if not claim_notices(db,owner,notice_ids,now,clock,demo_contacts,preview=True):
                        continue
                    try:
                        sender.check()
                    except (OSError,smtplib.SMTPException,ValueError) as exc:
                        LOG.warning("邮件通道暂不可用 %s，队列将在下轮继续",type(exc).__name__)
                        return {**totals,"channel_unavailable":True}
                    needs_check=False
                claimed = claim_notices(db,owner,notice_ids,now,clock,demo_contacts,preview=not sender)
            except Exception as exc:
                if _is_lock_timeout(exc):
                    LOG.warning("锁竞争，本组供应商通知延后至下轮，涉及 %d 条", len(notice_ids))
                    continue
                LOG.warning("一组供应商通知准备失败 %s，涉及 %d 条",type(exc).__name__,len(notice_ids))
                if sender:
                    defer_group(db,notice_ids,now)
                totals["failed"] += 1
                continue
            if not sender or not claimed:
                continue
            submitting = False
            delivery_id = None
            try:
                with db:
                    db.execute("begin immediate")
                    snapshot = clock().astimezone(SHANGHAI)
                    current = current_task_notices(db,owner,claimed,snapshot.date())
                if not current:
                    continue
                with db:
                    db.execute("begin")
                    message = digest_message(owner,current,db=db,snapshot=snapshot)
                with db:
                    db.execute("begin immediate")
                    delivery_id = begin_delivery(db,owner,current,message,stamp(snapshot))
                claimed = current
                submitting = True
                sender(message)
            except SendFailure as error:
                if error.transport:
                    restore_unsent(db, claimed, delivery_id, clock())
                    LOG.warning("邮件通道暂不可用 %s，队列将在下轮继续", error)
                    return {**totals, "channel_unavailable": True}
                outcome = error
            except Exception as exc:
                # A sender may have submitted DATA before raising. Never replay that group automatically.
                outcome = SendFailure(f"邮件处理异常 {type(exc).__name__}", uncertain=submitting)
            else:
                outcome = None
            completed = clock()
            completed_iso = stamp(completed)
            with db:
                db.execute("begin immediate")
                statuses = set()
                if outcome is None:
                    status = "已投递"
                    statuses.add(status)
                    for start in range(0, len(claimed), 400):
                        part = [n["id"] for n in claimed[start:start+400]]
                        pmarks = ",".join("?" for _ in part)
                        db.execute(f"update notice set status='已投递' where id in ({pmarks}) and status='投递中'", tuple(part))
                        db.execute(f"update notice_delivery set retry_at=null,sent_at=?,last_error=null where notice_id in ({pmarks})",
                                   (completed_iso, *part))
                else:
                    notice_rows, delivery_rows = [], []
                    error_text = str(outcome)
                    for notice in claimed:
                        attempts = (notice["attempts"] or 0)+1
                        if outcome.uncertain:
                            status = "待核实"
                        elif outcome.permanent or attempts >= 8:
                            status = "投递失败"
                        else:
                            status = "待重试"
                        statuses.add(status)
                        retry = stamp(completed + timedelta(minutes=15 * 2 ** (attempts - 1))) if status == "待重试" else None
                        notice_rows.append((status, notice["id"]))
                        delivery_rows.append((retry, None, error_text, notice["id"]))
                    db.executemany("update notice set status=? where id=? and status='投递中'", notice_rows)
                    db.executemany("update notice_delivery set retry_at=?,sent_at=?,last_error=? where notice_id=?", delivery_rows)
                if submitting:
                    finish_delivery(db, delivery_id, completed_iso, "投递失败" if len(statuses)>1 else status)
            totals["failed" if outcome else "sent"] += 1
            if outcome:
                LOG.warning("供应商通知合并投递异常，涉及 %d 条通知：%s", len(claimed), outcome)
    return totals


def prune_request_log(db, now=None, *, retention_days=None, batch=5000):
    """Bound operational request_log growth without long locks or deleting recent diagnostics."""
    if retention_days is None:
        raw = os.environ.get("ENV_REQUEST_LOG_RETENTION_DAYS", "180").strip()
        try:
            retention_days = int(raw)
        except ValueError:
            retention_days = 180
    if retention_days <= 0:
        return 0
    now = now or datetime.now(timezone.utc)
    cutoff = int((now - timedelta(days=retention_days)).timestamp())
    if not one(db, "select id from request_log where occurred_epoch<? limit 1", cutoff):
        return 0
    with db:
        deleted = db.execute(
            "delete from request_log where id in (select id from request_log where occurred_epoch<? order by occurred_epoch,id limit ?)",
            (cutoff, max(1, int(batch))),
        ).rowcount
    return max(0, deleted)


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
        batch = int(os.environ.get("ENV_MAIL_BATCH_SIZE","100"))
        if not 1 <= batch <= 1000:
            raise ValueError("ENV_MAIL_BATCH_SIZE 应为 1 至 1000 之间的整数")
        counts = run_once(db, sender, batch=batch, demo_contacts=demo_contacts)
        try:
            pruned = prune_request_log(db)
            if pruned:
                LOG.info("已清理 %s 条过期请求日志", pruned)
        except Exception as exc:
            LOG.warning("请求日志清理跳过 %s", type(exc).__name__)
    if not sender:
        LOG.info("提醒已生成，待投递通知保留在工作台内")
    else:
        LOG.info("本轮邮件成功 %s，异常 %s", counts["sent"], counts["failed"])
    return int(config_error or bool(counts["failed"]) or bool(counts.get("channel_unavailable")))


if __name__ == "__main__":
    raise SystemExit(main())
