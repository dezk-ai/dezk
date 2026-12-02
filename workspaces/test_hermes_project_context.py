import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from guest.hermes.project_context import (
    MAX_FILE_BYTES,
    MAX_RESULT_BYTES,
    bounded_project_context,
    install_project_context_tool,
)


class HermesProjectContextTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def read(self, arguments=None):
        return json.loads(bounded_project_context(arguments or {}, root=self.root))


    def test_escape_symlink_missing_and_non_file_fail_closed(self):
        outside = self.root.parent / (self.root.name + "-outside")
        outside.write_text("secret")
        os.symlink(outside, self.root / "escape")
        (self.root / "directory").mkdir()
        try:
            cases = {
                "../outside": "stay inside",
                "escape": "escapes or is unavailable",
                "missing": "escapes or is unavailable",
                "directory": "not a regular file",
            }
            for path, message in cases.items():
                with self.subTest(path=path):
                    result = self.read({"paths": [path]})
                    self.assertFalse(result["success"])
                    self.assertIn(message, result["error"])
        finally:
            outside.unlink()


    def test_registers_the_closed_platform_declaration(self):
        registered = {}

        class Registry:
            def register(self, **kwargs):
                registered.update(kwargs)

        with mock.patch.dict("sys.modules", {
                "tools": SimpleNamespace(),
                "tools.registry": SimpleNamespace(registry=Registry()),
        }):
            install_project_context_tool()

        self.assertEqual(registered["name"], "project_context")
        self.assertEqual(registered["toolset"], "project_context")
        self.assertFalse(registered["schema"]["parameters"]["additionalProperties"])
