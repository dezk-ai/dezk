"""ADR 0096: the tenant's plugin library and what the runtime reads of it.

A security administrator uploads a Hermes plugin as a zip archive, declares
every tool it registers (name, schema and action class) and the hooks it uses,
and names who receives it (everyone, or the members of named policy teams).
The host scans the files with the pinned Hermes plugin scanner and reads the
manifest with Hermes's own parser before anything is saved; a dangerous
verdict is refused and a caution verdict needs the author's acknowledgement.
Every change is a new immutable revision. The registry answers the runtime
with the newest enabled revision per name for a subject's teams, and one
plugin's files by name and revision.

Plugin code runs with a bot's guest privileges and is not isolated from other
bots in the same workspace. The archive checks, the scan, the manifest rules
and the declared surface are application guards, not a boundary.
"""
import io
import json
import re
import stat
import zipfile
from .catalog_access import require_catalog_administrator
from pathlib import Path, PurePosixPath

from django.core.exceptions import ValidationError
from django.db import transaction

from workspaces.firecracker import ProviderDenied
from workspaces.skill_store import bundle_digest
from .connector_endpoints import ENDPOINT_ROLES, active_team_ids
from .teams import team_names
from .models import CompanyPlugin, Membership, Organization

EVERYONE = CompanyPlugin.EVERYONE
PER_TENANT = 16
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}\Z')
# Plugin tools carry no dot, so they can never equal a host tool (`browser.read`,
# `connector.gitlab`); the pinned guest table and the bridge are refused by name.
TOOL_NAME = re.compile(r'[a-z][a-z0-9_]{0,47}\Z')
MAX_FILES = 64
# The wire protocol bounds each JSON string at 64 KiB.
MAX_FILE_BYTES = 64 * 1024
# One plugin travels to the guest in one protocol frame (576 KiB) with its JSON escaping.
MAX_TOTAL_BYTES = 256 * 1024
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024
MAX_TOOLS = 8
MAX_SCHEMA_BYTES = 8 * 1024
MAX_FINDINGS = 50
ACTION_CLASSES = ('guest-local', 'shell')
# ADR 0096: the only extension points besides tools; the guest refuses the rest.
HOOKS = ('post_tool_call', 'pre_tool_call', 'transform_terminal_output', 'transform_tool_result')
VERDICTS = ('safe', 'caution')
RUNTIME_INVENTORY = Path(__file__).resolve().parent.parent / 'guest/hermes/runtime-0.22.5/offline-inputs.json'


def _administrator(member):
    require_catalog_administrator(member, 'The plugin library requires a Company administrator.')


def plugin_digest(files):
    return bundle_digest(files)


def files_checked(files):
    """A bounded map of relative POSIX paths to text, with the two files Hermes loads."""
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise ValidationError(f'A plugin is 1 to {MAX_FILES} text files.')
    total = 0
    for path, text in files.items():
        if (type(path) is not str or not path or len(path) > 256 or '\\' in path or '\x00' in path
                or path.startswith('/') or any(part in ('', '.', '..') for part in path.split('/'))):
            raise ValidationError('A plugin file path must be relative and stay inside the plugin.')
        if type(text) is not str:
            raise ValidationError(f'{path} is not text.')
        size = len(text.encode('utf-8'))
        if size > MAX_FILE_BYTES:
            raise ValidationError(f'{path} is larger than {MAX_FILE_BYTES // 1024} KiB.')
        total += size
    if total > MAX_TOTAL_BYTES:
        raise ValidationError(f'A plugin is at most {MAX_TOTAL_BYTES // 1024} KiB of files.')
    if 'plugin.yaml' not in files or '__init__.py' not in files:
        raise ValidationError('A plugin needs plugin.yaml and __init__.py at its root.')
    return dict(files)


