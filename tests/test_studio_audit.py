import sys
import sqlite3
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from src import studio_audit as audit

class AuditTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.row_factory=sqlite3.Row
        self.conn.executescript("""CREATE TABLE links(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,destination_url TEXT,created_at TEXT,expires_at TEXT,is_active INTEGER,workspace_id TEXT,owner_key_id INTEGER,safety_status TEXT);
         CREATE TABLE link_destinations(id INTEGER PRIMARY KEY,link_id INTEGER,label TEXT,destination_url TEXT,weight INTEGER,created_at TEXT);""")
        audit.init(self.conn)
        self.ctx={"workspace_id":"one","scopes":{"links:read","links:write"},"key_id":7}
    def tearDown(self):
        self.conn.close()
    def row(self,slug):
        return self.conn.execute("SELECT * FROM links WHERE slug=?",(slug,)).fetchone()
    def insert(self,slug="demo",workspace="one",url="https://example.com/?private=secret",active=0,expiry=None):
        self.conn.execute("INSERT INTO links(slug,destination_url,created_at,expires_at,is_active,workspace_id,owner_key_id,safety_status) VALUES(?,?,?,?,?,?,?,?)",(slug,url,audit._now().isoformat(),expiry,active,workspace,7,"unchecked"))
        return self.row(slug)
    def call(self,method,parts,body=None,ctx=None,query=None):
        return audit.handle(self.conn,ctx or self.ctx,method,parts,query or {},body,{},None)
    def test_log_minimal_and_scoped(self):
        row=self.insert(active=1);audit.record(self.conn,self.ctx,"created",None,row)
        self.conn.execute("UPDATE links SET destination_url='https://example.org/secret2',is_active=0 WHERE slug='demo'")
        audit.record(self.conn,self.ctx,"disabled",row,self.row("demo"))
        audit.record(self.conn,self.ctx,"disabled",self.row("demo"),self.row("demo"))
        other=self.insert("other",workspace="two")
        audit.record(self.conn,{"workspace_id":"two"},"created",None,other)
        status,result=self.call("GET",["events"])
        self.assertEqual(status,200);self.assertEqual(len(result["items"]),2)
        self.assertEqual(result["items"][0]["changed"],["destination_url","is_active"])
        self.assertNotIn("secret",str(result));self.assertNotIn("key_id",str(result))
        self.assertEqual(self.call("GET",["review","other"])[0],404)
    def test_review_restore_only_active_flag_and_revision(self):
        expiry=(audit._now()+timedelta(days=1)).isoformat()
        row=self.insert(expiry=expiry)
        for label,url in [("control",row["destination_url"]),("B","https://example.org/")]:
            self.conn.execute("INSERT INTO link_destinations(link_id,label,destination_url,weight) VALUES(?,?,?,100)",(row["id"],label,url))
        status,review=self.call("GET",["review","demo"]);self.assertEqual(status,200);self.assertTrue(review["eligible"]);self.assertEqual(len(review["destinations"]),2)
        self.assertEqual(self.call("POST",["restore","demo"],{"revision":review["revision"],"confirm":False})[0],400)
        self.conn.execute("UPDATE link_destinations SET weight=200 WHERE label='B'")
        self.assertEqual(self.call("POST",["restore","demo"],{"revision":review["revision"],"confirm":True})[0],409)
        _,review=self.call("GET",["review","demo"])
        self.assertEqual(self.call("POST",["restore","demo"],{"revision":review["revision"],"confirm":True})[0],200)
        after=self.row("demo");self.assertEqual(after["is_active"],1);self.assertEqual(after["expires_at"],expiry);self.assertEqual(after["destination_url"],row["destination_url"])
        self.assertEqual(self.call("GET",["events"])[1]["items"][0]["action"],"restored")
    def test_scope_and_expired_and_suspicious(self):
        self.insert("expired",expiry=(audit._now()-timedelta(days=1)).isoformat())
        self.insert("danger",url="https://login-secure.example.com/")
        self.insert("private",url="https://127.0.0.1/")
        self.insert("demo")
        for slug in ["expired","danger","private"]:
            _,review=self.call("GET",["review",slug]);self.assertFalse(review["eligible"]);self.assertEqual(self.call("POST",["restore",slug],{"revision":review["revision"],"confirm":True})[0],409)
        _,review=self.call("GET",["review","demo"])
        read={"workspace_id":"one","scopes":{"links:read"}}
        self.assertEqual(self.call("POST",["restore","demo"],{"revision":review["revision"],"confirm":True},ctx=read)[0],403)
        self.assertEqual(self.call("GET",["events"],ctx={"workspace_id":"one","scopes":{"links:write"}})[0],403)
    def test_variant_required_and_invalid(self):
        row=self.insert()
        self.conn.execute("INSERT INTO link_destinations(link_id,label,destination_url,weight) VALUES(?,?,?,100)",(row["id"],"B","https://example.org/"))
        self.assertEqual(self.call("GET",["review","demo"])[1]["reason"],"missing_primary_variant")
        self.conn.execute("INSERT INTO link_destinations(link_id,label,destination_url,weight) VALUES(?,?,?,0)",(row["id"],"control",row["destination_url"]))
        self.assertEqual(self.call("GET",["review","demo"])[1]["reason"],"unsafe_variant")
    def test_inventory_and_keyset(self):
        self.insert("done",active=1)
        self.insert("disabled")
        self.insert("expired",active=1,expiry=(audit._now()-timedelta(days=1)).isoformat())
        self.insert("other",workspace="two")
        _,first=self.call("GET",["inventory"],query={"limit":["1"]})
        self.assertEqual(first["items"][0]["status"],"expired")
        _,second=self.call("GET",["inventory"],query={"limit":["1"],"before":[first["next_before"]]})
        self.assertEqual(second["items"][0]["status"],"disabled")
        self.assertIsNone(second["next_before"])
        self.assertEqual(self.call("GET",["inventory"],query={"limit":["101"]})[0],400)
    def test_rollback_atomic(self):
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        row=self.insert();audit.record(self.conn,self.ctx,"created",None,row)
        self.conn.rollback()
        self.assertEqual(self.call("GET",["events"])[1]["items"],[])
        self.assertIsNone(self.row("demo"))
if __name__=="__main__":unittest.main()
