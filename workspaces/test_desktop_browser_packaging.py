"""Packaging evidence; exclusive automated browser activation remains absent."""
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts.package_desktop_browser import FILES, install, installed_manifest


REPOSITORY = Path(__file__).resolve().parents[1]


def export_marker(root):
    """The project file and the open marker of a dezk export at ``root``: a tree without plugins is open only with
    the marker (``workspaces.edition.files_edition``)."""
    from workspaces.edition import OPEN_MARKER_TEXT
    (root / 'workspaces').mkdir(parents=True, exist_ok=True)
    (root / 'pyproject.toml').write_text('[project]\nname = "dezk"\n')
    (root / 'workspaces/open_edition.json').write_text(OPEN_MARKER_TEXT)


class DesktopBrowserPackagingTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / 'opt').mkdir()
        (self.root / 'opt/browser-relay.py').write_text('stale inherited relay')
        (self.root / 'opt/browser-start.sh').write_text('mount /dev/vdb /run/workspace')
        self.profile = self.root / 'run/workspace/profile/Default/Preferences'
        self.profile.parent.mkdir(parents=True)
        self.profile.write_bytes(b'preserved private profile')
        self.desktop = self.root / 'etc/systemd/system/desktop.service'
        self.desktop.parent.mkdir(parents=True)
        self.desktop.write_text('existing interactive desktop')


    def test_desktop_image_pins_and_validates_workspace_sudo(self):
        source = (REPOSITORY / 'scripts/build_desktop_image_2604.sh').read_text()
        self.assertIn('etc/sudoers.d/ubuntu', source)
        self.assertIn('ubuntu ALL=(ALL:ALL) NOPASSWD:ALL', source)
        self.assertIn('chmod 0440', source)
        self.assertIn('chroot "$root" visudo -cf /etc/sudoers', source)
        self.assertIn("grep -qxF '127.0.1.1 ubuntu-fc-uvm'", source)
        self.assertIn("'sudoers_sha256'", source)
        self.assertIn("'hosts_sha256'", source)
        # docs/editions.md: the packages, files, units, install steps and manifest sections of an edition come from
        # its guest overlays (scripts/package_guest_overlays.py), and the build requires each overlay package.
        self.assertIn('overlay_packages=$(python3 scripts/package_guest_overlays.py --repository "$project" packages)\n',
                      source)
        self.assertIn(' git openssh-client $overlay_packages\n', source)
        for command in ('files "$root"', 'units)"', 'install "$root"'):
            self.assertIn(f'python3 scripts/package_guest_overlays.py --repository "$project" {command}', source)
        self.assertIn("'python3-lxml', 'systemd', 'libc6', *overlays.packages('.'))", source)
        self.assertIn("if not set(overlays.packages('.')) <= set(packages):", source)
        # A package that only a guest overlay installs refuses in a tree whose overlays do not add it, also when another
        # package pulls it in: the Community image never has one.
        self.assertIn("if overlays.refused_packages('.', {full.split(':', 1)[0] for full in installed}):", source)
        from scripts.package_desktop_browser import repository_commercial
        from scripts.package_guest_overlays import refused_packages
        # SR3: only a guest overlay installs dnsmasq-base and iptables.
        network = {'git', 'dnsmasq-base', 'iptables', 'openvpn'}
        self.assertEqual(refused_packages(REPOSITORY, network),
                         [] if repository_commercial(REPOSITORY) else ['dnsmasq-base', 'iptables', 'openvpn'])
        with mock.patch('scripts.package_guest_overlays.packages', return_value=[]):
            self.assertEqual([refused_packages(REPOSITORY, installed) for installed in (network, {'git'})],
                             [['dnsmasq-base', 'iptables', 'openvpn'], []])
        self.assertIn("    **overlays.manifest(root, '.'),\n", source)
        # docs/editions.md amendment of 2026-11-25: the Community image follows the Enterprise snapshot, kernel and Chrome,
        # has the OpenSSH client of an internal issue and no SSH server.
        self.assertIn('snapshot=20261118T000000Z', source)
        self.assertIn('--with-new-pkgs upgrade', source)
        # The build installs Debian's Chromium with dpkg, or the browser of a guest overlay from its
        # pinned inputs; the commercial overlay installs Chrome. The open build names no Chrome package. The fetch
        # script gets each pinned Chromium package at the digest that the build checks.
        self.assertNotIn('chrome_version=', source)
        self.assertIn('browser=$(python3 scripts/package_guest_overlays.py --repository "$project" browser)\n', source)
        self.assertIn('python3 scripts/package_guest_overlays.py --repository "$project" install-browser "$root"', source)
        self.assertIn('"$package_inputs/$uv_archive" | sha256sum --check --quiet --strict\n', source)
        self.assertIn("raise SystemExit('The browser manifest section names a section of the build.')", source)
        from scripts.package_guest_overlays import browser, browser_inputs
        chosen = browser(REPOSITORY)
        if repository_commercial(REPOSITORY):
            self.assertEqual(chosen['section'], 'chrome_stable')
            self.assertEqual(len(browser_inputs(REPOSITORY)), 1)
            # A Community root has Chromium, so the weekly Chrome refresh refuses it before it reads the package.
            with TemporaryDirectory() as empty, self.assertRaisesRegex(ValueError, 'no Chrome to replace'):
                chosen['refresh'](Path(empty), Path(empty) / 'package.deb', '', '', Path(empty))
        else:
            self.assertEqual((chosen, browser_inputs(REPOSITORY)), (None, []))
        self.assertIn('chromium_version=156.0.8078.149', source)
        import re
        pins = re.findall(r'^ "(\S+\.deb) ([0-9a-f]{64})"$', source, re.M)
        self.assertEqual([name.split('_')[0] for name, _ in pins],
                         ['chromium', 'chromium-common', 'libjpeg62-turbo'])
        fetch = (REPOSITORY / 'scripts/fetch_desktop_image_inputs.sh').read_text()
        self.assertNotIn('chromium-sandbox', fetch)
        for name, digest in pins:
            self.assertRegex(fetch, rf'fetch {re.escape(name)} \\?\n?.*/{re.escape(name)}"? \\\n {digest}\n')
        self.assertIn('"${chromium_packages[@]}" >> "$build/apt.log" 2>&1', source)
        self.assertIn('test ! -e "$root/usr/lib/chromium/chrome-sandbox"', source)
        self.assertIn("raise SystemExit('The Community image must not carry the unused setuid chrome-sandbox.')", source)
        self.assertIn("raise SystemExit('The Community image must not install chromium-sandbox.')", source)
        self.assertIn('BASE_REQUIRED_SYMBOLS', source)
        self.assertIn("'sandbox': 'user-namespace'", source)
        from scripts.build_guest_kernel import BASE_REQUIRED_SYMBOLS
        self.assertEqual(
            set(BASE_REQUIRED_SYMBOLS),
            {'CONFIG_USER_NS', 'CONFIG_SECCOMP', 'CONFIG_SECCOMP_FILTER', 'CONFIG_PID_NS', 'CONFIG_NET_NS'},
        )
        self.assertIn('ln -s ../opt/chrome/policies "$root/etc/chromium/policies"', source)
        self.assertIn("raise SystemExit('The Community image must not have Chrome.')", source)
        # The installed copies are checked again, a desktop link opens in the shared browser, and the commercial
        # image cannot have Chromium beside Chrome.
        self.assertIn('done | sha256sum --check --quiet\n', source)
        self.assertIn('dpkg-divert --local --rename --divert /usr/bin/xdg-open.xdg-utils --add /usr/bin/xdg-open', source)
        self.assertIn('ln -s /opt/desktop/open-link.sh "$root/usr/bin/xdg-open"', source)
        self.assertIn("raise SystemExit('An image with the browser of a guest overlay must not have Chromium.')", source)
        from guest.browser import relay as open_relay
        self.assertEqual(open_relay.CHROME, '/usr/lib/chromium/chromium')
        self.assertIn('kernel_sha256=58c32295819cb0e1525762917741c34d345559ab23905e5f26096293fe700ae9', source)
        self.assertIn('for program in /usr/sbin/sshd /usr/lib/systemd/system/ssh.service ', source)
        # A second build of the same inputs gives the same root: no file keeps the build time.
        self.assertIn('SOURCE_DATE_EPOCH="$source_date_epoch"', source)
        self.assertIn('"$root/var/log/apt/"* "$root/var/cache/ldconfig/aux-cache"', source)
        # ADR 0303 (#1538): guest/browser/relay.py and guest/desktop/* ship unpatched in both editions.
        # Commercial trees add optional overlay modules (start-overlay.sh, browser-env.sh, browser_relay_overlay.py)
        # through guest_overlays['browser'] and guest_overlays['desktop'] without modifying open files.
        from scripts.package_desktop_browser import (
            COMPONENT, RELAY, relay_bytes, repository_commercial,
        )
        from workspaces.extensions import Registry
        community = (REPOSITORY / RELAY).read_text()
        compile(community, 'browser-relay.py', 'exec')
        self.assertNotRegex(community, '(?i)vault|redact')
        self.assertIn("'inspect-selected'", community)
        install(self.root, REPOSITORY)
        installed = (self.root / 'opt/browser-relay.py').read_bytes()
        self.assertEqual(installed, community.encode())
        self.assertEqual(relay_bytes(REPOSITORY), community.encode())
        self.assertEqual(relay_bytes(REPOSITORY, commercial=False), community.encode())
        commercial = repository_commercial(REPOSITORY)
        self.assertEqual((self.root / 'opt/browser_relay_overlay.py').exists(), commercial)
        compile(installed, 'browser-relay.py', 'exec')
        from scripts.package_desktop_browser import DESKTOP_COMPONENT, DESKTOP_FILES, DESKTOP_START, desktop_files
        start = (self.root / 'opt/desktop/start.sh').read_bytes()
        self.assertEqual({source: (self.root / target).read_bytes() for source, target in DESKTOP_FILES.items()},
                         desktop_files(REPOSITORY))
        self.assertNotIn(b'/dev/net/tun', (REPOSITORY / DESKTOP_START).read_bytes())
        self.assertNotIn(b'/dev/net/tun', start)
        self.assertIn(b'/opt/desktop/start-overlay.sh', start)
        self.assertEqual((self.root / 'opt/desktop/start-overlay.sh').exists(), commercial)
        self.assertEqual((self.root / 'opt/desktop/browser-env.sh').exists(), commercial)
        if commercial:
            self.assertIn(b'mknod -m 0666 /dev/net/tun c 10 200\n',
                          (self.root / 'opt/desktop/start-overlay.sh').read_bytes())
            browser_env = (self.root / 'opt/desktop/browser-env.sh').read_bytes()
            self.assertIn(b'/opt/chrome/chrome', browser_env)
            self.assertIn(b'google-chrome (/run/workspace/profile)', browser_env)
        for source, target in DESKTOP_FILES.items():
            self.assertNotIn(b'chrome/chrome', (REPOSITORY / source).read_bytes())
            self.assertNotIn(b'chrome (/run/workspace/profile)', (REPOSITORY / source).read_bytes())
            self.assertEqual(os.access(self.root / target, os.X_OK), source != 'guest/desktop/labwc/rc.xml')
        self.assertIn(b'identifier="* (/run/workspace/profile)"',
                      (self.root / 'opt/desktop/labwc/rc.xml').read_bytes())
        # Without a live Wayland socket, open-link.sh opens the tab once and exits 0 without invoking focus.
        open_link = (REPOSITORY / 'guest/desktop/open-link.sh').read_text()
        self.assertIn('WAYLAND_DISPLAY', open_link)
        import socket, subprocess, sys
        with TemporaryDirectory() as sim_dir:
            sim = Path(sim_dir)
            calls = sim / 'calls.log'
            relay_stub = sim / 'relay.py'
            relay_stub.write_text('import sys\nwith open(sys.argv[1], "a") as f: f.write("relay:" + " ".join(sys.argv[2:]) + "\\n")\n')
            focus_stub = sim / 'focus.sh'
            focus_stub.write_text(f'#!/bin/sh\necho "focus:$*" >> "{calls}"\n')
            focus_stub.chmod(0o755)
            script = sim / 'open-link.sh'
            patched = open_link.replace('/usr/bin/python3 /opt/browser-relay.py', f'"{sys.executable}" "{relay_stub}" "{calls}"')
            patched = patched.replace('/opt/desktop/launch-or-focus.sh', str(focus_stub))
            script.write_text(patched)
            script.chmod(0o755)
            clean_env = {k: v for k, v in os.environ.items() if k not in ('WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR')}
            r_headless = subprocess.run([str(script), 'https://example.test/a'], env=clean_env)
            self.assertEqual(r_headless.returncode, 0)
            self.assertEqual(calls.read_text().splitlines(), ['relay:--open-url https://example.test/a'])
            sock_path = sim / 'wayland-0'
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(sock_path))
                r_no_runtime = subprocess.run([str(script), 'https://example.test/c'],
                                              env={**clean_env, 'WAYLAND_DISPLAY': 'wayland-0'})
                r_wayland = subprocess.run([str(script), 'https://example.test/b'],
                                           env={**clean_env, 'XDG_RUNTIME_DIR': str(sim), 'WAYLAND_DISPLAY': 'wayland-0'})
            self.assertEqual((r_no_runtime.returncode, r_wayland.returncode), (0, 0))
            self.assertEqual(calls.read_text().splitlines(), [
                'relay:--open-url https://example.test/a',
                'relay:--open-url https://example.test/c',
                'relay:--open-url https://example.test/b',
                'focus:browser',
            ])
        # In a dezk export, which has no overlay, files install byte for byte; overlay modules refuse when present
        # in an open tree, missing in a commercial tree, or colliding with an open target.
        export = self.root / 'export'
        export_marker(export)
        self.assertFalse(repository_commercial(export))
        for source in (*FILES, *DESKTOP_FILES):
            (export / source).parent.mkdir(parents=True, exist_ok=True)
            (export / source).write_bytes((REPOSITORY / source).read_bytes())
        install(self.root, export)
        self.assertEqual((self.root / 'opt/browser-relay.py').read_text(), community)
        self.assertEqual(installed_manifest(self.root)['opt/browser-relay.py'],
                         hashlib.sha256(community.encode()).hexdigest())
        for source, target in DESKTOP_FILES.items():
            self.assertEqual((self.root / target).read_bytes(), (REPOSITORY / source).read_bytes())
        overlay_mod = 'overlay/browser_relay_overlay.py'
        (export / overlay_mod).parent.mkdir(parents=True)
        (export / overlay_mod).write_text('EXTRA = 1\n')
        overlays = mock.patch('workspaces.extensions.registry', return_value=Registry(
            'guest_overlays', [{'component': COMPONENT, 'labels': (),
                                'files': {overlay_mod: 'opt/browser_relay_overlay.py'}}]))
        overlays.start()
        self.addCleanup(overlays.stop)
        for refusal in ('not commercial', 'missing', 'replaces an open guest file'):
            if refusal != 'not commercial':
                (export / 'pyproject.toml').write_text('[project]\nname = "dezk"\n'
                                                       '[project.entry-points."dezk.settings"]\nenterprise = "a:b"\n')
            if refusal == 'missing':
                (export / overlay_mod).unlink()
            if refusal == 'replaces an open guest file':
                (export / overlay_mod).write_text('EXTRA = 1\n')
                overlays.stop()
                overlays = mock.patch('workspaces.extensions.registry', return_value=Registry(
                    'guest_overlays', [{'component': COMPONENT, 'labels': (),
                                        'files': {overlay_mod: 'opt/browser-relay.py'}}]))
                overlays.start()
            (self.root / 'opt/browser-home.py').unlink(missing_ok=True)
            with self.subTest(refusal=refusal), self.assertRaisesRegex(ValueError, refusal):
                install(self.root, export)
            self.assertFalse((self.root / 'opt/browser-home.py').exists())
        overlays.stop()
        overlays = mock.patch('workspaces.extensions.registry', return_value=Registry(
            'guest_overlays', [
                {'component': COMPONENT, 'labels': (),
                 'files': {overlay_mod: 'opt/browser_relay_overlay.py'}},
                {'component': DESKTOP_COMPONENT, 'labels': (),
                 'files': {overlay_mod: 'opt/browser_relay_overlay.py'}},
            ]))
        overlays.start()
        with self.assertRaisesRegex(ValueError, 'conflict on target path'):
            install(self.root, export)
        overlays.stop()
        overlays = mock.patch('workspaces.extensions.registry', return_value=Registry(
            'guest_overlays', [{'component': COMPONENT, 'labels': (),
                                'files': {overlay_mod: 'opt/browser_relay_overlay.py'}}]))
        overlays.start()
        install(self.root, export)
        self.assertEqual((self.root / 'opt/browser_relay_overlay.py').read_text(), 'EXTRA = 1\n')
        overlays.stop()
        self.check_hermes_guest_files_of_the_edition()

    def check_hermes_guest_files_of_the_edition(self):
        """docs/editions.md amendment of 2026-11-25: guest/hermes holds the Community files. The commercial tree adds the
        patch of its guest overlay, and a dezk export, which has no overlay, installs the files byte for byte."""
        from scripts.package_desktop_browser import overlay_patch, repository_commercial
        from scripts.package_hermes_guest import COMPONENT, HERMES, guest_sources, hermes_files, write
        from workspaces.extensions import Registry
        source = (REPOSITORY / 'scripts/build_desktop_image_2604.sh').read_text()
        self.assertIn('python3 scripts/package_hermes_guest.py --repository "$project" > /dev/null\n', source)
        self.assertIn('python3 scripts/package_hermes_guest.py --repository "$project" --output '
                      '"$root/opt/agent-platform/guest/hermes"\n', source)
        self.assertNotIn('cp guest/hermes/', source)
        community = hermes_files(REPOSITORY, commercial=False)
        self.assertEqual(sorted(community), guest_sources(REPOSITORY))
        for name, data in community.items():
            self.assertNotRegex(data.decode(), '(?i)vault', name)
        edition, commercial = hermes_files(REPOSITORY), repository_commercial(REPOSITORY)
        self.assertEqual(edition == community, not commercial)
        # The overlay patches start.sh too, so the commercial start.sh differs from the open file.
        start = f'{HERMES}/start.sh'
        self.assertEqual(edition[start] == community[start], not commercial)
        protocol = f'{HERMES}/protocol.py'
        # In a dezk export, which has no overlay, the refusals below use a patch of one added line.
        enterprise = (overlay_patch(REPOSITORY, COMPONENT) if commercial else
                      f'--- a/{protocol}\n+++ b/{protocol}\n@@ -1,1 +1,2 @@\n'
                      f' {community[protocol].decode().splitlines(True)[0]}+# added\n')
        export, output = self.root / 'hermes-export', self.root / 'hermes'
        (export / HERMES).mkdir(parents=True)
        output.mkdir()
        export_marker(export)
        for name, data in community.items():
            (export / name).write_bytes(data)
            (export / name).chmod((REPOSITORY / name).stat().st_mode & 0o777)
        write(output, export)
        self.assertEqual({f'{HERMES}/{path.name}': path.read_bytes() for path in output.iterdir()}, community)
        self.assertEqual((output / 'start.sh').stat().st_mode & 0o111 != 0,
                         (REPOSITORY / HERMES / 'start.sh').stat().st_mode & 0o111 != 0)
        # All or none: an export with the patch, a file that changed under a hunk, and a commercial tree without the
        # patch each refuse before the first file is written. The overlay here is one of the test, in each edition.
        patch = 'overlay/hermes.patch'
        self.enterContext(mock.patch('workspaces.extensions.registry', return_value=Registry(
            'guest_overlays', [{'component': COMPONENT, 'labels': (), 'patch': patch}])))
        (export / patch).parent.mkdir(parents=True)
        (export / patch).write_text(enterprise)
        target = enterprise.split('\n', 1)[0][len('--- a/'):]
        lines = community[target].decode().splitlines(True)
        under = int(enterprise.split('\n@@ -', 1)[1].split(',', 1)[0].split(' ', 1)[0]) - 1
        changed = ''.join(lines[:under] + ['#' + lines[under]] + lines[under + 1:])
        for text, refusal in ((community[target].decode(), 'not commercial'), (changed, 'changed under'),
                              (community[target].decode(), 'no patch of the hermes guest overlay')):
            if refusal != 'not commercial':
                (export / 'pyproject.toml').write_text('[project]\nname = "dezk"\n'
                                                       '[project.entry-points."dezk.settings"]\nenterprise = "a:b"\n')
            if refusal == 'no patch of the hermes guest overlay':
                (export / patch).unlink()
            (export / target).write_text(text)
            for path in output.iterdir():
                path.unlink()
            with self.subTest(refusal=refusal), self.assertRaisesRegex(ValueError, refusal):
                write(output, export)
            self.assertEqual(list(output.iterdir()), [])


