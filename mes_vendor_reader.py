"""Read one complete MES distributor listing. This module never writes GPM data."""
import hashlib
import http.client
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field

from mes_pcn_sync import SyncError, _HOST, query_path


_PAGE_SIZE = 200
_ROW_LIMIT = 500_000
_BYTE_LIMIT = 4 * 1024 * 1024
_BUDGET = 30 * 60
_PARALLEL = 5
_GAP = 0.21
_slots = threading.BoundedSemaphore(_PARALLEL)
_rate_lock = threading.Lock()
_next_start = 0.0
_FIELDS = ("物料编码", "厂家", "厂家型号", "供应商编号", "供应商", "供应商地点",
           "业务实体", "是否停用", "业务类型", "变更时间")


class VendorReadError(ValueError):
    """A curated error that does not include MES credentials or response content."""


class _RetryPage(VendorReadError):
    pass


class _Changed(VendorReadError):
    pass


@dataclass(slots=True)
class VendorSites:
    # An active site in one organization may coexist with stopped sites elsewhere.
    enabled: set[tuple[str, str]] = field(default_factory=set)
    disabled: set[tuple[str, str]] = field(default_factory=set)
    rows: int = 0


@dataclass(slots=True)
class VendorSnapshot:
    supplier: str
    total: int
    # Retain the source spelling for reconciliation. Identity is always the validated CODE.
    groups: dict[tuple[str, str, str, str], VendorSites]
    digest: str


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise VendorReadError("本次 MES 分销商读取超时。")
    return left


def _throttle(deadline):
    global _next_start
    with _rate_lock:
        wait = _next_start - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, _remaining(deadline)))
        _remaining(deadline)
        _next_start = time.monotonic() + _GAP


