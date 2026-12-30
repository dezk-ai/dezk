"""Closed catalog-to-runtime seam for ADR 0124.

The control plane publishes these records before a run.  A running turn must
never call the control plane to resolve a skill.  Identifiers and digests are
content references, not authority.  The trusted run owner and a current
published snapshot provide authority at each list and view read.
"""
from dataclasses import dataclass
from typing import Literal


SkillScope = Literal['platform', 'company']
# 'published' or 'retired', or a state of the named part ``read_only_skills`` (:func:`read_only_skills`).
SkillState = str

# Note: the members of the named part ``read_only_skills``.
READ_ONLY_MEMBERS = ('row_fields', 'result_fields', 'admits', 'index_row', 'tag', 'check_record')
# The stored values of tenancy.models.PlatformSkill.State (shared schema), and the states of the open edition. The part
# may name only a stored state that is not an open state.
STORED_PLATFORM_STATES = ('candidate', 'verified', 'published', 'unverified', 'retired')
OPEN_PLATFORM_STATES = ('candidate', 'verified', 'published', 'retired')

# ADR 0124: one ambient guide, not a general catalog read scope.
# A revision reaches agents in one request line from the publisher to the content service.
# The content service admits this longer line from the publisher's uid only; every other caller keeps
# workspaces.service_rpc.REQUEST_LINE_LIMIT. It holds a 256 KiB bundle of mostly ASCII text.
CATALOG_REQUEST_BYTES = 393_216
# The request fields that a bundle does not set: action, token, ids, digest, audience, capabilities, profiles.
CATALOG_HEADROOM_BYTES = 2_048


def catalog_size_problem(name, description, files):
    """A sentence when a bundle cannot reach agents through the catalog, or None.

    The publisher checks the exact request again and leaves out a revision that
    still does not fit; this refuses it where it is created, with the size.
    """
    import json
    size = len(json.dumps({'name': name, 'description': description, 'files': files},
                          sort_keys=True, separators=(',', ':')))
    limit = CATALOG_REQUEST_BYTES - CATALOG_HEADROOM_BYTES
    if size <= limit:
        return None
    return (f'The skill {name} is too large for agents to read: its files need {size:,} bytes '
            f'and the limit is {limit:,}. Make its files smaller.')


PLATFORM_GUIDE_NAME = 'dezk-help-admin'
PLATFORM_GUIDE_TEXT_LIMIT = 8_000
PLATFORM_GUIDE_ASSISTANT_PROFILE = 'admin-assistant-v1'
# ADR 0241: the closed list of platform skills of each host assistant, each with its evidence profile.
# docs/editions.md: the open guides; the dezk.guides plugin adds the guides of an extension's feature groups.
ASSISTANT_PLATFORM_SKILLS = {
    'admin': ((PLATFORM_GUIDE_NAME, PLATFORM_GUIDE_ASSISTANT_PROFILE),
              # ADR 0265: the guides that have admin steps.
              ('dezk-help-skills', PLATFORM_GUIDE_ASSISTANT_PROFILE),
              # The tools guide.
              ('dezk-help-tools', PLATFORM_GUIDE_ASSISTANT_PROFILE),
              # Setup that reads the company's state and prepares proposals.
              ('dezk-admin-mcp', PLATFORM_GUIDE_ASSISTANT_PROFILE),
              ('dezk-admin-onboarding', PLATFORM_GUIDE_ASSISTANT_PROFILE)),
}
# These are for the host assistants only: not in the Hub, and not selectable for an agent.
# Owner, 2026-11-09: decision-brief and source-summary stay only as text skills that a member can add
# to an assistant, which has no computer, web or connectors; an agent does this work without a skill.
ASSISTANT_ONLY_SKILLS = ('dezk-admin-mcp', 'dezk-admin-onboarding', 'decision-brief', 'source-summary')
# ADR 0241 amendment 2026-11-05: what a member can add to a host assistant, besides its defaults.
# An assistant has no computer, files, web or connectors, so each of these works from text in the chat.
ASSISTANT_OFFERED_SKILLS = ('decision-brief', 'document-actions', 'source-summary')
ASSISTANT_SKILLS_REFUSED = "Choose this assistant's skills in its Skills view."
# The platform's product help guides.
PRODUCT_HELP_GUIDES = (PLATFORM_GUIDE_NAME, 'dezk-help', 'dezk-help-rooms', 'dezk-help-skills', 'dezk-help-tools')
# ADR 0247 amendment of 2026-11-10 (owner): each install holds every platform seed of its release with no
# click; the hub keeps third-party and tenant skills. refresh_platform_seeds --release-skills.
# Owner, 2026-11-07: the old name of each renamed platform skill. A member's stored assistant
# choice under an old name applies to the new one; agents keep the revision that they selected.
# The guides plugin adds the renames of its own guides.
RENAMED_SKILLS = {'dezk-guide': 'dezk-help-admin', 'dezk-user-help': 'dezk-help'}

