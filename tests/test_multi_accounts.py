# -*- coding: utf-8 -*-
"""多账号：请求信封、来源标签、合并列表/统计、工作区与单账号兼容。"""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

import requests
import uvicorn

import app as web
from core import accounts as ACC
from core import storage
from core.fetch import ReportData, ReportStore, user_id


def _rep(rid, platform="Android", alias="", account_id="", power=False):
    rep = ReportData(rid)
    rep.platform = platform
    rep.meta = {"case_name": rid + " 报告", "device": "device-a"}
    rep.declared = ["fps", "power_watt"] if power else ["fps"]
    rep.labels = [{"id": 1, "name": "A", "start": 0, "end": 10, "duration": 10,
                   "stats": {"fps_avg": 60.0}}]
    rep.all_stats = {"fps_avg": 60.0}
    rep.account_alias = alias
    rep.account_id = account_id
    return rep


class AccountsUnitTests(unittest.TestCase):
    def test_normalize_dedup_limit_alias(self):
        raw = [{"alias": "张三", "token": "t1"}, {"alias": "重复", "token": "t1"},
               {"alias": "", "token": "t2"}]
        out = ACC.normalize(raw)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["alias"], "张三")
        self.assertEqual(out[0]["account_id"], user_id("t1"))
        self.assertEqual(out[1]["alias"], "账号3")
        with self.assertRaises(ValueError):
            ACC.normalize([{"token": "t%d" % i} for i in range(6)])
        with self.assertRaises(ValueError):
            ACC.normalize([{"token": ""}])

    def test_header_percent_encoding_and_public(self):
        raw = [{"alias": "李四", "token": "abc"}]
        header = quote(json.dumps(raw, ensure_ascii=False), safe="")
        out = ACC.parse_header(header)
        self.assertEqual(out[0]["alias"], "李四")
        self.assertNotIn("token", ACC.public(out)[0])
        with self.assertRaises(ValueError):
            ACC.parse_header("not-json")

    def test_workspace_uid_safe(self):
        self.assertEqual(ACC.workspace_uid("g12345678"), "ws_g12345678")
        self.assertEqual(ACC.workspace_uid(""), "")
        for bad in ("../x", "短", "a" * 49, "a b c d e"):
            with self.assertRaises(ValueError):
                ACC.workspace_uid(bad)


class RequireManyTests(unittest.TestCase):
    def test_group_order_and_source_labels(self):
        store = ReportStore()
        reps = {"r1": _rep("r1"), "r2": _rep("r2"), "r3": _rep("r3")}
        calls = []

        def fake_require(token, rids):
            calls.append((token, list(rids)))
            return [reps[r] for r in rids]

        store.require = fake_require
        accounts = [
            {"account_id": "a1", "alias": "张三", "token": "t1"},
            {"account_id": "a2", "alias": "李四", "token": "t2"},
        ]
        out = store.require_many(accounts, [("r1", "a1"), ("r3", "a2"), ("r2", "a1")])
        self.assertEqual([r.report_id for r in out], ["r1", "r3", "r2"])
        self.assertEqual(out[0].account_alias, "张三")
        self.assertEqual(out[1].account_alias, "李四")
        self.assertIn(("t1", ["r1", "r2"]), calls)
        self.assertIn(("t2", ["r3"]), calls)
        with self.assertRaises(ValueError):
            store.require_many(accounts, [("r1", "missing")])


class MultiHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        cls.server = uvicorn.Server(uvicorn.Config(web.app, log_level="error"))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.02)
        if not cls.server.started:
            raise RuntimeError("multi test server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_patch = patch.object(storage, "BASE", self.tmp.name)
        self.base_patch.start()
        web._TABLE_CACHE.clear()
        self.accounts = [
            {"alias": "张三", "token": "token-a"},
            {"alias": "李四", "token": "token-b"},
        ]
        self.ids = [user_id(a["token"]) for a in self.accounts]
        self.headers = {
            "X-PerfDog-Token": self.accounts[0]["token"],
            "X-PerfDog-Accounts": quote(json.dumps(self.accounts, ensure_ascii=False), safe=""),
        }

    def tearDown(self):
        self.base_patch.stop()
        web._TABLE_CACHE.clear()
        self.tmp.cleanup()

    def test_stats_two_accounts_and_partial_error(self):
        def fake_cached(token, tool, args=None, **kwargs):
            if tool == "perfdog_list_tasks":
                if token == "token-b":
                    raise RuntimeError("token-b 已失效")
                return {"tasks": [{"task_id": 1, "task_name": "任务A", "creator": "张三"}]}
            if tool == "perfdog_search_cases":
                return {"cases": [], "count": 12 if token == "token-a" else 0}
            raise AssertionError(tool)

        with patch.object(web, "cached_call", side_effect=fake_cached):
            r = requests.post(self.base + "/api/multi/stats", json={"platform": 1},
                              headers=self.headers, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["total_tasks"], 1)
        self.assertEqual(data["total_reports"], 12)
        self.assertEqual(data["accounts"][0]["alias"], "张三")
        self.assertIn("已失效", data["accounts"][1]["error"])
        self.assertNotIn("token-b", r.text)

    def test_tasks_merge_and_task_key(self):
        def fake_cached(token, tool, args=None, **kwargs):
            assert tool == "perfdog_list_tasks"
            return {"tasks": [{"task_id": 1, "task_name": "任务" + token[-1],
                               "creator": token[-1]}]}

        with patch.object(web, "cached_call", side_effect=fake_cached):
            r = requests.get(self.base + "/api/multi/tasks", headers=self.headers, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        tasks = r.json()["tasks"]
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0]["task_key"], self.ids[0] + ":1")
        self.assertEqual(tasks[1]["account_alias"], "李四")

    def test_cases_dedupe_and_sources(self):
        def fake_cached(token, tool, args=None, **kwargs):
            assert tool == "perfdog_search_cases"
            if token == "token-a":
                return {"cases": [{"report_id": "same", "case_name": "共享报告",
                                    "device_model": "dev", "platform": 1,
                                    "project_name": "p", "app_version": "1",
                                    "report_time": 1700000000}], "count": 1}
            return {"cases": [{"report_id": "same", "case_name": "共享报告",
                                "device_model": "dev", "platform": 1,
                                "project_name": "p", "app_version": "1",
                                "report_time": 1700000000},
                               {"report_id": "only-b", "case_name": "B 报告",
                                "device_model": "dev", "platform": 1,
                                "project_name": "p", "app_version": "1",
                                "report_time": 1700000000}], "count": 2}

        with patch.object(web, "cached_call", side_effect=fake_cached):
            r = requests.get(self.base + "/api/multi/cases", params={"platform": 1},
                             headers=self.headers, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        by_id = {c["report_id"]: c for c in data["cases"]}
        self.assertEqual(len(by_id), 2)
        self.assertEqual([s["alias"] for s in by_id["same"]["sources"]], ["张三", "李四"])
        self.assertEqual(data["counts"][self.ids[0]], 1)
        self.assertEqual(data["counts"][self.ids[1]], 2)

    def test_multi_table_account_column_and_single_mode(self):
        r1 = _rep("r1", alias="张三", account_id=self.ids[0], power=True)
        r2 = _rep("r2", alias="李四", account_id=self.ids[1], power=False)

        def fake_require_many(accounts, items):
            mapping = {"r1": r1, "r2": r2}
            out = []
            for rid, aid in items:
                rep = mapping[rid]
                rep.account_id = aid
                rep.account_alias = "张三" if aid == self.ids[0] else "李四"
                out.append(rep)
            return out

        body = {
            "platform": "Android",
            "selection": [
                {"report_id": "r1", "account_id": self.ids[0], "labels": [1], "all": False},
                {"report_id": "r2", "account_id": self.ids[1], "labels": [1], "all": False},
            ],
            "template": {"platform": "Android",
                         "columns": ["info:account", "info:case_name", "info:connection", "fps_avg"],
                         "rules": [], "tiers": [], "styles": {}},
        }
        with patch.object(web.STORE, "require_many", side_effect=fake_require_many), \
                patch.object(storage, "get_settings", return_value={"aliases": {}, "connections": {}}):
            r = requests.post(self.base + "/api/multi/table", json=body,
                              headers=self.headers, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        tbl = r.json()
        self.assertEqual([row["cells"][0]["t"] for row in tbl["rows"]], ["张三", "李四"])
        self.assertEqual(tbl["rows"][0]["cells"][2]["t"], "无线（推断）")
        self.assertEqual(tbl["rows"][1]["cells"][2]["t"], "有线（推断）")

        # 单账号接口仍只认自己的 token，不接受账号头
        body_single = dict(body, template={
            "platform": "Android", "columns": ["info:account", "fps_avg"],
            "rules": [], "tiers": [], "styles": {},
        })
        r1s = _rep("r1", alias="", account_id="")
        with patch.object(web.STORE, "require", return_value=[r1s]), \
                patch.object(storage, "get_settings", return_value={"aliases": {}, "connections": {}}):
            r = requests.post(self.base + "/api/table", json=body_single,
                              headers={"X-PerfDog-Token": "token-a"}, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["rows"][0]["cells"][0]["t"], "")

    def test_workspace_copy_has_no_token(self):
        source = user_id("token-a")
        storage.save_user(source, {
            "settings": {"aliases": {"dev": "别名"}, "connections": {"r": "wired"}},
            "templates_by_platform": {"Android": {"personal": {}, "shared": {}}},
        })
        r = requests.post(self.base + "/api/multi/workspace",
                          json={"workspace_id": "gworkspace1"}, headers=self.headers, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["settings"]["aliases"], {"dev": "别名"})
        path = os.path.join(self.tmp.name, "users", "ws_gworkspace1.json")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("token-a", text)
        self.assertNotIn("token-b", text)

    def test_single_mode_unchanged_and_duplicate_header(self):
        dup = {"X-PerfDog-Token": "token-a",
               "X-PerfDog-Accounts": quote(json.dumps(
                   [{"alias": "A", "token": "token-a"}, {"alias": "B", "token": "token-a"}],
                   ensure_ascii=False), safe="")}
        with patch.object(web, "cached_call", return_value={"tasks": [{"task_id": 1}]}):
            r = requests.get(self.base + "/api/multi/tasks", headers=dup, timeout=20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["tasks"]), 1)
        self.assertEqual(len(r.json()["accounts"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
