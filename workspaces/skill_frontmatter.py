"""SKILL.md frontmatter under the Agent Skills specification.

The frontmatter is the YAML mapping between a first `---` line and the next
`---` line. It is read with a safe loader that refuses aliases and is bounded
in size, because skill text is untrusted. A file without frontmatter is still
a skill; its description is the first body line that is not a heading.

`checked_skill_md` is the authoring check: it refuses invalid YAML, a `name`
outside the specification or different from the skill's own name, and an empty
or overlong `description`. It is an application guard on authored text, not a
content check and not a security boundary.
"""
import re

import yaml

FRONTMATTER_LIMIT = 8 * 1024
DESCRIPTION_LIMIT = 1024
KEYWORDS = 16
# agentskills.io: lowercase letters, digits, and single hyphens; no leading or trailing hyphen.
SPEC_NAME = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}\Z')


class SkillFormatError(ValueError):
    """A SKILL.md that breaks the Agent Skills rules; the message names the problem."""


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise SkillFormatError('The SKILL.md frontmatter uses a YAML alias; write each value out.')
        return super().compose_node(parent, index)


def _split(text):
    """(frontmatter text or None, body)."""
    lines = text.split('\n')
    if not lines or lines[0].strip() != '---':
        return None, text
    for index, line in enumerate(lines[1:], 1):
        if line.strip() == '---':
            return '\n'.join(lines[1:index]), '\n'.join(lines[index + 1:])
    return None, text


def frontmatter(text):
    """The frontmatter mapping, or None when the file has none. Raises SkillFormatError."""
    head, _body = _split(text.replace('\r\n', '\n'))
    if head is None:
        return None
    if len(head.encode('utf-8')) > FRONTMATTER_LIMIT:
        raise SkillFormatError('The SKILL.md frontmatter is longer than 8 KiB.')
    try:
        value = yaml.load(head, Loader=_Loader)  # noqa: S506  # _Loader subclasses yaml.SafeLoader
    except SkillFormatError:
        raise
    except yaml.YAMLError:
        raise SkillFormatError('The SKILL.md frontmatter is not valid YAML.') from None
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SkillFormatError('The SKILL.md frontmatter must be a list of keys and values.')
    return value


def _first_line(body):
    return next((line.strip() for line in body.splitlines() if line.strip() and not line.lstrip().startswith('#')), '')


def _line_values(head):
    # The reading before an internal issue, kept for a stored skill whose frontmatter is not valid YAML.
    values = {}
    for line in head.splitlines():
        key, separator, value = line.partition(':')
        if separator and value.strip():
            values.setdefault(key.strip(), value.strip().strip('"\''))
    return values


def description_of(text, limit=DESCRIPTION_LIMIT):
    """The frontmatter description as one line, else the first body line; '' when neither exists.
    A reader never fails on a stored skill: invalid YAML is read line by line as before."""
    text = text.replace('\r\n', '\n')
    head, body = _split(text)
    try:
        values = frontmatter(text)
    except SkillFormatError:
        values = _line_values(head or '')
    if values is not None:
        value = values.get('description')
        if isinstance(value, str) and value.strip():
            return ' '.join(value.split())[:limit]
    return _first_line(body)[:limit]


def keywords_of(text):
    """The words in `metadata.dezk.keywords` that offer this skill to a matching message.
    Casefolded, at most KEYWORDS, each 2 to 40 characters. A reader never fails on a stored skill."""
    try:
        values = frontmatter(text.replace('\r\n', '\n'))
    except SkillFormatError:
        return []
    found = values
    for key in ('metadata', 'dezk', 'keywords'):
        found = found.get(key) if isinstance(found, dict) else None
    if not isinstance(found, list):
        return []
    words = [word.strip().casefold() for word in found if isinstance(word, str)]
    return list(dict.fromkeys(word for word in words if 2 <= len(word) <= 40))[:KEYWORDS]