def unpack_archive(data):
    """The files of an uploaded zip: no links, special files, absolute or escaping
    paths, or anything over the bounds; one wrapping top-level folder is removed."""
    if type(data) is not bytes or not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValidationError(f'Upload a zip archive of at most {MAX_ARCHIVE_BYTES // (1024 * 1024)} MiB.')
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        entries = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ValidationError('The upload is not a zip archive.') from None
    if len(entries) > 4 * MAX_FILES:
        raise ValidationError(f'A plugin is 1 to {MAX_FILES} text files.')
    members, total = [], 0
    for entry in entries:
        mode = entry.external_attr >> 16
        path = entry.filename
        if entry.is_dir():
            continue
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise ValidationError(f'{path} is a link or special file.')
        pure = PurePosixPath(path)
        if pure.is_absolute() or '\\' in path or any(part in ('..', '') for part in path.split('/')):
            raise ValidationError('A plugin file path must be relative and stay inside the plugin.')
        if pure.parts and pure.parts[0] in ('__MACOSX',) or pure.name == '.DS_Store':
            continue
        if '__pycache__' in pure.parts or pure.suffix in ('.pyc', '.pyo'):
            continue
        if entry.file_size > MAX_FILE_BYTES:
            raise ValidationError(f'{path} is larger than {MAX_FILE_BYTES // 1024} KiB.')
        total += entry.file_size
        if total > MAX_TOTAL_BYTES:
            raise ValidationError(f'A plugin is at most {MAX_TOTAL_BYTES // 1024} KiB of files.')
        members.append((pure, entry))
    if not members:
        raise ValidationError('The archive holds no files.')
    roots = {pure.parts[0] for pure, _ in members}
    strip = len(roots) == 1 and all(len(pure.parts) > 1 for pure, _ in members)
    files = {}
    for pure, entry in members:
        relative = '/'.join(pure.parts[1:] if strip else pure.parts)
        with archive.open(entry) as source:
            raw = source.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ValidationError(f'{relative} is larger than {MAX_FILE_BYTES // 1024} KiB.')
        try:
            files[relative] = raw.decode('utf-8')
        except UnicodeDecodeError:
            raise ValidationError(f'{relative} is not UTF-8 text; a plugin holds text files only.') from None
    return files_checked(files)


def _reserved_tool_names():
    from workspaces.model_broker import PINNED_GUEST_TOOLS, TOOL_SEARCH_BRIDGE_NAMES
    return set(PINNED_GUEST_TOOLS) | set(TOOL_SEARCH_BRIDGE_NAMES)


def tools_checked(tools):
    """The author's declaration of every tool the plugin registers."""
    from workspaces.model_protocol import _schema
    if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
        raise ValidationError(f'Declare at most {MAX_TOOLS} tools.')
    reserved, names, checked = _reserved_tool_names(), set(), []
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) != {'name', 'description', 'parameters', 'action_class'}:
            raise ValidationError('Each tool needs a name, a description, parameters and an action class.')
        name = tool['name']
        if type(name) is not str or not TOOL_NAME.fullmatch(name):
            raise ValidationError('A plugin tool name is lowercase letters, digits and underscores, starting with a letter.')
        if name in reserved:
            raise ValidationError(f'{name} is a platform tool name.')
        if name in names:
            raise ValidationError(f'{name} is declared twice.')
        names.add(name)
        if type(tool['description']) is not str or not tool['description'].strip() or len(tool['description']) > 1024:
            raise ValidationError(f'{name} needs a description of at most 1024 characters.')
        if tool['action_class'] not in ACTION_CLASSES:
            raise ValidationError(f'{name} needs an action class: shell (runs commands, reviewed) or guest-local (runs only on the agent\'s computer).')
        parameters = tool['parameters']
        try:
            _schema(parameters)
        except ProviderDenied:
            raise ValidationError(f'{name} has an invalid parameter schema; every object needs '
                                  '"additionalProperties": false and only the supported keywords.') from None
        if parameters.get('type') != 'object':
            raise ValidationError(f'{name} parameters must be a JSON object schema.')
        if len(json.dumps(parameters, sort_keys=True, separators=(',', ':')).encode('utf-8')) > MAX_SCHEMA_BYTES:
            raise ValidationError(f'{name} parameters exceed {MAX_SCHEMA_BYTES // 1024} KiB.')
        checked.append({'name': name, 'description': tool['description'].strip(),
                        'parameters': parameters, 'action_class': tool['action_class']})
    return checked


def hooks_checked(hooks):
    if not isinstance(hooks, list) or any(hook not in HOOKS for hook in hooks) or len(set(hooks)) != len(hooks):
        raise ValidationError('Hooks are chosen from ' + ', '.join(HOOKS) + '.')
    return sorted(hooks)


def audience_checked(organization_id, audience, carried=()):
    """`everyone`, or the ids of this tenant's active policy teams, sorted;
    a removed group is kept only when `carried` (the previous revision's
    audience) already named it."""
    if audience == EVERYONE:
        return EVERYONE
    from .teams import audience_team_ids
    return audience_team_ids(organization_id, audience, carried=carried)


def _findings_checked(findings):
    if not isinstance(findings, list) or len(findings) > MAX_FINDINGS:
        raise ValidationError('Invalid scan findings.')
    for item in findings:
        if (not isinstance(item, dict) or set(item) != {'id', 'severity', 'file', 'description'}
                or any(type(item[key]) is not str or len(item[key]) > 512 for key in item)):
            raise ValidationError('Invalid scan findings.')
    return findings


