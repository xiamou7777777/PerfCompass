# -*- coding: utf-8 -*-
"""登录探针：账号没有任务（taskUser is empty）不等于 token 失效。"""
import unittest
from unittest.mock import patch

import app as web
from perfdog_mcp import McpAuthError, McpToolError


class LoginProbeTests(unittest.TestCase):
    def setUp(self):
        # 不读写真实个人数据目录；只验证探针本身的判定逻辑。
        self.settings = patch.object(web.storage, "get_settings", return_value={})
        self.save = patch.object(web.storage, "save_settings", return_value={})
        self.settings.start()
        self.save.start()
        self.addCleanup(self.settings.stop)
        self.addCleanup(self.save.stop)

    def test_no_task_user_logs_in_with_empty_tasks(self):
        def fake_cached(token, tool, args=None, **kwargs):
            assert tool == "perfdog_list_tasks"
            raise McpToolError("taskUser is empty")

        with patch.object(web, "cached_call", side_effect=fake_cached):
            out = web.login(x_perfdog_token="token-no-tasks")
            tasks = web.tasks(x_perfdog_token="token-no-tasks")
        self.assertEqual(out["uid"], web.user_id("token-no-tasks"))
        self.assertEqual(tasks, {"tasks": []})

    def test_invalid_token_still_rejected(self):
        with patch.object(web, "cached_call", side_effect=McpAuthError("token 无效")):
            with self.assertRaises(McpAuthError):
                web.login(x_perfdog_token="bad-token")

    def test_other_tool_errors_still_raise(self):
        with patch.object(web, "cached_call", side_effect=McpToolError("server busy")):
            with self.assertRaises(McpToolError):
                web.login(x_perfdog_token="token-x")

    def test_message_match_is_exact(self):
        # 只放行服务器原话，避免把其它含 taskUser 的错误也吞掉
        with patch.object(web, "cached_call",
                          side_effect=McpToolError("taskUser is empty or invalid")):
            with self.assertRaises(McpToolError):
                web.login(x_perfdog_token="token-x")


class AccountNameTests(unittest.TestCase):
    """账号显示名用本人报告(mine=1)的 creator，不用共享任务作者，避免张冠李戴。"""

    def setUp(self):
        self._settings = {}
        self.get = patch.object(web.storage, "get_settings",
                                side_effect=lambda uid: dict(self._settings))
        self.save = patch.object(web.storage, "save_settings", side_effect=self._save)
        self.get.start()
        self.save.start()
        self.addCleanup(self.get.stop)
        self.addCleanup(self.save.stop)

    def _save(self, uid, body):
        self._settings.update(body)
        return dict(self._settings)

    def _fake_call(self, token, tool, args=None, **kwargs):
        if tool == "perfdog_list_projects":
            return {"devices": [{"cases": [
                {"mine": 0, "report_id": "r-shared", "creator": "zhangyichi"},
                {"mine": 1, "report_id": "r-own"},
            ]}]}
        if tool == "perfdog_get_report_data":
            # 只允许取本人报告，绝不取共享报告
            assert args["report_id"] == "r-own", args
            return {"data": "## metadata\n  creator: 158****8516\n  platform: Android\n"}
        raise AssertionError("unexpected tool " + tool)

    def test_own_report_creator_not_shared_task_author(self):
        with patch.object(web, "cached_call", side_effect=self._fake_call):
            name = web.resolve_account_name("tok", "uid12345678")
        self.assertEqual(name, "158****8516")
        self.assertEqual(self._settings["display_name_src"], "own_report")

    def test_manual_name_wins_without_network(self):
        self._settings = {"display_name": "我自己起的名", "display_name_src": "manual"}
        with patch.object(web, "cached_call", side_effect=AssertionError("不应走网络")):
            name = web.resolve_account_name("tok", "uid12345678")
        self.assertEqual(name, "我自己起的名")

    def test_own_report_cache_hit_no_network(self):
        self._settings = {"display_name": "158****8516", "display_name_src": "own_report"}
        with patch.object(web, "cached_call", side_effect=AssertionError("不应走网络")):
            name = web.resolve_account_name("tok", "uid12345678")
        self.assertEqual(name, "158****8516")

    def test_legacy_cache_without_src_is_corrected(self):
        # 旧版按任务创建者写入的名字（无来源标记）会在下次登录时重新解析纠正
        self._settings = {"display_name": "zhangyichi"}
        with patch.object(web, "cached_call", side_effect=self._fake_call):
            name = web.resolve_account_name("tok", "uid12345678")
        self.assertEqual(name, "158****8516")

    def test_fallback_when_no_own_report(self):
        def fake(token, tool, args=None, **kwargs):
            if tool == "perfdog_list_projects":
                return {"devices": [{"cases": [{"mine": 0, "report_id": "r-shared"}]}]}
            raise AssertionError("不应取报告")
        with patch.object(web, "cached_call", side_effect=fake):
            name = web.resolve_account_name("tok", "uid12345678")
        self.assertEqual(name, "账号 uid12345")


if __name__ == "__main__":
    unittest.main()
