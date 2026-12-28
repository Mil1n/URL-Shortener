"""Authenticated additive Studio modules. No network operations are performed here."""
from __future__ import annotations

from importlib import import_module

NAMES = {
    "organize": "studio_organize",
    "qr": "studio_qr",
    "analytics": "studio_analytics",
    "audit": "studio_audit",
    "security": "studio_security",
}

def module_for(name):
    target = NAMES.get(name)
    return import_module("src." + target) if target else None

def init(conn):
    for name in NAMES:
        module = module_for(name)
        if hasattr(module, "init"):
            module.init(conn)

def handle(conn, context, method, parts, query, body, environ, config):
    module = module_for(parts[0]) if parts else None
    if module is None:
        return 404, {"error": "route_not_found"}
    return module.handle(conn, context, method, parts[1:], query, body, environ, config)
