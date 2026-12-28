"""Lightweight modern URL shortener prototype (SQLite).

Run:
    python -m src.server

Optional env:
    SHORTENER_DB_PATH=shortener.db
    SHORTENER_API_KEY=your-generated-key
    SHORTENER_BASE_URL=http://127.0.0.1:8080
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import json
import os
import random
import secrets
import sqlite3
import string
import urllib.error
import urllib.request
from contextlib import closing
from http import HTTPStatus
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse

from src import dashboard as ui, studio, studio_preview
from src.pages import validate_page, page_payload, public_html
from src.analytics import classify_user_agent, country_from_environ, is_bot
from src.ratelimit import InMemoryRateLimiter
from src.share import share_svg
from src.time_utils import is_expired, now_iso, parse_iso_datetime
from src.validation import RESERVED_SLUGS, SLUG_RE, safety_status_for_url, validate_destination_url, validate_slug
from wsgiref.simple_server import make_server


DB_PATH = os.getenv("SHORTENER_DB_PATH", "shortener.db")
API_KEY = os.getenv("SHORTENER_API_KEY", "")
BIND = os.getenv("SHORTENER_BIND", "127.0.0.1")
TRUST_PROXY = os.getenv("SHORTENER_TRUST_PROXY", "") == "1"
BASE_URL = os.getenv("SHORTENER_BASE_URL", "").rstrip("/")
DEFAULT_WORKSPACE_ID = os.getenv("SHORTENER_WORKSPACE_ID", "default")
WEBHOOK_TIMEOUT_SECONDS = float(os.getenv("SHORTENER_WEBHOOK_TIMEOUT", "2"))
WEBHOOK_DELIVERY_ENABLED = os.getenv("SHORTENER_ENABLE_WEBHOOK_DELIVERY", "") == "1"
WEBHOOK_ALLOWLIST = frozenset(
    value.strip() for value in os.getenv("SHORTENER_WEBHOOK_ALLOWLIST", "").splitlines()
    if value.strip().startswith("https://") and not validate_destination_url(value.strip())
)

class _NoWebhookRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

_WEBHOOK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoWebhookRedirect())

MAX_BODY_BYTES = 1_000_000
MAX_CSV_ROWS = 1000
CREATE_RATE_LIMIT = 60
REDIRECT_RATE_LIMIT = 600
RATE_LIMIT_WINDOW_SECONDS = 60
_RATE_LIMITER = InMemoryRateLimiter(RATE_LIMIT_WINDOW_SECONDS)
_RATE_LIMITS = _RATE_LIMITER.buckets


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    if column not in column_names(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id TEXT NOT NULL DEFAULT 'default',
            name TEXT NOT NULL,
            key_hash TEXT UNIQUE NOT NULL,
            scopes TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT,
            last_used_at TEXT,
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
        );

        CREATE TABLE IF NOT EXISTS links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            destination_url TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            workspace_id TEXT NOT NULL DEFAULT 'default',
            owner_key_id INTEGER,
            safety_status TEXT NOT NULL DEFAULT 'unchecked'
        );

        CREATE TABLE IF NOT EXISTS personal_pages (
            slug TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
            title TEXT NOT NULL, description TEXT NOT NULL, links_json TEXT NOT NULL,
            published INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS link_destinations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_id INTEGER NOT NULL,
            label TEXT NOT NULL,
            destination_url TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 100,
            created_at TEXT NOT NULL,
            FOREIGN KEY(link_id) REFERENCES links(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS clicks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_id INTEGER NOT NULL,
            ts TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            user_agent TEXT,
            referrer TEXT,
            is_bot INTEGER NOT NULL DEFAULT 0,
            device TEXT NOT NULL DEFAULT 'unknown',
            browser TEXT NOT NULL DEFAULT 'unknown',
            os TEXT NOT NULL DEFAULT 'unknown',
            country TEXT NOT NULL DEFAULT 'unknown',
            variant_label TEXT,
            FOREIGN KEY(link_id) REFERENCES links(id)
        );

        CREATE TABLE IF NOT EXISTS webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id TEXT NOT NULL DEFAULT 'default',
            url TEXT NOT NULL,
            events TEXT NOT NULL,
            secret TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
        );

        CREATE TABLE IF NOT EXISTS webhook_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            webhook_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            response_code INTEGER,
            error TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT,
            created_at TEXT NOT NULL,
            delivered_at TEXT,
            FOREIGN KEY(webhook_id) REFERENCES webhooks(id)
        );

        CREATE INDEX IF NOT EXISTS idx_links_workspace ON links(workspace_id);
        CREATE INDEX IF NOT EXISTS idx_clicks_link_id ON clicks(link_id);
        CREATE INDEX IF NOT EXISTS idx_clicks_link_bot ON clicks(link_id, is_bot);
        CREATE INDEX IF NOT EXISTS idx_clicks_link_ip ON clicks(link_id, ip_hash);
        CREATE INDEX IF NOT EXISTS idx_clicks_link_ts ON clicks(link_id, ts);
        CREATE INDEX IF NOT EXISTS idx_clicks_link_variant ON clicks(link_id, variant_label);
        """
    )
    conn.execute("INSERT OR IGNORE INTO workspaces(id, name, created_at) VALUES(?,?,?)", (DEFAULT_WORKSPACE_ID, "Default", now_iso()))
    for table, additions in {
        "links": [("workspace_id", "TEXT NOT NULL DEFAULT 'default'"), ("owner_key_id", "INTEGER"), ("safety_status", "TEXT NOT NULL DEFAULT 'unchecked'")],
        "clicks": [("device", "TEXT NOT NULL DEFAULT 'unknown'"), ("browser", "TEXT NOT NULL DEFAULT 'unknown'"), ("os", "TEXT NOT NULL DEFAULT 'unknown'"), ("country", "TEXT NOT NULL DEFAULT 'unknown'"), ("variant_label", "TEXT")],
        "webhook_deliveries": [("payload", "TEXT NOT NULL DEFAULT '{}'"), ("attempts", "INTEGER NOT NULL DEFAULT 0"), ("next_attempt_at", "TEXT"), ("delivered_at", "TEXT")],
    }.items():
        for column, definition in additions:
            ensure_column(conn, table, column, definition)
    studio.init(conn)
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(?,?)", (1, now_iso()))
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES(?,?)", (2, now_iso()))
    conn.commit()
    conn.close()


