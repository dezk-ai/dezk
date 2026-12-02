import json
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
import zipfile

from django.test import SimpleTestCase

from scripts.hermes_runtime import METADATA_ROOTS, PINS, load_metadata, pin_for, safe_wheel_members


METADATA = METADATA_ROOTS["ubuntu-26.04"]


class HermesRuntimeBuildTests(SimpleTestCase):
    def test_pinned_metadata_is_complete_and_consistent(self):
        # Each committed pin loads under its digests, and the series picks the pin (ADR 0231).
        # Counts come from the pin itself, so a re-pin edits only the metadata and its digests.
        for series, root in METADATA_ROOTS.items():
            with self.subTest(series=series):
                pin = pin_for(root)
                self.assertIs(pin, PINS[series])
                wheels = load_metadata(root)["wheels"]
                self.assertEqual(len({item["file"] for item in wheels}), pin["target"]["wheel_count"])
                self.assertEqual(sum(item["bytes"] for item in wheels), pin["target"]["wheel_bytes"])
                # Hermes's own `google` extra, for its google-workspace skill, and `mcp` extra, for its
                # MCP client through the route proxy, are in the closure.
                self.assertLessEqual({"google-api-python-client", "google-auth", "google-auth-httplib2",
                                      "httplib2", "mcp", "mcp-types", "httpx2", "sse-starlette"},
                                     {item["name"] for item in wheels})
                # No wheel is built for another Python, such as the cp312 of the removed 24.04 pin.
                self.assertTrue(all("cp312" not in item["file"] for item in wheels))
                self.assertEqual(set(pin["metadata_sha256"]), {
                    "offline-inputs.json", "requirements.txt", "wheel-manifest.json", "licenses.json",
                    *pin["patches"],
                })

    def test_tampered_metadata_fails_closed(self):
        with TemporaryDirectory() as temporary:
            target = Path(temporary)
            for path in METADATA.iterdir():
                shutil.copyfile(path, target / path.name)
            payload = json.loads((target / "offline-inputs.json").read_text())
            payload["upstream"]["commit"] = "0" * 40
            (target / "offline-inputs.json").write_text(json.dumps(payload))

            with self.assertRaisesRegex(ValueError, "failed verification"):
                load_metadata(target)

    def test_wheel_extraction_rejects_symlinks_and_parent_paths(self):
        with TemporaryDirectory() as temporary:
            for name, member, error in (
                ("parent.whl", "../escape", "unsafe path"),
                ("link.whl", "package/link", "non-regular entry"),
            ):
                with self.subTest(name=name):
                    archive_path = Path(temporary) / name
                    info = zipfile.ZipInfo(member)
                    if name == "link.whl":
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    with zipfile.ZipFile(archive_path, "w") as archive:
                        archive.writestr(info, b"escape")
                    with zipfile.ZipFile(archive_path) as archive:
                        with self.assertRaisesRegex(ValueError, error):
                            list(safe_wheel_members(archive))
