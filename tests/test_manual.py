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
    def check_manual(self, use_pdf):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "resource_dir", return_value=tmp):
            root = Path(tmp)
            readme = "# 测试使用说明\n".encode("utf-8")
            pdf = b"%PDF-1.4\nsynthetic guide\n%%EOF"
            (root / "README.md").write_bytes(readme)
            if use_pdf:
                folder = root / "static" / "docs"
                folder.mkdir(parents=True)
                (folder / "manual.pdf").write_bytes(pdf)
            status, headers, body = asyncio.run(get_guide())
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"content-disposition"], b"inline")
        self.assertEqual(headers[b"content-type"], b"application/pdf" if use_pdf else b"text/plain; charset=utf-8")
        self.assertEqual(body, pdf if use_pdf else readme)

    def test_readme_when_pdf_missing(self):
        self.check_manual(False)

    def test_pdf_preferred_when_present(self):
        self.check_manual(True)
