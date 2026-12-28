import sqlite3
import unittest
from src import studio_organize as org


class OrganizeTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
          CREATE TABLE workspaces(id TEXT PRIMARY KEY);
          INSERT INTO workspaces VALUES('one'),('two');
          CREATE TABLE links(id INTEGER PRIMARY KEY AUTOINCREMENT,slug TEXT UNIQUE,
               destination_url TEXT,is_active INTEGER,workspace_id TEXT);
          INSERT INTO links(slug,destination_url,is_active,workspace_id) VALUES
            ('one-a','https://fixture.invalid/a_%',1,'one'),
            ('one-b','https://fixture.invalid/b',0,'one'),
            ('two-a','https://fixture.invalid/private',1,'two');
        """)
        org.init(self.conn)
        org.init(self.conn)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def call(self, method="GET", parts=None, body=None, query=None, workspace="one", scopes=None):
        ctx={"workspace_id":workspace,"key_id":1,"scopes":{"*"} if scopes is None else scopes}
        with self.conn:
            status,data=org.handle(self.conn,ctx,method,parts or [],query or {},body,{}, {})
        return int(status),data

    def folder(self,name="Работа",workspace="one"):
        status,data=self.call("POST",["folders"],{"name":name},workspace=workspace)
        self.assertEqual(status,201)
        return data["id"]

    def assign(self,slug="one-a",folder=None,tags=None,note="",workspace="one"):
        return self.call("PATCH",["links",slug],{"folder_id":folder,"tags":tags or [],"note":note},workspace=workspace)

    def test_scopes_and_cross_workspace(self):
        f=self.folder(workspace="two")
        self.assertEqual(self.call(scopes={"links:write"})[0],403)
        self.assertEqual(self.call("POST",["folders"],{"name":"new"},scopes={"links:read"})[0],403)
        self.assertEqual(self.assign(folder=f)[0],404)
        self.assertEqual(self.assign(slug="two-a")[0],404)
        self.assertEqual(self.call("PATCH",["folders",str(f)],{"name":"stolen"})[0],404)
        self.assertEqual(self.call("DELETE",["folders",str(f)],{})[0],404)
        status,data=self.call()
        self.assertEqual(status,200)
        self.assertEqual(data["folders"],[])
        self.assertEqual({l["slug"] for l in data["links"]},{"one-a","one-b"})
        self.assertEqual(self.call(query={"folder":[str(f)]})[0],404)

    def test_metadata_and_literal_unicode_search(self):
        f=self.folder()
        self.assertEqual(self.assign(folder=f,tags=["Важное","a_%"],note="Ёлка <script>\n")[0],200)
        for query in [{"q":["ёлка"]},{"q":["работа"]},{"q":["_%"]},{"tag":["ВАЖНОЕ"]},{"folder":[str(f)]}]:
            status,data=self.call(query=query)
            self.assertEqual(status,200)
            self.assertEqual([x["slug"] for x in data["links"]],["one-a"])
        data=self.call(query={"folder":["none"]})[1]
        self.assertEqual([x["slug"] for x in data["links"]],["one-b"])
        self.assertEqual(self.call(query={"q":["%fake"]})[1]["links"],[])
        row=self.conn.execute("SELECT destination_url,is_active FROM links WHERE slug='one-a'").fetchone()
        self.assertEqual(tuple(row),("https://fixture.invalid/a_%",1))
        self.assertEqual(self.call(query={"q":["private"]})[1]["links"],[])

    def test_folder_lifecycle_no_bulk_detach(self):
        f=self.folder()
        self.assertEqual(self.call("POST",["folders"],{"name":"РАБОТА"})[0],409)
        self.assertEqual(self.assign(folder=f)[0],200)
        self.assertEqual(self.call("DELETE",["folders",str(f)],{})[0],409)
        self.assertEqual(self.call("PATCH",["folders",str(f)],{"name":"Проект"})[0],200)
        self.assertEqual(self.assign(folder=None)[0],200)
        self.assertEqual(self.call("DELETE",["folders",str(f)],{})[0],200)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM links").fetchone()[0],3)

    def test_pagination_strict_bounds(self):
        status,first=self.call(query={"limit":["1"]})
        self.assertEqual(status,200)
        self.assertEqual(first["links"][0]["slug"],"one-b")
        second=self.call(query={"limit":["1"],"before":[str(first["next_before"])]})[1]
        self.assertEqual(second["links"][0]["slug"],"one-a")
        self.assertIsNone(second["next_before"])
        for query in [{"limit":["51"]},{"limit":["-1"]},{"before":["99999999999999999999"]},{"q":["x","y"]},{"q":["x"*161]},{"unknown":["1"]}]:
            self.assertEqual(self.call(query=query)[0],400)

    def test_validation_atomic_no_lost_existing_metadata(self):
        self.assign(tags=["one"],note="original")
        for body in [
            {"folder_id":True,"tags":[],"note":""},
            {"folder_id":"1","tags":[],"note":""},
            {"folder_id":None,"tags":["Тег","тег"],"note":""},
            {"folder_id":None,"tags":[{}],"note":""},
            {"folder_id":None,"tags":["t"]*13,"note":""},
            {"folder_id":None,"tags":[],"note":"x"*2001},
            {"folder_id":None,"tags":[],"note":"\x00"},
            {"folder_id":None,"tags":[],"note":"","destination_url":"https://fixture.invalid/new"},
        ]:
            self.assertEqual(self.call("PATCH",["links","one-a"],body)[0],400)
        data=self.call(query={"q":["one-a"]})[1]["links"][0]
        self.assertEqual(data["tags"],["one"])
        self.assertEqual(data["note"],"original")

    def test_delete_link_cascade_and_workspace_limit(self):
        f=self.folder()
        self.assign(folder=f,tags=["a"])
        self.conn.execute("DELETE FROM links WHERE slug='one-a'")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM studio_link_metadata").fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM studio_link_tags").fetchone()[0],0)
        self.assertEqual(self.call("DELETE",["folders",str(f)],{})[0],200)
        for i in range(org.MAX_FOLDERS):
            self.folder(str(i))
        self.assertEqual(self.call("POST",["folders"],{"name":"overflow"})[0],409)
        self.assertEqual(self.folder("separate",workspace="two")>0,True)


if __name__ == "__main__":
    unittest.main()
