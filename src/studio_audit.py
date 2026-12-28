"""Workspace-local link lifecycle audit. No destination data in the audit log."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from src.validation import safety_status_for_url, validate_destination_url, validate_slug

FIELDS = ("destination_url", "expires_at", "is_active", "safety_status")
ACTIONS = {"created", "updated", "disabled", "restored"}
RETENTION = 5000
MAX_VARIANTS = 50


def init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS studio_link_audit (
      id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL,
      slug TEXT NOT NULL, ts TEXT NOT NULL, action TEXT NOT NULL,
      changed TEXT NOT NULL, is_active INTEGER NOT NULL, expires_at TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_studio_link_audit_workspace ON studio_link_audit(workspace_id,id DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_studio_link_audit_slug ON studio_link_audit(workspace_id,slug,id DESC)")


def _ctx(ctx, key):
    return ctx.get(key) if isinstance(ctx, dict) else getattr(ctx, key, None)


def _can(ctx, scope):
    scopes = _ctx(ctx, "scopes") or set()
    return "*" in scopes or scope in scopes


def _now():
    return datetime.now(timezone.utc)


def _expiry(value):
    """Return canonical UTC timestamp or None; deliberately reject malformed legacy values."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid_expiry")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("invalid_expiry")
    return dt.astimezone(timezone.utc)


def _expiry_text(value):
    try:
        dt = _expiry(value)
        return dt.isoformat() if dt else None
    except (ValueError, OverflowError):
        return None


def record(conn, ctx, action, before, after):
    """Call inside the same transaction as the original successful write."""
    if action not in ACTIONS or after is None:
        raise ValueError("invalid_audit_action")
    after = dict(after)
    before = dict(before) if before is not None else None
    workspace = _ctx(ctx, "workspace_id")
    if workspace != after["workspace_id"] or (before is not None and before["workspace_id"] != workspace):
        raise ValueError("audit_workspace_mismatch")
    slug = after["slug"]
    if validate_slug(slug):
        raise ValueError("invalid_audit_slug")
    changed = [key for key in FIELDS if before is None or before.get(key) != after.get(key)]
    if before is None and conn.execute("SELECT 1 FROM link_destinations WHERE link_id=? LIMIT 1", (after["id"],)).fetchone():
        changed.append("destinations")
    if not changed:
        return  # do not invent a change on idempotent write
    conn.execute("""INSERT INTO studio_link_audit(workspace_id,slug,ts,action,changed,is_active,expires_at)
      VALUES(?,?,?,?,?,?,?)""", (workspace, slug, _now().isoformat(), action, json.dumps(changed), int(bool(after["is_active"])), _expiry_text(after["expires_at"])))
    conn.execute("""DELETE FROM studio_link_audit WHERE workspace_id=? AND id IN (
      SELECT id FROM studio_link_audit WHERE workspace_id=? ORDER BY id DESC LIMIT -1 OFFSET ?)""",
      (workspace, workspace, RETENTION))


def _paging(query):
    def one(name, default):
        values = query.get(name, [str(default)])
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,19}", values[0]):
            raise ValueError("invalid_pagination")
        n = int(values[0])
        if n < 1 or n > 9223372036854775807:
            raise ValueError("invalid_pagination")
        return n
    limit = one("limit", 30)
    if limit > 100:
        raise ValueError("invalid_pagination")
    return one("before", 9223372036854775807), limit


def _status(row, now):
    try:
        expiry = _expiry(row["expires_at"])
    except (ValueError, OverflowError):
        return "invalid_expiry"
    if expiry and expiry <= now:
        return "expired"
    if not row["is_active"]:
        return "disabled"
    return "active"


def _public_destination(url):
    """Conservative syntax/hostname checks only, no DNS, HTTP or reputation requests."""
    if validate_destination_url(url):
        return False
    if safety_status_for_url(url) == "suspicious" or "\\" in url:
        return False
    parsed = urlparse(url)
    host = parsed.hostname.rstrip(".").lower()
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
        return False
    labels = host.split(".")
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,62}", labels[-1]):
        return False
    if not all(1<=len(label)<=63 and not label.startswith("-") and not label.endswith("-") for label in labels):
        return False
    return labels[-1] not in {"local", "localhost", "internal", "lan", "home", "onion", "invalid", "test"}


