"""Workspace-scoped Security Center: metadata only and opt-in click retention.

No key secrets, remote checks, automatic purges, or network activity.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http import HTTPStatus

ALLOWED_DAYS = (30, 90, 180, 365)
MAX_PRUNE_ROWS = 500
PLAN_MAX_AGE_SECONDS = 600
MAX_KEY_ROWS = 100
MAX_DESTINATION_ROWS = 100
_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
_SLUG_RE = re.compile(r"[A-Za-z0-9_-]{3,64}\Z")
_DIGEST_RE = re.compile(r"[a-f0-9]{64}\Z")


def init(conn):
    """The existing tables suffice; no migrations or retention writes on startup."""


def _get(ctx, key, default=None):
    if isinstance(ctx, dict):
        return ctx.get(key, default)
    return getattr(ctx, key, default)


def _scopes(ctx):
    scopes = _get(ctx, "scopes", ())
    if not isinstance(scopes, (set, frozenset, list, tuple)):
        return set()
    return {scope for scope in scopes if isinstance(scope, str)}


def _has(ctx, *scopes):
    actual = _scopes(ctx)
    return "*" in actual or all(scope in actual for scope in scopes)


def _workspace(ctx):
    value = _get(ctx, "workspace_id")
    return value if isinstance(value, str) and value else None


def _err(status, code):
    return status, {"error": code}


def _utc_now():
    return datetime.now(timezone.utc)


def _flag(config, name):
    """Only explicit boolean configuration flags may leave the server."""
    value = _get(config, name)
    return value if type(value) is bool else None


def _policy_days(config):
    value = _get(config, "retention_days")
    return value if type(value) is int and value in ALLOWED_DAYS else None


def _is_master(scopes):
    return "*" in (part.strip() for part in str(scopes).split(","))


def _permissions(ctx):
    return {
        "keys_read": _has(ctx, "keys:read"),
        "keys_revoke": _has(ctx, "keys:read", "keys:write"),
        "retention": _has(ctx, "stats:read", "keys:write"),
        "destinations": _has(ctx, "links:read"),
    }


def _status(conn, ctx, config):
    perms = _permissions(ctx)
    result = {
        "permissions": perms,
        "retention": {
            "automatic": False,
            "configured_days": _policy_days(config) if perms["retention"] else None,
            "allowed_days": list(ALLOWED_DAYS),
            "max_batch": MAX_PRUNE_ROWS,
        },
        "keys": [],
        "keys_more": False,
    }
    # Even non-secret deployment warnings need only be shown to key managers/readers.
    if perms["keys_read"]:
        result["settings"] = {
            "default_key": _flag(config, "default_key"),
            "base_url_configured": _flag(config, "base_url_configured"),
            "https_configured": _flag(config, "https_configured"),
            "trusted_proxy_configured": _flag(config, "trusted_proxy_configured"),
            "rate_limit": "in_memory_per_process",
            "public_preview": True,
        }
        rows = conn.execute(
            """SELECT id, substr(name, 1, 160), scopes, created_at, expires_at, revoked_at, last_used_at
               FROM api_keys WHERE workspace_id=? ORDER BY id DESC LIMIT ?""",
            (_workspace(ctx), MAX_KEY_ROWS + 1),
        ).fetchall()
        current_key = _get(ctx, "key_id")
        for row in rows[:MAX_KEY_ROWS]:
            key_id, name, scopes, created, expires, revoked, used = tuple(row)
            current = key_id == current_key
            protected = _is_master(scopes)
            result["keys"].append({
                "id": key_id,
                "name": name,
                "scopes": [s.strip() for s in str(scopes).split(",") if s.strip()][:32],
                "created_at": created,
                "expires_at": expires,
                "revoked_at": revoked,
                "last_used_at": used,
                "current": current,
                "protected": protected,
                "can_revoke": perms["keys_revoke"] and not current and not protected and revoked is None,
            })
        result["keys_more"] = len(rows) > MAX_KEY_ROWS
    return HTTPStatus.OK, result


@contextmanager
def _write_lock(conn):
    """Hold a SQLite write lock for recheck + mutation; don't commit caller work."""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute("SAVEPOINT studio_security_write")
    try:
        yield
        if own:
            conn.commit()
        else:
            conn.execute("RELEASE SAVEPOINT studio_security_write")
    except BaseException:
        if own:
            conn.rollback()
        else:
            conn.execute("ROLLBACK TO SAVEPOINT studio_security_write")
            conn.execute("RELEASE SAVEPOINT studio_security_write")
        raise


