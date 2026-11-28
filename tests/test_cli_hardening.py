"""CLI failure paths with temporary files and no remote PerfDog requests."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import perfdog_export as cli
from core.fetch import ReportData
from perfdog_mcp import McpError


class CliHardeningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "已有成绩.xlsx"
        self.output.write_bytes(b"previous workbook")
        self.report = ReportData("offline-report")
        self.report.platform = "Android"
        self.report.meta = {"case_name": "离线报告", "device": "测试设备"}

    def run_cli(self, *args, errors=()):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["perfdog_export.py", *args]), \
                patch.object(cli.ReportStore, "load_many", return_value=([self.report], list(errors))) as fetch, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main()
        return code, stdout.getvalue(), stderr.getvalue(), fetch.call_count

    def assert_output_unchanged(self):
        self.assertEqual(self.output.read_bytes(), b"previous workbook")
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_invalid_template_has_user_facing_error_before_fetch(self):
        template = self.root / "错误模板.json"
        for malformed in ('{"columns":', '[]', '{"col_widths": 42}'):
            with self.subTest(template=malformed):
                template.write_text(malformed, encoding="utf-8")
                code, _, stderr, fetched = self.run_cli("123", "--template-file", str(template))
                self.assertEqual(code, 2)
                self.assertEqual(fetched, 0)
                self.assertIn("--template-file", stderr)
                self.assertIn("错误模板.json", stderr)

    def test_missing_source_list_has_user_facing_error(self):
        code, _, stderr, fetched = self.run_cli("--from-file", str(self.root / "缺少列表.txt"))
        self.assertEqual(code, 2)
        self.assertEqual(fetched, 0)
        self.assertIn("--from-file", stderr)
        self.assertIn("缺少列表.txt", stderr)

    def test_workbook_build_failure_preserves_previous_report(self):
        with patch.object(cli, "export_xlsx", side_effect=ValueError("工作簿测试错误")):
            code, stdout, stderr, _ = self.run_cli("123", "-o", str(self.output))
        self.assertEqual(code, 1)
        self.assertNotIn("完成", stdout)
        self.assertIn("生成工作簿失败", stderr)
        self.assertIn("工作簿测试错误", stderr)
        self.assert_output_unchanged()

    def test_failed_replace_keeps_old_file_and_removes_temp_file(self):
        with patch.object(cli.os, "replace", side_effect=PermissionError("file in use")) as replace:
            code, stdout, stderr, _ = self.run_cli("123", "-o", str(self.output))
        self.assertEqual(code, 1)
        self.assertNotIn("完成", stdout)
        self.assertIn("Excel", stderr)
        self.assertIn(self.output.name, stderr)
        replace.assert_called_once()
        self.assert_output_unchanged()

    def test_partial_success_updates_existing_workbook_and_warns(self):
        code, stdout, stderr, _ = self.run_cli(
            "123", "-o", str(self.output), errors=[{"input": "456", "error": "读取失败"}])
        self.assertEqual(code, 0)
        self.assertIn("完成", stdout)
        self.assertIn("1 项未能载入", stderr)
        with self.output.open("rb") as stream:
            workbook = load_workbook(stream, read_only=True)
            self.addCleanup(workbook.close)
            self.assertIn("性能数据", workbook.sheetnames)
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_task_export_reads_real_workbook_and_uses_atomic_replace(self):
        with patch.object(cli.taskbatch, "list_cases", return_value=[{"report_id": self.report.report_id}]), \
                patch.object(cli.os, "replace", wraps=cli.os.replace) as replace:
            code, stdout, stderr, _ = self.run_cli("--task", "1", "-o", str(self.output))
        self.assertEqual(code, 0)
        self.assertIn("完成", stdout)
        self.assertEqual(stderr, "")
        replace.assert_called_once()
        with self.output.open("rb") as stream:
            workbook = load_workbook(stream, read_only=True)
            self.addCleanup(workbook.close)
            self.assertIn("汇总", workbook.sheetnames)
            self.assertIn("性能数据", workbook.sheetnames)
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_task_lookup_failure_has_retry_hint(self):
        with patch.object(cli.taskbatch, "list_cases", side_effect=McpError("连接超时")):
            code, _, stderr, fetched = self.run_cli("--task", "1", "-o", str(self.output))
        self.assertEqual(code, 1)
        self.assertIn("检查网络", stderr)
        self.assertIn("连接超时", stderr)
        self.assertEqual(fetched, 0)
        self.assert_output_unchanged()
