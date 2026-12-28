"""Isolated QR Studio fixture: direct destinations only, no network."""
import base64
import io
import sqlite3
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from src import studio_qr as qr

try:
    import zxingcpp
    from PIL import Image
except ImportError:
    zxingcpp = Image = None


class QRStudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.conn = sqlite3.connect(Path(self.temp.name) / "fixture.sqlite3")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE links(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, destination_url TEXT,
              expires_at TEXT, is_active INTEGER, workspace_id TEXT, safety_status TEXT);
            CREATE TABLE link_destinations(id INTEGER PRIMARY KEY,link_id INTEGER,destination_url TEXT);
        """)
        self.ctx = {"workspace_id":"mine", "scopes":{"links:read"}, "key_id":7}
        self.config = {"base_url":"https://short.example", "short_url":lambda slug:"https://short.example/"+slug}
        self.add("fixture", "https://example.com/a?first=1&second=2")
        self.add("foreign", "https://example.com/foreign",workspace="other")
        self.add("expired", "https://example.com/old",expires="2000-01-01T00:00:00+00:00")
        self.add("inactive", "https://example.com/off",active=0)
        self.add("ab-link", "https://example.com/control")
        link_id=self.conn.execute("SELECT id FROM links WHERE slug='ab-link'").fetchone()[0]
        self.conn.execute("INSERT INTO link_destinations(link_id,destination_url) VALUES (?,?)",(link_id,"https://example.com/variant"))
        self.add("suspicious","https://example.com/unsafe",safety="suspicious")
        self.add("own-short","https://short.example/fixture")
        self.add("private","http://localhost./private")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def add(self,slug,url,workspace="mine",expires=None,active=1,safety="unchecked"):
        self.conn.execute("INSERT INTO links(slug,destination_url,expires_at,is_active,workspace_id,safety_status) VALUES(?,?,?,?,?,?)",
                          (slug,url,expires,active,workspace,safety))

    def call(self,body=None,ctx=None,method="POST",parts=None,query=None):
        return qr.handle(self.conn,self.ctx if ctx is None else ctx,method,parts or [],query or {},
                         {"slug":"fixture"} if body is None else body,{},self.config)

    def test_owned_active_single_direct_destination_and_read_only(self):
        before=self.conn.total_changes
        status,result=self.call({"slug":"fixture","palette":"navy","size":"print"})
        self.assertEqual(status,200)
        self.assertEqual(result["encoding"],"direct")
        self.assertEqual(result["destination_url"],"https://example.com/a?first=1&second=2")
        self.assertEqual(result["quiet_zone"],4)
        self.assertEqual(self.conn.total_changes,before)
        self.assertNotIn("short.example",result["svg"])
        # Text is escaped in XML yet exactly recoverable when decoded.
        root=ET.fromstring(result["svg"])
        texts=[node.text or "" for node in root.findall("{http://www.w3.org/2000/svg}text")]
        self.assertEqual(texts[0],"DIRECT URL:")
        self.assertEqual("".join(texts[1:]),result["destination_url"])
        self.assertIn("&amp;",result["svg"])
        self.assertNotIn("<script",result["svg"])

    def test_scope_and_workspace_ownership(self):
        self.assertEqual(self.call(ctx={"workspace_id":"mine","scopes":{"stats:read"}})[0],403)
        self.assertEqual(self.call(ctx={"workspace_id":"mine","scopes":{"*"}})[0],200)
        self.assertEqual(self.call(ctx={})[0],401)
        self.assertEqual(self.call({"slug":"foreign"})[0],404)
        self.assertEqual(self.call({"slug":"fixture"},ctx={"workspace_id":"other","scopes":{"links:read"}})[0],404)

    def test_inactive_expired_ab_and_invalid_destination_rejected(self):
        for slug in ("expired","inactive","ab-link"):
            self.assertEqual(self.call({"slug":slug})[0],409,slug)
        for slug in ("suspicious","own-short","private"):
            self.assertEqual(self.call({"slug":slug})[0],400,slug)
        for slug,url in [
            ("numeric","http://127.1/private"),
            ("own-http","http://short.example/fixture"),
            ("raw-tag","https://example.com/<tag>"),
            ("backslash",r"https://example.com\@evil.example/a"),
            ("bad-percent","https://example.com/a%zz"),
            ("controls","https://example.com/a%0d%0a"),
            ("unusual-host","https://пример.рф/a"),
            ("long-one","https://example.com/"+("a"*513)),
        ]:
            self.add(slug,url)
            self.assertEqual(self.call({"slug":slug})[0],400,slug)

    def test_payload_bounds_single_only_no_arbitrary_url(self):
        for body in [{"slug":["fixture"]},{"slug":"fixture","url":"https://example.net"},
                     {"slug":"fixture","palette":"#fff"},{"slug":"fixture","size":10000},
                     {"slug":"fixture","size":"unknown"},{"slug":"../../fixture"}]:
            self.assertEqual(self.call(body)[0],400,body)
        self.assertEqual(self.call(method="GET")[0],405)
        self.assertEqual(self.call(parts=["other"])[0],404)
        self.assertEqual(self.call(query={"url":["https://example.com"]})[0],400)

    @unittest.skipIf(zxingcpp is None, "optional independent ZXing decoder unavailable")
    def test_independent_png_decode_all_palettes_sizes_and_long_url(self):
        urls=["https://example.com/p?utm_source=fixture&x=2",
              "https://example.com/"+("a"*490)]
        for url in urls:
            for palette in qr.PALETTES:
                for size in qr.SIZES:
                    with self.subTest(palette=palette,size=size,length=len(url)):
                        data=qr.generate_qr(url,palette,size)
                        image=Image.open(io.BytesIO(base64.b64decode(data["png_base64"])))
                        self.assertEqual(image.size,(data["qr_px"],data["qr_px"]))
                        read=zxingcpp.read_barcode(image)
                        self.assertIsNotNone(read)
                        self.assertEqual(read.text,url)
                        root=ET.fromstring(data["svg"])
                        labels=[node.text or "" for node in root.findall("{http://www.w3.org/2000/svg}text")]
                        self.assertEqual("".join(labels[1:]),url)

    def test_svg_label_escapes_markup_and_keeps_unicode_path_exact(self):
        url="https://example.com/путь?x=<test>&y=2"
        result=qr.generate_qr(url)
        root=ET.fromstring(result["svg"])
        texts=[node.text or "" for node in root.findall("{http://www.w3.org/2000/svg}text")]
        self.assertEqual("".join(texts[1:]),url)
        self.assertIn("&lt;test&gt;",result["svg"])
        self.assertNotIn("<test>",result["svg"])


if __name__ == "__main__":
    unittest.main()