def _revoke(conn, ctx, key_text, body):
    if not _has(ctx, "keys:read", "keys:write"):
        return _err(HTTPStatus.FORBIDDEN, "forbidden")
    if not isinstance(key_text, str) or not _ID_RE.fullmatch(key_text):
        return _err(HTTPStatus.BAD_REQUEST, "invalid_key_id")
    key_id = int(key_text)
    if key_id > 2**63 - 1:
        return _err(HTTPStatus.BAD_REQUEST, "invalid_key_id")
    if body.get("confirm") is not True or type(body.get("confirm_key_id")) is not int or body["confirm_key_id"] != key_id:
        return _err(HTTPStatus.BAD_REQUEST, "confirmation_required")
    if key_id == _get(ctx, "key_id"):
        return _err(HTTPStatus.FORBIDDEN, "self_revoke_forbidden")
    workspace = _workspace(ctx)
    with _write_lock(conn):
        row = conn.execute(
            "SELECT scopes, revoked_at FROM api_keys WHERE id=? AND workspace_id=?",
            (key_id, workspace),
        ).fetchone()
        if row is None:
            return _err(HTTPStatus.NOT_FOUND, "not_found")
        if _is_master(row[0]):
            return _err(HTTPStatus.FORBIDDEN, "protected_key")
        if row[1] is not None:
            return _err(HTTPStatus.CONFLICT, "already_revoked")
        timestamp = _utc_now().isoformat()
        changed = conn.execute(
            "UPDATE api_keys SET revoked_at=? WHERE id=? AND workspace_id=? AND revoked_at IS NULL",
            (timestamp, key_id, workspace),
        ).rowcount
        if changed != 1:
            return _err(HTTPStatus.CONFLICT, "key_changed")
    return HTTPStatus.OK, {"id": key_id, "revoked_at": timestamp}


def _days(body):
    value = body.get("days")
    return value if type(value) is int and value in ALLOWED_DAYS else None


def _candidates(conn, workspace, cutoff):
    # Existing timestamps are ISO UTC. The additional SQLite date check rejects
    # malformed values or off-zone strings that happen to sort before cutoff.
    rows = conn.execute(
        """SELECT c.id FROM clicks c JOIN links l ON l.id=c.link_id
           WHERE l.workspace_id=? AND c.ts < ? AND julianday(c.ts) < julianday(?)
           ORDER BY c.ts, c.id LIMIT ?""",
        (workspace, cutoff, cutoff, MAX_PRUNE_ROWS + 1),
    ).fetchall()
    return [row[0] for row in rows[:MAX_PRUNE_ROWS]], len(rows) > MAX_PRUNE_ROWS


