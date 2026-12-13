#!/usr/bin/env python3
"""One bounded Hermes skill hub operation for the host (ADR 0091).

The chat host runs this script in a separate interpreter that carries the
pinned Hermes source and its hub dependencies; the Django and chat services
never import Hermes themselves. Stdin carries one JSON request, stdout one JSON
reply, and the process's HERMES_HOME is a private host directory that holds
only the hub's quarantine and lock state. A fetched bundle is quarantined and
scanned by the pinned scanner before any of it is returned, and only text files
within the platform's bounds come back: the scanner is an application guard,
and the returned content stays untrusted.
"""
import json
from pathlib import Path
import shutil
import sys

MAX_FILES = 64
MAX_FILE_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 256 * 1024
NAME_LIMIT, DESCRIPTION_LIMIT, IDENTIFIER_LIMIT = 64, 1024, 256


def _text(value, limit):
    return str(value if value is not None else '')[:limit]


def _meta(item):
    project = str(Path(__file__).resolve().parents[1])
    if project not in sys.path:
        sys.path.insert(0, project)
    from guest.hermes.skill_identifiers import search_metadata
    return search_metadata(item, description_limit=DESCRIPTION_LIMIT)


def search(query):
    from tools.skills_hub_github import GitHubAuth
    from tools.skills_hub_search import create_source_router, unified_search
    found = list(unified_search(query, create_source_router(GitHubAuth()), source_filter='all', limit=10))
    return [_meta(item) for item in found[:10]]


def _description(files):
    """The YAML frontmatter description as one line, else the first body line."""
    import yaml

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise yaml.YAMLError('aliases are not allowed')
            return super().compose_node(parent, index)
    text = files.get('SKILL.md', '').replace('\r\n', '\n')
    lines, body = text.split('\n'), text
    if lines[0].strip() == '---':
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == '---'), None)
        if end is not None:
            head, body = '\n'.join(lines[1:end]), '\n'.join(lines[end + 1:])
            try:
                values = yaml.load(head, Loader=Loader) if len(head.encode()) <= 8192 else None  # noqa: S506  # SafeLoader subclass disallowing aliases
            except yaml.YAMLError:
                # Not valid YAML: read it line by line, as before.
                values = {}
                for line in head.splitlines():
                    key, separator, value = line.partition(':')
                    if separator and value.strip():
                        values.setdefault(key.strip(), value.strip().strip('"\''))
            value = values.get('description') if isinstance(values, dict) else None
            if isinstance(value, str) and value.strip():
                return ' '.join(value.split())
    return next((line.strip() for line in body.splitlines() if line.strip() and not line.lstrip().startswith('#')), '')


def fetch(identifier):
    from hermes_cli.skills_hub import _sources
    from tools.skills_guard import scan_skill, should_allow_install
    from tools.skills_hub_install import quarantine_bundle
    sources = {source.source_id(): source for source in _sources()}
    prefix = identifier.split('/', 1)[0]
    named = {'official': 'official', 'skills-sh': 'skills-sh', 'skills.sh': 'skills-sh',
             'github': 'github', 'clawhub': 'clawhub', 'lobehub': 'lobehub',
             'browse-sh': 'browse-sh'}
    if prefix in named:
        source = sources.get(named[prefix])
        # The index records an exact resolved GitHub path for catalog entries.
        # Prefer that one path over skills.sh's trial of several candidates.
        if prefix in ('skills-sh', 'skills.sh', 'github'):
            index = sources.get('hermes-index')
            metadata = index.inspect(identifier) if index else None
            if metadata is not None and metadata.identifier == identifier:
                source = index
    elif identifier.startswith(('http://', 'https://')):
        source = sources.get('url')
    elif identifier.startswith('well-known:'):
        source = sources.get('well-known')
    else:
        index = sources.get('hermes-index')
        metadata = index.inspect(identifier) if index else None
        if metadata is not None and metadata.identifier == identifier:
            source = index
        elif identifier.startswith('@') or '/' not in identifier:
            # ClawHub search returns bare slugs or @owner/slug, without a
            # source prefix. Neither is a GitHub repository identifier.
            source = sources.get('clawhub')
        else:
            source = sources.get('github')
    fetch_id = identifier[len('github/'):] if prefix == 'github' and source is sources.get('github') else identifier
    bundle = source.fetch(fetch_id) if source is not None else None
    if (bundle is None and prefix not in named and not identifier.startswith(('http://', 'https://', 'well-known:'))
            and (identifier.startswith('@') or '/' not in identifier)
            and source is not sources.get('clawhub') and sources.get('clawhub') is not None):
        # A bare slug the index knows but cannot fetch may still be a ClawHub
        # skill: a stored bare identifier keeps attaching (2026-10-02).
        bundle = sources['clawhub'].fetch(identifier)
    if bundle is None:
        return {'ok': False, 'error': 'The hub has no skill with that identifier.'}
    # Load only the lightweight local adapter from this trusted repository.
    project = str(Path(__file__).resolve().parents[1])
    if project not in sys.path:
        sys.path.insert(0, project)
    from guest.hermes.skill_bundle import bundle_available
    if not bundle_available(bundle):
        return {'ok': False, 'error': 'The skill download is incomplete. Try again later.'}
    quarantine = quarantine_bundle(bundle)
    try:
        result = scan_skill(quarantine, source='official' if bundle.source == 'official' else identifier)
        allowed, reason = should_allow_install(result, force=False)
    finally:
        if quarantine.exists():
            shutil.rmtree(quarantine, ignore_errors=True)
    if allowed is not True:
        return {'ok': False, 'error': 'The skill scanner refused this skill: ' + _text(reason, 200)}
    files, omitted, total = {}, [], 0
    for path, content in bundle.files.items():
        if isinstance(content, bytes):
            try:
                content = content.decode('utf-8')
            except UnicodeDecodeError:
                omitted.append(path); continue
        encoded = content.encode('utf-8')
        if len(encoded) > MAX_FILE_BYTES or len(files) >= MAX_FILES or total + len(encoded) > MAX_BUNDLE_BYTES:
            omitted.append(path); continue
        files[path] = content
        total += len(encoded)
    if 'SKILL.md' not in files:
        return {'ok': False, 'error': 'The skill has no readable SKILL.md within the size bounds.'}
    if not bundle_available(bundle, files=files):
        return {'ok': False, 'error': 'Required skill files do not fit the readable bundle bounds.'}
    return {'ok': True, 'result': {
        'name': _text(bundle.name, NAME_LIMIT), 'description': _text(_description(files), DESCRIPTION_LIMIT) or 'No description.',
        'identifier': _text(identifier, IDENTIFIER_LIMIT), 'source': _text(bundle.source, 32),
        'trust_level': _text(result.trust_level, 32), 'scan_verdict': _text(result.verdict, 32),
        'files': files, 'omitted': omitted[:MAX_FILES]}}


