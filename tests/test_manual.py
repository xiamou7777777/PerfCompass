"""从固定的临时资源目录验证网页手册，不读取用户已有的 PDF。"""
import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from core.guide import packaged_data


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
    def check_manual(self, *, has_readme=True, has_pdf=False, marker=None, expected='readme'):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "resource_dir", return_value=tmp):
            root = Path(tmp)
            readme = "# 测试使用说明\n".encode("utf-8")
            pdf = b"%PDF-1.4\nsynthetic guide\n%%EOF"
            if has_readme:
                (root / "README.md").write_bytes(readme)
            folder = root / "static" / "docs"
            folder.mkdir(parents=True)
            if has_pdf:
                (folder / "manual.pdf").write_bytes(pdf)
            if marker is not None:
                # 模拟发布记录；摘要未匹配的旧版 PDF 不应意外出现在「使用说明」。
                digest = hashlib.sha256(pdf).hexdigest() if marker == 'match' else marker
                (folder / "manual.pdf.sha256").write_text(digest + '\n', encoding='ascii')
            status, headers, body = asyncio.run(get_guide())
        if expected == 'missing':
            self.assertEqual(status, 404)
            return
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"content-disposition"], b"inline")
        self.assertEqual(headers[b"cache-control"], b"no-cache")
        self.assertEqual(headers[b"content-type"], b"application/pdf" if expected == 'pdf' else b"text/plain; charset=utf-8")
        self.assertEqual(body, pdf if expected == 'pdf' else readme)

    def test_readme_when_pdf_missing(self):
        self.check_manual()

    def test_current_guide_is_not_shadowed_by_a_leftover_manual(self):
        self.check_manual(has_pdf=True)

    def test_reviewed_pdf_precedes_readme(self):
        self.check_manual(has_pdf=True, marker='match', expected='pdf')

    def test_stale_or_malformed_markers_do_not_publish_an_arbitrary_pdf(self):
        for marker in ('0' * 64, 'broken', ''):
            with self.subTest(marker=marker):
                self.check_manual(has_pdf=True, marker=marker)

    def test_missing_pdf_with_marker_uses_readme(self):
        self.check_manual(marker='match')

    def test_without_readme_only_the_reviewed_pdf_is_eligible(self):
        self.check_manual(has_readme=False, has_pdf=True, marker='match', expected='pdf')
        self.check_manual(has_readme=False, has_pdf=True, expected='missing')
        self.check_manual(has_readme=False, expected='missing')


class ManualPackagingTests(unittest.TestCase):
    def test_static_docs_is_never_collected_wholesale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / 'static' / 'docs'
            docs.mkdir(parents=True)
            (root / 'README.md').write_text('文字版', encoding='utf-8')
            (root / 'static' / 'univer').mkdir()
            (root / 'static' / 'index.html').touch()
            pdf = docs / 'manual.pdf'
            pdf.write_bytes(b'%PDF-1.4\nsynthetic\n%%EOF')
            (docs / 'not-for-release.pdf').touch()
            marker = docs / 'manual.pdf.sha256'

            def sources():
                return {(Path(src).relative_to(root).as_posix(), dst) for src, dst in packaged_data(root)}

            base = {('README.md', '.'), ('static/index.html', 'static'), ('static/univer', 'static/univer')}
            self.assertEqual(sources(), base)  # 仅有历史 PDF，不复制也不阻止打包。
            marker.write_text(hashlib.sha256(pdf.read_bytes()).hexdigest(), encoding='ascii')
            self.assertEqual(sources(), base | {('static/docs/manual.pdf', 'static/docs'),
                                               ('static/docs/manual.pdf.sha256', 'static/docs')})
            pdf.write_bytes(b'outdated')
            with self.assertRaisesRegex(ValueError, '摘要不符'):
                sources()
