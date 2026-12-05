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


if __name__ == "__main__":
    unittest.main()
