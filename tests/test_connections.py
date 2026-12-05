# -*- coding: utf-8 -*-
"""有线/无线连接方式：只认人工标记，PerfDog 无原始字段，不允许自动猜测。"""
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import requests
import uvicorn
from openpyxl import load_workbook

import app as web
from core import storage
from core.catalog import default_columns_for
from core.fetch import ReportData, user_id
from core.table import build_table
from core.taskbatch import export_task_xlsx


class ConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        cls.base = 'http://127.0.0.1:' + str(sock.getsockname()[1])
        cls.server = uvicorn.Server(uvicorn.Config(web.app, log_level='error'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.02)
        if not cls.server.started:
            raise RuntimeError('connection test server did not start')

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_patch = patch.object(storage, 'BASE', self.tmp.name)
        self.base_patch.start()
        web._TABLE_CACHE.clear()
        self.uid = user_id('conn-secret')
        self.rep = ReportData('conn-rid')
        self.rep.platform = 'Android'
        self.rep.meta = {'case_name': '连接方式测试', 'device': 'device-a'}
        self.rep.declared = []
        self.rep.labels = [{'id': 1, 'name': 'A', 'start': 0, 'end': 10,
                            'duration': 10, 'stats': {'fps_avg': 60.0}}]
        self.rep.all_stats = {'fps_avg': 60.0}
        self.require = patch.object(web.STORE, 'require', side_effect=lambda *a: [self.rep])
        self.require.start()
        self.headers = {'X-PerfDog-Token': 'conn-secret'}
        self.tpl = {'platform': 'Android',
                    'columns': ['info:case_name', 'info:connection', 'fps_avg'],
                    'rules': [], 'tiers': [], 'styles': {}}
        self.body = {'platform': 'Android',
                     'selection': [{'report_id': 'conn-rid', 'labels': [1], 'all': False}],
                     'template': self.tpl}

    def tearDown(self):
        self.require.stop()
        self.base_patch.stop()
        web._TABLE_CACHE.clear()
        self.tmp.cleanup()

    def settings(self, mode):
        return {'aliases': {}, 'connections': {'conn-rid': mode} if mode else {}}

    def test_default_column_only_on_mobile(self):
        for p in ('Android', 'iOS', 'HarmonyOS'):
            self.assertIn('info:connection', default_columns_for(p))
        for p in ('Windows', 'Switch', 'PlayStation', 'Xbox'):
            self.assertNotIn('info:connection', default_columns_for(p))

    def test_table_text_and_icon(self):
        for mode, text, icon in (('wired', '有线', 'wired'),
                                 ('wireless', '无线', 'wireless')):
            with patch.object(web.storage, 'get_settings', return_value=self.settings(mode)):
                r = requests.post(self.base + '/api/table', json=self.body, headers=self.headers, timeout=20)
            self.assertEqual(r.status_code, 200, r.text)
            cell = r.json()['rows'][0]['cells'][1]
            self.assertEqual(cell['t'], text)
            self.assertEqual(cell.get('icon'), icon)

    def test_power_metrics_infer_wireless_and_ignore_fake_meta(self):
        # 有功耗/电池指标 → 临时推断无线；报告里混进的非官方字段仍然不读
        self.rep.declared = ['fps', 'power_watt', 'power_current', 'energy_cpu',
                             'temp_battery', 'battery_power']
        self.rep.meta.update({'connection': 'wired', 'network_type': 'wifi',
                              'device_details': {'Connection': 'USB'}})
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '无线（推断）')
        self.assertEqual(cell['icon'], 'wireless')
        self.assertTrue(cell.get('auto'))

    def test_no_power_metric_infers_wired(self):
        self.rep.declared = ['fps', 'cpu_total']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '有线（推断）')
        self.assertEqual(cell['icon'], 'wired')
        self.assertTrue(cell.get('auto'))

    def test_battery_temp_or_level_alone_infers_wired(self):
        # 电池温度（BTemp）、电量（BatteryLevel）有线也能采到，不能当作无线依据
        self.rep.declared = ['fps', 'battery_temp_avg', 'battery_level_avg', 'temp_battery']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '有线（推断）')
        self.assertEqual(cell['icon'], 'wired')
        self.assertTrue(cell.get('auto'))

    def test_battery_current_or_voltage_infers_wireless(self):
        # 电池电流/电压属于 Battery 功耗，只有无线（不充电）才能采到
        self.rep.declared = ['fps', 'battery_current_avg', 'battery_voltage_avg',
                             'battery_temp_avg']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '无线（推断）')
        self.assertEqual(cell['icon'], 'wireless')
        self.assertTrue(cell.get('auto'))

    def test_manual_mark_is_rendered(self):
        self.rep.declared = ['fps', 'power_watt']
        tbl = build_table([self.rep], self.body['selection'], self.tpl,
                          connections={'conn-rid': 'wired'})
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '有线')
        self.assertEqual(cell['icon'], 'wired')
        self.assertNotIn('auto', cell)

    def test_non_mobile_platform_stays_unmarked(self):
        self.rep.platform = 'Windows'
        self.rep.declared = ['fps', 'power_watt']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '未标注')
        self.assertNotIn('icon', cell)

    def test_ios_energy_only_infers_wired(self):
        self.rep.platform = 'iOS'
        self.rep.declared = ['fps', 'energy_cpu', 'energy_network']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '有线（推断）')
        self.assertEqual(cell['icon'], 'wired')
        self.assertTrue(cell.get('auto'))

    def test_ios_power_infers_wireless(self):
        self.rep.platform = 'iOS'
        self.rep.declared = ['fps', 'power_watt', 'power_current', 'power_voltage']
        tbl = build_table([self.rep], self.body['selection'], self.tpl)
        cell = tbl['rows'][0]['cells'][1]
        self.assertEqual(cell['t'], '无线（推断）')
        self.assertEqual(cell['icon'], 'wireless')
        self.assertTrue(cell.get('auto'))

    def test_summary_connection_is_inferred(self):
        self.rep.declared = ['fps', 'power_watt']
        summary = self.rep.summary()
        self.assertEqual(summary['connection'], 'wireless')
        self.assertTrue(summary['connection_auto'])

    def test_connection_change_invalidates_table_cache(self):
        with patch.object(web.storage, 'get_settings', return_value=self.settings('wired')):
            first = requests.post(self.base + '/api/table', json=self.body, headers=self.headers, timeout=20).json()
        self.assertEqual(first['rows'][0]['cells'][1]['t'], '有线')
        with patch.object(web.storage, 'get_settings', return_value=self.settings('wireless')):
            second = requests.post(self.base + '/api/table', json=self.body, headers=self.headers, timeout=20).json()
        self.assertEqual(second['rows'][0]['cells'][1]['t'], '无线')
        self.assertEqual(second['rows'][0]['cells'][1]['icon'], 'wireless')

    def test_put_connections_persists_and_clears(self):
        r = requests.put(self.base + '/api/connections', headers=self.headers,
                         json={'report_id': 'conn-rid', 'mode': 'wired'}, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['connections'], {'conn-rid': 'wired'})
        self.assertEqual(storage.load_user(self.uid)['settings']['connections'],
                         {'conn-rid': 'wired'})
        r = requests.put(self.base + '/api/connections', headers=self.headers,
                         json={'report_id': 'conn-rid', 'mode': ''}, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['connections'], {})

    def test_put_connections_rejects_bad_input(self):
        for body in ({'report_id': 'conn-rid', 'mode': 'usb'},
                     {'report_id': '', 'mode': 'wired'},
                     {'report_id': 'x' * 81, 'mode': 'wired'}):
            r = requests.put(self.base + '/api/connections', headers=self.headers,
                             json=body, timeout=20)
            self.assertEqual(r.status_code, 400, (body, r.text))

    def test_storage_drops_unknown_modes(self):
        storage.save_user(self.uid, {'settings': {'connections': {'conn-rid': 'usb', 'keep': 'wireless'}}})
        conns = storage.set_connection(self.uid, 'conn-rid', 'wired')
        self.assertEqual(conns, {'keep': 'wireless', 'conn-rid': 'wired'})
        conns = storage.set_connection(self.uid, 'conn-rid', '')
        self.assertEqual(conns, {'keep': 'wireless'})

    def test_task_export_keeps_connection_column(self):
        data = export_task_xlsx([self.rep], self.body['selection'], self.tpl,
                                aliases={}, connections={'conn-rid': 'wired'})
        wb = load_workbook(io.BytesIO(data), read_only=True)
        ws = wb['性能数据']
        values = [str(c.value) for row in ws.iter_rows() for c in row]
        self.assertIn('连接方式', values)
        self.assertIn('有线', values)
        wb.close()

    def test_saved_user_without_connections_is_backfilled(self):
        path = storage._path_user(self.uid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'templates': {}, 'settings': {'aliases': {}}}, fh)
        self.assertEqual(storage.load_user(self.uid)['settings']['connections'], {})


if __name__ == '__main__':
    unittest.main()
