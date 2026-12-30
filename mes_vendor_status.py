"""Read-only aggregates of each vendor's latest MES distributor sync result."""
from core import one


def summary(db):
    # A failed attempt can retain a previous success time. Its counters must
    # never contribute stale changes to the latest successful snapshots.
    return one(db, """select count(*) as queried,
        max(attempted_at) as last_attempt, max(nullif(success_at,'')) as last_success,
        count(case when status='failed' then 1 end) as failed,
        coalesce(sum(case when status='success' then row_count end),0) as row_count,
        coalesce(sum(case when status='success' then pending end),0) as pending,
        coalesce(sum(case when status='success' then added end),0) as added,
        coalesce(sum(case when status='success' then disabled end),0) as disabled,
        coalesce(sum(case when status='success' then resumed end),0) as resumed
        from mes_vendor_sync_state""")
