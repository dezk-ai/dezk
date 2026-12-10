"""Application tests for the fixed guest OverlayFS bootstrap contract."""

import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from guest.desktop import overlay_init


class RecordingOperations:
    def __init__(self, failure=None):
        self.failure = failure
        self.events = []
        self.failed = []

    def __getattr__(self, name):
        if name not in overlay_init.STAGES:
            raise AttributeError(name)

        def operation():
            self.events.append(name)
            if name == self.failure:
                raise RuntimeError("hostile diagnostic that must not reach the console")

        return operation

    def fail(self, stage):
        self.failed.append(stage)


class GuestOverlayBootstrapTests(TestCase):
    def test_repair_mode_accepts_only_one_exact_kernel_argument(self):
        self.assertIsNone(overlay_init.repair_mode("root=/dev/vda console=ttyS0"))
        self.assertEqual(
            overlay_init.repair_mode(
                "root=/dev/vda agent_platform.repair=system-v1 console=ttyS0"
            ),
            "system-v1",
        )
        for command_line in (
            "agent_platform.repair",
            "agent_platform.repair=",
            "agent_platform.repair=unknown",
            "agent_platform.repair=system-v1 agent_platform.repair=system-v1",
            "agent_platform.repair=system-v1 agent_platform.repair=unknown",
        ):
            with self.subTest(command_line=command_line), self.assertRaises(
                    overlay_init.OverlayBootstrapError):
                overlay_init.repair_mode(command_line)
        with self.assertRaises(overlay_init.OverlayBootstrapError):
            overlay_init.repair_mode(None)

    def test_success_runs_the_exact_order_through_systemd_exec(self):
        operations = RecordingOperations()
        operations.timing = lambda seconds: operations.times.append(list(seconds))
        operations.times = []
        self.assertTrue(overlay_init.run(operations))
        # The console line reports each stage that ran before systemd.
        self.assertEqual(operations.times, [list(overlay_init.STAGES[:-1])])
        self.assertEqual(operations.events, list(overlay_init.STAGES))
        self.assertEqual(operations.failed, [])

    def test_every_stage_failure_prevents_systemd_exec(self):
        for failed_stage in overlay_init.STAGES:
            with self.subTest(stage=failed_stage):
                operations = RecordingOperations(failed_stage)
                self.assertFalse(overlay_init.run(operations))
                failed_index = overlay_init.STAGES.index(failed_stage)
                self.assertEqual(operations.events, list(overlay_init.STAGES[:failed_index + 1]))
                self.assertNotIn("exec_init", operations.events[:-1])
                self.assertEqual(operations.failed, [failed_stage])

    def test_fresh_disk_accepts_only_lost_found_and_writes_fixed_layout(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "lost+found").mkdir()
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid()
            )
            marker = workspace / overlay_init.MARKER
            self.assertEqual(marker.read_bytes(), overlay_init.MARKER_BYTES)
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
            for name in ("system", "system/upper", "system/work", "home", "profile"):
                self.assertTrue((workspace / name).is_dir())
            self.assertEqual(stat.S_IMODE((workspace / "system").stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE((workspace / "system/upper").stat().st_mode), 0o711)
            for name in ("system/work", "home", "profile"):
                self.assertEqual(stat.S_IMODE((workspace / name).stat().st_mode), 0o700)
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid()
            )

    def test_unformatted_disk_with_any_other_entry_is_denied(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "user-data").write_text("preserve me")
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid()
                )
            self.assertEqual((workspace / "user-data").read_text(), "preserve me")
            self.assertFalse((workspace / overlay_init.MARKER).exists())

    def test_marker_rejects_symlink_mode_malformed_fields_and_format(self):
        bad_values = (
            b'{"format":"overlayfs-v1","schema":1,"owner":"host"}\n',
            b'{"format":"overlayfs-v1","format":"overlayfs-v1","schema":1}\n',
            b'{"format":"immutable-root-v1","schema":1}\n',
            b'{"format":"overlayfs-v1","schema":true}\n',
            b'not-json\n',
        )
        for value in bad_values:
            with self.subTest(value=value), TemporaryDirectory() as temporary:
                workspace = Path(temporary)
                marker = workspace / overlay_init.MARKER
                marker.write_bytes(value)
                marker.chmod(0o600)
                with self.assertRaises(overlay_init.OverlayBootstrapError):
                    overlay_init.prepare_workspace(
                        workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                        user_uid=os.geteuid(), user_gid=os.getegid()
                    )
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            target = workspace / "target"
            target.write_bytes(overlay_init.MARKER_BYTES)
            (workspace / overlay_init.MARKER).symlink_to(target.name)
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid()
                )
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            marker = workspace / overlay_init.MARKER
            marker.write_bytes(overlay_init.MARKER_BYTES)
            marker.chmod(0o644)
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid()
                )

    def test_existing_layout_clears_only_overlay_work_bookkeeping(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid()
            )
            (workspace / "system/work/pending/nested").mkdir(parents=True)
            (workspace / "system/work/pending/nested/state").write_text("x")
            (workspace / "system/upper/user-data").write_text("preserve")
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid()
            )
            self.assertEqual(list((workspace / "system/work").iterdir()), [])
            self.assertEqual((workspace / "system/upper/user-data").read_text(), "preserve")
            # A boot of another lower image clears the upper layer and records the image;
            # a later boot of that image keeps the layer, and home stays throughout.
            (workspace / "home/document").write_text("home")
            first, second = "a" * 64, "b" * 64
            for lower, kept in ((first, False), (first, True), (second, False)):
                (workspace / "system/upper/user-data").write_text("installed")
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid(), lower=lower
                )
                self.assertEqual((workspace / "system/upper/user-data").exists(), kept)
                self.assertEqual((workspace / "system/lower").read_text(), lower + "\n")
            # Declared legacy state in system/upper migrates to a persistent workspace directory
            # before upper is cleared; existing persistent state is never overwritten and symlinks are ignored.
            manifest = workspace.parent / "overlay-preserve.json"
            manifest.write_text(
                '[{"source":"var/lib/example-state","target":".ap-example-state",'
                '"primary":"service.state","optional":["meta.json"]}]'
            )
            legacy = workspace / "system/upper/var/lib/example-state"
            legacy.mkdir(parents=True)
            (legacy / "service.state").write_bytes(b"transition-identity")
            (legacy / "meta.json").write_bytes(b'["8.8.8.8"]')
            third = "c" * 64
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid(), lower=third,
                preserve_manifest=manifest,
            )
            self.assertFalse(legacy.exists())
            migrated = workspace / ".ap-example-state/service.state"
            self.assertEqual(migrated.read_bytes(), b"transition-identity")
            self.assertEqual(migrated.stat().st_mode & 0o777, 0o600)
            self.assertEqual((workspace / ".ap-example-state").stat().st_mode & 0o777, 0o700)
            self.assertEqual((workspace / ".ap-example-state/meta.json").read_bytes(), b'["8.8.8.8"]')
            # A later upper copy never overwrites the live persistent state.
            legacy.mkdir(parents=True)
            (legacy / "service.state").write_bytes(b"stale-copy")
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid(), lower="d" * 64,
                preserve_manifest=manifest,
            )
            self.assertEqual(migrated.read_bytes(), b"transition-identity")
            # Symlinked legacy path is ignored cleanly even when the target holds the primary file.
            migrated.unlink()
            decoy = workspace / "home/service.state"
            decoy.write_bytes(b"symlinked-secret")
            (workspace / "system/upper/var/lib").mkdir(parents=True)
            (workspace / "system/upper/var/lib/example-state").symlink_to(workspace / "home")
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid(), lower="e" * 64,
                preserve_manifest=manifest,
            )
            self.assertFalse(migrated.exists())
            decoy.unlink()
            manifest.unlink()
            self.assertEqual((workspace / "home/document").read_text(), "home")
            self.assertEqual(overlay_init.lower_digest("quiet agent_platform.lower=" + first), first)
            self.assertIsNone(overlay_init.lower_digest("quiet agent_platform.mode=desktop"))
            for line in ("agent_platform.lower=" + "A" * 64, "agent_platform.lower=abc",
                         "agent_platform.lower=" + first + " agent_platform.lower=" + second):
                with self.assertRaises(overlay_init.OverlayBootstrapError):
                    overlay_init.lower_digest(line)

    def test_system_repair_clears_upper_and_work_and_preserves_private_data(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            arguments = {
                "owner_uid": os.geteuid(), "owner_gid": os.getegid(),
                "user_uid": os.geteuid(), "user_gid": os.getegid(),
            }
            overlay_init.prepare_workspace(workspace, **arguments)
            marker = workspace / overlay_init.MARKER
            home = workspace / "home"
            profile = workspace / "profile"
            upper = workspace / "system/upper"
            work = workspace / "system/work"
            (home / "document").write_bytes(b"home-data")
            (profile / "browser-state").write_bytes(b"profile-data")
            (upper / "package/nested").mkdir(parents=True)
            (upper / "package/nested/file").write_bytes(b"installed")
            (upper / "whiteout").symlink_to("missing")
            (work / "work/incomplete").mkdir(parents=True)
            (work / "work/incomplete/index").write_bytes(b"bookkeeping")
            preserved = {
                path: (path.lstat().st_ino, path.read_bytes())
                for path in (marker, home / "document", profile / "browser-state")
            }
            directory_inodes = {path: path.lstat().st_ino for path in (home, profile)}
            overlay_init.prepare_workspace(
                workspace, repair="system-v1", **arguments
            )
            self.assertEqual(list(upper.iterdir()), [])
            self.assertEqual(list(work.iterdir()), [])
            for path, expected in preserved.items():
                self.assertEqual((path.lstat().st_ino, path.read_bytes()), expected)
            self.assertEqual(
                {path: path.lstat().st_ino for path in (home, profile)},
                directory_inodes,
            )

    def test_repair_validates_the_complete_layout_before_deleting_upper(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            arguments = {
                "owner_uid": os.geteuid(), "owner_gid": os.getegid(),
                "user_uid": os.geteuid(), "user_gid": os.getegid(),
            }
            overlay_init.prepare_workspace(workspace, **arguments)
            retained = workspace / "system/upper/installed"
            retained.write_bytes(b"keep-on-denial")
            (workspace / "profile").chmod(0o755)
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace, repair="system-v1", **arguments
                )
            self.assertEqual(retained.read_bytes(), b"keep-on-denial")

    def test_repair_never_initializes_an_unformatted_workspace(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "lost+found").mkdir()
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace,
                    owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid(),
                    repair="system-v1",
                )
            self.assertEqual(
                [entry.name for entry in workspace.iterdir()], ["lost+found"]
            )

    def test_invalid_kernel_repair_argument_never_enters_workspace_preparation(self):
        operations = overlay_init.SystemOperations()
        with patch.object(overlay_init.Path, "read_text",
                          return_value="agent_platform.repair=wrong"), patch.object(
                              overlay_init, "prepare_workspace"
                          ) as prepare:
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                operations.prepare_workspace()
        prepare.assert_not_called()

    def test_repair_selection_occurs_before_the_overlay_mount_stage(self):
        self.assertLess(
            overlay_init.STAGES.index("prepare_workspace"),
            overlay_init.STAGES.index("mount_overlay"),
        )
        operations = overlay_init.SystemOperations()
        with patch.object(overlay_init.Path, "read_text",
                          return_value="agent_platform.repair=system-v1 agent_platform.lower=" + "d" * 64), patch.object(
                              overlay_init, "prepare_workspace"
                          ) as prepare:
            operations.prepare_workspace()
        prepare.assert_called_once_with(repair="system-v1", lower="d" * 64)

    def test_existing_marker_never_recreates_a_missing_layout_directory(self):
        for missing in ("system/upper", "system/work", "home", "profile"):
            with self.subTest(missing=missing), TemporaryDirectory() as temporary:
                workspace = Path(temporary)
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid()
                )
                target = workspace / missing
                target.rmdir()
                with self.assertRaises(overlay_init.OverlayBootstrapError):
                    overlay_init.prepare_workspace(
                        workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                        user_uid=os.geteuid(), user_gid=os.getegid()
                    )
                self.assertFalse(target.exists())
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / overlay_init.MARKER).write_bytes(overlay_init.MARKER_BYTES)
            (workspace / overlay_init.MARKER).chmod(0o600)
            (workspace / "system").write_text("not a directory")
            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                    user_uid=os.geteuid(), user_gid=os.getegid()
                )

    def test_upper_and_work_must_share_the_workspace_filesystem(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            overlay_init.prepare_workspace(
                workspace, owner_uid=os.geteuid(), owner_gid=os.getegid(),
                user_uid=os.geteuid(), user_gid=os.getegid()
            )
            real_stat = os.stat

            def mismatched(path):
                details = real_stat(path)
                if Path(path).name == "upper":
                    return SimpleNamespace(st_dev=details.st_dev + 1)
                return details

            with self.assertRaises(overlay_init.OverlayBootstrapError):
                overlay_init.prepare_workspace(
                    workspace,
                    owner_uid=os.geteuid(),
                    owner_gid=os.getegid(),
                    user_uid=os.geteuid(),
                    user_gid=os.getegid(),
                    stat_function=mismatched,
                )

    def test_mount_options_and_failure_diagnostic_are_fixed_and_identity_free(self):
        self.assertEqual(
            overlay_init.OVERLAY_OPTIONS,
            "lowerdir=/mnt/agent-platform/lower,"
            "upperdir=/mnt/agent-platform/workspace/system/upper,"
            "workdir=/mnt/agent-platform/workspace/system/work,"
            "index=off,metacopy=off,redirect_dir=off,xino=off",
        )
        self.assertLessEqual(max(len("OVERLAY_ROOT_FAILED stage=" + stage + "\n")
                                 for stage in overlay_init.STAGES), 96)
        source = Path(overlay_init.__file__).read_text()
        for forbidden in ("tenant", "workspace_id", "generation", "argparse", "os.environ"):
            self.assertNotIn(forbidden, source)

    def test_production_adapter_uses_fixed_lower_overlay_and_strict_unmount_commands(self):
        operations = overlay_init.SystemOperations()
        commands = []
        operations._command = lambda *arguments, **keywords: commands.append(
            (arguments, keywords)
        )
        operations.bind_lower()
        operations.mount_overlay()
        operations.unmount_oldroot()
        self.assertEqual(
            commands,
            [
                (("/usr/bin/mount", "--bind", "/", "/mnt/agent-platform/lower"), {}),
                (("/usr/bin/mount", "-o", "remount,bind,ro", "/mnt/agent-platform/lower"), {}),
                (("/usr/bin/mount", "-t", "overlay", "overlay", "-o",
                  overlay_init.OVERLAY_OPTIONS, "/mnt/agent-platform/newroot"), {}),
                (("/usr/bin/umount", "--lazy", "/.oldroot"), {}),
            ],
        )

    def test_production_adapter_remounts_kernel_devtmpfs_with_nosuid(self):
        operations = overlay_init.SystemOperations()
        commands = []
        operations._command = lambda *arguments, **keywords: commands.append(
            (arguments, keywords)
        )
        operations.mount_dev()
        self.assertEqual(commands, [
            (("/usr/bin/mount", "-t", "devtmpfs", "-o", "remount,nosuid",
              "devtmpfs", "/dev"), {}),
        ])

    def test_workspace_mount_allows_packaged_sudo_but_denies_devices(self):
        operations = overlay_init.SystemOperations()
        commands = []
        operations._command = lambda *arguments, **keywords: commands.append(
            (arguments, keywords)
        )
        with patch.object(overlay_init.os, "stat", return_value=SimpleNamespace(
                st_mode=stat.S_IFBLK)):
            operations.mount_workspace()
        self.assertEqual(commands, [
            (("/usr/bin/mount", "-t", "ext4", "-o", "rw,nodev", "/dev/vdb",
              "/mnt/agent-platform/workspace"), {}),
        ])
