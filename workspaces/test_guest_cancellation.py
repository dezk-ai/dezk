"""Unit tests for guest cancellation, turn-close hygiene, and MCP wait interruption."""
import asyncio
from contextlib import ExitStack
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, mock
from uuid import uuid4

from guest.hermes import bootstrap, tool_runner, turn_scope
from guest.hermes.protocol import MCP_APPROVAL_WAITING
from guest.hermes.tool_frames import TURN_CLOSE
from workspaces import bot_channel


class _RecordingWriter:
    def __init__(self, *, closing=False):
        self.data = bytearray()
        self._closing = closing

    def write(self, chunk):
        self.data.extend(chunk)

    async def drain(self):
        return None

    def is_closing(self):
        return self._closing

    def frames(self):
        return [json.loads(line) for line in self.data.splitlines()]


class GuestCancellationTests(IsolatedAsyncioTestCase):
    async def test_run_guest_tool_sends_tool_cancel_on_cancelled_error(self):
        writer = _RecordingWriter()
        broker = SimpleNamespace(check=lambda *_a: None, runner_context=False)
        session = bot_channel._TurnV2Session(None, writer, broker, 'ch', turn_seconds=5, attach=None)
        session.guest_ready = True
        call_id = str(uuid4())

        async def cancelled_outcome(*_a, **_kw):
            raise asyncio.CancelledError()

        session._tool_outcome = cancelled_outcome
        with self.assertRaises(asyncio.CancelledError):
            await session.run_guest_tool({'id': call_id, 'name': 'terminal', 'arguments': {'command': 'sleep 10'}}, 1)
        ops = [frame['operation'] for frame in writer.frames()]
        self.assertEqual(ops, ['tool.run', 'tool.cancel'])
        self.assertEqual(writer.frames()[1]['call_id'], call_id)

    async def test_drive_turn_sends_turn_close_in_finally_on_exception(self):
        writer = _RecordingWriter()
        broker = SimpleNamespace(
            check=lambda *_a: None,
            runner_context=False,
            round_limit=4,
            host_delegation=False,
        )
        session = bot_channel._TurnV2Session(None, writer, broker, 'ch', turn_seconds=5, attach=None)
        session.guest_ready = True
        session.catalog = {'tools': [], 'sha256': '0' * 64}
        session.tools = []

        async def boom(self):
            raise RuntimeError('loop exploded')

        with (
            mock.patch.object(session, '_prepare_catalog', new=mock.AsyncMock(return_value=None)),
            mock.patch.object(session, '_import_notes_if_due', new=mock.AsyncMock(return_value=None)),
            mock.patch('workspaces.bot_turn_loop.TurnLoop.run', new=boom),
        ):
            with self.assertRaisesRegex(RuntimeError, 'loop exploded'):
                await session.drive_turn({'cache_label': 'lbl', 'correction_limit': 1})
        self.assertEqual(writer.frames(), [TURN_CLOSE])

    async def test_drive_turn_skips_turn_close_when_writer_closed(self):
        writer = _RecordingWriter(closing=True)
        broker = SimpleNamespace(check=lambda *_a: None, runner_context=False, round_limit=4, host_delegation=False)
        session = bot_channel._TurnV2Session(None, writer, broker, 'ch', turn_seconds=5, attach=None)
        session.guest_ready = True

        async def boom(self):
            raise RuntimeError('loop exploded')

        with (
            mock.patch.object(session, '_prepare_catalog', new=mock.AsyncMock(return_value=None)),
            mock.patch.object(session, '_import_notes_if_due', new=mock.AsyncMock(return_value=None)),
            mock.patch('workspaces.bot_turn_loop.TurnLoop.run', new=boom),
        ):
            with self.assertRaisesRegex(RuntimeError, 'loop exploded'):
                await session.drive_turn({'cache_label': 'lbl', 'correction_limit': 1})
        self.assertEqual(writer.frames(), [])

    def test_wait_for_mcp_approval_interrupts_and_uses_short_sleep(self):
        calls = {'n': 0, 'sleeps': []}
        interrupted = {'flag': False}

        def fake_is_interrupted():
            return interrupted['flag']

        def fake_sleep(seconds):
            calls['sleeps'].append(seconds)
            interrupted['flag'] = True

        def handler(args, **kwargs):
            calls['n'] += 1
            return json.dumps({'result': MCP_APPROVAL_WAITING})

        interrupt_mod = SimpleNamespace(is_interrupted=fake_is_interrupted)
        with (
            mock.patch.dict('sys.modules', {'tools': SimpleNamespace(interrupt=interrupt_mod),
                                            'tools.interrupt': interrupt_mod}),
            mock.patch.object(bootstrap.time, 'sleep', side_effect=fake_sleep),
        ):
            reply = json.loads(bootstrap._wait_for_mcp_approval(handler)({}))
        self.assertIn('error', reply)
        self.assertEqual(calls['n'], 1)
        self.assertEqual(len(calls['sleeps']), 1)
        self.assertLessEqual(calls['sleeps'][0], 0.25)

    def test_hermes_tools_close_isolates_per_process_and_per_task_failures(self):
        killed, shutdowns, cleanups = [], [], []
        fake_registry = SimpleNamespace(
            list_sessions=lambda: [
                {'session_id': 'p1', 'status': 'running', 'owner_task_id': 't1'},
                {'session_id': 'p2', 'status': 'running', 'owner_task_id': 't2'},
            ],
            kill_process=lambda sid: (killed.append(sid), (_ for _ in ()).throw(RuntimeError('kill boom')))
            if sid == 'p1' else killed.append(sid),
        )

        def fake_shutdown(task_id):
            shutdowns.append(task_id)
            if task_id == 't1':
                raise RuntimeError('kernel boom')

        def fake_cleanup(task_id):
            cleanups.append(task_id)
            if task_id == 't1':
                raise RuntimeError('vm boom')

        tools_obj = object.__new__(tool_runner.HermesTools)
        tools_obj.mcp_manager = mock.Mock()
        tools_obj.labels_held = ()
        tools_obj.scope = SimpleNamespace(key='/run/platform-turn/99')
        tools_obj.pinned_plugin_tools = []
        tools_obj.company = mock.Mock()
        tools_obj.entered = ExitStack()
        left = []
        tools_obj.entered.callback(lambda: left.append(True))

        modules = {
            'tools': SimpleNamespace(),
            'tools.code_kernel': SimpleNamespace(shutdown_kernels_for_owner=fake_shutdown),
            'tools.process_registry': SimpleNamespace(process_registry=fake_registry),
            'tools.terminal_tool_lifecycle': SimpleNamespace(cleanup_vm=fake_cleanup),
        }
        with (
            mock.patch.dict('sys.modules', modules),
            mock.patch.object(bootstrap, 'close_proxy_mcp'),
            mock.patch.object(bootstrap, 'drop_turn_tools'),
            mock.patch.object(bootstrap, 'unpin_plugin_tools'),
            mock.patch.object(turn_scope, 'leave', side_effect=lambda s: s.close()),
        ):
            tools_obj.close(['t1', 't2'])

        self.assertEqual(killed, ['p1', 'p2'])
        self.assertEqual(shutdowns, ['t1', 't2'])
        self.assertEqual(cleanups, ['t1', 't2'])
        tools_obj.mcp_manager.close.assert_called_once()
        tools_obj.company.close.assert_called_once()
        self.assertEqual(left, [True])
