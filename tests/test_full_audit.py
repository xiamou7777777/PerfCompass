# -*- coding: utf-8 -*-
"""全功能巡检发现的问题：空筛选、缓存别名/刷新、视图导出、快照安全。全部离线隔离。"""
import copy
import io
import os
import tempfile
import unittest
from unittest.mock import patch
import socket
import threading
import time
import requests
import uvicorn
from openpyxl import load_workbook


class HttpClient:
    def __init__(self, base):
        self.base = base
        self.session = requests.Session()
        self.cookies = self.session.cookies

    def post(self, path, content=None, follow_redirects=True, **kwargs):
        return self.session.post(self.base + path, data=content, allow_redirects=follow_redirects,
                                 timeout=20, **kwargs)

    def get(self, path):
        return self.session.get(self.base + path, timeout=20)

    def close(self):
        self.session.close()
import app as web
from core import snapshot
from core.fetch import ReportData


class AuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        cls.base = 'http://127.0.0.1:' + str(sock.getsockname()[1])
        cls.server = uvicorn.Server(uvicorn.Config(web.app, log_level='error'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets':[sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started: break
            time.sleep(.02)
        if not cls.server.started: raise RuntimeError('Isolated audit server did not start')

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(snapshot, 'SNAP_DIR', self.tmp.name),
                        patch.object(snapshot, 'INDEX', os.path.join(self.tmp.name, 'index.json')),
                        patch.object(web.storage, 'get_settings', return_value={'aliases': {}})]
        for p in self.patches: p.start()
        self.rep = ReportData('audit-rid')
        self.rep.platform = 'Android'
        self.rep.meta = {'case_name': '=HYPERLINK("http://evil","oops")', 'device': 'device-a'}
        self.rep.labels = [{'id': 1, 'name': 'A', 'start': 0, 'end': 10, 'duration': 10, 'stats': {'fps_avg': 60.0}},
                           {'id': 2, 'name': 'B', 'start': 10, 'end': 20, 'duration': 10, 'stats': {'fps_avg': 30.0}}]
        self.rep.all_stats = {'fps_avg': 45.0}
        self.require = patch.object(web.STORE, 'require', side_effect=lambda *args: [self.rep])
        self.require.start()
        web._TABLE_CACHE.clear(); web._SNAP_ATTEMPTS.clear()
        self.client = HttpClient(self.base)
        self.headers = {'X-PerfDog-Token': 'audit-secret-token'}
        self.body = {'platform': 'Android', 'selection': [{'report_id': 'audit-rid', 'labels': [1,2], 'all': False}],
                     'template': {'platform': 'Android', 'columns': ['info:case_name','info:label','info:device','fps_avg']}}

    def tearDown(self):
        self.client.close(); self.require.stop()
        for p in reversed(self.patches): p.stop()
        web._TABLE_CACHE.clear(); web._SNAP_ATTEMPTS.clear(); self.tmp.cleanup()

    def post(self, path, body=None):
        return self.client.post(path, json=body or self.body, headers=self.headers)

    def test_empty_export_selection_never_exports_full_table(self):
        b = dict(self.body, only_rows=[])
        self.assertEqual(self.post('/api/export', b).status_code, 400)

    def test_empty_snapshot_selection_never_shares_full_table(self):
        b = dict(self.body, only_rows=[])
        self.assertEqual(self.post('/api/snapshots', b).status_code, 400)
        self.assertFalse(os.path.exists(snapshot.INDEX))

    def test_alias_change_invalidates_table_cache(self):
        # 别名只作用于设备名称，不能改原始设备型号或独立序列号。
        b = copy.deepcopy(self.body)
        b['template']['columns'][2] = 'info:device'
        self.post('/api/table', b)
        with patch.object(web.storage, 'get_settings', return_value={'aliases': {'device-a': 'NEW-ALIAS'}}):
            rows = self.post('/api/table', b).json()['rows']
        self.assertEqual(rows[0]['cells'][2]['t'], 'NEW-ALIAS')

    def test_report_refresh_invalidates_table_cache(self):
        self.post('/api/table')
        self.rep = copy.deepcopy(self.rep)
        self.rep.fetched_at += 1
        self.rep.labels[0]['stats']['fps_avg'] = 59.0
        rows = self.post('/api/table').json()['rows']
        self.assertEqual(rows[0]['cells'][3]['v'], 59.0)

    def test_export_keeps_row_order_and_hides_columns(self):
        b = copy.deepcopy(self.body)
        b['only_rows'] = ['audit-rid|2','audit-rid|1']
        b['template']['hidden_columns'] = ['info:device']
        r = self.post('/api/export', b)
        self.assertEqual(r.status_code, 200)
        ws = load_workbook(io.BytesIO(r.content))['性能数据']
        self.assertEqual(ws['B5'].value, 'B')
        self.assertEqual(ws['B6'].value, 'A')
        self.assertEqual(ws.max_column, 3)
        self.assertEqual(ws['C5'].value, 30.0)

    def test_excel_remote_strings_are_not_formulas(self):
        ws = load_workbook(io.BytesIO(self.post('/api/export').content))['性能数据']
        self.assertEqual(ws['A5'].data_type, 's')
        self.assertTrue(ws['A5'].value.startswith('='))

    def test_snapshot_hides_columns_and_preserves_order(self):
        b = copy.deepcopy(self.body)
        b['only_rows'] = ['audit-rid|2','audit-rid|1']
        b['template']['hidden_columns'] = ['info:device']
        info = self.post('/api/snapshots', b).json()['snapshot']
        text = self.client.get(info['path']).text
        self.assertNotIn('device-a', text)
        self.assertLess(text.index('>B</td>'), text.index('>A</td>'))

    def test_permanent_http_password_cookie_and_security_headers(self):
        b = dict(self.body, expire_hours=0, password='CorrectPassword')
        r = self.post('/api/snapshots', b)
        self.assertEqual(r.status_code, 200, r.text)
        info = r.json()['snapshot']; path = info['path']
        self.assertEqual(info['expires'], 0)
        locked = self.client.get(path)
        self.assertEqual(locked.status_code, 200)
        self.assertIn('type=\'password\'', locked.text)
        self.assertNotIn('<tbody>', locked.text)
        self.assertEqual(self.client.post(path, content='password=wrong').status_code, 401)
        unlock = self.client.post(path, content='password=CorrectPassword', follow_redirects=False)
        self.assertEqual(unlock.status_code, 200)
        self.assertIn('<tbody>', unlock.text)
        cookie = unlock.headers['set-cookie']
        self.assertIn('Max-Age=86400', cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('Path=' + path, cookie)
        view = self.client.get(path)
        self.assertEqual(view.status_code, 200)
        self.assertIn('永久有效', view.text)
        self.assertEqual(view.headers['cache-control'], 'no-store')
        self.assertIn("default-src 'none'", view.headers['content-security-policy'])
        for secret in ['audit-secret-token','CorrectPassword','Mcp_token','localStorage']:
            self.assertNotIn(secret, view.text)
        self.client.cookies.clear()
        with patch.object(snapshot.time, 'time', return_value=4102444800):
            locked = self.client.get(path)
        self.assertEqual(locked.status_code, 200)
        self.assertIn('type=\'password\'', locked.text)
        self.assertNotIn('<tbody>', locked.text)

    def test_password_rate_limit(self):
        info = self.post('/api/snapshots', dict(self.body, password='p')).json()['snapshot']
        for _ in range(8):
            self.assertEqual(self.client.post(info['path'], content='password=bad').status_code, 401)
        self.assertEqual(self.client.post(info['path'], content='password=p').status_code, 429)

    def test_snapshot_create_requires_token_but_public_view_does_not(self):
        self.assertEqual(self.client.post('/api/snapshots', json=self.body).status_code, 401)
        info = self.post('/api/snapshots').json()['snapshot']
        self.assertEqual(self.client.get(info['path']).status_code, 200)
        self.assertEqual(info['expires'] > 0, True)

    def test_baseline_with_single_metric_column(self):
        b = copy.deepcopy(self.body)
        b['baseline'] = {'report_id':'audit-rid','label_id':1}
        b['template']['hidden_columns'] = ['info:case_name','info:label','info:device']
        r = self.post('/api/export', b)
        self.assertEqual(r.status_code, 200, r.text[:100])
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb['性能数据'].max_column, 1)
        self.assertEqual(wb['基线对比'].max_row, 3)  # 只比较B，不把基线自身加入
        self.assertEqual(wb['基线对比']['E3'].value, -30.0)

    def test_output_cannot_modify_cached_table(self):
        before = self.post('/api/table').json()
        b = copy.deepcopy(self.body); b['only_rows'] = ['audit-rid|2']
        b['template']['hidden_columns'] = ['info:device']
        self.post('/api/export', b)
        self.assertEqual(self.post('/api/table').json(), before)

    def test_snapshot_escapes_remote_text(self):
        self.rep.meta['case_name'] = '<script>alert(1)</script>'
        info = self.post('/api/snapshots', dict(self.body, title='<img src=x onerror=alert(1)>')).json()['snapshot']
        text = self.client.get(info['path']).text
        self.assertNotIn('<script>', text)
        self.assertNotIn('<img src=x', text)
        self.assertIn('&lt;script&gt;', text)


if __name__ == '__main__': unittest.main()