def _fetch(code, page, deadline):
    user = os.environ.get("ENV_MES_PCN_USER_CODE", "").strip()
    if not user or not user.isprintable() or len(user) > 100:
        raise VendorReadError("请配置 MES 分销商查询身份。")
    try:
        path = query_path()
    except SyncError:
        raise VendorReadError("请检查 MES 分销商查询配置。") from None
    # Deliberately fetch both N and Y. An absent row alone cannot confirm a stop.
    body = dict(module="query_item", sub="vendor", user_code=user, page=page, page_size=_PAGE_SIZE,
                filters=[dict(field="vendor_code", operator="eq", value=code),
                         dict(field="vendor_business_type", operator="eq", value="分销商")])
    try:
        with closing(http.client.HTTPConnection(_HOST, 9080, timeout=min(25, _remaining(deadline)))) as conn:
            conn.request("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status in (408, 429, 500, 502, 503, 504):
                    raise _RetryPage("MES 分销商查询服务暂不可用。")
                if response.status != 200:
                    raise VendorReadError("MES 分销商查询未成功，请核对权限和接口状态。")
                raw = response.read(_BYTE_LIMIT + 1)
    except (OSError, http.client.HTTPException):
        raise _RetryPage("MES 分销商查询连接未完成。") from None
    if len(raw) > _BYTE_LIMIT:
        raise VendorReadError("MES 分销商响应超过单页大小限制。")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise _RetryPage("MES 分销商响应格式异常。") from None
    if not isinstance(data, dict) or type(data.get("code")) is not int or data["code"] != 0:
        raise VendorReadError("MES 分销商查询未成功，请检查接口状态。")
    if not isinstance(data.get("ObjectData"), list):
        raise _RetryPage("MES 分销商查询未返回有效的记录列表。")
    return data["ObjectData"]


def _field(value):
    if value is None:
        return ""
    if type(value) not in (str, int) or len(str(value)) > 1000:
        raise VendorReadError("MES 分销商字段格式异常。")
    text = str(value).strip()
    if "\x00" in text:
        raise VendorReadError("MES 分销商字段包含无效字符。")
    return text


def _parse(code, page, batch):
    if not isinstance(batch, list) or len(batch) > _PAGE_SIZE:
        raise VendorReadError("MES 分销商分页数据格式异常。")
    if not batch:
        if page == 1:
            return 0, []
        raise _Changed("MES 分销商读取过程中出现空页。")
    rows = []
    total = None
    for row in batch:
        if not isinstance(row, dict) or not all(k in row for k in _FIELDS):
            raise VendorReadError("MES 分销商记录缺少所需字段。")
        count = _field(row.get("总条数"))
        if not (count.isascii() and count.isdecimal() and len(count) <= 10 and 0 < int(count) <= _ROW_LIMIT):
            raise VendorReadError("MES 分销商记录总数无效或超过上限。")
        if total is not None and total != int(count):
            raise _Changed("MES 分销商页内记录总数不一致。")
        total = int(count)
        fields = tuple(_field(row[k]) for k in _FIELDS)
        if fields[3] != code or fields[8] != "分销商" or fields[7] not in ("N", "Y"):
            raise VendorReadError("MES 返回的厂商代码、业务类型或停用标记与查询要求不符。")
        rows.append(fields)
    if len(rows) != min(_PAGE_SIZE, total - (page - 1) * _PAGE_SIZE):
        raise _Changed("MES 分销商实际记录数与声明总数不符。")
    return total, rows


def _page(code, page, deadline, fetch):
    for delay in (1, 3, None):
        if not _slots.acquire(timeout=_remaining(deadline)):
            raise VendorReadError("等待 MES 分销商查询超时。")
        try:
            try:
                _throttle(deadline)
                batch = fetch(code, page) if fetch else _fetch(code, page, deadline)
                _remaining(deadline)
                return _parse(code, page, batch)
            finally:
                _slots.release()
        except _RetryPage:
            if delay is None:
                raise
            time.sleep(min(delay, _remaining(deadline)))


def _signature(rows):
    try:
        raw = json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:
        raise VendorReadError("MES 分销商记录文字编码异常。") from None
    return hashlib.sha256(raw).digest()


def _snapshot(code, deadline, fetch):
    def get(number):
        return _page(code, number, deadline, fetch)

    total, first = get(1)
    groups = {}
    signatures = set()
    digest = hashlib.sha256(code.encode())

    def add(n, rows):
        if n != total:
            raise _Changed("MES 分销商数据在读取期间发生变化。")
        signature = _signature(rows)
        if signature in signatures:
            raise _Changed("MES 分销商查询返回重复页。")
        signatures.add(signature)
        digest.update(signature)
        for item, maker, model, _, name, site, org, flag, _, _ in rows:
            key = item, maker, "" if model == "/" else model, name
            if key not in groups:
                groups[key] = VendorSites()
            sites = groups[key]
            sites.rows += 1
            (sites.enabled if flag == "N" else sites.disabled).add((org, site))

    add(total, first)
    pages = (total + _PAGE_SIZE - 1) // _PAGE_SIZE
    if pages > 1:
        # Bound queued reads so a changed listing cannot leave a large backlog.
        with ThreadPoolExecutor(max_workers=_PARALLEL) as pool:
            for start in range(2, pages + 1, _PARALLEL):
                for n, rows in pool.map(get, range(start, min(pages + 1, start + _PARALLEL))):
                    add(n, rows)
        count, again = get(1)
        if count != total or _signature(again) != _signature(first):
            raise _Changed("MES 分销商首页在读取期间发生变化。")
    if sum(group.rows for group in groups.values()) != total:
        raise VendorReadError("MES 分销商数据不完整。")
    _remaining(deadline)
    return VendorSnapshot(code, total, groups, digest.hexdigest())


def read_vendor(code, *, deadline=None, fetch=None):
    """Return a verified full listing or raise. Deadline is an absolute monotonic time."""
    if not isinstance(code, str) or not code or code != code.strip() or not code.isprintable() or len(code) > 256:
        raise VendorReadError("请提供完整的供应商代码。")
    limit = time.monotonic() + _BUDGET
    if deadline is not None:
        limit = min(limit, deadline)
    try:
        return _snapshot(code, limit, fetch)
    except _Changed:
        # A live ASL can change mid-read. Never mix pages from two attempts.
        return _snapshot(code, limit, fetch)