def json_response(start_response, status: HTTPStatus, payload: dict | list):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text_response(start_response, status, body, "application/json; charset=utf-8")


def text_response(start_response, status: HTTPStatus, payload: str, content_type: str = "text/plain; charset=utf-8"):
    body = payload.encode("utf-8")
    start_response(f"{status.value} {status.phrase}", [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
    ])
    return [body]


def make_slug(n: int = 7) -> str:
    chars = string.ascii_letters + string.digits
    return "".join(random.SystemRandom().choice(chars) for _ in range(n))


def hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def scopes_from_row(row: sqlite3.Row | None) -> set[str]:
    if not row:
        return {"*"}
    return {scope.strip() for scope in row["scopes"].split(",") if scope.strip()}


def api_context(environ) -> dict | None:
    raw = environ.get("HTTP_X_API_KEY", "")
    if not raw:
        return None
    if API_KEY and secrets.compare_digest(raw.encode("utf-8"), API_KEY.encode("utf-8")):
        if API_KEY == "dev-secret-key" and (environ.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"} or TRUST_PROXY):
            return None
        return {"workspace_id": DEFAULT_WORKSPACE_ID, "key_id": None, "scopes": {"*"}, "legacy": True}
    conn = db()
    row = conn.execute("SELECT * FROM api_keys WHERE key_hash=? AND revoked_at IS NULL", (hash_key(raw),)).fetchone()
    if not row:
        conn.close()
        return None
    if row["expires_at"] and is_expired(row["expires_at"]):
        conn.close()
        return None
    conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now_iso(), row["id"]))
    conn.commit()
    conn.close()
    return {"workspace_id": row["workspace_id"], "key_id": row["id"], "scopes": scopes_from_row(row), "legacy": False}


def has_scope(context: dict, scope: str) -> bool:
    return "*" in context["scopes"] or scope in context["scopes"]


def require_api_key(environ, scope: str | None = None) -> dict | None:
    context = api_context(environ)
    if not context:
        return None
    if scope and not has_scope(context, scope):
        return None
    return context


def auth_error(environ, scope: str | None = None) -> HTTPStatus:
    context = api_context(environ)
    if not context:
        return HTTPStatus.UNAUTHORIZED
    if scope and not has_scope(context, scope):
        return HTTPStatus.FORBIDDEN
    return HTTPStatus.UNAUTHORIZED


def client_ip(environ) -> str:
    forwarded_for = environ.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip() if TRUST_PROXY else ""
    return forwarded_for or environ.get("REMOTE_ADDR", "0.0.0.0")


def rate_limited(scope: str, key: str, limit: int) -> bool:
    return _RATE_LIMITER.is_limited(scope, key, limit)


def parse_json_body(environ) -> dict:
    try:
        size = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        size = 0
    if size < 0 or size > MAX_BODY_BYTES:
        raise ValueError("request_body_too_large")
    raw = environ["wsgi.input"].read(size).decode("utf-8") if size else ""
    if not raw:
        return {}
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("json_object_required")
    return payload


