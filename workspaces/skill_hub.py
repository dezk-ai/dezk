"""The host's own access to the pinned Hermes skill hub (ADR 0091).

Search and fetch run in a separate bounded process that carries the pinned
Hermes source: the chat service passes one JSON request on stdin and reads one
JSON reply, under a timeout and an output bound. The process reaches the
network from the host at authoring time, never from a run; a run reads only
what was stored. This adapter is an application guard: it bounds and validates,
it does not make the fetched text trusted.
"""
import grp
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

from .firecracker import ProviderDenied
from .skill_store import checked_bundle

WORKER = Path(__file__).resolve().parent.parent / 'scripts' / 'skill_hub_worker.py'
QUERY_LIMIT = 256
IDENTIFIER_LIMIT = 256
MAX_RESULTS = 10
MAX_REPLY_BYTES = 1024 * 1024
DEFAULT_TIMEOUT = 90.
META_FIELDS = {'name': 64, 'description': 1024, 'source': 32, 'identifier': 256, 'trust_level': 32,
               'publisher': 64, 'install_reason': 256}


class SkillHubUnavailable(ProviderDenied):
    """The hub could not answer: not configured, timed out, or replied badly."""


class SkillHubRefused(ProviderDenied):
    """The hub answered with a refusal the page can show."""


def bundled_web_hub_environment(source):
    """Use the Community install's pinned copy when the deployer supplies no hub."""
    hub = source.parent / 'web-skill-hub/opt'
    hermes = hub / 'hermes-agent'
    packages = hub / 'hermes-runtime/site-packages'
    if not hermes.is_dir() or not packages.is_dir():
        return {}
    return {'SKILL_HUB_PYTHON': str(source / '.venv/bin/python'),
            'SKILL_HUB_SOURCE': str(hermes), 'SKILL_HUB_PACKAGES': str(packages)}


def hub_config(value):
    """The closed hub configuration: the interpreter, the pinned source root, an
    optional package directory, and a private home for the hub's own state."""
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) - {'python', 'source', 'packages', 'home', 'timeout', 'user'}
            or set(value) < {'python', 'source', 'home'}):
        raise ProviderDenied('Invalid skill hub configuration.')
    for key in ('python', 'source', 'home', *(('packages',) if 'packages' in value else ())):
        if type(value[key]) is not str or not value[key] or not os.path.isabs(value[key]):
            raise ProviderDenied('Invalid skill hub configuration.')
    timeout = value.get('timeout', DEFAULT_TIMEOUT)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 600:
        raise ProviderDenied('Invalid skill hub configuration.')
    if 'user' in value and (type(value['user']) is not str or not value['user'] or len(value['user']) > 32
                            or not value['user'].replace('-', '').replace('_', '').isalnum()):
        raise ProviderDenied('Invalid skill hub configuration.')
    return {**value, 'timeout': float(timeout)}


