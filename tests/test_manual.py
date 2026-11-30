"""从固定的临时资源目录验证网页手册，不读取用户已有的 PDF。"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


async def get_guide():
    messages = []
    disconnected = asyncio.Event()

    async def receive():
        # GET 无请求体；文件发送期间客户端保持连接，不连续制造请求事件。
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            disconnected.set()

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": "/guide", "root_path": "",
             "raw_path": b"/guide", "query_string": b"", "headers": []}
    await asyncio.wait_for(app.app(scope, receive, send), timeout=5)
    start, *parts = messages
    return start["status"], dict(start["headers"]), b"".join(m["body"] for m in parts)


class ManualTests(unittest.TestCase):
    def check_manual(self, *, has_readme=True, has_pdf=False):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "resource_dir", return_value=tmp):
            root = Path(tmp)
            readme = "# 测试使用说明\n".encode("utf-8")
            pdf = b"%PDF-1.4\nsynthetic guide\n%%EOF"
            if has_readme:
                (root / "README.md").write_bytes(readme)
            if has_pdf:
                folder = root / "static" / "docs"
                folder.mkdir(parents=True)
                (folder / "manual.pdf").write_bytes(pdf)
            status, headers, body = asyncio.run(get_guide())
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"content-disposition"], b"inline")
        self.assertEqual(headers[b"content-type"], b"text/plain; charset=utf-8" if has_readme else b"application/pdf")
        self.assertEqual(body, readme if has_readme else pdf)

    def test_readme_when_pdf_missing(self):
        self.check_manual()

    def test_current_guide_is_not_shadowed_by_a_leftover_manual(self):
        self.check_manual(has_pdf=True)

    def test_pdf_fallback_for_distribution_without_readme(self):
        self.check_manual(has_readme=False, has_pdf=True)
