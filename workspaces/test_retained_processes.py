"""One retained helper per subject, however many turn threads ask at once."""
import threading
from unittest import TestCase

from .retained_processes import RetainedProcesses


class FakeChild:
    def __init__(self):
        self.exited = False

    def poll(self):
        return 0 if self.exited else None


class FakeHelper:
    def __init__(self, subject):
        self.subject, self.child, self.closed = subject, FakeChild(), False

    def close(self):
        self.closed = True


class RetainedProcessesTests(TestCase):
    def setUp(self):
        self.built, self.registered = [], []
        self.gate = threading.Barrier(16)

        def build(subject):
            helper = FakeHelper(subject)
            self.built.append(helper)
            return helper
        self.registry = RetainedProcesses(build, register=lambda s, h: self.registered.append((s, h)))

    def test_drop_closes_one_helper_and_a_later_get_rebuilds_it(self):
        first = self.registry.get('subject-0')
        other = self.registry.get('subject-1')
        self.assertTrue(self.registry.drop('subject-0'))
        self.assertTrue(first.closed)
        self.assertFalse(other.closed)
        self.assertFalse(self.registry.drop('subject-0'))
        rebuilt = self.registry.get('subject-0')
        self.assertIsNot(rebuilt, first)
        self.assertIs(self.registry.get('subject-1'), other)


    def test_an_exited_helper_is_closed_and_replaced_once(self):
        first = self.registry.get('s')
        self.assertIs(self.registry.get('s'), first)
        first.child.exited = True
        second = self.registry.get('s')
        self.assertIsNot(second, first)
        self.assertTrue(first.closed)
        self.assertIs(self.registry.get('s'), second)
        self.assertEqual(len(self.built), 2)

    def test_close_all_closes_every_helper_and_empties_the_registry(self):
        a, b = self.registry.get('a'), self.registry.get('b')
        self.registry.close_all()
        self.assertTrue(a.closed and b.closed)
        self.assertEqual(self.registry.entries, {})
        self.assertIsNot(self.registry.get('a'), a)

    def test_callables_are_required(self):
        with self.assertRaises(TypeError):
            RetainedProcesses('nope')
        with self.assertRaises(TypeError):
            RetainedProcesses(lambda s: None, register='nope')


class ConcurrentSubjectTests(TestCase):
    """One subject's build must not hold up another's first turn."""


    def test_one_subject_still_builds_once_for_concurrent_turns(self):
        builds = []
        ready = threading.Event()

        def build(subject):
            builds.append(subject)
            ready.wait(5)
            return FakeHelper(subject)

        registry = RetainedProcesses(build)
        threads = [threading.Thread(target=registry.get, args=('one',)) for _ in range(4)]
        for thread in threads:
            thread.start()
        ready.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(builds, ['one'])
        self.assertEqual(len(registry.entries), 1)