class SkillHub:
    def __init__(self, config, *, worker=None):
        """``worker(request) -> reply dict`` replaces the subprocess in tests."""
        self.config = hub_config(config)
        if self.config is None and worker is None:
            raise ProviderDenied('Skill hub unavailable.')
        self.worker = worker or self._subprocess

    def _identity(self):
        """The uid and gid the worker runs as: the configured user when this
        process is root and may drop to it, else this process's own. A configured
        user that does not exist fails closed rather than running the hub as root."""
        user = self.config.get('user')
        if user is None or os.geteuid() != 0:
            return None
        try:
            record = pwd.getpwnam(user)
        except KeyError as exc:
            raise SkillHubUnavailable('Skill hub user unavailable.') from exc
        return record.pw_uid, record.pw_gid

    def _launch(self, request):
        """The subprocess arguments: the worker, its closed environment, and the
        identity it drops to; the hub's home is made and owned before the launch."""
        config = self.config
        identity = self._identity()
        home = Path(config['home'])
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        if identity is not None:
            os.chown(home, *identity)
            os.chmod(home, 0o700)
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': config['home'], 'HERMES_HOME': config['home'],
               'PYTHONPATH': config['source'] + (os.pathsep + config['packages'] if config.get('packages') else ''),
               'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'C.UTF-8'}
        token = os.environ.get('GITHUB_TOKEN')
        if token:
            env['GITHUB_TOKEN'] = token  # the hub's own rate-limit relief; never a platform credential
        options = {'input': json.dumps(request).encode('utf-8'), 'capture_output': True, 'timeout': config['timeout'],
                   'env': env, 'cwd': config['home'], 'check': False}
        if identity is not None:
            options.update(user=identity[0], group=identity[1], extra_groups=[])
        return [config['python'], str(WORKER)], options

    def _subprocess(self, request):
        try:
            command, options = self._launch(request)
            completed = subprocess.run(command, **options)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SkillHubUnavailable('Skill hub did not answer.') from exc
        if completed.returncode != 0 or len(completed.stdout) > MAX_REPLY_BYTES:
            raise SkillHubUnavailable('Skill hub did not answer.')
        try:
            return json.loads(completed.stdout.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SkillHubUnavailable('Skill hub did not answer.') from exc

    def _call(self, request):
        reply = self.worker(request)
        if not isinstance(reply, dict) or set(reply) not in ({'ok', 'result'}, {'ok', 'error'}):
            raise SkillHubUnavailable('Skill hub did not answer.')
        if reply['ok'] is not True:
            error = reply.get('error')
            if type(error) is not str or not error:
                raise SkillHubUnavailable('Skill hub did not answer.')
            raise SkillHubRefused(error[:300])
        return reply['result']

    def search(self, query):
        """Up to ten bounded metadata records; the identifier is what attach takes."""
        if type(query) is not str or not query.strip() or len(query.encode('utf-8')) > QUERY_LIMIT:
            raise ProviderDenied('Invalid skill search.')
        found = self._call({'operation': 'search', 'query': query.strip()})
        if not isinstance(found, list) or len(found) > MAX_RESULTS:
            raise SkillHubUnavailable('Skill hub did not answer.')
        results = []
        for item in found:
            if not isinstance(item, dict) or set(item) != set(META_FIELDS) | {'installable'}:
                raise SkillHubUnavailable('Skill hub did not answer.')
            if (type(item['installable']) is not bool
                    or item['installable'] == bool(item['install_reason'])):
                raise SkillHubUnavailable('Skill hub did not answer.')
            if any(type(item[key]) is not str or len(item[key].encode('utf-8')) > limit for key, limit in META_FIELDS.items()):
                raise SkillHubUnavailable('Skill hub did not answer.')
            if item['name'] and item['identifier']:
                results.append(dict(item))
        return results

    def fetch(self, identifier):
        """The scanned bundle of one exact hub identifier, in the store's closed shape."""
        if (type(identifier) is not str or not identifier or len(identifier.encode('utf-8')) > IDENTIFIER_LIMIT
                or identifier != identifier.strip() or any(c.isspace() for c in identifier)):
            raise ProviderDenied('Invalid skill identifier.')
        result = self._call({'operation': 'fetch', 'identifier': identifier})
        if not isinstance(result, dict) or set(result) != {'name', 'description', 'identifier', 'source', 'trust_level',
                                                            'scan_verdict', 'files', 'omitted'}:
            raise SkillHubUnavailable('Skill hub did not answer.')
        omitted = result['omitted']
        if not isinstance(omitted, list) or any(type(path) is not str for path in omitted):
            raise SkillHubUnavailable('Skill hub did not answer.')
        bundle = checked_bundle({key: value for key, value in result.items() if key != 'omitted'})
        if bundle['identifier'] != identifier:
            raise SkillHubUnavailable('Skill hub did not answer.')
        return {**bundle, 'omitted': omitted[:64]}


    def scan(self, name, files):
        """The pinned scanner's verdict on pasted text (ADR 0092): the store's
        bounds first, then the same quarantine and scan a hub bundle gets."""
        bundle = checked_bundle({'name': name, 'description': 'x', 'identifier': 'company:' + str(name)[:200],
                                 'source': 'company', 'trust_level': 'community', 'scan_verdict': 'pending',
                                 'files': files})
        result = self._call({'operation': 'scan', 'name': bundle['name'], 'files': bundle['files']})
        if (not isinstance(result, dict) or set(result) != {'scan_verdict', 'trust_level'}
                or any(type(result[key]) is not str or not result[key] or len(result[key]) > 32 for key in result)):
            raise SkillHubUnavailable('Skill hub did not answer.')
        return result

    def scan_plugin(self, files):
        """ADR 0096: the pinned plugin scanner's verdict and findings, and the
        manifest as Hermes's own parser reads it. A dangerous verdict is a
        refusal; the files are checked against the library's bounds first."""
        from tenancy.company_plugins import files_checked
        result = self._call({'operation': 'plugin_scan', 'files': files_checked(files)})
        manifest_fields = {'declared_name', 'version', 'description', 'kind', 'requires_env', 'optional_env',
                           'capabilities', 'python_dependencies'}
        if (not isinstance(result, dict) or set(result) != {'scan_verdict', 'scanner_version', 'findings', 'manifest'}
                or result['scan_verdict'] not in ('safe', 'caution') or type(result['scanner_version']) is not str
                or not isinstance(result['findings'], list) or not isinstance(result['manifest'], dict)
                or set(result['manifest']) != manifest_fields):
            raise SkillHubUnavailable('Skill hub did not answer.')
        return result


def hub_from_config(config):
    """The chat host's hub, or None when the deployment configures none."""
    value = hub_config(config)
    return SkillHub(value) if value is not None else None


if __name__ == '__main__':  # a manual probe: python -m workspaces.skill_hub '<json config>' search pdf
    hub = SkillHub(json.loads(sys.argv[1]))
    print(json.dumps(getattr(hub, sys.argv[2])(sys.argv[3]), indent=1)[:4000])
