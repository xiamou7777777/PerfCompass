# -*- coding: utf-8 -*-
"""任务批量导出的完整性契约：实际 HTTP 与 XLSX，远端报告使用隔离替身。"""
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from collections import Counter
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import requests
import uvicorn
from openpyxl import load_workbook

import app as web
from core import fetch
from perfdog_mcp import McpAuthError, McpToolError


FIRST, MISSING, LAST = ["00000000-0000-4000-8000-%012d" % i for i in (1, 2, 3)]
PRIVATE = "synthetic-upstream-detail-must-not-leave-the-server"
A, B = "fixture-task-account-a", "fixture-task-account-b"


def report(rid, name, platform="Android"):
    rep = fetch.ReportData(rid)
    rep.platform = platform
    rep.meta = {"case_name": name, "device": "测试机"}
    rep.all_stats = {"fps_avg": 59.25}
    return rep


class TaskExportIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.base = "http://127.0.0.1:%d" % sock.getsockname()[1]
        cls.server = uvicorn.Server(uvicorn.Config(web.app, log_level="error"))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                return
            time.sleep(.02)
        raise RuntimeError("本地测试服务未启动")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(web.storage, "BASE", stack.enter_context(tempfile.TemporaryDirectory())))
        self.session = stack.enter_context(requests.Session())
        self.session.trust_env = False
        self.store = fetch.ReportStore()
        stack.enter_context(patch.object(web, "STORE", self.store))
        self.listed = {A: [FIRST, MISSING, FIRST], B: [LAST]}
        self.items = {(A, FIRST): report(FIRST, "甲成功"), (B, LAST): report(LAST, "乙成功")}
        self.reads = Counter()

        def cases(token, **_):
            return [{"report_id": rid} for rid in self.listed[token]]

        def read(client, rid, *_args, **_kwargs):
            self.reads[client.owner, rid] += 1
            if (client.owner, rid) not in self.items:
                raise McpToolError(PRIVATE)
            return self.items[client.owner, rid]

        self.cases = stack.enter_context(patch.object(web.taskbatch, "list_cases", side_effect=cases))
        stack.enter_context(patch.object(fetch, "make_client", side_effect=lambda token, *_: SimpleNamespace(
            owner=token, close=lambda: None)))
        stack.enter_context(patch.object(fetch, "fetch_report", side_effect=read))

    def post(self, multi=False, **body):
        headers = {"X-PerfDog-Token": A}
        if multi:
            accounts = [{"alias": "甲账号", "token": A}, {"alias": "乙账号", "token": B}]
            headers["X-PerfDog-Accounts"] = quote(json.dumps(accounts), safe="")
        url = self.base + ("/api/multi/task-export" if multi else "/api/task-export")
        return self.session.post(url, json={"platform": "Android", **body}, headers=headers, timeout=8)

    def incomplete(self, response, requested, succeeded):
        self.assertEqual(response.status_code, 409)
        self.assertNotIn(PRIVATE, response.text)
        self.assertNotIn(A, response.text)
        self.assertNotIn(B, response.text)
        data = response.json()
        self.assertEqual(data["code"], "task_export_incomplete")
        self.assertIn("confirmation", data)
        self.assertRegex(data["confirmation"], r"^[0-9a-f]{64}$")
        self.assertEqual((data["requested"], data["succeeded"], data["failed"]),
                         (requested, succeeded, requested - succeeded))
        self.assertEqual(len(data["failures"]), data["failed"])
        return data["failures"]

    def workbook(self, response, requested, succeeded):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Report-Count"), str(succeeded))
        self.assertEqual(response.headers.get("X-Report-Requested"), str(requested))
        self.assertEqual(response.headers.get("X-Report-Failed"), str(requested - succeeded))
        book = load_workbook(io.BytesIO(response.content), read_only=True, data_only=False)
        self.addCleanup(book.close)
        return book

    def test_single_requires_consent_and_retries_only_missing_on_same_selection(self):
        failures = self.incomplete(self.post(), 2, 1)
        self.assertEqual(failures[0]["report_id"], MISSING)
        self.assertIn("权限", failures[0]["reason"])
        self.incomplete(self.post(allow_partial="true"), 2, 1)  # 字符串不是用户的布尔确认。
        self.items[A, MISSING] = report(MISSING, "修复后成功")
        wb = self.workbook(self.post(allow_partial=True, confirmation="历史确认"), 2, 2)
        self.assertNotIn("缺失清单", wb.sheetnames)
        self.assertEqual([r[0] for r in list(wb["汇总"].values)[2:]], ["甲成功", "修复后成功"])
        self.assertEqual((self.reads[A, FIRST], self.reads[A, MISSING]), (1, 3))

    def test_partial_workbook_records_counts_report_and_reason(self):
        needs_confirmation = self.post(allow_partial=True)
        self.incomplete(needs_confirmation, 2, 1)
        wb = self.workbook(self.post(allow_partial=True, confirmation=needs_confirmation.json()["confirmation"]), 2, 1)
        rows = list(wb["缺失清单"].values)
        self.assertEqual(rows[1][:3], (2, 1, 1))
        self.assertTrue(any(MISSING in row and "权限" in str(row) for row in rows))
        self.assertNotIn(PRIVATE, str(rows))
        self.assertEqual([r[0] for r in list(wb["汇总"].values)[2:]], ["甲成功"])

    def test_all_failed_does_not_create_an_empty_workbook(self):
        self.items.clear()
        self.incomplete(self.post(allow_partial=True), 2, 0)

    def test_multi_uses_only_selected_accounts_cache_and_keeps_duplicate_policy(self):
        self.listed[B].append(MISSING)
        self.store.put(fetch.user_id(B), report(MISSING, "仅乙可读"))
        original = self.post(multi=True)
        failures = self.incomplete(original, 3, 2)
        self.assertEqual([(f["report_id"], f["account_id"]) for f in failures], [(MISSING, fetch.user_id(A))])
        partial = self.workbook(self.post(multi=True, allow_partial=True, confirmation=original.json()["confirmation"]), 3, 2)
        self.assertEqual([r[0] for r in list(partial["汇总"].values)[2:]], ["甲成功", "乙成功"])
        self.assertNotIn("仅乙可读", str(list(partial["缺失清单"].values)))
        # 同一个报告 ID 只有选中乙自己的任务时才允许命中乙的缓存。
        own = self.workbook(self.post(multi=True, task_key=fetch.user_id(B) + ":7"), 2, 2)
        self.assertEqual([r[0] for r in list(own["汇总"].values)[2:]], ["乙成功", "仅乙可读"])

    def test_wrong_platform_cannot_disappear_from_counts(self):
        self.items[A, MISSING] = report(MISSING, "其它平台", "iOS")
        failures = self.incomplete(self.post(), 2, 1)
        self.assertIn("平台", failures[0]["reason"])

    def test_empty_task_distinct_from_listing_or_auth_failure(self):
        self.listed[A] = []
        self.assertEqual(self.post().status_code, 400)
        self.cases.side_effect = McpAuthError(PRIVATE)
        res = self.post(allow_partial=True)
        self.assertEqual(res.status_code, 401)
        self.assertNotIn(PRIVATE, res.text)

    def test_unreadable_second_account_index_cannot_claim_known_completeness(self):
        def cases(token, **_):
            if token == B:
                raise ValueError(PRIVATE)  # 例如上游返回无法转换的 count，并在异常里带回原始内容。
            return [{"report_id": FIRST}]

        self.cases.side_effect = cases
        res = self.post(multi=True, allow_partial=True)
        self.assertEqual(res.status_code, 502)
        self.assertNotIn(PRIVATE, res.text)
        self.assertNotIn("X-Report-Count", res.headers)

    def test_confirmation_binds_current_scope_and_failure_set_not_just_counts(self):
        initial = self.post()
        self.incomplete(initial, 2, 1)
        old = initial.json()["confirmation"]
        self.listed[A] = [MISSING, FIRST]  # 重新枚举的顺序不影响确认结果。
        self.workbook(self.post(allow_partial=True, confirmation=old), 2, 1)
        self.listed[A].append(LAST)
        changed_scope = self.post(allow_partial=True, confirmation=old)
        self.incomplete(changed_scope, 3, 1)
        self.assertNotEqual(changed_scope.json()["confirmation"], old)
        # 请求 3 / 成功 1 的数量不变，但另一份变为失败，必须向人展示新清单。
        self.items[A, LAST] = report(LAST, "本次修复")
        del self.items[A, FIRST]
        cached = self.store.get(fetch.user_id(A), FIRST)
        assert cached is not None
        cached.fetched_at = 0
        changed_failures = self.post(allow_partial=True, confirmation=changed_scope.json()["confirmation"])
        self.incomplete(changed_failures, 3, 1)
        current = changed_failures.json()["confirmation"]
        self.assertNotEqual(current, changed_scope.json()["confirmation"])
        self.workbook(self.post(allow_partial=True, confirmation=current), 3, 1)

    def test_confirmation_from_another_account_cannot_approve_same_report_set(self):
        first = self.post()
        self.incomplete(first, 2, 1)
        self.listed[B] = list(self.listed[A])
        self.items[B, FIRST] = report(FIRST, "乙的成功项")
        second = self.post(multi=True, task_key=fetch.user_id(B) + ":7", allow_partial=True,
                           confirmation=first.json()["confirmation"])
        self.incomplete(second, 2, 1)
        self.assertNotEqual(first.json()["confirmation"], second.json()["confirmation"])


if __name__ == "__main__":
    unittest.main()