def _safe_only_refusal(organization_id, verdict):
    """ADR 0157 item 4: when the company permits only safe plugins, only a plugin the scanner
    found safe is saved; a caution verdict has no acknowledgement override."""
    from .company_controls import settings_for
    if verdict != 'safe' and settings_for(organization_id)['safe_plugins_only']:
        raise ValidationError('Company security settings permit only a plugin the scanner found safe.')


def validate_company_plugin(record):
    """The library rules, checked on every save."""
    if not NAME.fullmatch(record.name or ''):
        raise ValidationError('A plugin name is lowercase letters, digits, hyphens and underscores.')
    record.files = files_checked(record.files)
    if record.digest != plugin_digest(record.files):
        raise ValidationError('The plugin digest does not match its files.')
    if record.scan_verdict not in VERDICTS:
        raise ValidationError('Only a plugin the scanner found safe or cautionary can be saved.')
    if record.scan_verdict == 'caution' and record.acknowledged is not True:
        raise ValidationError('The scanner found issues; acknowledge them to save this plugin.')
    if record.enabled:
        # Turning a caution plugin off stays possible; only enabling it is refused.
        _safe_only_refusal(record.organization_id, record.scan_verdict)
    if type(record.scanner_version) is not str or not record.scanner_version:
        raise ValidationError('The plugin has no scanner version.')
    _findings_checked(record.scan_findings)
    record.tools = tools_checked(record.tools)
    record.hooks = hooks_checked(record.hooks)
    if not record.tools and not record.hooks:
        raise ValidationError('Declare at least one tool or hook.')
    from .teams import carried_audience
    record.audience = audience_checked(record.organization_id, record.audience,
                                       carried_audience(CompanyPlugin, record, 'name'))
    names = {tool['name'] for tool in record.tools}
    for other in current_company_plugins(record.organization):
        if other.name != record.name and names & {tool['name'] for tool in other.tools}:
            raise ValidationError('Tool ' + ', '.join(sorted(names & {tool['name'] for tool in other.tools}))
                                  + f' is already declared by plugin {other.name}.')


def _pinned_distributions():
    inventory = json.loads(RUNTIME_INVENTORY.read_text())
    return {re.sub(r'[-_.]+', '-', wheel['name']).lower() for wheel in inventory['wheels']}


def manifest_checked(manifest, name):
    """The rules on the manifest as Hermes's own parser read it (from the scan)."""
    if not isinstance(manifest, dict):
        raise ValidationError('The scanner did not return the plugin manifest.')
    if manifest.get('declared_name') != name:
        raise ValidationError(f'plugin.yaml must name the plugin {name}.')
    if manifest.get('kind') != 'standalone':
        raise ValidationError('Only a standalone plugin can be published; this one is ' + str(manifest.get('kind')) + '.')
    if manifest.get('requires_env') or manifest.get('optional_env'):
        raise ValidationError('A company plugin receives no secrets; remove requires_env and optional_env.')
    if manifest.get('capabilities'):
        raise ValidationError('A company plugin may not request capabilities: '
                              + ', '.join(map(str, manifest['capabilities']))[:200] + '.')
    pinned = _pinned_distributions()
    for requirement in manifest.get('python_dependencies') or []:
        match = re.match(r'\s*([A-Za-z0-9][A-Za-z0-9._-]*)', str(requirement))
        if match is None or re.sub(r'[-_.]+', '-', match.group(1)).lower() not in pinned:
            raise ValidationError(f"{requirement} isn't available on agent computers, and plugins can't install packages. Remove the dependency.")
    version = manifest.get('version') or ''
    description = (manifest.get('description') or '').strip() or 'No description.'
    return str(version)[:32], description[:1024]


def current_company_plugins(organization):
    """The newest revision per name, in name order, enabled or not."""
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    from .revisions import newest
    return list(newest(organization.plugins, 'name').order_by('name').select_related('created_by__user'))


def current_company_plugin(organization, name):
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    return organization.plugins.filter(name=name).order_by('-revision').select_related('created_by__user').first()


