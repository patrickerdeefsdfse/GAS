"""Revocable sessions shared by the password and IAM login paths."""
import hashlib
import secrets
import time


LIFETIME_SECONDS = 8 * 60 * 60
SLIDE_THRESHOLD_SECONDS = 30 * 60


def token_digest(token):
    if isinstance(token, str) and len(token) == 43 and token.isascii():
        return hashlib.sha256(token.encode("ascii")).hexdigest()
    return None


def new_session(db, name, previous_token=None, now=None):
    now = int(time.time()) if now is None else now
    revoke_session(db, previous_token)
    db.execute("delete from auth_session where expires_at<=?", (now,))
    token = secrets.token_urlsafe(32)
    db.execute("insert into auth_session(digest,name,expires_at) values(?,?,?)",
               (token_digest(token), name, now + LIFETIME_SECONDS))
    return token


def session_expiry(db, name, token, now=None):
    digest = token_digest(token)
    if digest is None:
        return None
    now = int(time.time()) if now is None else now
    row = db.execute("select expires_at from auth_session where digest=? and name=? and expires_at>?",
                     (digest, name, now)).fetchone()
    return row["expires_at"] if row is not None else None


def session_is_active(db, name, token, now=None):
    return session_expiry(db, name, token, now) is not None


def touch_session(db, name, token, now=None, *, threshold=SLIDE_THRESHOLD_SECONDS):
    """Extend an active session on activity so working suppliers are not dropped mid-form."""
    digest = token_digest(token)
    if digest is None:
        return False
    now = int(time.time()) if now is None else now
    new_expiry = now + LIFETIME_SECONDS
    cutoff = new_expiry - threshold
    updated = db.execute("""update auth_session set expires_at=?
                            where digest=? and name=? and expires_at>? and expires_at<=?""",
                         (new_expiry, digest, name, now, cutoff))
    return updated.rowcount == 1


def revoke_session(db, token):
    digest = token_digest(token)
    if digest is not None:
        db.execute("delete from auth_session where digest=?", (digest,))
