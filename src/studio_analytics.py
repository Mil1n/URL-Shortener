"""Workspace-scoped, aggregate-only analytics for Link Studio.

Uses completed UTC calendar days to compare like-for-like periods. The existing
click timestamps are stored as UTC ISO strings; no visitor fields are selected.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http import HTTPStatus
import re

DAYS = {7, 14, 30, 90}
DEVICES = ("desktop", "mobile", "tablet", "unknown")
SLUG = re.compile(r"^[A-Za-z0-9_-]{3,64}$")


def _get(ctx, key, default=None):
    return ctx.get(key, default) if isinstance(ctx, dict) else getattr(ctx, key, default)


def periods(days, now=None):
    if type(days) is not int or days not in DAYS:
        raise ValueError("Invalid period")
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Expected timezone-aware UTC time")
    end = now.astimezone(timezone.utc).date()
    start = end - timedelta(days=days)
    previous = start - timedelta(days=days)
    return previous, start, end


def _period(start, end):
    n = (end - start).days
    return {
        "from": start.isoformat(), "to_exclusive": end.isoformat(),
        "to": (end - timedelta(days=1)).isoformat(),
        "clicks": 0, "bot_clicks": 0,
        "devices": {device: 0 for device in DEVICES},
        "daily": [{"date": (start + timedelta(days=i)).isoformat(), "clicks": 0, "bot_clicks": 0} for i in range(n)],
    }


def percentage(current, previous):
    """No percentage is defined when the baseline is zero (including 0 → 0)."""
    return round(100 * (current - previous) / previous, 2) if previous else None


def aggregate(conn, workspace, days, slug=None, now=None):
    if not isinstance(workspace, str) or not workspace:
        raise ValueError("Missing workspace")
    previous_start, current_start, end = periods(days, now)
    if slug is not None:
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            raise ValueError("Invalid slug")
        # Never disclose whether a slug belongs to another workspace.
        exists = conn.execute("SELECT 1 FROM links WHERE workspace_id=? AND slug=?", (workspace, slug)).fetchone()
        if exists is None:
            return None
    previous = _period(previous_start, current_start)
    current = _period(current_start, end)
    dates = {row["date"]: (period, row) for period in (previous, current) for row in period["daily"]}
    # Device categories are allowlisted before aggregation; arbitrary stored
    # strings, visitors, destinations, referrers and raw events are never returned.
    source = """
        SELECT substr(c.ts,1,10) AS day,
               CASE WHEN c.device IN ('desktop','mobile','tablet') THEN c.device ELSE 'unknown' END AS coarse_device,
               COUNT(*), SUM(CASE WHEN c.is_bot=1 THEN 1 ELSE 0 END)
        FROM links AS l JOIN clicks AS c ON c.link_id=l.id
        WHERE l.workspace_id=? AND c.ts>=? AND c.ts<?
    """
    args = [workspace, previous_start.isoformat(), end.isoformat()]
    if slug is not None:
        source += " AND l.slug=?"
        args.append(slug)
    source += " GROUP BY 1,2"
    for day, device, clicks, bots in conn.execute(source, args):
        target = dates.get(day)
        if target is None:
            continue
        period, row = target
        period["clicks"] += clicks
        period["bot_clicks"] += bots
        period["devices"][device] += clicks
        row["clicks"] += clicks
        row["bot_clicks"] += bots
    comparison = {}
    for metric in ("clicks", "bot_clicks"):
        old, new = previous[metric], current[metric]
        comparison[metric] = {"difference": new - old, "percent": percentage(new, old)}
    return {
        "days": days, "timezone": "UTC", "completed_days_only": True, "slug": slug,
        "current": current, "previous": previous, "comparison": comparison,
    }


def init(conn):
    # Existing links(workspace_id) and clicks(link_id, ts) indexes cover this view.
    # No new collection, migration, persistence or visitor identifiers.
    return None


def handle(conn, ctx, method, parts, query, body=None, environ=None, config=None):
    if method != "GET":
        return HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method_not_allowed"}
    if parts:
        return HTTPStatus.NOT_FOUND, {"error": "not_found"}
    workspace = _get(ctx, "workspace_id")
    scopes = _get(ctx, "scopes", set())
    if (not isinstance(workspace, str) or not workspace or not isinstance(scopes, (set, frozenset, list, tuple))
            or ("*" not in scopes and not all(scope in scopes for scope in ("stats:read", "links:read")))):
        return HTTPStatus.FORBIDDEN, {"error": "forbidden"}
    if not isinstance(query, dict) or set(query) - {"days", "slug"}:
        return HTTPStatus.BAD_REQUEST, {"error": "invalid_query"}
    raw_days = query.get("days", ["30"])
    if not isinstance(raw_days, list) or len(raw_days) != 1 or not isinstance(raw_days[0], str) or raw_days[0] not in {"7", "14", "30", "90"}:
        return HTTPStatus.BAD_REQUEST, {"error": "invalid_period"}
    raw_slug = query.get("slug")
    slug = None
    if raw_slug is not None:
        if not isinstance(raw_slug, list) or len(raw_slug) != 1 or not isinstance(raw_slug[0], str) or not SLUG.fullmatch(raw_slug[0]):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_slug"}
        slug = raw_slug[0]
    result = aggregate(conn, workspace, int(raw_days[0]), slug)
    if result is None:
        return HTTPStatus.NOT_FOUND, {"error": "not_found"}
    return HTTPStatus.OK, result
