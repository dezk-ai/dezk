import json
import unittest

from .tool_preload import merge_hints, sidecar_hints


class PreloadHintTests(unittest.TestCase):
    def test_optional_sidecar_rejects_schema_injection_duplicate_keys_and_excess(self):
        for value in ('{"schema":1,"tools":[],"tools":["terminal"]}',
                      '{"schema":true,"tools":[]}',
                      json.dumps({'schema': 1, 'tools': [], 'owner': 'forged'}),
                      json.dumps({'schema': 1, 'tools': ['tool'] * 17}),
                      'x' * 4097):
            with self.subTest(value=value[:60]):
                self.assertEqual(sidecar_hints(value), ([], 1))
        self.assertEqual(sidecar_hints(None), ([], 0))

    def test_priority_and_overflow_report_without_adding_authority(self):
        names, issues = merge_hints([(['schedule.tool'], 0),
                                    (['skill.tool'] + ['skill.t%d' % n for n in range(15)], 1)])
        self.assertEqual(names[:2], ['schedule.tool', 'skill.tool'])
        self.assertEqual(len(names), 16)
        self.assertEqual(issues, 2)
