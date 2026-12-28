import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import patch

from src import studio_analytics as analytics


class StudioAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript("""
            CREATE TABLE links(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, workspace_id TEXT, destination_url TEXT);
            CREATE TABLE clicks(id INTEGER PRIMARY KEY, link_id INTEGER, ts TEXT, is_bot INTEGER, device TEXT,
                                ip_hash TEXT, user_agent TEXT, referrer TEXT, country TEXT, browser TEXT);
            INSERT INTO links VALUES(1,'own-a','alpha','https://fixture.invalid/destination-a');
            INSERT INTO links VALUES(2,'own-b','alpha','https://fixture.invalid/destination-b');
            INSERT INTO links VALUES(3,'foreign','beta','https://fixture.invalid/foreign');
        """)
        self.now = datetime(2026, 12, 28, 12, 30, tzinfo=timezone.utc)
        self.ctx = {"workspace_id": "alpha", "scopes": {"links:read", "stats:read"}, "key_id": 1}
        self.add(1, '2026-12-14T00:00:00+00:00', 0, 'desktop')
        self.add(1, '2026-12-20T23:59:59.999999+00:00', 1, 'mobile')
        self.add(1, '2026-12-21T00:00:00+00:00', 0, 'mobile')
        self.add(2, '2026-12-25T10:00:00+00:00', 1, 'tablet')
        self.add(1, '2026-12-27T23:59:59.999999Z', 0, 'private-device-field')
        self.add(1, '2026-12-28T00:00:00+00:00', 0, 'desktop')  # current incomplete UTC day omitted
        self.add(1, '2026-12-13T23:59:59+00:00', 0, 'desktop')  # prior period excluded
        self.add(3, '2026-12-25T10:00:00+00:00', 0, 'desktop')  # foreign excluded

    def tearDown(self):
        self.conn.close()

    def add(self, link, ts, bot, device):
        self.conn.execute("INSERT INTO clicks(link_id,ts,is_bot,device,ip_hash,user_agent,referrer,country,browser) VALUES(?,?,?,?,?,?,?,?,?)",
                          (link,ts,bot,device,'sentinel-ip','sentinel-agent','https://fixture.invalid/referrer','sentinel-country','sentinel-browser'))

    def request(self, ctx=None, method='GET', parts=None, query=None):
        with patch.object(analytics, 'periods', side_effect=lambda days, now=None: self._real_periods(days,self.now)):
            return analytics.handle(self.conn,ctx if ctx is not None else self.ctx,method,parts or [],query if query is not None else {'days':['7']},{},None,None)

    _real_periods = staticmethod(analytics.periods)

    def test_completed_utc_periods_equal_adjacent_and_timezone(self):
        for days in (7,14,30,90):
            previous,start,end=analytics.periods(days,self.now)
            self.assertEqual((end-start).days,days);self.assertEqual((start-previous).days,days)
            self.assertEqual(end.isoformat(),'2026-12-28')
        # A local timestamp already on the following day still belongs to the UTC date.
        t=datetime(2026,12,29,1,0,tzinfo=timezone(timedelta(hours=3)))
        self.assertEqual(analytics.periods(7,t)[2].isoformat(),'2026-12-28')
        with self.assertRaises(ValueError):analytics.periods(8,self.now)
        with self.assertRaises(ValueError):analytics.periods(7,datetime(2026,12,28))

    def test_aggregate_exact_counts_zero_days_and_no_visitor_data(self):
        trace=[];self.conn.set_trace_callback(trace.append)
        data=analytics.aggregate(self.conn,'alpha',7,now=self.now)
        self.assertEqual(data['current']['clicks'],3);self.assertEqual(data['current']['bot_clicks'],1)
        self.assertEqual(data['previous']['clicks'],2);self.assertEqual(data['previous']['bot_clicks'],1)
        self.assertEqual(data['current']['devices'],{'desktop':0,'mobile':1,'tablet':1,'unknown':1})
        self.assertEqual(len(data['current']['daily']),7);self.assertEqual(data['current']['daily'][0],{'date':'2026-12-21','clicks':1,'bot_clicks':0})
        self.assertEqual(data['current']['daily'][1]['clicks'],0);self.assertEqual(data['current']['daily'][-1]['clicks'],1)
        self.assertEqual(data['comparison']['clicks'],{'difference':1,'percent':50.0});self.assertEqual(data['comparison']['bot_clicks']['percent'],0.0)
        serialized=json.dumps(data)
        for value in ('sentinel-ip','sentinel-agent','referrer','sentinel-country','sentinel-browser','destination','private-device-field','foreign'):
            self.assertNotIn(value,serialized)
        for value in ('ip_hash','user_agent','referrer','country','browser','destination_url'):
            self.assertNotIn(value,' '.join(trace))

    def test_slug_workspace_isolation_and_zero_baseline(self):
        self.assertIsNone(analytics.aggregate(self.conn,'alpha',7,'foreign',self.now))
        self.assertIsNone(analytics.aggregate(self.conn,'alpha',7,'missing',self.now))
        data=analytics.aggregate(self.conn,'alpha',7,'own-b',self.now)
        self.assertEqual(data['current']['clicks'],1);self.assertEqual(data['previous']['clicks'],0);self.assertIsNone(data['comparison']['clicks']['percent'])
        empty=analytics.aggregate(self.conn,'empty',7,now=self.now);self.assertEqual(empty['current']['clicks'],0);self.assertIsNone(empty['comparison']['clicks']['percent'])
        self.assertEqual(self.request(query={'days':['7'],'slug':['foreign']})[:1],(HTTPStatus.NOT_FOUND,))
        self.assertEqual(self.request(query={'days':['7'],'slug':['missing']}),self.request(query={'days':['7'],'slug':['foreign']}))

    def test_both_scopes_and_strict_query_method_route(self):
        for scopes in ({'stats:read'},{'links:read'},set()):
            status,_=self.request({**self.ctx,'scopes':scopes});self.assertEqual(status,HTTPStatus.FORBIDDEN)
        status,_=self.request(SimpleNamespace(workspace_id='alpha',key_id=7,scopes={'*'}));self.assertEqual(status,HTTPStatus.OK)
        for query in ({'days':['8']},{'days':['']},{'days':['7','30']},{'days':[[]]},{'slug':['']},{'slug':['a;DROP TABLE links']},{'slug':['own-a','own-b']},{'fields':['ip_hash']},{'workspace':['beta']}):
            self.assertEqual(self.request(query=query)[0],HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.request(method='POST')[0],HTTPStatus.METHOD_NOT_ALLOWED)
        self.assertEqual(self.request(parts=['other'])[0],HTTPStatus.NOT_FOUND)
        self.assertEqual(self.request(query={})[1]['days'],30)


if __name__ == '__main__':unittest.main()