class BrowserTransportTests(TestCase):
    """The guest browser must not wait on a transport the egress never carries."""

    def test_installed_managed_policy_disables_ech_and_search_content_sharing(self):
        """Inspect the installed policy, not Chrome's enforcement of that policy."""
        import json
        with TemporaryDirectory() as directory:
            root = Path(directory)
            install(root, REPOSITORY)
            self.assertEqual(FILES['guest/browser/chrome-policy.json'],
                             'etc/opt/chrome/policies/managed/agent-platform.json')
            path = root / FILES['guest/browser/chrome-policy.json']
            policy = json.loads(path.read_text())
            self.assertIs(policy['EncryptedClientHelloEnabled'], False)
            self.assertEqual(policy['SearchContentSharingSettings'], 1)
            self.assertIs(type(policy['SearchContentSharingSettings']), int)
            # Downloads and Save as PDF go to the member's Downloads folder
            # without a native save dialog (ADR 0030 amendment of 2026-10-23).
            self.assertEqual(policy['DownloadDirectory'], '/run/workspace/home/Downloads')
            self.assertIs(policy['PromptForDownloadLocation'], False)
            self.assertIs(policy['PrintingEnabled'], True)
            # No warning bar for the relay's AutomationControlled switch.
            self.assertIs(policy['CommandLineFlagSecurityWarningsEnabled'], False)
            from guest.browser import relay
            self.assertEqual(policy['DownloadDirectory'], relay.DOWNLOADS)
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
