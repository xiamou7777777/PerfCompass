# -*- coding: utf-8 -*-
"""只读快照安全回归：无 token、可选密码、哈希存储、过期时间、开关。"""
import os
import json
import tempfile
import unittest
from unittest.mock import patch

from core import snapshot


def make_table():
    return {"columns": [{"id": "info:case_name", "label": "报告名称", "group": "基础信息", "kind": "info"}],
            "rows": [{"cells": [{"v": "A", "t": "报告A"}], "verdict": "pass"}],
            "summary": {"rows": 1, "pass": 1, "fail": 0}}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p1 = patch.object(snapshot, "SNAP_DIR", self.tmp.name)
        self.p2 = patch.object(snapshot, "INDEX", os.path.join(self.tmp.name, "index.json"))
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p2.stop(); self.p1.stop(); self.tmp.cleanup()

    def test_no_token_in_html_and_password_hashed(self):
        token = "TOKEN-MUST-NOT-LEAK"
        info = snapshot.create(make_table(), {}, "Android", "t", 24, "p@ss")
        with open(os.path.join(self.tmp.name, info["id"] + ".html"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(token, text)
        self.assertNotIn("p@ss", text)
        meta = snapshot.get(info["id"])
        self.assertTrue(meta["password"])
        self.assertIn("salt", meta); self.assertIn("hash", meta)
        self.assertTrue(snapshot.verify(meta, "p@ss"))
        self.assertFalse(snapshot.verify(meta, "wrong"))
        self.assertEqual(meta["expires"] - meta["created"], 24 * 3600)

    def test_expired_is_removed(self):
        info = snapshot.create(make_table(), {}, "Android", "t", 1, "")
        sid = info["id"]
        import json
        with open(snapshot.INDEX, encoding="utf-8") as fh:
            data = json.load(fh)
        data[sid]["expires"] = 1
        with open(snapshot.INDEX, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertIsNone(snapshot.get(sid))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, sid + ".html")))

    def test_permanent_survives_future_and_other_cleanup(self):
        permanent = snapshot.create(make_table(), {}, 'Android', '永久', 0, 'secret')
        finite = snapshot.create(make_table(), {}, 'Android', '临时', 1, '')
        self.assertEqual(permanent['expires'], 0)
        with patch.object(snapshot.time, 'time', return_value=4102444800):
            self.assertIsNotNone(snapshot.get(permanent['id']))
        data = json.load(open(snapshot.INDEX, encoding='utf-8'))
        self.assertIn(permanent['id'], data)
        self.assertNotIn(finite['id'], data)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, finite['id'] + '.html')))
        self.assertIn('永久有效', open(os.path.join(self.tmp.name, permanent['id'] + '.html'), encoding='utf-8').read())

    def test_default_and_legacy_expiry_do_not_become_permanent(self):
        info = snapshot.create(make_table(), {}, 'Android', '默认')
        self.assertEqual(info['expires'] - snapshot.get(info['id'])['created'], 86400)
        self.assertFalse(snapshot.is_permanent({}))
        self.assertFalse(snapshot.is_permanent({'expires': None}))
        self.assertFalse(snapshot.is_permanent({'expires': False}))
        self.assertFalse(snapshot.is_permanent({'expires': '0'}))
        for duration in (False, True, 0.5, None, float('inf'), 'invalid'):
            with self.subTest(duration=duration):
                safe = snapshot.create(make_table(), {}, 'Android', '非永久输入', duration)
                self.assertNotEqual(safe['expires'], 0)
        with open(snapshot.INDEX, encoding='utf-8') as fh: data = json.load(fh)
        data[info['id']].pop('expires')
        with open(snapshot.INDEX, 'w', encoding='utf-8') as fh: json.dump(data, fh)
        self.assertIsNone(snapshot.get(info['id']))

    def test_limit_and_password_length(self):
        info = snapshot.create(make_table(), {}, 'Android', '上限', 99999)
        self.assertEqual(info['expires'] - snapshot.get(info['id'])['created'], 720 * 3600)
        with self.assertRaises(ValueError): snapshot.create(make_table(), {}, 'Android', '长密码', 0, 'x'*65)
        self.assertIsNone(snapshot.get('../index'))
        self.assertIsNone(snapshot.get(info['id'] + '\n'))

    def test_hidden_data_not_saved_in_html(self):
        # API统一投影视图后传入；核心HTML本身必须转义文本和不接受任意协议链接。
        tbl = make_table(); tbl['rows'][0]['cells'][0]['t'] = '<img src=x onerror=alert(1)>'
        tbl['rows'][0]['cells'][0]['link'] = 'javascript:alert(1)'
        info = snapshot.create(tbl, {}, 'Android', '<script>x</script>', 0)
        text = open(os.path.join(self.tmp.name, info['id'] + '.html'), encoding='utf-8').read()
        self.assertNotIn('<script>', text); self.assertNotIn('javascript:', text)
        self.assertIn('&lt;img', text)

    def test_disabled_by_env(self):
        with patch.dict(os.environ, {"PERFDOG_ALLOW_SNAPSHOT": "0"}):
            with self.assertRaises(PermissionError):
                snapshot.create(make_table(), {}, "Android", "t", 1, "")


if __name__ == "__main__":
    unittest.main()