# Closed executor requirements, supplied by the trusted launcher, never a skill.
# These are guest workspace tools, not host/device permissions.
RUNTIME_TOOL_REQUIREMENTS = frozenset({'tool:terminal', 'tool:file'})

def read_only_skills():
    """Note: the named part ``read_only_skills`` (``workspaces.extensions.provided``), or None.

    The part names the platform skill states, beside ``published``, whose revisions a member and an agent can read
    but never select (``STATES``), and how each list marks such a revision: its row fields, its read results, its
    publication shape, its index tag, the catalog guidance sentence (``GUIDANCE``) and the check of a stored record.
    The open edition gives no part: each list and read takes only published revisions, and a record in another
    state is refused.
    The tree decides (``workspaces.edition.open_tree``): an open tree reads no part. A tree with extensions that gives
    no part, a None-valued part, a part that lacks a member, or a part that names an open state or no
    stored state (:data:`STORED_PLATFORM_STATES`) refuses (``EditionRefused``).
    This is an application guard, not a security boundary.
    """
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from . import extensions
    if open_tree():
        return None
    # The rule: the tree decides. A tree with extensions takes the part, and a missing, None-valued or
    # malformed part refuses; it never falls back to the open answer.
    part = extensions.provided('read_only_skills', {'DEZK_EDITION': COMMERCIAL})
    states = getattr(part, 'STATES', None)
    if (part is None or type(states) is not tuple or not states
            or any(type(state) is not str or state not in STORED_PLATFORM_STATES
                   or state in OPEN_PLATFORM_STATES for state in states)
            or type(getattr(part, 'GUIDANCE', None)) is not str
            or any(not callable(getattr(part, name, None)) for name in READ_ONLY_MEMBERS)):
        raise EditionRefused('The read_only_skills part is missing or malformed.')
    return part


def read_only_states():
    """The states of :func:`read_only_skills`, or no state in the open edition."""
    part = read_only_skills()
    return part.STATES if part is not None else ()


def runtime_tools_checked(value) -> tuple[str, ...]:
    """Validate the content service's launch-time executor declaration.

    Missing means no executors; unknown requirements remain unavailable.
    A malformed declaration fails closed rather than granting a tool.
    """
    from .errors import ProviderDenied
    if (type(value) not in (list, tuple) or len(value) > len(RUNTIME_TOOL_REQUIREMENTS)
            or any(type(item) is not str or item not in RUNTIME_TOOL_REQUIREMENTS for item in value)
            or len(set(value)) != len(value)):
        raise ProviderDenied('Invalid skill runtime tool configuration.')
    return tuple(value)


@dataclass(frozen=True)
class PublishedSkillRevision:
    scope: SkillScope
    catalog_id: str
    revision: int
    name: str
    description: str
    digest: str
    files: dict[str, str]
    audience: tuple[str, ...]
    state: SkillState
    required_capabilities: tuple[str, ...]
    verified_profiles: tuple[str, ...]
    ambient_guide: bool = False
    catalog_readable: bool = False
    # ADR 0241 amendment 2026-11-05: the assistant bot kinds (assistant_contract) this member chose it for.
    assistants: tuple[str, ...] = ()


@dataclass(frozen=True)
class BotSkillSelection:
    bot: str
    scope: SkillScope
    catalog_id: str
    revision: int
    digest: str


@dataclass(frozen=True)
class EffectiveSkill:
    name: str
    description: str
    scope: SkillScope
    catalog_id: str
    revision: int
    digest: str
    available: bool
    reason: str = ''


def _with_plugin_guides():
    """docs/editions.md: the guides plugin of an extension adds the guides of its feature groups, in its own order after the
    open guides of each list. A tree with extensions and without the plugin refuses."""
    global ASSISTANT_PLATFORM_SKILLS, ASSISTANT_ONLY_SKILLS, PRODUCT_HELP_GUIDES, RENAMED_SKILLS
    from .plugins import require
    for guides in require('guides'):
        ASSISTANT_PLATFORM_SKILLS = {role: ASSISTANT_PLATFORM_SKILLS.get(role, ()) + guides.ASSISTANT_PLATFORM_SKILLS.get(role, ())
                                     for role in {*ASSISTANT_PLATFORM_SKILLS, *guides.ASSISTANT_PLATFORM_SKILLS}}
        ASSISTANT_ONLY_SKILLS += guides.ASSISTANT_ONLY_SKILLS
        PRODUCT_HELP_GUIDES += guides.PRODUCT_HELP_GUIDES
        RENAMED_SKILLS = {**RENAMED_SKILLS, **guides.RENAMED_SKILLS}


_with_plugin_guides()
