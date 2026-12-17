"""Optional end-to-end check with Chromium and an independent QR reader."""

from io import BytesIO
from pathlib import Path
import secrets
import shutil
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
                    browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    page = context.new_page()
                    self.exercise_dashboard(page, f"http://127.0.0.1:{httpd.server_port}")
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