def add_utm_params(url: str, payload: dict) -> str:
    utm = {key: str(payload[key]).strip() for key in ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term") if payload.get(key)}
    if not utm:
        return url
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update(utm)
    return urlunparse(parsed._replace(query=urlencode(query)))


def public_short_url(environ, slug: str) -> str:
    if BASE_URL:
        return f"{BASE_URL}/{slug}"
    scheme = environ.get("wsgi.url_scheme", "http")
    host = environ.get("HTTP_HOST") or environ.get("SERVER_NAME", "127.0.0.1")
    return f"{scheme}://{host}/{slug}"


def row_destinations(conn: sqlite3.Connection, link_id: int) -> list[dict]:
    return [dict(row) for row in conn.execute("SELECT label, destination_url, weight FROM link_destinations WHERE link_id=? ORDER BY id", (link_id,)).fetchall()]


def link_payload(environ, row: sqlite3.Row, conn: sqlite3.Connection | None = None) -> dict:
    own_conn = conn or db()
    destinations = row_destinations(own_conn, row["id"])
    if conn is None:
        own_conn.close()
    payload = {
        "slug": row["slug"],
        "destination_url": row["destination_url"],
        "short_url": public_short_url(environ, row["slug"]),
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "is_active": bool(row["is_active"]),
        "workspace_id": row["workspace_id"],
        "safety_status": row["safety_status"],
    }
    if "total_clicks" in row.keys():
        payload["total_clicks"] = row["total_clicks"]
    if destinations:
        payload["destinations"] = destinations
    return payload


def normalized_destinations(payload: dict, primary_url: str) -> list[dict]:
    raw = payload.get("destinations")
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise ValueError("destinations_must_be_non_empty_list")
    result = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError("destination_item_must_be_object")
        url = add_utm_params(str(item.get("url") or item.get("destination_url") or "").strip(), payload)
        error = validate_destination_url(url)
        if error:
            raise ValueError(error)
        weight = int(item.get("weight", 100))
        if weight <= 0 or weight > 10000:
            raise ValueError("destination_weight_must_be_1_10000")
        result.append({"label": str(item.get("label") or f"variant-{index}").strip()[:64], "destination_url": url, "weight": weight})
    if not any(item["destination_url"] == primary_url for item in result):
        result.insert(0, {"label": "control", "destination_url": primary_url, "weight": 100})
    return result


def create_link(environ, start_response, payload: dict, context: dict):
    for field in ("destination_url", "slug", "expires_at"):
        if payload.get(field) is not None and not isinstance(payload[field], str):
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
    destination = (payload.get("destination_url") or "").strip()
    if validate_destination_url(destination):
        return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": validate_destination_url(destination)})
    destination = add_utm_params(destination, payload)
    slug = (payload.get("slug") or "").strip() or make_slug()
    expires_raw = (payload.get("expires_at") or "").strip() or None
    url_error = validate_destination_url(destination)
    if url_error:
        return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": url_error})
    slug_error = validate_slug(slug)
    if slug_error:
        return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": slug_error})
    try:
        expires_at = parse_iso_datetime(expires_raw)
        destinations = normalized_destinations(payload, destination)
    except (ValueError, TypeError) as exc:
        return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": str(exc) or "invalid_payload"})
    conn = db()
    try:
        safety = safety_status_for_url(destination)
        conn.execute(
            "INSERT INTO links(slug, destination_url, created_at, expires_at, is_active, workspace_id, owner_key_id, safety_status) VALUES(?,?,?,?,1,?,?,?)",
            (slug, destination, now_iso(), expires_at, context["workspace_id"], context["key_id"], safety),
        )
        link_id = conn.execute("SELECT id FROM links WHERE slug=?", (slug,)).fetchone()["id"]
        for item in destinations:
            conn.execute(
                "INSERT INTO link_destinations(link_id, label, destination_url, weight, created_at) VALUES(?,?,?,?,?)",
                (link_id, item["label"], item["destination_url"], item["weight"], now_iso()),
            )
        row = conn.execute("SELECT * FROM links WHERE slug=?", (slug,)).fetchone()
        studio.module_for("audit").record(conn, context, "created", None, row)
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return json_response(start_response, HTTPStatus.CONFLICT, {"error": "slug_taken"})
    response = link_payload(environ, row, conn)
    conn.close()
    return json_response(start_response, HTTPStatus.CREATED, response)


def choose_destination(conn: sqlite3.Connection, link: sqlite3.Row, visitor_key: str) -> tuple[str, str | None]:
    variants = conn.execute("SELECT label, destination_url, weight FROM link_destinations WHERE link_id=?", (link["id"],)).fetchall()
    if not variants:
        return link["destination_url"], None
    total = sum(max(1, row["weight"]) for row in variants)
    seed = hashlib.sha256(f"{link['id']}|{visitor_key}".encode("utf-8")).hexdigest()
    pick = (int(seed, 16) % total) + 1
    upto = 0
    for row in variants:
        upto += max(1, row["weight"])
        if pick <= upto:
            return row["destination_url"], row["label"]
    last = variants[-1]
    return last["destination_url"], last["label"]


def enqueue_webhook_events(conn: sqlite3.Connection, workspace_id: str, event: str, payload: dict) -> int:
    hooks = conn.execute("SELECT * FROM webhooks WHERE workspace_id=? AND is_active=1", (workspace_id,)).fetchall()
    body = json.dumps({"event": event, "payload": payload}, ensure_ascii=False, separators=(",", ":"))
    queued = 0
    for hook in hooks:
        events = {item.strip() for item in hook["events"].split(",")}
        if event not in events and "*" not in events:
            continue
        conn.execute(
            "INSERT INTO webhook_deliveries(webhook_id, event, payload, status, next_attempt_at, created_at) VALUES(?,?,?,?,?,?)",
            (hook["id"], event, body, "pending", now_iso(), now_iso()),
        )
        queued += 1
    return queued


def process_webhook_deliveries(conn: sqlite3.Connection, workspace_id: str, limit: int = 20) -> dict:
    if not WEBHOOK_ALLOWLIST:
        return {"processed": 0, "delivered": 0, "failed": 0, "blocked": 0}
    placeholders = ",".join("?" for _ in WEBHOOK_ALLOWLIST)
    rows = conn.execute(
        f"""
        SELECT d.*, w.url, w.secret
        FROM webhook_deliveries d
        JOIN webhooks w ON w.id=d.webhook_id
        WHERE w.workspace_id=? AND w.is_active=1 AND w.url IN ({placeholders})
          AND d.status IN ('pending','failed')
          AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=?)
          AND d.attempts < 3
        ORDER BY d.id
        LIMIT ?
        """,
        (workspace_id, *sorted(WEBHOOK_ALLOWLIST), now_iso(), limit),
    ).fetchall()
    delivered = 0
    failed = 0
    blocked = 0
    for row in rows:
        # Only exact operator-approved HTTPS recipients. Never follow a redirect
        # or use environment proxy configuration. Unapproved queues stay intact.
        if row["url"] not in WEBHOOK_ALLOWLIST:
            blocked += 1
            continue
        body = row["payload"].encode("utf-8")
        signature = hmac.new(row["secret"].encode("utf-8"), body, hashlib.sha256).hexdigest()
        request = urllib.request.Request(row["url"], data=body, method="POST", headers={"Content-Type": "application/json", "X-Shortener-Signature": signature})
        status = "delivered"
        code = None
        error = None
        delivered_at = now_iso()
        try:
            with _WEBHOOK_OPENER.open(request, timeout=WEBHOOK_TIMEOUT_SECONDS) as response:
                code = response.status
        except urllib.error.HTTPError as exc:
            status = "failed"
            code = exc.code
            error = str(exc)
            delivered_at = None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            status = "failed"
            error = str(exc)
            delivered_at = None
        attempts = row["attempts"] + 1
        next_attempt_at = None if status == "delivered" or attempts >= 3 else now_iso()
        conn.execute(
            "UPDATE webhook_deliveries SET status=?, response_code=?, error=?, attempts=?, next_attempt_at=?, delivered_at=? WHERE id=?",
            (status, code, error, attempts, next_attempt_at, delivered_at, row["id"]),
        )
        delivered += 1 if status == "delivered" else 0
        failed += 1 if status == "failed" else 0
    return {"processed": delivered + failed, "delivered": delivered, "failed": failed, "blocked": blocked}


def debug_listing(environ, start_response):
    context = require_api_key(environ, "links:read")
    if not context:
        return json_response(start_response, auth_error(environ, "links:read"), {"error": "invalid_api_key"})
    conn = db()
    rows = conn.execute(
        """SELECT slug, destination_url, created_at, is_active, safety_status FROM links
           WHERE workspace_id=? ORDER BY id DESC LIMIT 50""", (context["workspace_id"],)
    ).fetchall()
    conn.close()
    items = "".join(
        f"<tr><td><a href='/{html.escape(row['slug'])}'>{html.escape(row['slug'])}</a></td><td>{html.escape(row['destination_url'])}</td><td>{html.escape(row['created_at'])}</td><td>{'active' if row['is_active'] else 'disabled'}</td><td>{html.escape(row['safety_status'])}</td></tr>"
        for row in rows
    )
    page = f"""<!doctype html><html><head><meta charset='utf-8'><title>URL Shortener Admin</title><style>body{{font-family:system-ui;margin:2rem}}table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:.6rem;text-align:left}}</style></head><body><h1>Debug link listing</h1><p>Latest 50 links in this workspace.</p><table><thead><tr><th>Slug</th><th>Destination</th><th>Created</th><th>Status</th><th>Safety</th></tr></thead><tbody>{items}</tbody></table></body></html>"""
    return text_response(start_response, HTTPStatus.OK, page, "text/html; charset=utf-8")


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    if method == "GET":
        if path in ui.ASSETS:
            return ui.serve_asset(path, start_response)
        # Keep the header-authenticated debug listing for existing API clients.
        if path == "/admin" and not environ.get("HTTP_X_API_KEY") and "text/html" in environ.get("HTTP_ACCEPT", ""):
            return ui.serve_asset("/", start_response)

    init_db()
    query = parse_qs(environ.get("QUERY_STRING", ""))

    if path.startswith("/api/studio/"):
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            return json_response(start_response, HTTPStatus.METHOD_NOT_ALLOWED, {"error": "invalid_method"})
        context = api_context(environ)
        if not context:
            return json_response(start_response, HTTPStatus.UNAUTHORIZED, {"error": "invalid_api_key"})
        if rate_limited("studio", client_ip(environ), 120):
            return json_response(start_response, HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"})
        try:
            body = {} if method == "GET" else parse_json_body(environ)
        except (ValueError, TypeError, UnicodeDecodeError, OverflowError):
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
        config = {
            "default_key": not API_KEY or API_KEY == "dev-secret-key",
            "base_url_configured": bool(BASE_URL),
            "https_configured": BASE_URL.startswith("https://"),
            "trusted_proxy_configured": TRUST_PROXY,
            "retention_days": None,
            "base_url": BASE_URL,
            "short_url": lambda slug: public_short_url(environ, slug),
        }
        try:
            with closing(db()) as conn:
                # A revocation racing against a mutation cannot commit with a
                # stale context. Read data in a consistent transaction too.
                conn.execute("BEGIN" if method == "GET" else "BEGIN IMMEDIATE")
                if context["key_id"] is not None:
                    key = conn.execute("SELECT workspace_id, scopes, expires_at, revoked_at FROM api_keys WHERE id=?", (context["key_id"],)).fetchone()
                    if not key or key["revoked_at"] or key["workspace_id"] != context["workspace_id"] or is_expired(key["expires_at"]):
                        conn.rollback()
                        return json_response(start_response, HTTPStatus.UNAUTHORIZED, {"error": "invalid_api_key"})
                    context = dict(context, scopes=scopes_from_row(key))
                status, result = studio.handle(conn, context, method, path[len("/api/studio/"):].split("/"), parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True), body, environ, config)
                if 200 <= int(status) < 300:
                    conn.commit()
                else:
                    conn.rollback()
            return json_response(start_response, HTTPStatus(status), result)
        except (ValueError, TypeError, OverflowError, UnicodeError):
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
        except sqlite3.IntegrityError:
            return json_response(start_response, HTTPStatus.CONFLICT, {"error": "conflict"})
        except sqlite3.OperationalError:
            return json_response(start_response, HTTPStatus.SERVICE_UNAVAILABLE, {"error": "database_busy"})

    if path == "/api/pages" and method in {"GET", "POST"}:
        scope = "links:read" if method == "GET" else "links:write"
        context = require_api_key(environ, scope)
        if not context:
            return json_response(start_response, auth_error(environ, scope), {"error": "invalid_api_key"})
        with closing(db()) as conn:
            if method == "GET":
                rows = conn.execute("SELECT * FROM personal_pages WHERE workspace_id=? ORDER BY created_at DESC LIMIT 100",(context["workspace_id"],)).fetchall()
                return json_response(start_response, HTTPStatus.OK, {"pages":[page_payload(row) for row in rows]})
            try:
                slug,title,description,links,published = validate_page(parse_json_body(environ))
                existing = conn.execute("SELECT workspace_id FROM personal_pages WHERE slug=?",(slug,)).fetchone()
                if existing and existing["workspace_id"] != context["workspace_id"]:
                    return json_response(start_response, HTTPStatus.CONFLICT, {"error":"slug_taken"})
                if not existing and conn.execute("SELECT count(*) n FROM personal_pages WHERE workspace_id=?",(context["workspace_id"],)).fetchone()["n"] >= 100:
                    return json_response(start_response, HTTPStatus.CONFLICT, {"error":"page_limit"})
                if existing:
                    conn.execute("UPDATE personal_pages SET title=?,description=?,links_json=?,published=? WHERE slug=? AND workspace_id=?",(title,description,links,published,slug,context["workspace_id"]))
                else:
                    conn.execute("INSERT INTO personal_pages VALUES(?,?,?,?,?,?,?)",(slug,context["workspace_id"],title,description,links,published,now_iso()))
                conn.commit()
                saved=conn.execute("SELECT * FROM personal_pages WHERE slug=?",(slug,)).fetchone()
                return json_response(start_response,HTTPStatus.OK if existing else HTTPStatus.CREATED,page_payload(saved))
            except (ValueError,TypeError):
                return json_response(start_response,HTTPStatus.BAD_REQUEST,{"error":"invalid_page"})

    if method == "GET" and path.startswith("/p/"):
        parts=path.strip("/").split("/")
        if len(parts) not in (2,3) or (len(parts)==3 and parts[2]!="qr"):
            return text_response(start_response,HTTPStatus.NOT_FOUND,"Not found")
        with closing(db()) as conn:
            row=conn.execute("SELECT * FROM personal_pages WHERE slug=? AND published=1",(parts[1],)).fetchone()
        if not row:
            return text_response(start_response,HTTPStatus.NOT_FOUND,"Not found")
        if len(parts)==3:
            try: content=share_svg(public_short_url(environ,"p/"+parts[1])).encode("utf-8")
            except ValueError: return text_response(start_response,HTTPStatus.BAD_REQUEST,"QR too long")
            content_type="image/svg+xml"
        else:
            content=public_html(row).encode("utf-8")
            content_type="text/html; charset=utf-8"
        start_response("200 OK",[("Content-Type",content_type),("Content-Length",str(len(content))),("Cache-Control","no-store"),("Referrer-Policy","no-referrer"),("X-Content-Type-Options","nosniff"),("X-Robots-Tag","noindex, nofollow"),("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")])
        return [content]

    if method == "GET" and path == "/health":
        return json_response(start_response, HTTPStatus.OK, {"status": "ok"})
    if method == "GET" and path == "/admin":
        return debug_listing(environ, start_response)

    if method == "GET" and path == "/api/overview":
        context = require_api_key(environ, "links:read")
        if not context:
            return json_response(start_response, auth_error(environ, "links:read"), {"error": "invalid_api_key"})
        days = query.get("days", ["7"])[0]
        if days not in {"7", "14", "30"}:
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_days"})
        if rate_limited("overview", client_ip(environ), CREATE_RATE_LIMIT):
            return json_response(start_response, HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"})
        with closing(db()) as conn:
            data = ui.overview(conn, context["workspace_id"], int(days), include_stats=has_scope(context, "stats:read"))
        data["can_edit"] = has_scope(context, "links:write")
        return json_response(start_response, HTTPStatus.OK, data)

    if path == "/api/keys" and method in {"GET", "POST"}:
        scope = "keys:write" if method == "POST" else "keys:read"
        context = require_api_key(environ, scope)
        if not context:
            return json_response(start_response, auth_error(environ, scope), {"error": "invalid_api_key"})
        conn = db()
        if method == "GET":
            rows = conn.execute("SELECT id, workspace_id, name, scopes, created_at, expires_at, revoked_at, last_used_at FROM api_keys WHERE workspace_id=? ORDER BY id DESC", (context["workspace_id"],)).fetchall()
            conn.close()
            return json_response(start_response, HTTPStatus.OK, {"api_keys": [dict(row) for row in rows]})
        try:
            body = parse_json_body(environ)
            expiration = body.get("expires_at")
            if expiration is not None and not isinstance(expiration, str):
                raise ValueError("invalid_expires_at")
            expires_at = parse_iso_datetime((expiration or "").strip() or None)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            conn.close()
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
        raw_key = "sk_" + secrets.token_urlsafe(32)
        requested_scopes = body.get("scopes", ["links:read", "links:write", "stats:read"])
        allowed_scopes = {"links:read", "links:write", "stats:read", "keys:read", "keys:write", "webhooks:read", "webhooks:write"}
        if not isinstance(requested_scopes, list) or not requested_scopes or len(requested_scopes) > 7 or any(not isinstance(scope, str) or scope not in allowed_scopes for scope in requested_scopes):
            conn.close()
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_scopes"})
        if any(not has_scope(context, scope) for scope in requested_scopes):
            conn.close()
            return json_response(start_response, HTTPStatus.FORBIDDEN, {"error": "scope_delegation_denied"})
        scopes = ",".join(dict.fromkeys(requested_scopes))
        conn.execute("INSERT INTO api_keys(workspace_id, name, key_hash, scopes, created_at, expires_at) VALUES(?,?,?,?,?,?)", (context["workspace_id"], str(body.get("name") or "API key"), hash_key(raw_key), scopes, now_iso(), expires_at))
        conn.commit()
        key_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        conn.close()
        return json_response(start_response, HTTPStatus.CREATED, {"id": key_id, "api_key": raw_key, "scopes": scopes.split(",")})

    if path == "/api/webhooks/deliveries/process" and method == "POST":
        context = require_api_key(environ, "webhooks:write")
        if not context:
            return json_response(start_response, auth_error(environ, "webhooks:write"), {"error": "invalid_api_key"})
        if not WEBHOOK_DELIVERY_ENABLED or not WEBHOOK_ALLOWLIST or not context.get("legacy"):
            return json_response(start_response, HTTPStatus.FORBIDDEN, {"error":"webhook_delivery_disabled"})
        conn = db()
        result = process_webhook_deliveries(conn, context["workspace_id"])
        conn.commit()
        conn.close()
        return json_response(start_response, HTTPStatus.OK, result)

    if path == "/api/webhooks" and method in {"GET", "POST"}:
        scope = "webhooks:write" if method == "POST" else "webhooks:read"
        context = require_api_key(environ, scope)
        if not context:
            return json_response(start_response, auth_error(environ, scope), {"error": "invalid_api_key"})
        conn = db()
        if method == "GET":
            rows = conn.execute("SELECT id, url, events, is_active, created_at FROM webhooks WHERE workspace_id=? ORDER BY id DESC", (context["workspace_id"],)).fetchall()
            conn.close()
            return json_response(start_response, HTTPStatus.OK, {"webhooks": [dict(row) for row in rows]})
        try:
            body = parse_json_body(environ)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            conn.close()
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
        url = str(body.get("url") or "").strip()
        url_error = validate_destination_url(url)
        if url_error:
            conn.close()
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": url_error})
        events = ",".join(body.get("events") or ["click.created"])
        secret = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO webhooks(workspace_id, url, events, secret, created_at) VALUES(?,?,?,?,?)", (context["workspace_id"], url, events, secret, now_iso()))
        conn.commit()
        hook_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        conn.close()
        return json_response(start_response, HTTPStatus.CREATED, {"id": hook_id, "url": url, "events": events.split(","), "secret": secret})

    if path == "/api/links" and method in {"GET", "POST"}:
        scope = "links:write" if method == "POST" else "links:read"
        context = require_api_key(environ, scope)
        if not context:
            return json_response(start_response, auth_error(environ, scope), {"error": "invalid_api_key"})
        if rate_limited("api", client_ip(environ), CREATE_RATE_LIMIT):
            return json_response(start_response, HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"})
        if method == "GET":
            try:
                limit = min(max(int(query.get("limit", ["100"])[0]), 1), 500)
                offset = min(max(int(query.get("offset", ["0"])[0]), 0), 2**31 - 1)
                for field in ("created_from", "created_to"):
                    if query.get(field):
                        parse_iso_datetime(query[field][0])
            except (ValueError, OverflowError):
                return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_query"})
            filters = ["workspace_id=?"]
            values: list[object] = [context["workspace_id"]]
            if query.get("q"):
                filters.append("(slug LIKE ? OR destination_url LIKE ?)")
                q = f"%{query['q'][0]}%"
                values.extend([q, q])
            if query.get("is_active"):
                filters.append("is_active=?")
                values.append(1 if query["is_active"][0].lower() in {"1", "true", "yes"} else 0)
            if query.get("created_from"):
                filters.append("created_at>=?")
                values.append(parse_iso_datetime(query["created_from"][0]))
            if query.get("created_to"):
                filters.append("created_at<=?")
                values.append(parse_iso_datetime(query["created_to"][0]))
            sort = "created_at ASC" if query.get("sort", ["desc"])[0] == "created_at" else "id DESC"
            conn = db()
            columns = "*"
            if query.get("include_clicks") == ["true"] and has_scope(context, "stats:read"):
                columns += ", (SELECT COUNT(*) FROM clicks WHERE link_id = links.id) AS total_clicks"
            sql = f"SELECT {columns} FROM links WHERE {' AND '.join(filters)} ORDER BY {sort} LIMIT ? OFFSET ?"
            rows = conn.execute(sql, (*values, limit, offset)).fetchall()
            total = conn.execute(f"SELECT COUNT(*) AS c FROM links WHERE {' AND '.join(filters)}", values).fetchone()["c"]
            payload = {"links": [link_payload(environ, row, conn) for row in rows], "pagination": {"limit": limit, "offset": offset, "total": total}}
            conn.close()
            return json_response(start_response, HTTPStatus.OK, payload)
        try:
            body = parse_json_body(environ)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
        return create_link(environ, start_response, body, context)

    if path == "/api/links/import" and method == "POST":
        context = require_api_key(environ, "links:write")
        if not context:
            return json_response(start_response, auth_error(environ, "links:write"), {"error": "invalid_api_key"})
        try:
            size = int(environ.get("CONTENT_LENGTH") or 0)
            if size < 0 or size > MAX_BODY_BYTES:
                return json_response(start_response, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "csv_too_large"})
            raw = environ["wsgi.input"].read(size).decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(raw)))
            if len(rows) > MAX_CSV_ROWS:
                return json_response(start_response, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "csv_too_many_rows"})
        except (ValueError, csv.Error, UnicodeDecodeError):
            return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_csv"})
        created = []
        errors = []
        for index, row in enumerate(rows, start=2):
            capture = {}
            def local_start(status, headers):
                capture["status"] = status
                capture["headers"] = headers
            result = b"".join(create_link(environ, local_start, row, context)).decode("utf-8")
            if capture.get("status", "").startswith("201"):
                created.append(json.loads(result))
            else:
                errors.append({"line": index, "detail": json.loads(result)})
        return json_response(start_response, HTTPStatus.CREATED if created else HTTPStatus.BAD_REQUEST, {"created": created, "errors": errors})

    if path.startswith("/api/links/"):
        scope = "stats:read" if path.endswith("/stats") else "links:write"
        context = require_api_key(environ, scope)
        if not context:
            return json_response(start_response, auth_error(environ, scope), {"error": "invalid_api_key"})
        parts = path.strip("/").split("/")
        slug = parts[2] if len(parts) >= 3 else ""
        conn = db()
        row = conn.execute("SELECT * FROM links WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"])).fetchone()
        if not row:
            conn.close()
            return json_response(start_response, HTTPStatus.NOT_FOUND, {"error": "not_found"})
        if len(parts) == 4 and parts[3] == "stats" and method == "GET":
            link_id = row["id"]
            filters = ["link_id=?"]
            values: list[object] = [link_id]
            try:
                for field in ("date_from", "date_to"):
                    if query.get(field):
                        parse_iso_datetime(query[field][0])
            except (ValueError, OverflowError):
                conn.close()
                return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_query"})
            if query.get("date_from"):
                filters.append("ts>=?")
                values.append(parse_iso_datetime(query["date_from"][0]))
            if query.get("date_to"):
                filters.append("ts<=?")
                values.append(parse_iso_datetime(query["date_to"][0]))
            where = " AND ".join(filters)
            total = conn.execute(f"SELECT COUNT(*) AS c FROM clicks WHERE {where}", values).fetchone()["c"]
            unique = conn.execute(f"SELECT COUNT(DISTINCT ip_hash) AS c FROM clicks WHERE {where}", values).fetchone()["c"]
            bots = conn.execute(f"SELECT COUNT(*) AS c FROM clicks WHERE {where} AND is_bot=1", values).fetchone()["c"]
            def grouped(column: str, fallback: str = "unknown"):
                return [dict(item) for item in conn.execute(f"SELECT COALESCE(NULLIF({column},''),?) AS name, COUNT(*) AS clicks FROM clicks WHERE {where} GROUP BY 1 ORDER BY clicks DESC LIMIT 10", (fallback, *values)).fetchall()]
            referrers = conn.execute(f"SELECT COALESCE(NULLIF(referrer,''),'direct') AS referrer, COUNT(*) AS clicks FROM clicks WHERE {where} GROUP BY 1 ORDER BY clicks DESC LIMIT 10", values).fetchall()
            daily = conn.execute(f"SELECT substr(ts,1,10) AS date, COUNT(*) AS clicks FROM clicks WHERE {where} GROUP BY 1 ORDER BY date", values).fetchall()
            payload = {"slug": slug, "total_clicks": total, "unique_clicks": unique, "bot_clicks": bots, "bot_ratio": round(bots / total, 4) if total else 0, "top_referrers": [dict(item) for item in referrers], "clicks_by_day": [dict(item) for item in daily], "devices": grouped("device"), "browsers": grouped("browser"), "operating_systems": grouped("os"), "countries": grouped("country"), "variants": grouped("variant_label", "control")}
            if query.get("include_recent", ["false"])[0].lower() in {"1", "true", "yes"}:
                columns = "ts, referrer, is_bot, device, browser, os, country, variant_label"
                if query.get("include_user_agent", ["false"])[0].lower() in {"1", "true", "yes"}:
                    columns += ", user_agent"
                recent = conn.execute(f"SELECT {columns} FROM clicks WHERE {where} ORDER BY id DESC LIMIT 10", values).fetchall()
                payload["recent_clicks"] = [dict(item) for item in recent]
            conn.close()
            return json_response(start_response, HTTPStatus.OK, payload)
        if len(parts) == 3 and method == "PATCH":
            try:
                body = parse_json_body(environ)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                conn.close()
                return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_payload"})
            updates = []
            values = []
            if "destination_url" in body:
                destination = str(body.get("destination_url") or "").strip()
                url_error = validate_destination_url(destination)
                if not url_error:
                    destination = add_utm_params(destination, body)
                    url_error = validate_destination_url(destination)
                if url_error:
                    conn.close()
                    return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": url_error})
                updates.extend(["destination_url=?", "safety_status=?"])
                values.extend([destination, safety_status_for_url(destination)])
            if "expires_at" in body:
                try:
                    expires_at = parse_iso_datetime((body.get("expires_at") or "").strip() or None)
                except ValueError:
                    conn.close()
                    return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "invalid_expires_at"})
                updates.append("expires_at=?")
                values.append(expires_at)
            if "is_active" in body:
                updates.append("is_active=?")
                values.append(1 if bool(body.get("is_active")) else 0)
            if not updates:
                conn.close()
                return json_response(start_response, HTTPStatus.BAD_REQUEST, {"error": "no_fields_to_update"})
            values.extend([slug, context["workspace_id"]])
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM links WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"])).fetchone()
            conn.execute(f"UPDATE links SET {', '.join(updates)} WHERE slug=? AND workspace_id=?", values)
            updated = conn.execute("SELECT * FROM links WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"])).fetchone()
            studio.module_for("audit").record(conn, context, "disabled" if row["is_active"] and not updated["is_active"] else "updated", row, updated)
            conn.commit()
            payload = link_payload(environ, updated, conn)
            conn.close()
            return json_response(start_response, HTTPStatus.OK, payload)
        if len(parts) == 3 and method == "DELETE":
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM links WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"])).fetchone()
            conn.execute("UPDATE links SET is_active=0 WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"]))
            updated = conn.execute("SELECT * FROM links WHERE slug=? AND workspace_id=?", (slug, context["workspace_id"])).fetchone()
            studio.module_for("audit").record(conn, context, "disabled", row, updated)
            conn.commit()
            conn.close()
            return json_response(start_response, HTTPStatus.OK, {"slug": slug, "is_active": False})
        conn.close()
        return json_response(start_response, HTTPStatus.NOT_FOUND, {"error": "route_not_found"})

    if method == "GET" and path.startswith("/qr/") and path.count("/") == 2:
        slug = path.split("/")[2]
        conn = db()
        row = conn.execute("SELECT slug FROM links WHERE slug=?", (slug,)).fetchone()
        conn.close()
        if not row:
            return text_response(start_response, HTTPStatus.NOT_FOUND, "Not found")
        try:
            body = share_svg(public_short_url(environ, slug)).encode("utf-8")
        except ValueError:
            return text_response(start_response, HTTPStatus.BAD_REQUEST, "Short URL too long for QR code")
        start_response("200 OK", [("Content-Type", "image/svg+xml; charset=utf-8"), ("Content-Length", str(len(body))), ("Content-Disposition", f'inline; filename="{slug}.svg"')])
        return [body]

    if method == "GET" and path.startswith("/preview/") and (path.count("/") == 2 or (path.count("/") == 3 and path.endswith("/page"))):
        slug = path.split("/")[2]
        conn = db()
        row = conn.execute("SELECT * FROM links WHERE slug=?", (slug,)).fetchone()
        if not row:
            conn.close()
            return text_response(start_response, HTTPStatus.NOT_FOUND, "Not found")
        payload = studio_preview.public_preview(link_payload(environ, row, conn))
        conn.close()
        if path.count("/") == 3:
            content = studio_preview.page(payload).encode("utf-8")
            start_response("200 OK", [("Content-Type","text/html; charset=utf-8"),("Content-Length",str(len(content))),("Cache-Control","no-store"),("Referrer-Policy","no-referrer"),("X-Content-Type-Options","nosniff"),("X-Robots-Tag","noindex, nofollow"),("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")])
            return [content]
        return json_response(start_response, HTTPStatus.OK, payload)

    if method == "GET" and path.count("/") == 1 and len(path) > 1:
        slug = path[1:]
        if rate_limited("redirect", f"{slug}:{client_ip(environ)}", REDIRECT_RATE_LIMIT):
            return text_response(start_response, HTTPStatus.TOO_MANY_REQUESTS, "Rate limited")
        conn = db()
        link = conn.execute("SELECT * FROM links WHERE slug=?", (slug,)).fetchone()
        if not link:
            conn.close()
            return text_response(start_response, HTTPStatus.NOT_FOUND, "Not found")
        if not link["is_active"]:
            conn.close()
            return text_response(start_response, HTTPStatus.GONE, "Link disabled")
        if is_expired(link["expires_at"]):
            conn.close()
            return text_response(start_response, HTTPStatus.GONE, "Link expired")
        ip = client_ip(environ)
        ua = environ.get("HTTP_USER_AGENT", "")
        ref = environ.get("HTTP_REFERER", "")
        ua_info = classify_user_agent(ua)
        ip_hash = hashlib.sha256(f"{ip}|{ua}".encode("utf-8")).hexdigest()[:16]
        destination_url, variant_label = choose_destination(conn, link, ip_hash)
        bot = 1 if is_bot(ua) else 0
        conn.execute("INSERT INTO clicks(link_id, ts, ip_hash, user_agent, referrer, is_bot, device, browser, os, country, variant_label) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (link["id"], now_iso(), ip_hash, ua, ref, bot, ua_info["device"], ua_info["browser"], ua_info["os"], country_from_environ(environ), variant_label))
        enqueue_webhook_events(conn, link["workspace_id"], "click.created", {"slug": slug, "destination_url": destination_url, "variant_label": variant_label, "is_bot": bool(bot), "ts": now_iso()})
        conn.commit()
        conn.close()
        start_response("302 Found", [("Location", destination_url), ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store")])
        return [b""]

    return json_response(start_response, HTTPStatus.NOT_FOUND, {"error": "route_not_found"})


if __name__ == "__main__":
    init_db()
    port = int(os.getenv("PORT", "8080"))
    if not API_KEY:
        raise SystemExit("Set SHORTENER_API_KEY before starting LinkOS.")
    if API_KEY == "dev-secret-key" and (BIND not in {"127.0.0.1", "::1", "localhost"} or TRUST_PROXY):
        raise SystemExit("Set a non-default SHORTENER_API_KEY for network access.")
    print(f"URL Shortener started on http://{BIND}:{port}")
    with make_server(BIND, port, app) as server:
        server.serve_forever()
