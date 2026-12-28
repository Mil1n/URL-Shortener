import io
import json
import os
import tempfile
import unittest
from urllib.parse import urlsplit

os.environ["SHORTENER_API_KEY"] = "test-key"

from src import server


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.tmp.close()
        server.DB_PATH = self.tmp.name
        server.API_KEY = "test-key"
        server.BASE_URL = "http://sho.rt"
        server._RATE_LIMITS.clear()
        server.init_db()

    def tearDown(self):
        os.unlink(self.tmp.name)

    def request(self, method, path, body=None, headers=None, remote_addr="203.0.113.10"):
        payload = b""
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
        parsed_path = urlsplit(path)
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": parsed_path.path,
            "QUERY_STRING": parsed_path.query,
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
            "REMOTE_ADDR": remote_addr,
            "HTTP_HOST": "sho.rt",
            "wsgi.url_scheme": "http",
        }
        for key, value in (headers or {}).items():
            environ[key] = value
        capture = {}

        def start_response(status, response_headers):
            capture["status"] = status
            capture["headers"] = dict(response_headers)

        response = b"".join(server.app(environ, start_response))
        capture["body"] = response
        return capture

    def api_headers(self):
        return {"HTTP_X_API_KEY": "test-key"}

    def test_create_redirect_and_stats(self):
        created = self.request(
            "POST",
            "/api/links",
            {"destination_url": "https://example.com/landing", "slug": "launch-2026"},
            self.api_headers(),
        )
        self.assertTrue(created["status"].startswith("201"))
        self.assertEqual(json.loads(created["body"])["short_url"], "http://sho.rt/launch-2026")

        redirected = self.request("GET", "/launch-2026", headers={"HTTP_USER_AGENT": "Mozilla", "HTTP_REFERER": "https://ref.example"})
        self.assertTrue(redirected["status"].startswith("302"))
        self.assertEqual(redirected["headers"]["Location"], "https://example.com/landing")

        stats = self.request("GET", "/api/links/launch-2026/stats", headers=self.api_headers())
        body = json.loads(stats["body"])
        self.assertEqual(body["total_clicks"], 1)
        self.assertEqual(body["unique_clicks"], 1)
        self.assertEqual(body["top_referrers"][0]["referrer"], "https://ref.example")

    def test_rejects_invalid_slug_and_unsafe_url(self):
        bad_slug = self.request(
            "POST",
            "/api/links",
            {"destination_url": "https://example.com", "slug": "api"},
            self.api_headers(),
        )
        self.assertTrue(bad_slug["status"].startswith("400"))

        bad_url = self.request(
            "POST",
            "/api/links",
            {"destination_url": "javascript:alert(1)", "slug": "safe-slug"},
            self.api_headers(),
        )
        self.assertTrue(bad_url["status"].startswith("400"))

    def test_patch_delete_list_and_preview(self):
        self.request("POST", "/api/links", {"destination_url": "https://example.com", "slug": "editable"}, self.api_headers())
        patched = self.request("PATCH", "/api/links/editable", {"is_active": False}, self.api_headers())
        self.assertFalse(json.loads(patched["body"])["is_active"])

        gone = self.request("GET", "/editable")
        self.assertTrue(gone["status"].startswith("410"))

        listed = self.request("GET", "/api/links", headers=self.api_headers())
        self.assertEqual(json.loads(listed["body"])["links"][0]["slug"], "editable")

        preview = self.request("GET", "/preview/editable")
        self.assertEqual(json.loads(preview["body"])["slug"], "editable")

    def test_utm_and_csv_import_and_qr(self):
        created = self.request(
            "POST",
            "/api/links",
            {"destination_url": "https://example.com", "slug": "utm-link", "utm_source": "newsletter", "utm_campaign": "summer"},
            self.api_headers(),
        )
        self.assertIn("utm_source=newsletter", json.loads(created["body"])["destination_url"])

        csv_payload = b"destination_url,slug\nhttps://example.org,csv-link\n"
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/links/import",
            "wsgi.input": io.BytesIO(csv_payload),
            "CONTENT_LENGTH": str(len(csv_payload)),
            "REMOTE_ADDR": "203.0.113.10",
            "HTTP_X_API_KEY": "test-key",
            "HTTP_HOST": "sho.rt",
            "wsgi.url_scheme": "http",
        }
        capture = {}

        def start_response(status, response_headers):
            capture["status"] = status
            capture["headers"] = dict(response_headers)

        capture["body"] = b"".join(server.app(environ, start_response))
        self.assertTrue(capture["status"].startswith("201"))

        qr = self.request("GET", "/qr/csv-link")
        self.assertTrue(qr["status"].startswith("200"))
        self.assertEqual(qr["headers"]["Content-Type"], "image/svg+xml; charset=utf-8")

    def test_ab_routing_enriched_stats_filters_and_dashboard(self):
        created = self.request(
            "POST",
            "/api/links",
            {
                "destination_url": "https://example.com/control",
                "slug": "ab-link",
                "destinations": [
                    {"label": "a", "url": "https://example.com/a", "weight": 1},
                    {"label": "b", "url": "https://example.com/b", "weight": 1},
                ],
            },
            self.api_headers(),
        )
        body = json.loads(created["body"])
        self.assertTrue(created["status"].startswith("201"))
        self.assertEqual(len(body["destinations"]), 3)

        redirect = self.request(
            "GET",
            "/ab-link",
            headers={"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone) Safari/605.1", "HTTP_CF_IPCOUNTRY": "US"},
        )
        self.assertTrue(redirect["status"].startswith("302"))
        self.assertIn(redirect["headers"]["Location"], {"https://example.com/control", "https://example.com/a", "https://example.com/b"})

        stats = self.request("GET", "/api/links/ab-link/stats", headers=self.api_headers())
        stats_body = json.loads(stats["body"])
        self.assertEqual(stats_body["devices"][0]["name"], "mobile")
        self.assertEqual(stats_body["countries"][0]["name"], "US")
        self.assertTrue(stats_body["variants"])
        self.assertNotIn("recent_clicks", stats_body)

        stats_recent = self.request("GET", "/api/links/ab-link/stats?include_recent=true", headers=self.api_headers())
        recent_body = json.loads(stats_recent["body"])
        self.assertIn("recent_clicks", recent_body)
        self.assertNotIn("user_agent", recent_body["recent_clicks"][0])

        first_variant = recent_body["recent_clicks"][0]["variant_label"]
        repeat_redirect = self.request(
            "GET",
            "/ab-link",
            headers={"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone) Safari/605.1", "HTTP_CF_IPCOUNTRY": "US"},
        )
        self.assertTrue(repeat_redirect["status"].startswith("302"))
        repeat_stats = self.request("GET", "/api/links/ab-link/stats?include_recent=true", headers=self.api_headers())
        self.assertEqual(json.loads(repeat_stats["body"])["recent_clicks"][0]["variant_label"], first_variant)

        listed = self.request("GET", "/api/links?q=ab-link&limit=10&offset=0&is_active=true", headers=self.api_headers())
        listed_body = json.loads(listed["body"])
        self.assertEqual(listed_body["pagination"]["total"], 1)
        self.assertEqual(listed_body["links"][0]["slug"], "ab-link")

        dashboard = self.request("GET", "/admin", headers=self.api_headers())
        self.assertTrue(dashboard["status"].startswith("200"))
        self.assertIn(b"Debug link listing", dashboard["body"])

    def test_api_keys_and_webhooks(self):
        key = self.request(
            "POST",
            "/api/keys",
            {"name": "readonly", "scopes": ["links:read", "stats:read"]},
            self.api_headers(),
        )
        self.assertTrue(key["status"].startswith("201"))
        api_key = json.loads(key["body"])["api_key"]

        invalid_key = self.request("POST", "/api/keys", {"name": "bad", "scopes": ["root"]}, self.api_headers())
        self.assertTrue(invalid_key["status"].startswith("400"))

        allowed = self.request("GET", "/api/links", headers={"HTTP_X_API_KEY": api_key})
        self.assertTrue(allowed["status"].startswith("200"))

        denied = self.request("POST", "/api/links", {"destination_url": "https://example.com", "slug": "nope"}, {"HTTP_X_API_KEY": api_key})
        self.assertTrue(denied["status"].startswith("403"))

        webhook = self.request("POST", "/api/webhooks", {"url": "https://example.com/hook", "events": ["click.created"]}, self.api_headers())
        self.assertTrue(webhook["status"].startswith("201"))
        webhook_body = json.loads(webhook["body"])
        self.assertEqual(webhook_body["events"], ["click.created"])
        self.assertTrue(webhook_body["secret"])

        self.request("POST", "/api/links", {"destination_url": "https://example.com", "slug": "hooked"}, self.api_headers())
        self.request("GET", "/hooked")
        conn = server.db()
        delivery = conn.execute("SELECT status, attempts, payload FROM webhook_deliveries").fetchone()
        conn.close()
        self.assertEqual(delivery["status"], "pending")
        self.assertEqual(delivery["attempts"], 0)
        self.assertIn("click.created", delivery["payload"])

    def test_dashboard_shell_contains_no_workspace_data(self):
        self.request("POST", "/api/links", {"destination_url": "https://example.com/private"}, self.api_headers())
        shell = self.request("GET", "/")
        self.assertTrue(shell["status"].startswith("200"))
        self.assertIn(b"LinkOS", shell["body"])
        self.assertNotIn(server.API_KEY.encode(), shell["body"])
        self.assertNotIn(b"example.com/private", shell["body"])
        admin = self.request("GET", "/admin", headers={"HTTP_ACCEPT": "text/html"})
        self.assertEqual(shell["body"], admin["body"])
        self.assertTrue(self.request("GET", "/admin")["status"].startswith("401"))
        for asset in ("dashboard.js", "dashboard.css", "mark.svg"):
            resource = self.request("GET", "/assets/" + asset)
            self.assertTrue(resource["status"].startswith("200"))
            self.assertNotIn(server.API_KEY.encode(), resource["body"])
        self.assertTrue(self.request("GET", "/assets/../server.py")["status"].startswith("404"))

    def test_overview_period_counts_and_devices(self):
        headers = self.api_headers()
        for slug in ["first", "second", "paused", "expired"]:
            payload = {"destination_url": "https://example.com", "slug": slug}
            if slug == "expired":
                payload["expires_at"] = "2020-01-01T00:00:00Z"
            self.request("POST", "/api/links", payload, headers)
        self.request("DELETE", "/api/links/paused", headers=headers)
        self.request("GET", "/first", headers={"HTTP_USER_AGENT": "iPhone"})
        self.request("GET", "/second", headers={"HTTP_USER_AGENT": "iPhone"})
        self.request("GET", "/first", headers={"HTTP_USER_AGENT": "Firefox/80"})
        conn = server.db()
        conn.execute("UPDATE clicks SET ts = datetime('now', '-10 days') WHERE device='desktop'")
        conn.commit()
        conn.close()

        response = self.request("GET", "/api/overview", headers=headers)
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        overview = json.loads(response["body"])
        self.assertTrue(overview["can_edit"])
        self.assertEqual(overview["total_links"], 4)
        self.assertEqual(overview["active_links"], 2)
        stats = overview["stats"]
        self.assertEqual(stats["total_clicks"], 2)
        self.assertEqual(stats["unique_clicks"], 1)
        self.assertEqual(stats["devices"], {"mobile": 2})
        self.assertEqual([d["clicks"] for d in stats["clicks_by_day"]], [0] * 6 + [2])
        month = json.loads(self.request("GET", "/api/overview?days=30", headers=headers)["body"])
        self.assertEqual(month["stats"]["total_clicks"], 3)
        self.assertEqual(len(month["stats"]["clicks_by_day"]), 30)
        listed = json.loads(self.request("GET", "/api/links?include_clicks=true", headers=headers)["body"])
        counts = {link["slug"]: link["total_clicks"] for link in listed["links"]}
        self.assertEqual(counts, {"first": 2, "second": 1, "paused": 0, "expired": 0})
        self.assertTrue(self.request("GET", "/api/overview?days=0", headers=headers)["status"].startswith("400"))

    def test_overview_permissions_and_workspace_isolation(self):
        self.assertTrue(self.request("GET", "/api/overview")["status"].startswith("401"))

        def scoped_headers(scopes):
            result = self.request("POST", "/api/keys", {"scopes": scopes}, self.api_headers())
            return {"HTTP_X_API_KEY": json.loads(result["body"])["api_key"]}

        stats_only = scoped_headers(["stats:read"])
        self.assertTrue(self.request("GET", "/api/overview", headers=stats_only)["status"].startswith("403"))
        self.request("POST", "/api/links", {"destination_url": "https://example.com", "slug": "one"}, self.api_headers())
        self.request("GET", "/one")
        read = scoped_headers(["links:read"])
        limited = json.loads(self.request("GET", "/api/overview", headers=read)["body"])
        self.assertFalse(limited["can_edit"])
        self.assertNotIn("stats", limited)
        links = json.loads(self.request("GET", "/api/links?include_clicks=true", headers=read)["body"])
        self.assertNotIn("total_clicks", links["links"][0])

        other = scoped_headers(["links:read", "stats:read"])
        conn = server.db()
        conn.execute("INSERT INTO workspaces VALUES ('other','Other',?)", (server.now_iso(),))
        conn.execute("UPDATE api_keys SET workspace_id='other' WHERE key_hash=?",
                     (server.hash_key(other["HTTP_X_API_KEY"]),))
        conn.commit()
        conn.close()
        isolated = json.loads(self.request("GET", "/api/overview", headers=other)["body"])
        self.assertEqual(isolated["workspace_id"], "other")
        self.assertEqual(isolated["total_links"], 0)
        self.assertEqual(isolated["stats"]["total_clicks"], 0)
        self.assertNotIn(b"example.com", self.request("GET", "/admin", headers=other)["body"])

    def test_qr_uses_public_short_url_and_survives_destination_change(self):
        server.BASE_URL = "https://go.example.com"
        path = "/qr/print-me"
        self.assertTrue(self.request("GET", path)["status"].startswith("404"))
        self.request("POST", "/api/links", {"destination_url": "https://example.com",
                                           "slug": "print-me"}, self.api_headers())
        qr = self.request("GET", path)
        self.assertEqual(qr["headers"]["Content-Disposition"], 'inline; filename="print-me.svg"')
        self.assertEqual(qr["body"].decode(), server.share_svg("https://go.example.com/print-me"))
        self.request("PATCH", "/api/links/print-me", {"destination_url": "https://example.org"}, self.api_headers())
        self.assertEqual(qr["body"], self.request("GET", path)["body"])
        server.BASE_URL = "https://other.example.com"
        self.assertNotEqual(qr["body"], self.request("GET", path)["body"])


    def test_malformed_queries_are_client_errors(self):
        for query in ("limit=bad", "offset=bad", "created_from=not-a-date"):
            request = self.request("GET", "/api/links?" + query, headers=self.api_headers())
            self.assertTrue(request["status"].startswith("400"))

    def test_malformed_url_is_rejected(self):
        for url in ("http://[", "https://example.com:invalid", "https://example.com/a b", "https://example.com/a\nb"):
            result = self.request("POST", "/api/links", {"destination_url": url}, self.api_headers())
            self.assertTrue(result["status"].startswith("400"), result)

    def test_personal_pages_draft_publish_and_hide(self):
        payload={"slug":"demo-card","title":"<Sample>","description":"Personal demo","links":[{"label":"Example","url":"https://example.com/"}],"published":False}
        auth=self.api_headers()
        self.assertTrue(self.request("POST","/api/pages",payload,auth)["status"].startswith("201"))
        self.assertTrue(self.request("GET","/p/demo-card")["status"].startswith("404"))
        self.assertTrue(self.request("GET","/api/pages")["status"].startswith("401"))
        payload["published"]=True
        self.assertTrue(self.request("POST","/api/pages",payload,auth)["status"].startswith("200"))
        page=self.request("GET","/p/demo-card");self.assertTrue(page["status"].startswith("200"))
        self.assertIn(b"&lt;Sample&gt;",page["body"]);self.assertNotIn(b"<Sample>",page["body"])
        self.assertEqual(page["headers"]["X-Robots-Tag"],"noindex, nofollow")
        self.assertTrue(self.request("GET","/p/demo-card/qr")["status"].startswith("200"))
        payload["published"]=False;self.request("POST","/api/pages",payload,auth)
        self.assertTrue(self.request("GET","/p/demo-card/qr")["status"].startswith("404"))
        payload["links"][0]["url"]="javascript:alert(1)"
        self.assertTrue(self.request("POST","/api/pages",payload,auth)["status"].startswith("400"))

if __name__ == "__main__":
    unittest.main()
