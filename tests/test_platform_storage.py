# -*- coding: utf-8 -*-
"""平台模板隔离回归测试：不调用网络，也不碰用户真实 data 目录。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import storage


class PlatformStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = patch.object(storage, 'BASE', self.tmp.name)
        self.base.start()
        self.uid = 'a' * 16

    def tearDown(self):
        self.base.stop()
        self.tmp.cleanup()

    def tpl(self, platform, metric='fps_avg'):
        return {'platform': platform, 'columns': ['info:case_name', metric],
                'rules': [], 'tiers': [], 'styles': {'fail': 'red_bold', 'pass': 'none'}}

    def test_same_name_independent(self):
        storage.save_template(self.uid, '常用', self.tpl('Android'), False, platform='Android')
        storage.save_template(self.uid, '常用', self.tpl('iOS', 'gpu_device'), False, platform='iOS')
        android = storage.list_templates(self.uid, 'Android')['personal']
        ios = storage.list_templates(self.uid, 'iOS')['personal']
        self.assertEqual(android[0]['columns'], ['info:case_name', 'fps_avg'])
        self.assertEqual(ios[0]['columns'], ['info:case_name', 'gpu_device'])
        storage.delete_template(self.uid, '常用', False, 'Android')
        self.assertFalse(storage.list_templates(self.uid, 'Android')['personal'])
        self.assertEqual(len(storage.list_templates(self.uid, 'iOS')['personal']), 1)

    def test_wrong_platform_rejected(self):
        with self.assertRaises(ValueError):
            storage.save_template(self.uid, '错误', self.tpl('iOS'), False, platform='Android')

    def test_legacy_preserved_and_canonicalized(self):
        old = {'columns': ['real_avg', 'd:memory_real_avg', 'gpu_merged', 'ncpu_app', 'd:cpu_normalized_app_avg'],
               'rules': [], 'tiers': [], 'styles': {}}
        storage.save_user(self.uid, {'templates': {'旧模板': copy.deepcopy(old)}, 'settings': {}})
        a = storage.list_templates(self.uid, 'Android')['personal'][0]
        i = storage.list_templates(self.uid, 'iOS')['personal'][0]
        self.assertEqual(len(a['columns']), len(set(a['columns'])))
        self.assertNotIn('real_avg', a['columns'])
        self.assertEqual(i['columns'].count('real_avg'), 1)
        self.assertIn('gpu_usage', a['columns'])
        self.assertIn('gpu_device', i['columns'])
        self.assertEqual(storage.load_user(self.uid)['templates']['旧模板'], old)
        storage.delete_template(self.uid, '旧模板', False, 'Android')
        self.assertFalse(storage.list_templates(self.uid, 'Android')['personal'])
        self.assertTrue(storage.list_templates(self.uid, 'iOS')['personal'])

    def test_team_owner_and_platform(self):
        storage.save_template(self.uid, '团队', self.tpl('iOS'), True, '甲', 'iOS')
        self.assertFalse(storage.list_templates('b' * 16, 'iOS')['shared'][0]['mine'])
        self.assertFalse(storage.list_templates(self.uid, 'Android')['shared'])
        with self.assertRaises(PermissionError):
            storage.delete_template('b' * 16, '团队', True, 'iOS')
        with self.assertRaises(PermissionError):
            storage.save_template('b' * 16, '团队', self.tpl('iOS'), True, platform='iOS')

    def test_last_template_partial_merge(self):
        storage.save_settings(self.uid, {'last_templates': {'Android': 'p:常用'}})
        s = storage.save_settings(self.uid, {'last_templates': {'iOS': 's:手机'}, 'active_platform': 'iOS'})
        self.assertEqual(s['last_templates'], {'Android': 'p:常用', 'iOS': 's:手机'})


if __name__ == '__main__':
    unittest.main()
