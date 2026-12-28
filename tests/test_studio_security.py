"""Offline Security Center regressions. All data is synthetic."""
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from src import studio_security as security


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE api_keys(id INTEGER PRIMARY KEY, workspace_id TEXT, name TEXT, key_hash TEXT,
                scopes TEXT, created_at TEXT, expires_at TEXT, revoked_at TEXT, last_used_at TEXT);
            CREATE TABLE links(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, destination_url TEXT,
                is_active INTEGER, expires_at TEXT, workspace_id TEXT, safety_status TEXT);
            CREATE TABLE link_destinations(id INTEGER PRIMARY KEY, link_id INTEGER, label TEXT,
                destination_url TEXT, weight INTEGER);
            CREATE TABLE clicks(id INTEGER PRIMARY KEY, link_id INTEGER, ts TEXT, ip_hash TEXT);
        """)
        security.init(self.conn)
        self.now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        self.clock = patch.object(security, "_utc_now", lambda: self.now)
        self.clock.start()
        self.ctx = {"workspace_id": "one", "key_id": 1,
                    "scopes": {"keys:read", "keys:write", "stats:read", "links:read"}}
        self.config = {"default_key": True, "base_url_configured": False, "https_configured": True,
                       "trusted_proxy_configured": False, "retention_days": 90,
                       "base_url": "https://secret-config.example"}
        self.conn.executemany("INSERT INTO api_keys VALUES(?,?,?,?,?,?,?,?,?)", [
            (1, "one", "current", "raw-hash-one", "keys:read,keys:write", "2026-01-01", None, None, None),
            (2, "one", "other", "raw-hash-two", "links:read", "2026-01-01", None, None, None),
            (3, "two", "foreign", "foreign-key-hash", "links:read", "2026-01-01", None, None, None),
            (4, "one", "protected", "wildcard-key-hash", "*", "2026-01-01", None, None, None),
        ])
        self.conn.executemany("INSERT INTO links VALUES(?,?,?,?,?,?,?)", [
            (1, "owned", "https://example.test/?x=1&y=2", 1, None, "one", "unchecked"),
            (2, "foreign", "https://foreign.test/secret", 1, None, "two", "unchecked"),
        ])
        self.conn.execute("INSERT INTO link_destinations VALUES(1,1,'variant','https://variant.test/?q=%3C',20)")
        self.conn.commit()

    def tearDown(self):
        self.clock.stop()
        self.conn.close()

    def call(self, method, parts, body=None, ctx=None, query=None, config=None):
        return security.handle(self.conn, self.ctx if ctx is None else ctx, method, parts,
                               query or {}, body or {}, {}, self.config if config is None else config)

    def click(self, link, age, ts=None):
        self.conn.execute("INSERT INTO clicks(link_id,ts,ip_hash) VALUES(?,?,?)",
                          (link, ts if ts is not None else (self.now-timedelta(days=age)).isoformat(), "synthetic-hash"))

    def count(self, link):
        return self.conn.execute("SELECT COUNT(*) FROM clicks WHERE link_id=?", (link,)).fetchone()[0]

    def test_status_scope_and_no_secrets(self):
        status, result = self.call("GET", [])
        self.assertEqual(status, 200)
        self.assertEqual({key["id"] for key in result["keys"]}, {1, 2, 4})
        self.assertNotIn("hash", str(result))
        self.assertNotIn("secret-config", str(result))
        self.assertNotIn("foreign", str(result))
        self.assertTrue(result["settings"]["default_key"])
        self.assertFalse(result["retention"]["automatic"])
        key = {row["id"]: row for row in result["keys"]}
        self.assertTrue(key[2]["can_revoke"])
        self.assertFalse(key[1]["can_revoke"])
        self.assertFalse(key[4]["can_revoke"])
        _, restricted = self.call("GET", [], ctx={"workspace_id":"one","scopes":{"links:read"}})
        self.assertEqual(restricted["keys"], [])
        self.assertNotIn("settings", restricted)

    def test_non_boolean_config_values_never_leak(self):
        _, result = self.call("GET", [], config={"default_key": "do-not-expose", "https_configured": "private"})
        self.assertIsNone(result["settings"]["default_key"])
        self.assertIsNone(result["settings"]["https_configured"])
        self.assertNotIn("do-not-expose", str(result))
        attrs = SimpleNamespace(workspace_id="one", key_id=None, scopes={"*"})
        self.assertEqual(self.call("GET", [], ctx=attrs)[0], 200)

    def test_revoke_scope_confirmation_and_tenant(self):
        path = ["keys", "2", "revoke"]
        good = {"confirm": True, "confirm_key_id": 2}
        for scopes in ({"keys:read"}, {"keys:write"}, {"stats:read"}):
            self.assertEqual(self.call("POST", path, good, ctx={"workspace_id":"one","scopes":scopes})[0], 403)
        self.assertEqual(self.call("POST", path, {"confirm": True, "confirm_key_id": "2"})[0], 400)
        self.assertEqual(self.call("POST", path, {"confirm": False, "confirm_key_id": 2})[0], 400)
        self.assertEqual(self.call("POST", ["keys","3","revoke"], {"confirm":True,"confirm_key_id":3})[0], 404)
        self.assertEqual(self.call("POST", ["keys","1","revoke"], {"confirm":True,"confirm_key_id":1})[0], 403)
        self.assertEqual(self.call("POST", ["keys","4","revoke"], {"confirm":True,"confirm_key_id":4})[0], 403)
        self.assertIsNone(self.conn.execute("SELECT revoked_at FROM api_keys WHERE id=2").fetchone()[0])
        status, result = self.call("POST", path, good)
        self.assertEqual(status, 200)
        self.assertEqual(result["id"], 2)
        self.assertIsNotNone(self.conn.execute("SELECT revoked_at FROM api_keys WHERE id=2").fetchone()[0])
        self.assertIsNone(self.conn.execute("SELECT revoked_at FROM api_keys WHERE id=3").fetchone()[0])
        self.assertEqual(self.call("POST", path, good)[0], 409)

    def test_revoke_respects_outer_transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.call("POST", ["keys","2","revoke"], {"confirm":True,"confirm_key_id":2})[0], 200)
        self.conn.rollback()
        self.assertIsNone(self.conn.execute("SELECT revoked_at FROM api_keys WHERE id=2").fetchone()[0])

    def test_preview_and_prune_only_old_own_clicks(self):
        for age in (31, 40, 2, -2):
            self.click(1, age)
        self.click(1, 0, "invalid-time")
        self.click(2, 100)
        self.conn.commit()
        status, plan = self.call("POST", ["retention","preview"], {"days":30})
        self.assertEqual(status, 200)
        self.assertEqual(plan["count"], 2)
        self.assertEqual(self.count(1), 5)
        self.assertEqual(self.call("POST", ["retention","prune"], plan)[0], 400)
        status, result = self.call("POST", ["retention","prune"], dict(plan, confirm=True))
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(self.count(1), 3)
        self.assertEqual(self.count(2), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0], 2)
        self.assertEqual(self.call("POST", ["retention","prune"], dict(plan, confirm=True))[0], 409)

    def test_retention_requires_admin_and_valid_days(self):
        for scopes in ({"stats:read"}, {"keys:write"}, {"keys:read","keys:write"}):
            self.assertEqual(self.call("POST", ["retention","preview"], {"days":30},
                ctx={"workspace_id":"one","scopes":scopes})[0], 403)
        for days in (0, 1, 29, 100, 366, "30", True):
            self.assertEqual(self.call("POST", ["retention","preview"], {"days":days})[0], 400)

    def test_changed_rows_same_count_forces_new_preview(self):
        self.click(1, 45)
        self.conn.commit()
        _, plan = self.call("POST", ["retention","preview"], {"days":30})
        self.conn.execute("INSERT INTO clicks(id,link_id,ts,ip_hash) VALUES(99,1,?,?)",
                          ((self.now-timedelta(days=44)).isoformat(), "other-synthetic"))
        self.conn.execute("DELETE FROM clicks WHERE link_id=1 AND id<>99")
        self.conn.commit()
        self.assertEqual(self.call("POST", ["retention","prune"], dict(plan,confirm=True))[0], 409)
        self.assertEqual(self.count(1), 1)

    def test_expired_cutoff_and_cross_workspace_plan_denied(self):
        self.click(1, 45)
        self.click(2, 45)
        self.conn.commit()
        _, plan = self.call("POST", ["retention","preview"], {"days":30})
        self.assertEqual(self.call("POST", ["retention","prune"], dict(plan,confirm=True),
            ctx=dict(self.ctx,workspace_id="two"))[0], 409)
        future = dict(plan, confirm=True, cutoff=self.now.isoformat())
        self.assertEqual(self.call("POST", ["retention","prune"], future)[0], 409)
        self.now += timedelta(minutes=11)
        self.assertEqual(self.call("POST", ["retention","prune"], dict(plan,confirm=True))[0], 409)
        self.assertEqual(self.count(1), 1)
        self.assertEqual(self.count(2), 1)

    def test_bounded_batch_and_transaction_rollback(self):
        total = security.MAX_PRUNE_ROWS + 3
        for _ in range(total):
            self.click(1, 70)
        self.conn.commit()
        _, plan = self.call("POST", ["retention","preview"], {"days":30})
        self.assertEqual(plan["count"], security.MAX_PRUNE_ROWS)
        self.assertTrue(plan["has_more"])
        self.conn.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.call("POST", ["retention","prune"], dict(plan,confirm=True))[0], 200)
        self.assertEqual(self.count(1), 3)
        self.conn.rollback()
        self.assertEqual(self.count(1), total)

    def test_exact_destinations_scope_and_no_foreign_values(self):
        status, result = self.call("GET", ["destinations"], query={"slug":["owned"]})
        self.assertEqual(status, 200)
        self.assertEqual(result["destination_url"], "https://example.test/?x=1&y=2")
        self.assertEqual(result["destinations"][0]["destination_url"], "https://variant.test/?q=%3C")
        self.assertNotIn("foreign", str(result))
        self.assertEqual(self.call("GET", ["destinations"], query={"slug":["foreign"]})[0],404)
        self.assertEqual(self.call("GET", ["destinations"], query={"slug":["owned","foreign"]})[0],400)
        self.assertEqual(self.call("GET", ["destinations"], query={"slug":["owned"]},
            ctx={"workspace_id":"one","scopes":{"stats:read"}})[0],403)


if __name__ == "__main__":
    unittest.main()