def scan(name, files):
    """Quarantine and scan text an administrator pasted, as a hub bundle would be."""
    # ADR 0247: only the guard, so this process needs no hub dependencies. The caller's
    # store bounds have already checked the name and each path.
    import tempfile
    from tools.skills_guard import scan_skill, should_allow_install
    if type(name) is not str or not isinstance(files, dict) or 'SKILL.md' not in files:
        return {'ok': False, 'error': 'A skill needs a name and a SKILL.md.'}
    with tempfile.TemporaryDirectory(prefix='skill-scan-') as private:
        quarantine = Path(private) / name
        for relative, content in files.items():
            target = quarantine / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding='utf-8')
        result = scan_skill(quarantine, source='company:' + name)
        allowed, reason = should_allow_install(result, force=False)
    if allowed is not True:
        return {'ok': False, 'error': 'The skill scanner refused this skill: ' + _text(reason, 200)}
    return {'ok': True, 'result': {'scan_verdict': _text(result.verdict, 32), 'trust_level': _text(result.trust_level, 32)}}


def plugin_scan(files):
    """ADR 0096: the pinned plugin scanner's verdict and Hermes's own reading of
    plugin.yaml for uploaded files. Nothing is imported from the plugin."""
    import tempfile
    from pathlib import Path
    from hermes_cli.plugins_manifest import parse_manifest_file
    from tools.plugin_guard import PLUGIN_SCANNER_VERSION, scan_plugin, should_allow_plugin_install
    from utils import fast_safe_load
    if not isinstance(files, dict) or 'plugin.yaml' not in files or '__init__.py' not in files:
        return {'ok': False, 'error': 'A plugin needs plugin.yaml and __init__.py at its root.'}
    with tempfile.TemporaryDirectory(prefix='company-plugin-') as scratch:
        root = Path(scratch) / 'plugin'
        for relative, text in files.items():
            target = (root / relative).resolve()
            if type(text) is not str or not str(target).startswith(str(root.resolve()) + '/'):
                return {'ok': False, 'error': 'A plugin file path must stay inside the plugin.'}
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        result = scan_plugin(root, source='company-upload')
        allowed, reason = should_allow_plugin_install(result, force=False)
        raw = fast_safe_load(files['plugin.yaml']) or {}
        manifest = parse_manifest_file(root / 'plugin.yaml', root, 'company', '')
    if allowed is False:
        return {'ok': False, 'error': 'The plugin scanner refused this plugin: ' + _text(reason, 200)}
    if manifest is None or not isinstance(raw, dict):
        return {'ok': False, 'error': 'plugin.yaml could not be read.'}
    strings = lambda values: [_text(str(value), 200) for value in (values or [])][:32]
    return {'ok': True, 'result': {
        'scan_verdict': _text(result.verdict, 16), 'scanner_version': _text(PLUGIN_SCANNER_VERSION, 32),
        'findings': [{'id': _text(item.pattern_id, 128), 'severity': _text(item.severity, 16),
                      'file': _text(item.file, 256), 'description': _text(item.description, 512)}
                     for item in result.findings[:50]],
        'manifest': {'declared_name': raw.get('name') if isinstance(raw.get('name'), str) else None,
                     'version': _text(str(manifest.version or ''), 32),
                     'description': _text(str(manifest.description or ''), 1024),
                     'kind': _text(str(manifest.kind), 32),
                     'requires_env': strings(manifest.requires_env), 'optional_env': strings(raw.get('optional_env')),
                     'capabilities': strings(manifest.capabilities),
                     'python_dependencies': strings(manifest.python_dependencies)}}}


def main():
    try:
        request = json.loads(sys.stdin.read(4 * 1024 * 1024))
        if request.get('operation') == 'search':
            reply = {'ok': True, 'result': search(request['query'])}
        elif request.get('operation') == 'fetch':
            reply = fetch(request['identifier'])
        elif request.get('operation') == 'scan':
            reply = scan(request['name'], request['files'])
        elif request.get('operation') == 'plugin_scan':
            reply = plugin_scan(request['files'])
        else:
            reply = {'ok': False, 'error': 'Unknown hub operation.'}
    except Exception as exc:  # noqa: BLE001 - one line for the host, never a traceback with paths
        reply = {'ok': False, 'error': 'Hub operation failed: ' + type(exc).__name__}
    sys.stdout.write(json.dumps(reply, ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    main()