def _review(conn, ctx, slug):
    row = conn.execute("SELECT * FROM links WHERE workspace_id=? AND slug=?", (_ctx(ctx,"workspace_id"),slug)).fetchone()
    if row is None:
        return None, None
    variants = [dict(r) for r in conn.execute(
        "SELECT label,destination_url,weight FROM link_destinations WHERE link_id=? ORDER BY id LIMIT ?", (row["id"],MAX_VARIANTS+1))]
    latest = conn.execute("SELECT max(id) FROM studio_link_audit WHERE workspace_id=? AND slug=?", (_ctx(ctx,"workspace_id"),slug)).fetchone()[0]
    status = _status(row,_now())
    reason = None
    if status != "disabled":
        reason = "only_disabled_unexpired"
    elif row["safety_status"] == "suspicious" or not _public_destination(row["destination_url"]):
        reason = "unsafe_primary"
    elif len(variants)>MAX_VARIANTS:
        reason = "too_many_variants"
    elif variants and not any(v["destination_url"]==row["destination_url"] for v in variants):
        reason = "missing_primary_variant"
    elif any(not isinstance(v["label"],str) or not v["label"].strip() or len(v["label"])>64
             or type(v["weight"]) is not int or not 1<=v["weight"]<=10000
             or not _public_destination(v["destination_url"]) for v in variants):
        reason = "unsafe_variant"
    # Review token is a state fingerprint only, not a credential. It is not stored.
    # Includes the latest audit event to detect changes that restored the old value.
    revision = hashlib.sha256(json.dumps([dict(row),variants,latest], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    result = {"slug":row["slug"],"status":status,"expires_at":_expiry_text(row["expires_at"]),
              "destination_url":row["destination_url"],"destinations":variants[:MAX_VARIANTS],
              "variants_truncated":len(variants)>MAX_VARIANTS,
              "eligible":reason is None,"reason":reason,"revision":revision}
    return row,result


def handle(conn, ctx, method, parts, query, body, environ, config):
    if not _ctx(ctx,"workspace_id"):
        return 401,{"error":"unauthorized"}
    if not _can(ctx,"links:read"):
        return 403,{"error":"forbidden"}
    workspace = _ctx(ctx,"workspace_id")
    parts = list(parts)
    if method=="GET" and parts in ([],["events"],["inventory"]):
        try:
            before,limit = _paging(query)
        except (ValueError,TypeError):
            return 400,{"error":"invalid_pagination"}
        if parts == ["inventory"]:
            now = _now()
            rows = conn.execute("""SELECT id,slug,is_active,expires_at FROM links
              WHERE workspace_id=? AND id<? AND (is_active=0 OR (expires_at IS NOT NULL AND
                (julianday(expires_at) IS NULL OR julianday(expires_at)<=julianday(?))))
              ORDER BY id DESC LIMIT ?""",(workspace,before,now.isoformat(),limit+1)).fetchall()
            items=[{"id":r["id"],"slug":r["slug"],"is_active":bool(r["is_active"]),
                    "expires_at":_expiry_text(r["expires_at"]),"status":_status(r,now)} for r in rows[:limit]]
        else:
            rows=conn.execute("""SELECT id,slug,ts,action,changed,is_active,expires_at FROM studio_link_audit
              WHERE workspace_id=? AND id<? ORDER BY id DESC LIMIT ?""",(workspace,before,limit+1)).fetchall()
            items=[{**dict(r),"changed":json.loads(r["changed"]),"is_active":bool(r["is_active"])} for r in rows[:limit]]
        return 200,{"items":items,"next_before":str(rows[limit-1]["id"]) if len(rows)>limit else None,
                    "server_time":_now().isoformat(),"retention":RETENTION}
    if len(parts)==2 and parts[0] in {"review","restore"} and not validate_slug(parts[1]):
        slug=parts[1]
        if method=="GET" and parts[0]=="review":
            _,review=_review(conn,ctx,slug)
            return (200,review) if review else (404,{"error":"not_found"})
        if method=="POST" and parts[0]=="restore":
            if not _can(ctx,"links:write"):
                return 403,{"error":"forbidden"}
            if not isinstance(body,dict) or set(body)!={"revision","confirm"} or body["confirm"] is not True or not isinstance(body["revision"],str) or not re.fullmatch("[0-9a-f]{64}",body["revision"]):
                return 400,{"error":"review_confirmation_required"}
            row,review=_review(conn,ctx,slug)
            if row is None:
                return 404,{"error":"not_found"}
            if not hmac.compare_digest(review["revision"],body["revision"]):
                return 409,{"error":"audit_review_stale"}
            if not review["eligible"]:
                return 409,{"error":review["reason"]}
            # Caller owns BEGIN IMMEDIATE. No changes to destination or expiration.
            updated=conn.execute("UPDATE links SET is_active=1 WHERE id=? AND workspace_id=? AND is_active=0",(row["id"],workspace))
            if updated.rowcount!=1:
                return 409,{"error":"audit_review_stale"}
            after=conn.execute("SELECT * FROM links WHERE id=? AND workspace_id=?",(row["id"],workspace)).fetchone()
            record(conn,ctx,"restored",row,after)
            return 200,{"slug":slug,"is_active":True}
    return 404,{"error":"route_not_found"}
