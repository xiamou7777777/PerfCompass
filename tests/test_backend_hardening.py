# -*- coding: utf-8 -*-
"""账号标签、表格缓存和配置读写的离线回归测试。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as web
from core import storage
from core.fetch import ReportData, ReportStore, user_id


class StorageProtectionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = patch.object(storage, "BASE", root.name)
        base.start()
        self.addCleanup(base.stop)
        self.uid = user_id("test-user")

    def test_listing_templates_does_not_write(self):
        legacy = {"columns": ["info:case_name"], "rules": []}
        storage.save_user(self.uid, {"templates": {"旧模板": legacy}})
        with patch.object(storage, "_write", wraps=storage._write) as write:
            for _ in range(2):
                self.assertEqual(storage.list_templates(self.uid, "iOS")["personal"][0]["name"], "旧模板")
            write.assert_not_called()
        storage.delete_template(self.uid, "旧模板", False, "iOS")
        self.assertFalse(storage.list_templates(self.uid, "iOS")["personal"])
        self.assertTrue(storage.list_templates(self.uid, "Android")["personal"])

    def test_invalid_personal_json_is_not_overwritten_on_save(self):
        path = Path(storage.BASE, "users", self.uid + ".json")
        path.parent.mkdir()
        for content in (b'{"settings":', b'[]', b'{"settings": []}'):
            with self.subTest(content=content):
                path.write_bytes(content)
                with self.assertRaisesRegex(RuntimeError, "配置"):
                    storage.save_settings(self.uid, {"display_name": "新的设置"})
                self.assertEqual(path.read_bytes(), content)

    def test_invalid_shared_json_is_not_overwritten_on_list_or_save(self):
        path = Path(storage.BASE, "shared.json")
        content = b'{"unfinished":'
        path.write_bytes(content)
        with self.assertRaisesRegex(RuntimeError, "配置"):
            storage.list_templates(self.uid)
        with self.assertRaisesRegex(RuntimeError, "配置"):
            storage.save_template(self.uid, "新模板", {"columns": ["fps_avg"]}, True)
        self.assertEqual(path.read_bytes(), content)

    def test_report_set_keeps_only_known_report_ids_and_account_hashes(self):
        first, second = user_id("first-account"), user_id("second-account")
        saved = web.put_report_set({
            "id": "rs_multi", "name": "两组设备", "platform": "Android",
            "report_ids": ["one", "two", "three"],
            "report_accounts": {"one": first, "two": second, "three": "not-an-account-id", "unused": second},
            "selection": [{"report_id": "one", "account_id": first, "labels": [4], "all": False},
                          {"report_id": "three", "account_id": {"unexpected": "shape"}, "all": True}],
        }, "test-user", None)["set"]
        item = web.get_report_sets("Android", "test-user", None)["sets"][0]
        self.assertEqual(item, saved)
        self.assertEqual(item["report_accounts"], {"one": first, "two": second})
        self.assertEqual(item["selection"][0]["account_id"], first)
        self.assertEqual(item["selection"][0]["labels"], ["4"])
        self.assertNotIn("account_id", item["selection"][1])


class ReportAccountCacheTests(unittest.TestCase):
    def setUp(self):
        self.token = "test-primary"
        self.uid = user_id(self.token)
        self.report = ReportData("report-1")
        self.report.meta = {"case_name": "合成报告"}
        self.report.platform = "Android"
        self.report.all_stats = {"fps_avg": 60.0}
        self.store = ReportStore()
        self.store.put(self.uid, self.report)
        for name, value in (("STORE", self.store), ("_TABLE_CACHE", {})):
            patcher = patch.object(web, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        settings = patch.object(web.storage, "get_settings", return_value={})
        settings.start()
        self.addCleanup(settings.stop)

    def account(self, alias):
        return {"account_id": self.uid, "token": self.token, "alias": alias}

    def test_request_local_report_labels_leave_cached_record_unmodified(self):
        items = [(self.report.report_id, self.uid)]
        first = self.store.require_many([self.account("旧别名")], items)[0]
        second = self.store.require_many([self.account("新别名")], items)[0]
        self.assertEqual((first.account_alias, second.account_alias), ("旧别名", "新别名"))
        self.assertEqual((self.report.account_id, self.report.account_alias), ("", ""))

    def test_multi_report_response_does_not_change_single_account_summary(self):
        account = self.account("工作分别名")
        with patch.object(web, "_ctx", return_value={"accounts": [account], "settings_uid": self.uid}):
            with patch.object(self.store, "load_many", return_value=([self.report], [])):
                multi = web.multi_reports({"inputs": [self.report.report_id]}, self.token, None, None)
                single = web.reports({"inputs": [self.report.report_id]}, self.token)
        self.assertEqual(multi["reports"][0]["account_alias"], account["alias"])
        self.assertEqual(single["reports"][0]["account_alias"], "")
        self.assertEqual(single["reports"][0]["account_id"], "")

    def test_table_cache_is_refreshed_after_account_alias_changes(self):
        body = {"selection": [{"report_id": self.report.report_id, "all": True, "account_id": self.uid}],
                "platform": "Android", "template": {"columns": ["info:account"]}}

        def cell(alias):
            ctx = {"accounts": [self.account(alias)], "settings_uid": self.uid, "multi": True}
            table = web._table_ctx(ctx, body)[0]
            return table["rows"][0]["cells"][0]["v"]

        self.assertEqual(cell("旧别名"), "旧别名")
        self.assertEqual(cell("新别名"), "新别名")


if __name__ == "__main__":
    unittest.main()
