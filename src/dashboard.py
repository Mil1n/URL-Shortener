"""Static dashboard shell and workspace-scoped aggregates."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/assets/dashboard.css": ("dashboard.css", "text/css"),
    "/assets/dashboard.js": ("dashboard.js", "text/javascript"),
    "/assets/mark.svg": ("mark.svg", "image/svg+xml"),
    "/assets/studio.css": ("studio.css", "text/css"),
    "/assets/studio.js": ("studio.js", "text/javascript"),
    "/assets/studio-organize.css": ("studio-organize.css", "text/css"),
    "/assets/studio-organize.js": ("studio-organize.js", "text/javascript"),
    "/assets/studio-qr.css": ("studio-qr.css", "text/css"),
    "/assets/studio-qr.js": ("studio-qr.js", "text/javascript"),
    "/assets/studio-analytics.css": ("studio-analytics.css", "text/css"),
    "/assets/studio-analytics.js": ("studio-analytics.js", "text/javascript"),
    "/assets/studio-audit.css": ("studio-audit.css", "text/css"),
    "/assets/studio-audit.js": ("studio-audit.js", "text/javascript"),
    "/assets/studio-security.css": ("studio-security.css", "text/css"),
    "/assets/studio-security.js": ("studio-security.js", "text/javascript"),
}


def serve_asset(path, start_response):
    filename, content_type = ASSETS[path]
    body = (WEB / filename).read_bytes()
    start_response("200 OK", [
        ("Content-Type", content_type + "; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("X-Content-Type-Options", "nosniff"),
        ("Cache-Control", "no-cache"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", "default-src 'self'; base-uri 'none'; form-action 'none'; "
                                    "object-src 'none'; frame-ancestors 'none'; img-src 'self' blob:"),
    ])
    return [body]


def overview(conn: sqlite3.Connection, workspace: str, days: int, *, include_stats: bool) -> dict:
    now = datetime.now(timezone.utc)
    counts = conn.execute(
        """SELECT COUNT(*) AS total_links,
                  COUNT(CASE WHEN is_active AND (expires_at IS NULL OR expires_at >= ?) THEN 1 END)
                      AS active_links
           FROM links WHERE workspace_id = ?""",
        (now.isoformat(), workspace),
    ).fetchone()
    result = dict(counts, workspace_id=workspace)
    if not include_stats:
        return result

    first = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    params = (workspace, first.isoformat(), now.isoformat())
    source = """ FROM clicks c JOIN links l ON l.id = c.link_id
                 WHERE l.workspace_id = ? AND c.ts BETWEEN ? AND ?"""
    totals = conn.execute(
        "SELECT COUNT(*) AS total_clicks, COUNT(DISTINCT c.ip_hash) AS unique_clicks" + source, params
    ).fetchone()
    daily = dict(conn.execute(
        "SELECT substr(c.ts, 1, 10), COUNT(*)" + source + " GROUP BY 1", params
    ))
    devices = dict(conn.execute(
        "SELECT c.device, COUNT(*)" + source + " GROUP BY 1 ORDER BY 2 DESC", params
    ))
    dates = [(first.date() + timedelta(days=i)).isoformat() for i in range(days)]
    result["stats"] = dict(totals, devices=devices, clicks_by_day=[
        {"date": date, "clicks": daily.get(date, 0)} for date in dates
    ])
    return result
