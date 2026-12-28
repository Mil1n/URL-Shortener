"""Transparent public destination preview. No scripts, network, or auto-redirect."""
from html import escape

from src.time_utils import is_expired

def public_preview(payload):
    # Avoid exposing the workspace name, operational IDs, or creation info.
    # All advertised destinations are deliberately visible to the visitor.
    return {key: payload[key] for key in ("slug", "short_url", "destination_url",
            "expires_at", "is_active", "safety_status", "destinations") if key in payload}

def page(data):
    state = "Отключена" if not data["is_active"] else "Истекла" if is_expired(data["expires_at"]) else "Активна"
    slug = escape(data["slug"])
    target = escape(data["destination_url"])
    warning = "Адрес отмечен как подозрительный. Не открывайте его, если не доверяете источнику." if data["safety_status"] == "suspicious" else "Безопасность адреса не подтверждена. Проверяйте домен самостоятельно."
    variants = "".join("<li><strong>" + escape(str(v["label"])) + "</strong><code>" + escape(v["destination_url"]) + "</code></li>" for v in data.get("destinations", ()))
    listing = "<h2>Все варианты назначения</h2><ul>" + variants + "</ul>" if variants else ""
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Предпросмотр LinkOS</title>
<style>body{{font:16px/1.6 system-ui,sans-serif;background:#f3f5fa;color:#192034;margin:0;padding:24px}}main{{max-width:760px;margin:6vh auto;background:white;border-radius:20px;padding:clamp(16px,5vw,36px);border:1px solid #dfe3ef}}small{{color:#58627b;letter-spacing:.1em}}h1{{line-height:1.2}}code{{display:block;white-space:pre-wrap;overflow-wrap:anywhere;padding:16px;background:#eef0f9;border-radius:9px;color:#192034}}.warning{{padding:14px;background:#fff2da;border:1px solid #e8c986;border-radius:10px}}@media(prefers-color-scheme:dark){{body{{background:#11121c;color:#f4f4ff}}main{{background:#1d1f2e;border-color:#323648}}small{{color:#c6cae1}}code{{background:#323648;color:#f4f4ff}}.warning{{background:#45351c;color:#fff0ce}}}}</style>
</head><body><main><small>LINKOS / PROVERKA ADRESA</small><h1>Предпросмотр: {slug}</h1><p>Состояние: <strong>{state}</strong></p><p class="warning">{escape(warning)}</p><h2>Основной адрес назначения</h2><code>{target}</code>{listing}<p>Эта страница не открывает адрес автоматически и не регистрирует переход. Данные могут измениться после просмотра.</p></main></body></html>"""