def _plan_digest(workspace, days, cutoff, ids):
    payload = json.dumps([workspace, days, cutoff, ids], ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _preview_retention(conn, ctx, body):
    if not _has(ctx, "stats:read", "keys:write"):
        return _err(HTTPStatus.FORBIDDEN, "forbidden")
    days = _days(body)
    if days is None:
        return _err(HTTPStatus.BAD_REQUEST, "invalid_days")
    cutoff = (_utc_now() - timedelta(days=days)).isoformat()
    ids, has_more = _candidates(conn, _workspace(ctx), cutoff)
    return HTTPStatus.OK, {
        "days": days,
        "cutoff": cutoff,
        "count": len(ids),
        "has_more": has_more,
        "digest": _plan_digest(_workspace(ctx), days, cutoff, ids),
        "max_batch": MAX_PRUNE_ROWS,
        "expires_in_seconds": PLAN_MAX_AGE_SECONDS,
        "automatic": False,
    }


def _fresh_cutoff(value, days):
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        cutoff = datetime.fromisoformat(value)
        if cutoff.tzinfo is None or cutoff.utcoffset() != timedelta(0) or cutoff.isoformat() != value:
            return False
        elapsed = (_utc_now() - timedelta(days=days) - cutoff).total_seconds()
    except (ValueError, OverflowError):
        return False
    return 0 <= elapsed <= PLAN_MAX_AGE_SECONDS


def _prune_retention(conn, ctx, body):
    if not _has(ctx, "stats:read", "keys:write"):
        return _err(HTTPStatus.FORBIDDEN, "forbidden")
    days = _days(body)
    if days is None:
        return _err(HTTPStatus.BAD_REQUEST, "invalid_days")
    cutoff, count, digest = body.get("cutoff"), body.get("count"), body.get("digest")
    if (
        body.get("confirm") is not True or type(count) is not int or not 1 <= count <= MAX_PRUNE_ROWS
        or not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest)
    ):
        return _err(HTTPStatus.BAD_REQUEST, "confirmation_required")
    if not _fresh_cutoff(cutoff, days):
        return _err(HTTPStatus.CONFLICT, "retention_preview_expired")
    workspace = _workspace(ctx)
    with _write_lock(conn):
        # Recheck after the lock is acquired; never delete from a stale preview.
        if not _fresh_cutoff(cutoff, days):
            return _err(HTTPStatus.CONFLICT, "retention_preview_expired")
        ids, _ = _candidates(conn, workspace, cutoff)
        expected = _plan_digest(workspace, days, cutoff, ids)
        if len(ids) != count or not hmac.compare_digest(expected, digest):
            return _err(HTTPStatus.CONFLICT, "retention_preview_changed")
        placeholders = ",".join("?" for _ in ids)
        # Reassert tenant ownership and cutoff at the DELETE itself.
        changed = conn.execute(
            f"""DELETE FROM clicks WHERE id IN ({placeholders})
                AND link_id IN (SELECT id FROM links WHERE workspace_id=?)
                AND ts < ? AND julianday(ts) < julianday(?)""",
            (*ids, workspace, cutoff, cutoff),
        ).rowcount
        if changed != count:
            raise RuntimeError("retention_delete_count_changed")
    return HTTPStatus.OK, {"deleted": changed, "cutoff": cutoff, "days": days}


def _destinations(conn, ctx, query):
    if not _has(ctx, "links:read"):
        return _err(HTTPStatus.FORBIDDEN, "forbidden")
    values = query.get("slug", [])
    slug = values[0] if isinstance(values, list) and len(values) == 1 else None
    if not isinstance(slug, str) or not _SLUG_RE.fullmatch(slug):
        return _err(HTTPStatus.BAD_REQUEST, "invalid_slug")
    row = conn.execute(
        """SELECT id, destination_url, is_active, expires_at, safety_status
           FROM links WHERE slug=? AND workspace_id=?""",
        (slug, _workspace(ctx)),
    ).fetchone()
    if not row:
        return _err(HTTPStatus.NOT_FOUND, "not_found")
    variants = conn.execute(
        """SELECT label, destination_url, weight FROM link_destinations
           WHERE link_id=? ORDER BY id LIMIT ?""",
        (row[0], MAX_DESTINATION_ROWS + 1),
    ).fetchall()
    return HTTPStatus.OK, {
        "slug": slug,
        "destination_url": row[1],
        "is_active": bool(row[2]),
        "expires_at": row[3],
        "safety_status": row[4],
        "destinations": [{"label": v[0], "destination_url": v[1], "weight": v[2]} for v in variants[:MAX_DESTINATION_ROWS]],
        "destinations_more": len(variants) > MAX_DESTINATION_ROWS,
    }


def handle(conn, ctx, method, parts, query, body, environ, config):
    """Dispatch a security subroute; callers have already authenticated the key."""
    if not _workspace(ctx) or not _scopes(ctx):
        return _err(HTTPStatus.UNAUTHORIZED, "invalid_api_key")
    parts = list(parts)
    method = str(method).upper()
    body = body if isinstance(body, dict) else {}
    query = query if isinstance(query, dict) else {}
    if method == "GET" and parts in ([], ["status"]):
        return _status(conn, ctx, config)
    if method == "POST" and len(parts) == 3 and parts[0] == "keys" and parts[2] == "revoke":
        return _revoke(conn, ctx, parts[1], body)
    if method == "POST" and parts == ["retention", "preview"]:
        return _preview_retention(conn, ctx, body)
    if method == "POST" and parts == ["retention", "prune"]:
        try:
            return _prune_retention(conn, ctx, body)
        except (sqlite3.OperationalError, RuntimeError):
            return _err(HTTPStatus.CONFLICT, "retention_preview_changed")
    if method == "GET" and parts == ["destinations"]:
        return _destinations(conn, ctx, query)
    return _err(HTTPStatus.NOT_FOUND, "not_found")
