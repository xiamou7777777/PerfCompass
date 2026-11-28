# -*- coding: utf-8 -*-
"""No upstream/data writes: cache isolation, single-flight, lightweight streaming, cancellation."""
import concurrent.futures
import json
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
import uvicorn
import app as web
from core import fetch
from core.cache import BatchClients, RequestCache

RID = '00000000-0000-4000-8000-000000000001'


def metadata(rid=RID, mode='wireless'):
    rep = fetch.ReportData(rid)
    rep.platform = 'Android'
    rep.meta = {'case_name': '测试', 'platform': 'Android'}
    rep.declared = ['fps', 'power_watt'] if mode == 'wireless' else ['fps']
    return rep


class PerformanceTests(unittest.TestCase):
    def test_metadata_fetch_only_one_tool_call(self):
        client = MagicMock()
        client.call.return_value = {'success': True, 'data': '## metadata\n  case_name: 测试\n  platform: Android\nmetrics_available: fps,power_watt'}
        rep = fetch.fetch_metadata(client, RID)
        self.assertEqual(rep.detected_connection(), 'wireless')  # 有功耗 → 临时推断无线
        client.call.assert_called_once_with('perfdog_get_report_data', report_id=RID, metrics='fps', password=None)
        self.assertFalse(rep.labels)
        self.assertFalse(rep.all_stats)

    def test_identification_does_not_fetch_full_report_and_deduplicates(self):
        store = fetch.ReportStore()
        with patch.object(fetch, 'make_client', return_value=MagicMock()) as clients, patch.object(fetch, 'fetch_metadata', return_value=metadata()) as load, patch.object(fetch, 'fetch_report') as full:
            events = list(store.iter_connections('A', [RID, RID]))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['mode'], 'wireless')
            self.assertEqual(load.call_count, 1)
            self.assertFalse(full.called)
            self.assertEqual(len(list(store.iter_connections('A', [RID]))), 1)
            self.assertEqual(load.call_count, 1)
            self.assertEqual(clients.call_count, 1)

    def test_metadata_cache_isolation_ttl_and_unknown(self):
        store = fetch.ReportStore()
        rep = metadata(); rep.platform = 'iOS'; rep.declared = ['fps']
        store.put_metadata(fetch.user_id('A'), rep)
        self.assertEqual(store.cached_connections('A', [RID]), {RID: 'wired'})
        self.assertEqual(store.cached_connections('B', [RID]), {})
        with patch.object(fetch.time, 'time', return_value=rep.fetched_at + fetch.CACHE_TTL):
            self.assertEqual(store.cached_connections('A', [RID]), {})

    def test_full_report_cache_serves_identification_without_client(self):
        store = fetch.ReportStore(); store.put(fetch.user_id('A'), metadata())
        with patch.object(fetch, 'make_client') as client:
            self.assertEqual(next(store.iter_connections('A', [RID]))['mode'], 'wireless')
            self.assertFalse(client.called)

    def test_clients_reused_per_thread_and_always_closed(self):
        clients = []
        def factory():
            c = MagicMock(); clients.append(c); return c
        store = fetch.ReportStore()
        def load(client, rid, **_): return metadata(rid)
        with patch.object(fetch, 'make_client', side_effect=factory), patch.object(fetch, 'fetch_metadata', side_effect=load):
            events = list(store.iter_connections('A', [str(i) for i in range(20)]))
        self.assertEqual(len(events), 20)
        self.assertLessEqual(len(clients), fetch.MAX_WORKERS)
        for c in clients: c.close.assert_called_once()

    def test_concurrent_metadata_calls_single_flight(self):
        gate = threading.Event(); entered = threading.Event()
        store = fetch.ReportStore()
        def load(*_, **__):
            entered.set(); self.assertTrue(gate.wait(2)); return metadata()
        with BatchClients(lambda: MagicMock()) as clients, patch.object(fetch, 'fetch_metadata', side_effect=load) as call:
            with concurrent.futures.ThreadPoolExecutor(6) as pool:
                futures = [pool.submit(store.metadata, 'A', RID, clients) for _ in range(6)]
                self.assertTrue(entered.wait(1)); gate.set()
                self.assertTrue(all(f.result().report_id == RID for f in futures))
        self.assertEqual(call.call_count, 1)

    def test_full_load_reuses_identification_metadata(self):
        store = fetch.ReportStore(); store.put_metadata(fetch.user_id('A'), metadata())
        def full(client, rid, source, password, metadata=None, on_metadata=None):
            self.assertIsNotNone(metadata); return metadata
        with patch.object(fetch, 'make_client', return_value=MagicMock()), patch.object(fetch, 'fetch_report', side_effect=full), patch.object(fetch, 'fetch_metadata') as load:
            rows, errors = store.load_many('A', [RID, RID])
        self.assertEqual(len(rows), 1); self.assertFalse(errors); self.assertFalse(load.called)

    def test_concurrent_full_reports_single_flight(self):
        gate = threading.Event(); entered = threading.Event(); store = fetch.ReportStore()
        def full(*_, **__): entered.set(); gate.wait(2); return metadata()
        with patch.object(fetch, 'make_client', return_value=MagicMock()), patch.object(fetch, 'fetch_report', side_effect=full) as call:
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                futures = [pool.submit(store.load_many, 'A', [RID]) for _ in range(4)]
                self.assertTrue(entered.wait(1)); gate.set()
                for f in futures: self.assertEqual(len(f.result()[0]), 1)
        self.assertEqual(call.call_count, 1)

    def test_partial_failure_not_marked_done_and_retryable(self):
        store = fetch.ReportStore()
        def load(_client, rid, **_):
            if rid == 'bad': raise fetch.McpToolError('unavailable')
            return metadata(rid)
        with patch.object(fetch, 'make_client', return_value=MagicMock()), patch.object(fetch, 'fetch_metadata', side_effect=load):
            events = list(store.iter_connections('A', ['good','bad']))
        self.assertIn('error', next(e for e in events if e['report_id'] == 'bad'))
        self.assertEqual(store.cached_connections('A', ['good','bad']), {'good':'wireless'})

    def test_metadata_transient_retry_and_auth_never_retried(self):
        store = fetch.ReportStore()
        with BatchClients(lambda: MagicMock()) as clients, patch.object(fetch.time, 'sleep'), patch.object(fetch, 'fetch_metadata', side_effect=[requests.Timeout('slow'), metadata()]) as call:
            self.assertEqual(store.metadata('A', RID, clients).report_id, RID)
            self.assertEqual(call.call_count, 2)
        with BatchClients(lambda: MagicMock()) as clients, patch.object(fetch, 'fetch_metadata', side_effect=fetch.McpAuthError('expired')) as call:
            with self.assertRaises(fetch.McpAuthError): store.metadata('B', RID, clients)
            self.assertEqual(call.call_count, 1)

    def test_cancelled_generator_does_not_start_whole_page(self):
        store = fetch.ReportStore()
        with patch.object(fetch, 'make_client', return_value=MagicMock()), patch.object(fetch, 'fetch_metadata', side_effect=lambda _c,rid,**_: metadata(rid)) as load:
            gen = store.iter_connections('A', [str(i) for i in range(50)])
            next(gen); gen.close()
        self.assertLessEqual(load.call_count, fetch.MAX_WORKERS)

    def test_request_cache_copies_expires_and_force_refreshes(self):
        cache = RequestCache(); load = MagicMock(return_value={'rows':[1]})
        with patch('core.cache.time.monotonic', return_value=10):
            a = cache.get_or_load(('A',1), 5, load); a['rows'].append(2)
            self.assertEqual(cache.get_or_load(('A',1), 5, load), {'rows':[1]})
            self.assertEqual(load.call_count, 1)
            cache.get_or_load(('B',1), 5, load)
            cache.get_or_load(('A',1), 5, load, force=True)
        with patch('core.cache.time.monotonic', return_value=16): cache.get_or_load(('A',1), 5, load)
        self.assertEqual(load.call_count, 4)

    def test_request_cache_failure_not_cached(self):
        cache = RequestCache(); load = MagicMock(side_effect=[ValueError('failed'), {'ok':True}])
        with self.assertRaises(ValueError): cache.get_or_load('a', 5, load)
        self.assertTrue(cache.get_or_load('a', 5, load)['ok'])

    def test_request_cache_single_flight_and_bounded(self):
        cache = RequestCache(max_entries=8); gate = threading.Event(); entered = threading.Event()
        def work(): entered.set(); gate.wait(2); return {'ok':True}
        load = MagicMock(side_effect=work)
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            futures = [pool.submit(cache.get_or_load,'a',60,load) for _ in range(6)]
            self.assertTrue(entered.wait(1)); gate.set()
            results = [f.result() for f in futures]
            self.assertTrue(all(r == {'ok':True} for r in results))
        self.assertEqual(load.call_count, 1)
        for i in range(20): cache.get_or_load(str(i), 60, lambda: i)
        self.assertLessEqual(len(cache._data), 8)


class StreamApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket(); sock.bind(('127.0.0.1',0))
        cls.base = 'http://127.0.0.1:' + str(sock.getsockname()[1])
        cls.server = uvicorn.Server(uvicorn.Config(web.app, log_level='error'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets':[sock]}, daemon=True); cls.thread.start()
        for _ in range(100):
            if cls.server.started: break
            time.sleep(.02)
        assert cls.server.started

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True; cls.thread.join(5)

    def test_json_compatibility_partial_errors_and_validation(self):
        events = [{'report_id':'a','mode':'wired'}, {'report_id':'b','mode':''}, {'report_id':'c','error':'failed'}]
        with patch.object(web.STORE, 'iter_connections', side_effect=lambda *_: iter(events)):
            r = requests.post(self.base+'/api/cases/connections',headers={'X-PerfDog-Token':'A'},json={'report_ids':['a','b','c']})
        self.assertEqual(r.json()['connections'], {'a':'wired'})
        self.assertEqual(r.json()['completed'], ['a','b'])
        self.assertIn('c', r.json()['errors'])
        self.assertEqual(requests.post(self.base+'/api/cases/connections',json={'report_ids':[]}).status_code, 401)
        self.assertEqual(requests.post(self.base+'/api/cases/connections',headers={'X-PerfDog-Token':'A'},json={'report_ids':'bad'}).status_code, 400)

    def test_http_stream_first_arrives_before_tail(self):
        gate = threading.Event()
        def events(*_):
            yield {'report_id':'fast','mode':'wireless'}
            gate.wait(2)
            yield {'report_id':'slow','mode':'wired'}
        with patch.object(web.STORE, 'iter_connections', side_effect=events):
            try:
                with requests.post(self.base+'/api/cases/connections',headers={'X-PerfDog-Token':'A'},json={'report_ids':['fast','slow'],'stream':True},stream=True,timeout=5) as r:
                    lines = r.iter_lines(chunk_size=1)
                    first = json.loads(next(lines))
                    self.assertEqual(first['report_id'],'fast'); self.assertFalse(gate.is_set())
                    self.assertEqual(r.headers['Cache-Control'],'no-store')
                    gate.set(); rest = [json.loads(line) for line in lines]
                    self.assertEqual(rest[-1], {'done':True})
            finally: gate.set()

    def test_stream_auth_before_headers_and_during_stream(self):
        def fail(*_):
            raise fetch.McpAuthError('expired')
            yield
        with patch.object(web.STORE, 'iter_connections', side_effect=fail):
            r = requests.post(self.base+'/api/cases/connections',headers={'X-PerfDog-Token':'A'},json={'report_ids':['a'],'stream':True})
            self.assertEqual(r.status_code,401)
        def late(*_):
            yield {'report_id':'a','mode':'wired'}
            raise fetch.McpAuthError('expired')
        with patch.object(web.STORE,'iter_connections',side_effect=late):
            r = requests.post(self.base+'/api/cases/connections',headers={'X-PerfDog-Token':'A'},json={'report_ids':['a'],'stream':True})
            self.assertEqual(json.loads(r.text.splitlines()[-1])['fatal'],401)


if __name__ == '__main__': unittest.main()
