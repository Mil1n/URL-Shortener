"""Single owned-link QR design. No URL lookup, redirect, tracker or network access."""
from __future__ import annotations

import base64
import html
import io
import ipaddress
import re
import unicodedata
from http import HTTPStatus
from urllib.parse import urlsplit

import segno

from .validation import validate_slug, validate_destination_url, safety_status_for_url
from .time_utils import is_expired

MAX_URL_BYTES = 512
BORDER = 4
PALETTES = {
    "classic": ("#101010", "#ffffff"),
    "navy": ("#10233f", "#ffffff"),
    "forest": ("#143b2b", "#fffdf3"),
}
SIZES = {"compact": 384, "standard": 512, "print": 768}


def _error(status, code):
    return status, {"error": code}


def _origin(url):
    try:
        p = urlsplit(url)
        if p.scheme not in {"http", "https"} or not p.hostname:
            return None
        return p.scheme, p.hostname.lower().rstrip("."), p.port or (443 if p.scheme == "https" else 80)
    except (TypeError, ValueError):
        return None


def _safe_direct(url, config, slug):
    """Conservative local validation, not a claim that the destination is safe."""
    if validate_destination_url(url):
        return False
    try:
        if len(url.encode("utf-8")) > MAX_URL_BYTES:
            return False
        p = urlsplit(url)
        host = p.hostname
        if not host or not host.isascii() or host.endswith("."):
            return False
        if any(c in url for c in "\\<>\"{}|^" ) or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in url):
            return False
        if re.search(r"%(?![0-9a-fA-F]{2})", url) or re.search(r"%(?:0[0-9A-F]|1[0-9A-F]|7F)", url, re.I):
            return False
        # Reject special/local hosts and noncanonical numeric host encodings.
        lower = host.lower()
        if lower == "localhost" or lower.endswith((".localhost", ".local", ".internal")):
            return False
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if "." not in lower or re.fullmatch(r"[0-9.]+", lower) or lower.startswith("0x"):
                return False
            if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in lower.split(".")):
                return False
        else:
            if not ip.is_global:
                return False
        if safety_status_for_url(url) == "suspicious":
            return False
        destination_origin = _origin(url)
        own = [_origin(config.get("base_url"))]
        callback = config.get("short_url")
        if callable(callback):
            own.append(_origin(callback(slug)))
        if destination_origin is None or any(value[1] == destination_origin[1] for value in own if value):
            return False
    except (ValueError, TypeError, UnicodeError):
        return False
    return True


def _wrap_url(url, columns):
    """Split only for visible display; joining lines restores the exact URL."""
    lines, line, width = [], "", 0
    for char in url:
        advance = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if line and width + advance > columns:
            lines.append(line)
            line, width = "", 0
        line += char
        width += advance
    if line:
        lines.append(line)
    return lines


def _labeled_svg(qr, qr_px, scale, url, dark, light, preset):
    # Build only static SVG paths and escaped text. Never embed a URL as a link,
    # image, script, style, or raw markup.
    width = max(qr_px, 320)
    padding = 12
    font = {"compact": 13, "standard": 16, "print": 18}[preset]
    line_height = font + 5
    lines = _wrap_url(url, max(16, int((width - padding * 2) / (font * 0.72))))
    qr_x = (width - qr_px) // 2
    qr_y = padding
    label_y = qr_y + qr_px + font + 10
    height = label_y + (len(lines) + 1) * line_height + padding
    runs = []
    for row_index, row in enumerate(qr.matrix):
        col = 0
        while col < len(row):
            if not row[col]:
                col += 1
                continue
            start = col
            while col < len(row) and row[col]:
                col += 1
            x = qr_x + (BORDER + start) * scale
            y = qr_y + (BORDER + row_index) * scale
            length = (col - start) * scale
            runs.append(f"M{x} {y}h{length}v{scale}h-{length}z")
    path = "".join(runs)
    label = [
        f'<text x="{padding}" y="{label_y}" font-family="monospace" font-size="{font}" fill="{dark}">DIRECT URL:</text>'
    ]
    for index, chunk in enumerate(lines, start=1):
        label.append(
            f'<text x="{padding}" y="{label_y + index * line_height}" '
            f'font-family="monospace" font-size="{font}" fill="{dark}">{html.escape(chunk, quote=True)}</text>'
        )
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
           f'<rect width="{width}" height="{height}" fill="{light}"/>'
           f'<path fill="{dark}" shape-rendering="crispEdges" d="{path}"/>'
           + "".join(label) + "</svg>")
    return svg, width, height


