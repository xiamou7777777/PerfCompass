import unittest
from unittest.mock import patch, MagicMock
import requests
from core import fetch
from perfdog_mcp import McpAuthError, McpError, McpToolError, McpClient
RID = '00000000-0000-4000-8000-000000000001'

class StabilityTests(unittest.TestCase):
    def setUp(self):
        self.store = fetch.ReportStore();self.rep = fetch.ReportData(RID)
        self.client = MagicMock()

    def load(self, effect):
        with patch.object(fetch, 'make_client', return_value=self.client), patch.object(fetch,'fetch_report',side_effect=effect) as call, patch.object(fetch.time,'sleep'):
            result = self.store.load_many('test-token', [RID])
            return result, call.call_count

    def test_cache_token_isolation_and_ttl(self):
        self.store.put(fetch.user_id('A'),self.rep)
        self.assertIsNone(self.store.get(fetch.user_id('B'),RID))
        self.assertIs(self.store.get(fetch.user_id('A'),RID),self.rep)
        with patch.object(fetch.time,'time',return_value=self.rep.fetched_at+fetch.CACHE_TTL):
            self.assertIsNone(self.store.get(fetch.user_id('A'),RID))

    def test_cache_eviction_keeps_recent_reports(self):
        for i in range(801):
            rep=fetch.ReportData(str(i));rep.fetched_at=i;self.store.put('test',rep)
        self.assertEqual(len(self.store._data['test']),601)
        self.assertNotIn('0',self.store._data['test']);self.assertIn('800',self.store._data['test'])

    def test_transient_mcp_retry_twice_then_success(self):
        (rows,errs),count=self.load([McpError('temporary'),McpError('temporary'),self.rep])
        self.assertEqual(count,3);self.assertEqual(rows,[self.rep]);self.assertEqual(errs,[])
        self.client.close.assert_called_once()

    def test_network_timeout_and_connection_retry(self):
        (rows,errs),count=self.load([requests.Timeout('timeout'),requests.ConnectionError('network'),self.rep])
        self.assertEqual(count,3);self.assertEqual(rows,[self.rep]);self.assertEqual(errs,[])

    def test_retry_limit_and_client_close(self):
        (rows,errs),count=self.load(McpError('down'))
        self.assertEqual(count,3);self.assertFalse(rows);self.assertEqual(len(errs),1)
        self.client.close.assert_called_once()

    def test_auth_does_not_retry(self):
        with self.assertRaises(McpAuthError): self.load(McpAuthError('expired'))
        self.client.close.assert_called_once()

    def test_business_error_does_not_retry(self):
        (rows,errs),count=self.load(McpToolError('no permission'))
        self.assertEqual(count,1);self.assertFalse(rows);self.assertEqual(len(errs),1)

    def test_initialize_preserves_auth_error_and_does_not_retry(self):
        client=McpClient(token='test-token',use_local_config=False)
        try:
            with patch.object(client,'_rpc',side_effect=McpAuthError('expired')) as call:
                with self.assertRaises(McpAuthError):client.initialize()
                self.assertEqual(call.call_count,1)
        finally:client.close()

if __name__=='__main__':unittest.main()
