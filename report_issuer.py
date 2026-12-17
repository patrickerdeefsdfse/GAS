"""Issuer checks bound to one original. Never persist a QR token or send the supplier PDF."""
from datetime import datetime, timezone
import hashlib

from core import audit, one, require
from files import evidence_bytes
from issuer_transport import approved_url, retrieve
from report_authenticity import last_lookup, latest_comparison, report_state, rohs_report, save_comparison
from report_comparison import _run_worker, compare_pdfs, ComparisonUnavailable


def _digest(link):
    return hashlib.sha256(link.encode("ascii")).hexdigest() if link else ""


def issuer_links(submitted):
    return sorted({link for link in _run_worker("issuer",submitted) if approved_url(link)})


def open_url(db, report_id):
    report=rohs_report(db,report_id)
    previous=last_lookup(db,report)
    require(previous and previous["link_digest"],"请先完成本份原件的扫码查询")
    submitted=evidence_bytes(db,report_id)
    db.commit()
    links=issuer_links(submitted)
    require(len(links)==1 and _digest(links[0])==previous["link_digest"],"二维码已变化，请重新扫码核对")
    return links[0]


def _lookup(submitted):
    try:
        urls=issuer_links(submitted)
    except ValueError:
        return "MANUAL","无法读取原件，请改用机构回执核验。","","",None
    if len(urls)>1:
        return "MULTIPLE","发现多个机构查询码，请手动确认报告归属。","","",None
    if not urls:
        if _run_worker("qr",submitted):
            return "UNSUPPORTED","识别到的二维码不属于已支持的官方查询入口，请人工核对。","","",None
        return "NO_CODE","未识别到可用的机构二维码，请通过机构官方入口核验。","","",None
    url=urls[0]
    status,message,pdf=retrieve(url)
    return status,message,approved_url(url),_digest(url),pdf


def _current(db,report_id,sha,version):
    report=rohs_report(db,report_id)
    return report["sha"]==sha and (latest_comparison(db,report) or {}).get("version",0)==version


def _background_allowed(db,report_id,sha):
    return one(db,"""select 1 from evidence e join material m on m.id=e.material and m.revision=e.revision
        where e.id=? and e.sha=? and m.state='REVIEW' and e.kind in ('TEST','ROHS')
        and not exists(select 1 from evidence_verification v where v.evidence_id=e.id and v.sha=e.sha)
        and not exists(select 1 from evidence_official_pending p where p.evidence_id=e.id and p.sha=e.sha)
        and not exists(select 1 from evidence_pdf_comparison c where c.evidence_id=e.id and c.sha=e.sha)""",report_id,sha)


def run_check(db,report_id,sha,version,actor,*,background=False,authorize=None):
    require(type(version) is int and version>=0,"请重新读取当前比对版本")
    stale={"error":"报告或核验记录已更新，请刷新后重试"},409
    if not _current(db,report_id,sha,version) or (background and not _background_allowed(db,report_id,sha)):
        return stale
    key=dict(id=report_id,sha=sha)
    previous=last_lookup(db,key)
    attempt=(previous or {}).get("attempt",0)
    if previous and (datetime.now(timezone.utc)-datetime.fromisoformat(previous["checked_at"])).total_seconds()<30:
        return report_state(db,report_id),200
    submitted=evidence_bytes(db,report_id)
    # Do not hold a transaction or the application write lock while parsing or waiting for a site.
    db.commit()
    try:
        status,message,issuer,digest,official=_lookup(submitted)
    except ComparisonUnavailable:
        status,message,issuer,digest,official="UNAVAILABLE","本地扫码暂未完成，请稍后重试。","","",None
    details=None
    if official:
        try:
            details=compare_pdfs(submitted,official)
        except ComparisonUnavailable:
            status,message="UNAVAILABLE","机构原件比对暂未完成，请稍后重试。"
        except ValueError:
            status,message="MANUAL","机构返回的文件无法读取，请在官网核查报告版本。"
    db.execute("begin immediate")
    if authorize and not authorize():
        return {"error":"审核权限已变化，请重新登录"},403
    if (not _current(db,report_id,sha,version)
            or (last_lookup(db,key) or {}).get("attempt",0)!=attempt
            or (background and not _background_allowed(db,report_id,sha))):
        return stale
    db.execute("""insert into evidence_issuer_lookup(evidence_id,sha,attempt,status,message,issuer,checked_at,actor,link_digest)
        values(?,?,?,?,?,?,?,?,?)""",(report_id,sha,attempt+1,status,message,issuer,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),actor,digest))
    audit(db,actor,"扫码查询检测机构",dict(evidence_id=report_id,status=status,issuer=issuer,attempt=attempt+1))
    if details:
        return save_comparison(db,report_id,sha,version,details,hashlib.sha256(official).hexdigest(),
                               issuer+" 官方二维码原件",actor,official)
    return report_state(db,report_id),200