def edition_of(text):
    """The edition that a skill names in `metadata.dezk.edition`, or None when it names none. The open edition takes
    only a skill that names the open edition (tenancy.skill_hub_pull).
    A value that is not text, or a frontmatter that is not valid YAML, gives '', which names no edition.
    A reader never fails on a stored skill."""
    try:
        values = frontmatter(text.replace('\r\n', '\n'))
    except SkillFormatError:
        return ''
    found = values
    for key in ('metadata', 'dezk'):
        found = found.get(key) if isinstance(found, dict) else None
    if not isinstance(found, dict) or 'edition' not in found:
        return None
    return found['edition'] if isinstance(found['edition'], str) else ''


ROOM_HELPERS = 4
HELPER_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,47}\.py\Z')
ROOM_FILES_PREFIX = re.compile(r'[a-z][a-z0-9]{1,15}-\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')


def room_helpers_of(text):
    """ADR 0292: the helpers that a room turn may run, as ({helper: sha256}, files prefix),
    from `metadata.dezk.room_helpers` and `metadata.dezk.room_files`; None when the skill declares
    none or the declaration is not exact. A reader never fails on a stored skill."""
    try:
        values = frontmatter(text.replace('\r\n', '\n'))
    except SkillFormatError:
        return None
    dezk = values
    for key in ('metadata', 'dezk'):
        dezk = dezk.get(key) if isinstance(dezk, dict) else None
    if not isinstance(dezk, dict):
        return None
    helpers, prefix = dezk.get('room_helpers'), dezk.get('room_files')
    if (not isinstance(helpers, dict) or not 0 < len(helpers) <= ROOM_HELPERS
            or not isinstance(prefix, str) or not ROOM_FILES_PREFIX.fullmatch(prefix)
            or not all(isinstance(name, str) and HELPER_NAME.fullmatch(name)
                       and isinstance(digest, str) and SHA256.fullmatch(digest) for name, digest in helpers.items())):
        return None
    return dict(sorted(helpers.items())), prefix


ROOM_VIEWS = 6
VIEW_TITLE_LIMIT = 40


def room_views_of(text):
    """ADR 0292 amendment 2026-11-17: the read-only views of a skill with room helpers, as
    [{'file', 'title'}] in the declared order, from `metadata.dezk.room_views`, a mapping of file to
    title. Each file is an HTML file under the skill's `room_files` prefix. A declaration that is not
    exact gives no views; a reader never fails on a stored skill."""
    pins = room_helpers_of(text)
    if pins is None:
        return []
    values = frontmatter(text.replace('\r\n', '\n'))
    views = values['metadata']['dezk'].get('room_views')
    shape = re.compile(re.escape(pins[1]) + r'[a-z0-9][a-z0-9-]{0,47}\.html\Z')
    if (not isinstance(views, dict) or not 0 < len(views) <= ROOM_VIEWS
            or not all(isinstance(name, str) and shape.fullmatch(name) and isinstance(title, str)
                       and 0 < len(title.strip()) <= VIEW_TITLE_LIMIT and title.isprintable()
                       for name, title in views.items())):
        return []
    return [{'file': name, 'title': title.strip()} for name, title in views.items()]


def checked_skill_md(text, *, name):
    """Refuse a SKILL.md whose frontmatter breaks the Agent Skills rules for the skill `name`."""
    values = frontmatter(text)
    if values is None:
        return
    declared = values.get('name')
    if declared is not None:
        if not isinstance(declared, str) or not SPEC_NAME.fullmatch(declared):
            raise SkillFormatError('The SKILL.md name must be lowercase letters, digits, and single hyphens, '
                                   'at most 64 characters.')
        if declared != name:
            raise SkillFormatError(f'The SKILL.md name is {declared}, but the skill is named {name}. Use one name.')
    if 'description' in values:
        description = values['description']
        if not isinstance(description, str) or not description.strip():
            raise SkillFormatError('The SKILL.md description is empty. Say what the skill does and when to use it.')
        if len(' '.join(description.split())) > DESCRIPTION_LIMIT:
            raise SkillFormatError('The SKILL.md description is longer than 1024 characters.')