def register_company_plugin(member, *, files, tools, hooks, audience=EVERYONE, enabled=True,
                            acknowledged=False, scan=None):
    """A new immutable revision from uploaded files. ``scan(files)`` is the host's
    pinned scanner and manifest reader; without one nothing is saved."""
    _administrator(member)
    files = files_checked(files)
    if scan is None:
        raise ValidationError("Plugins can't be added right now because the safety scanner is offline. Try again later, or ask whoever runs Dezk for your company.")
    result = scan(files)
    name = result['manifest'].get('declared_name')
    if type(name) is not str or not NAME.fullmatch(name):
        raise ValidationError('plugin.yaml must name the plugin with lowercase letters, digits, hyphens and underscores.')
    version, description = manifest_checked(result['manifest'], name)
    if enabled:
        _safe_only_refusal(member.organization_id, result['scan_verdict'])
    if result['scan_verdict'] == 'caution' and acknowledged is not True:
        shown = '; '.join(f"{item['severity']} {item['id']} in {item['file']}" for item in result['findings'][:5])
        raise ValidationError(f'The plugin scanner found {len(result["findings"])} issue(s): {shown}. '
                              'Review them, then upload again with the findings acknowledged.')
    with transaction.atomic():
        organization = Organization.objects.select_for_update().get(pk=member.organization_id)
        _administrator(member)
        current = current_company_plugin(organization, name)
        if current is None and len(current_company_plugins(organization)) >= PER_TENANT:
            raise ValidationError(f'The library holds at most {PER_TENANT} plugins.')
        record = CompanyPlugin(
            organization=organization, name=name, revision=1 if current is None else current.revision + 1,
            version=version, description=description, scan_verdict=result['scan_verdict'],
            scanner_version=result['scanner_version'], scan_findings=result['findings'],
            acknowledged=acknowledged is True and result['scan_verdict'] == 'caution',
            digest=plugin_digest(files), files=files, tools=tools, hooks=hooks, audience=audience,
            enabled=enabled is True, created_by=member)
        record.save()
    return record


def _revision_of(member, organization, current, **changes):
    fields = {'organization': organization, 'name': current.name, 'revision': current.revision + 1,
              'version': current.version, 'description': current.description,
              'scan_verdict': current.scan_verdict, 'scanner_version': current.scanner_version,
              'scan_findings': list(current.scan_findings), 'acknowledged': current.acknowledged,
              'digest': current.digest, 'files': dict(current.files), 'tools': list(current.tools),
              'hooks': list(current.hooks), 'audience': current.audience, 'enabled': current.enabled,
              'created_by': member, **changes}
    record = CompanyPlugin(**fields)
    record.save()
    return record


def _current_for_change(member, organization, record):
    if not isinstance(record, CompanyPlugin) or record.organization_id != member.organization_id:
        raise ValidationError('Choose one of the listed plugins.')
    current = current_company_plugin(organization, record.name)
    if current is None or current.pk != record.pk:
        raise ValidationError('Only the current revision can be changed.')
    return current


def update_company_plugin(member, record, *, tools, hooks, audience, enabled):
    """A revision of a current plugin with a changed declaration, audience or
    enabled flag; the files, digest and scan are kept."""
    _administrator(member)
    with transaction.atomic():
        organization = Organization.objects.select_for_update().get(pk=member.organization_id)
        _administrator(member)
        current = _current_for_change(member, organization, record)
        return _revision_of(member, organization, current, tools=tools, hooks=hooks, audience=audience,
                            enabled=enabled is True)


def set_company_plugin_enabled(member, record, enabled):
    _administrator(member)
    with transaction.atomic():
        organization = Organization.objects.select_for_update().get(pk=member.organization_id)
        _administrator(member)
        current = _current_for_change(member, organization, record)
        return _revision_of(member, organization, current, enabled=enabled is True)


def audience_names(record):
    if record.audience == EVERYONE:
        return []
    return team_names(record.organization_id, record.audience)


def plugins_for_subject(organization, subject, at=None):
    """The enabled current plugins a subject receives now: everyone's, and those
    of the active policy teams the subject belongs to."""
    teams = set(active_team_ids(subject, at)) if isinstance(subject, Membership) else set()
    # ADR 0157 item 4: when the company permits only safe plugins, an earlier acknowledged caution plugin is not
    # served.
    from .company_controls import settings_for
    safe_only = settings_for(organization.pk)['safe_plugins_only']
    return [record for record in current_company_plugins(organization)
            if served_to(record, teams, safe_only=safe_only)]


def served_to(record, teams, *, safe_only):
    """Whether this current plugin revision is served to a member of these
    active policy teams: enabled, in its audience, and safe when the company
    requires safe plugins."""
    from .teams import audience_admits
    return (record.enabled and audience_admits(record.audience, teams)
            and not (safe_only and record.scan_verdict != 'safe'))


def plugin_answer(record, tenant=None, files=False):
    """The registry's answer: the loadable identity and declared surface, and the files on request."""
    answer = {'tenant': str(record.organization_id) if tenant is None else tenant, 'name': record.name,
              'revision': record.revision, 'digest': record.digest, 'scan_verdict': record.scan_verdict,
              'tools': [dict(tool) for tool in record.tools], 'hooks': list(record.hooks)}
    if files:
        answer['files'] = dict(record.files)
    return answer