def generate_qr(url, palette="classic", size="standard"):
    """Build raw PNG QR and a standalone labeled SVG card; no network."""
    if palette not in PALETTES or size not in SIZES:
        raise ValueError("invalid_qr_style")
    if len(url.encode("utf-8")) > MAX_URL_BYTES:
        raise ValueError("destination_too_long")
    dark, light = PALETTES[palette]
    qr = segno.make_qr(url, error="m", encoding="utf-8", eci=True)
    modules = qr.symbol_size(scale=1, border=BORDER)[0]
    scale = max(4, SIZES[size] // modules)
    qr_px = modules * scale
    png = io.BytesIO()
    qr.save(png, kind="png", scale=scale, border=BORDER, dark=dark, light=light)
    svg, width, height = _labeled_svg(qr, qr_px, scale, url, dark, light, size)
    return {
        "encoding": "direct", "palette": palette, "size": size,
        "qr_px": qr_px, "quiet_zone": BORDER,
        "width": width, "height": height,
        "png_base64": base64.b64encode(png.getvalue()).decode("ascii"),
        "svg": svg,
    }


def init(conn):
    """No tables, state changes or persistence needed for QR generation."""
    return None


def handle(conn, ctx, method, parts, query, body, environ, config):
    if not ctx or not isinstance(ctx.get("workspace_id"), str) or not ctx["workspace_id"]:
        return _error(HTTPStatus.UNAUTHORIZED, "invalid_api_key")
    if not any(scope in (ctx.get("scopes") or ()) for scope in ("*", "links:read")):
        return _error(HTTPStatus.FORBIDDEN, "scope_required")
    if parts:
        return _error(HTTPStatus.NOT_FOUND, "not_found")
    if method != "POST":
        return _error(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed")
    if not isinstance(body, dict) or set(body) - {"slug", "palette", "size"} or query:
        return _error(HTTPStatus.BAD_REQUEST, "invalid_payload")
    slug, palette, size = body.get("slug"), body.get("palette", "classic"), body.get("size", "standard")
    if not isinstance(slug, str) or validate_slug(slug):
        return _error(HTTPStatus.BAD_REQUEST, "invalid_slug")
    if not isinstance(palette, str) or not isinstance(size, str) or palette not in PALETTES or size not in SIZES:
        return _error(HTTPStatus.BAD_REQUEST, "invalid_qr_style")
    row = conn.execute("""SELECT id,destination_url,expires_at,is_active,safety_status FROM links
        WHERE slug=? AND workspace_id=?""", (slug, ctx["workspace_id"])).fetchone()
    if row is None:
        return _error(HTTPStatus.NOT_FOUND, "not_found")
    try:
        if row["is_active"] != 1 or is_expired(row["expires_at"]):
            return _error(HTTPStatus.CONFLICT, "link_inactive_or_expired")
    except (ValueError, TypeError):
        return _error(HTTPStatus.CONFLICT, "link_inactive_or_expired")
    if conn.execute("SELECT 1 FROM link_destinations WHERE link_id=? LIMIT 1", (row["id"],)).fetchone():
        return _error(HTTPStatus.CONFLICT, "variant_link_not_supported")
    url = row["destination_url"]
    try:
        if isinstance(url, str) and len(url.encode("utf-8")) > MAX_URL_BYTES:
            return _error(HTTPStatus.BAD_REQUEST, "destination_too_long")
    except UnicodeError:
        return _error(HTTPStatus.BAD_REQUEST, "invalid_destination")
    if row["safety_status"] == "suspicious" or not _safe_direct(url, config, slug):
        return _error(HTTPStatus.BAD_REQUEST, "invalid_destination")
    try:
        result = generate_qr(url, palette, size)
    except (ValueError, TypeError, UnicodeError):
        return _error(HTTPStatus.BAD_REQUEST, "qr_generation_failed")
    return HTTPStatus.OK, {"slug": slug, "destination_url": url, **result}
