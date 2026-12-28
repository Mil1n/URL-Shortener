"""Integrated WSGI regression tests using only synthetic data and a temp DB."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from src import server

class StudioIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for key,new in {"DB_PATH":str(Path(self.temp.name)/"fixture.db"), "API_KEY":"fixture-key",
                        "BASE_URL":"https://short.example", "TRUST_PROXY":False,
                        "WEBHOOK_DELIVERY_ENABLED":False,"WEBHOOK_ALLOWLIST":frozenset()}.items():
            old = getattr(server,key)
            self.addCleanup(setattr,server,key,old)
            setattr(server,key,new)
        server._RATE_LIMITS.clear()
        server.init_db()

    def request(self, method, path, body=None, key="fixture-key", remote="203.0.113.8", headers=None):
        data = b"" if body is None else json.dumps(body).encode()
        parsed = urlsplit(path)
        env = {"REQUEST_METHOD":method,"PATH_INFO":parsed.path,"QUERY_STRING":parsed.query,
               "wsgi.input":BytesIO(data),"CONTENT_LENGTH":str(len(data)),
               "REMOTE_ADDR":remote,"HTTP_HOST":"short.example","wsgi.url_scheme":"https"}
        if key: env["HTTP_X_API_KEY"]=key
        env.update(headers or {})
        result={}
        def begin(status,headers):
            result.update(status=int(status.split()[0]),headers=dict(headers))
        result["body"]=b"".join(server.app(env,begin))
        return result

    def json(self, method,path,body=None,key="fixture-key",status=200):
        result=self.request(method,path,body,key)
        self.assertEqual(result["status"],status,result["body"])
        return json.loads(result["body"])

    def link(self,slug="fixture-link",destination="https://example.com/synthetic",**kwargs):
        return self.json("POST","/api/links",{"slug":slug,"destination_url":destination,**kwargs},status=201)

    def issue(self,scopes,workspace=None):
        key=self.json("POST","/api/keys",{"name":"fixture role","scopes":scopes},status=201)
        if workspace:
            with closing(server.db()) as conn:
                conn.execute("INSERT OR IGNORE INTO workspaces VALUES(?,?,?)",(workspace,"Fixture only",server.now_iso()))
                conn.execute("UPDATE api_keys SET workspace_id=? WHERE id=?",(workspace,key["id"]))
                conn.commit()
        return key

    def test_existing_rows_survive_additive_schema(self):
        self.link()
        click=self.request("GET","/fixture-link",key=None)
        self.assertEqual(click["status"],302)
        # Reconstruct a v1-only database by dropping only synthetic new tables.
        with closing(server.db()) as conn:
            for table in ("studio_link_tags","studio_link_metadata","studio_folders","studio_link_audit"):
                conn.execute("DROP TABLE IF EXISTS "+table)
            conn.execute("DELETE FROM schema_migrations WHERE version=2")
            link_before=dict(conn.execute("SELECT * FROM links").fetchone())
            click_before=dict(conn.execute("SELECT * FROM clicks").fetchone())
            conn.commit()
        server.init_db()
        server.init_db()
        with closing(server.db()) as conn:
            self.assertEqual(dict(conn.execute("SELECT * FROM links").fetchone()),link_before)
            self.assertEqual(dict(conn.execute("SELECT * FROM clicks").fetchone()),click_before)
        self.assertEqual(self.json("GET","/api/studio/audit/events")["items"],[])
        self.assertEqual(self.json("GET","/api/studio/organize")["links"][0]["slug"],"fixture-link")

    def test_new_routes_require_key_and_workspace(self):
        self.link()
        reader=self.issue(["links:read"])
        stranger=self.issue(["links:read","links:write","stats:read","keys:read"],"other-fixture")
        for path in ("organize","analytics","audit","security"):
            self.assertEqual(self.request("GET","/api/studio/"+path,key=None)["status"],401)
        self.assertEqual(self.request("POST","/api/studio/qr",{"slug":"fixture-link"},key=None)["status"],401)
        self.assertEqual(self.request("POST","/api/studio/organize/folders",{"name":"X"},key=reader["api_key"])["status"],403)
        self.assertEqual(self.request("GET","/api/studio/analytics",key=reader["api_key"])["status"],403)
        self.assertEqual(self.json("GET","/api/studio/organize",key=stranger["api_key"])["links"],[])
        self.assertEqual(self.request("POST","/api/studio/qr",{"slug":"fixture-link"},key=stranger["api_key"])["status"],404)
        self.assertEqual(self.request("GET","/api/studio/audit/review/fixture-link",key=stranger["api_key"])["status"],404)
        self.assertEqual(self.request("GET","/api/studio/analytics?slug=fixture-link",key=stranger["api_key"])["status"],404)

    def test_audit_history_and_stale_restore(self):
        self.link()
        self.json("DELETE","/api/links/fixture-link")
        review=self.json("GET","/api/studio/audit/review/fixture-link")
        self.assertTrue(review["eligible"])
        self.json("PATCH","/api/links/fixture-link",{"destination_url":"https://example.org/new"})
        self.json("POST","/api/studio/audit/restore/fixture-link",{"revision":review["revision"],"confirm":True},status=409)
        self.assertEqual(self.request("GET","/fixture-link",key=None)["status"],410)
        review=self.json("GET","/api/studio/audit/review/fixture-link")
        self.json("POST","/api/studio/audit/restore/fixture-link",{"revision":review["revision"],"confirm":True})
        response=self.request("GET","/fixture-link",key=None)
        self.assertEqual(response["status"],302)
        self.assertEqual(response["headers"]["Location"],"https://example.org/new")
        audit=self.json("GET","/api/studio/audit/events")
        self.assertEqual(audit["items"][0]["action"],"restored")
        self.assertNotIn("https://",json.dumps(audit))

    def test_preview_is_non_navigating_and_escaped(self):
        self.link("page","https://example.com/path?value=<script>")
        json_preview=self.json("GET","/preview/page",key=None)
        self.assertNotIn("workspace_id",json_preview)
        response=self.request("GET","/preview/page/page",key=None)
        self.assertEqual(response["status"],200)
        self.assertNotIn("Location",response["headers"])
        self.assertEqual(response["headers"]["X-Robots-Tag"],"noindex, nofollow")
        self.assertIn(b"&lt;script&gt;",response["body"])
        self.assertNotIn(b"<script>",response["body"])
        with closing(server.db()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM clicks").fetchone()[0],0)

    def test_dev_key_not_implicit_and_no_proxy_spoof(self):
        server.API_KEY=""
        self.assertEqual(self.request("GET","/api/overview",key="dev-secret-key")["status"],401)
        server.API_KEY="dev-secret-key"
        self.assertEqual(self.request("GET","/api/overview",key="dev-secret-key",headers={"HTTP_X_FORWARDED_FOR":"127.0.0.1"})["status"],401)
        self.assertEqual(self.request("GET","/api/overview",key="dev-secret-key",remote="127.0.0.1")["status"],200)
        self.assertEqual(server.client_ip({"REMOTE_ADDR":"203.0.113.8","HTTP_X_FORWARDED_FOR":"127.0.0.1"}),"203.0.113.8")

    def test_no_scope_increase_and_revocation(self):
        issued=self.issue(["keys:read","keys:write","links:read"])
        self.assertEqual(self.request("POST","/api/keys",{"scopes":["stats:read"]},key=issued["api_key"])["status"],403)
        other=self.issue(["links:read"],"other-fixture")
        self.assertIn(self.request("POST",f"/api/studio/security/keys/{other['id']}/revoke",
            {"confirm":True,"confirm_key_id":other["id"]})["status"],(403,404))
        self.json("POST",f"/api/studio/security/keys/{issued['id']}/revoke",{"confirm":True,"confirm_key_id":issued["id"]})
        self.assertEqual(self.request("GET","/api/studio/organize",key=issued["api_key"])["status"],401)

    def test_webhooks_queued_but_no_outbound_by_default(self):
        self.link()
        self.json("POST","/api/webhooks",{"url":"https://example.com/synthetic-hook","events":["click.created"]},status=201)
        self.assertEqual(self.request("GET","/fixture-link",key=None)["status"],302)
        with patch.object(server._WEBHOOK_OPENER,"open",side_effect=AssertionError("network not allowed")) as outbound:
            self.assertEqual(self.request("POST","/api/webhooks/deliveries/process",{})["status"],403)
            outbound.assert_not_called()
        with closing(server.db()) as conn:
            self.assertEqual(conn.execute("SELECT status FROM webhook_deliveries").fetchone()[0],"pending")

    def test_explicit_webhook_allowlist_workspace_and_no_redirects(self):
        # Only a mock transport: no external request is made.
        approved="https://example.com/synthetic-hook"
        unapproved="https://example.org/unapproved-hook"
        other=self.issue(["links:read","links:write","webhooks:write"],"other-fixture")
        self.link()
        self.json("POST","/api/webhooks",{"url":approved,"events":["click.created"]},status=201)
        self.json("POST","/api/webhooks",{"url":unapproved,"events":["click.created"]},status=201)
        self.json("POST","/api/links",{"slug":"other-link","destination_url":"https://example.org/other"},key=other["api_key"],status=201)
        self.json("POST","/api/webhooks",{"url":approved,"events":["click.created"]},key=other["api_key"],status=201)
        self.request("GET","/fixture-link",key=None)
        self.request("GET","/other-link",key=None)
        server.WEBHOOK_DELIVERY_ENABLED=True
        server.WEBHOOK_ALLOWLIST=frozenset({approved})
        with patch.object(server._WEBHOOK_OPENER,"open") as outbound:
            outbound.return_value.__enter__.return_value.status=200
            self.assertEqual(self.request("POST","/api/webhooks/deliveries/process",{},key=other["api_key"])["status"],403)
            result=self.json("POST","/api/webhooks/deliveries/process",{})
            self.assertEqual(result["delivered"],1)
            self.assertEqual(outbound.call_count,1)
            self.assertEqual(outbound.call_args.args[0].full_url,approved)
        with closing(server.db()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM webhook_deliveries WHERE status='pending'").fetchone()[0],2)
        self.assertIsNone(server._NoWebhookRedirect().redirect_request(None,None,302,"",{},"https://example.org/redirect"))

if __name__=="__main__":
    unittest.main()
