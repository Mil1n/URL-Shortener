"""Optional end-to-end check with Chromium and an independent QR reader."""

from io import BytesIO
from pathlib import Path
import secrets
import os
import tempfile
from threading import Thread
import unittest
from wsgiref.simple_server import make_server

from PIL import Image
from playwright.sync_api import expect, sync_playwright
import zxingcpp

from src import server


class BrowserSmokeTest(unittest.TestCase):
    def test_create_scan_edit_and_disable(self):
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            server.DB_PATH = str(Path(tmp) / "links.db")
            server.API_KEY = secrets.token_urlsafe(32)
            server.BASE_URL = ""
            with make_server("127.0.0.1", 0, server.app) as httpd:
                thread = Thread(target=httpd.serve_forever)
                thread.start()
                try:
                    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM") or None)
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    page = context.new_page()
                    self.exercise_dashboard(page, f"http://127.0.0.1:{httpd.server_port}")
                    browser.close()
                finally:
                    httpd.shutdown()
                    thread.join()

    def test_link_studio_workflow_mobile_and_desktop(self):
        from datetime import datetime, timedelta, timezone
        from contextlib import closing
        import json
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            server.DB_PATH = str(Path(tmp) / "studio-fixture.db")
            server.API_KEY = secrets.token_urlsafe(32)
            server.BASE_URL = ""
            server._RATE_LIMITS.clear()
            server.init_db()
            with make_server("127.0.0.1", 0, server.app) as httpd:
                thread = Thread(target=httpd.serve_forever)
                thread.start()
                try:
                    origin=f"http://127.0.0.1:{httpd.server_port}"
                    browser=pw.chromium.launch(executable_path=os.getenv("CHROMIUM") or None)
                    context=browser.new_context(viewport={"width":390,"height":844},accept_downloads=True)
                    # All browser traffic stays on this isolated fixture origin.
                    context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                    headers={"X-API-Key":server.API_KEY}
                    for slug,url in [("studio-demo","https://example.com/fixture"),("disabled-demo","https://example.org/fixture")]:
                        assert context.request.post(origin+"/api/links",headers=headers,data={"slug":slug,"destination_url":url}).status==201
                    assert context.request.delete(origin+"/api/links/disabled-demo",headers=headers).ok
                    issued=context.request.post(origin+"/api/keys",headers=headers,data={"name":"Test report key","scopes":["links:read"]}).json()
                    with closing(server.db()) as conn:
                        link=conn.execute("SELECT id FROM links WHERE slug='studio-demo'").fetchone()[0]
                        for days,tag in [(2,"fixture-current"),(45,"fixture-old")]:
                            conn.execute("INSERT INTO clicks(link_id,ts,ip_hash,user_agent,referrer,device) VALUES(?,?,?,?,?,?)",
                              (link,(datetime.now(timezone.utc)-timedelta(days=days)).isoformat(),tag,"fixture-visitor","https://example.org/private-fixture","mobile"))
                        conn.commit()
                    page=context.new_page()
                    errors=[]
                    page.on("pageerror",lambda e: errors.append(str(e)))
                    page.on("console",lambda msg:errors.append(msg.text) if msg.type=="error" and ("Content Security Policy" in msg.text or "Link Studio" in msg.text) else None)
                    page.goto(origin+"/admin")
                    page.fill("#credential",server.API_KEY)
                    page.click("#auth button")
                    expect(page.locator("#items")).to_contain_text("studio-demo")
                    page.locator("nav [data-page=studio]").click()
                    expect(page.locator(".studio-navigation-button")).to_have_count(5)
                    panel=page.locator(".studio-panel")
                    def tab(key):
                        page.locator(f".studio-navigation-button[data-studio-tab={key}]").click()
                        expect(panel).to_have_attribute("data-studio-panel",key)
                    for width,height in [(320,640),(390,844),(1440,920)]:
                        page.set_viewport_size({"width":width,"height":height})
                        for name in ("organize","qr","analytics","audit","security"):
                            tab(name)
                            expect(panel).to_be_visible()
                            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),width+1,(name,width))
                    page.set_viewport_size({"width":390,"height":844})
                    tab("organize")
                    panel.get_by_placeholder("Например, Работа").fill("Тестовая папка")
                    panel.get_by_role("button",name="Создать папку").click()
                    expect(panel.locator(".ls-org-folders")).to_contain_text("Тестовая папка")
                    card=panel.locator(".ls-org-card").filter(has_text="/studio-demo")
                    card.get_by_role("button",name="Изменить метаданные").click()
                    card.locator("select").select_option(label="Тестовая папка")
                    card.locator("textarea").first.fill("Тестовый тег")
                    card.locator("textarea").last.fill("<script>private fixture</script>")
                    card.get_by_role("button",name="Сохранить",exact=True).click()
                    expect(card).to_contain_text("Тестовый тег")
                    self.assertEqual(card.locator("script").count(),0)
                    tab("qr")
                    panel.get_by_role("textbox",name="Slug существующей ссылки").fill("studio-demo")
                    panel.get_by_role("button",name="Создать QR для прямого адреса").click()
                    expect(panel.locator(".studio-qr-destination")).to_have_text("https://example.com/fixture")
                    with page.expect_download() as downloaded:
                        panel.get_by_role("button",name="Скачать PNG с адресом").click()
                    png=Image.open(downloaded.value.path())
                    read=zxingcpp.read_barcode(png)
                    self.assertIsNotNone(read)
                    self.assertEqual(read.text,"https://example.com/fixture")
                    tab("analytics")
                    panel.get_by_role("combobox",name="Период (дни)").select_option("7")
                    panel.get_by_role("textbox",name="Короткий адрес (необязательно)").fill("studio-demo")
                    panel.get_by_role("button",name="Построить отчёт").click()
                    expect(panel.get_by_role("button",name="Экспорт агрегатов JSON")).to_be_visible()
                    with page.expect_download() as downloaded:
                        panel.get_by_role("button",name="Экспорт агрегатов JSON").click()
                    report=json.loads(downloaded.value.path().read_text())
                    self.assertNotIn("fixture-visitor",json.dumps(report))
                    self.assertNotIn("private-fixture",json.dumps(report))
                    tab("audit")
                    panel.get_by_role("button",name="Проверить адреса").click()
                    expect(panel.locator(".lsa-review")).to_contain_text("https://example.org/fixture")
                    restore=panel.get_by_role("button",name="Восстановить активность")
                    expect(restore).to_be_disabled()
                    panel.locator(".lsa-review input[type=checkbox]").check()
                    restore.click()
                    expect(panel.locator(".lsa-list").first).to_contain_text("Восстановлена")
                    self.assertEqual(context.request.get(origin+"/disabled-demo",max_redirects=0).status,302)
                    tab("security")
                    keyrow=panel.locator(".ls-sec-key").filter(has_text="Test report key")
                    keyrow.get_by_role("button",name="Отозвать",exact=True).click()
                    keyrow.get_by_role("button",name=f"Подтверждаю отзыв #{issued['id']}").click()
                    expect(keyrow.locator(".ls-sec-key-head")).to_contain_text("Отозван")
                    self.assertEqual(context.request.get(origin+"/api/overview",headers={"X-API-Key":issued["api_key"]}).status,401)
                    card=panel.locator(".ls-sec-card").filter(has_text="Приватность статистики")
                    card.locator("select").select_option("30")
                    expect(card.locator("select")).to_have_value("30")
                    card.get_by_role("button",name="Предварительная оценка").click()
                    expect(card).to_contain_text("Записей в этой порции: 1")
                    with closing(server.db()) as conn:
                        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clicks WHERE ip_hash='fixture-old'").fetchone()[0],1)
                    card.locator("input[type=checkbox]").check()
                    card.get_by_role("button",name="Удалить подтверждённый объём").click()
                    expect(card).to_contain_text("Удалено записей: 1")
                    with closing(server.db()) as conn:
                        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clicks WHERE ip_hash='fixture-old'").fetchone()[0],0)
                        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clicks WHERE ip_hash='fixture-current'").fetchone()[0],1)
                    page.locator("nav [data-page=home]").click()
                    expect(page.locator("#collection")).to_be_visible()
                    self.assertEqual(errors,[])
                    browser.close()
                finally:
                    httpd.shutdown()
                    thread.join()

    def exercise_dashboard(self, page, origin):
        page.goto(origin + "/admin")
        page.fill("#credential", server.API_KEY)
        page.click("#auth button")
        expect(page.locator("#empty")).to_be_visible()
        page.click("#create")
        page.fill("#destination", "https://example.com/start")
        page.fill("#slug", "scan-me")
        page.click("#editor .primary")
        expect(page.locator("#short")).to_have_value(origin + "/scan-me")
        with page.expect_download() as download:
            page.click("#share a")
        self.assertEqual(download.value.suggested_filename, "scan-me.svg")
        # Render the downloaded bytes, then decode the pixels without using Segno.
        scan = page.context.new_page()
        scan.set_viewport_size({"width": 512, "height": 512})
        svg = download.value.path().read_bytes()
        scan.route(origin + "/download.svg", lambda route: route.fulfill(content_type="image/svg+xml", body=svg))
        scan.goto(origin + "/download.svg")
        barcode = zxingcpp.read_barcode(Image.open(BytesIO(scan.screenshot())))
        self.assertIsNotNone(barcode)
        self.assertEqual(barcode.text, origin + "/scan-me")
        scan.close()
        page.keyboard.press("Escape")

        page.set_viewport_size({"width": 1280, "height": 900})
        page.click("button[title='Изменить ссылку']")
        page.fill("#destination", "https://example.org/edited")
        page.click("#editor .primary")
        expect(page.locator("#items small")).to_have_text("https://example.org/edited")
        redirect = page.request.get(barcode.text, max_redirects=0)
        self.assertEqual(redirect.status, 302)
        self.assertEqual(redirect.headers["location"], "https://example.org/edited")
        page.click("#reload")
        expect(page.locator("#clicks")).to_have_text("1")
        expect(page.locator(".count")).to_have_text("1")
        page.click("button[title='Изменить ссылку']")
        page.uncheck("#enabled")
        page.click("#editor .primary")
        expect(page.locator("#items .badge")).to_have_text("Отключена")
        self.assertEqual(page.request.get(barcode.text, max_redirects=0).status, 410)
        page.click("#exit")
        expect(page.locator("#credential")).to_have_value("")


if __name__ == "__main__":
    unittest.main()
