"""Bot desktop alert call and its closed content-effect contract."""

import json
from unittest import TestCase
from uuid import uuid4

from testing.desktop_alert_fake import FakeDesktopAlertEffect
from .desktop_alert_tools import DesktopAlertToolExecutor, desktop_alert_host_tools, markdown_preview
from .firecracker import ProviderDenied


class DesktopAlertToolTests(TestCase):
    def test_the_tool_sends_only_the_current_grant_and_no_model_fields(self):
        content = FakeDesktopAlertEffect()
        tool = desktop_alert_host_tools(DesktopAlertToolExecutor(content))['desktop.alert']
        grant = {'run': str(uuid4()), 'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())}}
        self.assertEqual(tool['action_class'], 'automation')
        self.assertEqual(tool['execution'], 'guest-called')
        call = {'name': 'desktop.alert', 'arguments': {}}
        self.assertEqual(json.loads(tool['execute'](grant, {}, call)), {'queued': True})
        self.assertEqual(json.loads(tool['execute'](grant, {}, call)),
                         {'queued': False, 'reason': 'already-requested'})
        self.assertEqual(content.calls, [(grant, {}), (grant, {})])
        refused = json.loads(tool['execute'](grant, {},
                            {'name': 'desktop.alert', 'arguments': {'message': 'private text'}}))
        self.assertEqual(refused['reason'], 'invalid-arguments')
        self.assertFalse(refused['queued'])
        self.assertIn('text, markdown, and severity', refused['guidance'])
        self.assertEqual(content.calls, [(grant, {}), (grant, {})])
        sent = FakeDesktopAlertEffect()
        text_tool = desktop_alert_host_tools(DesktopAlertToolExecutor(sent))['desktop.alert']
        self.assertEqual(json.loads(text_tool['execute'](grant, {},
                         {'name': 'desktop.alert', 'arguments': {'text': 'The report is ready.'}})),
                         {'queued': True})
        self.assertEqual(sent.calls, [(grant, {'text': 'The report is ready.'})])
        rich = FakeDesktopAlertEffect()
        rich_tool = desktop_alert_host_tools(DesktopAlertToolExecutor(rich))['desktop.alert']
        self.assertEqual(json.loads(rich_tool['execute'](grant, {}, {'name': 'desktop.alert',
                         'arguments': {'markdown': '# Report\n\n**Ready**', 'severity': 'critical'}})),
                         {'queued': True})
        self.assertEqual(rich.calls, [(grant, {'markdown': '# Report\n\n**Ready**', 'severity': 'critical'})])
        self.assertLessEqual(len(markdown_preview('🔥' * 200).encode('utf-8')), 400)
        long = 'The report is ready. ' + 'Details remain available. ' * 15
        expanded = FakeDesktopAlertEffect()
        expanded_tool = desktop_alert_host_tools(DesktopAlertToolExecutor(expanded))['desktop.alert']
        self.assertEqual(json.loads(expanded_tool['execute'](grant, {}, {'name': 'desktop.alert',
                         'arguments': {'text': long}})), {'queued': True})
        self.assertEqual(expanded.calls, [(grant, {'text': markdown_preview(long), 'markdown': long})])
        for arguments in ({'markdown': ''}, {'markdown': 'x' * 16385}, {'text': 'x' * 16385},
                          {'text': long, 'markdown': '# Different report'}, {'severity': 'urgent'}):
            self.assertEqual(json.loads(rich_tool['execute'](grant, {}, {'name': 'desktop.alert',
                             'arguments': arguments}))['reason'], 'invalid-arguments')
        for invalid in ('',):
            refusal = json.loads(text_tool['execute'](grant, {},
                {'name': 'desktop.alert', 'arguments': {'text': invalid}}))
            self.assertEqual(refusal['reason'], 'invalid-arguments')
        for bad in ({'name': 'desktop.alert', 'arguments': []},
                    {'name': 'desktop.notify', 'arguments': {}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                tool['execute'](grant, {}, bad)
        self.assertEqual(len(content.calls), 2)
