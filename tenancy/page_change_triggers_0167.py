"""ADR 0225: control-plane writes that a member's open page shows send a topic key.

These sources are frozen inputs of migration 0167; a later change adds a new
manifest and migration. Each trigger sends ``pg_notify('runtime_change', key)``
inside the writing transaction, so the edge's listener receives it only if the
write commits. A key is the digest that ``workspaces.stream_wake`` computes for
the same parts. A notice grants nothing; it is an application guard.
"""
from dataclasses import dataclass

TOPICS = ('devices', 'apps', 'model', 'rooms', 'announcements')
_MEMBER = ('SELECT m."organization_id"::text AS tenant, m."id"::text AS subject FROM "tenancy_membership" m '
           'WHERE m."id" = {row}."membership_id"')
_DEVICE = ('SELECT m."organization_id"::text AS tenant, m."id"::text AS subject FROM "tenancy_installeddevice" d '
           'JOIN "tenancy_membership" m ON m."id" = d."membership_id" WHERE d."id" = {row}."device_id"')
_SELECTION = ('SELECT m."organization_id"::text AS tenant, m."id"::text AS subject FROM "tenancy_installedrouteselection" s '
              'JOIN "tenancy_installeddevice" d ON d."id" = s."device_id" '
              'JOIN "tenancy_membership" m ON m."id" = d."membership_id" WHERE s."id" = {row}."selection_id"')
_COMPANY = 'SELECT {row}."organization_id"::text AS tenant'
_ROOM = 'SELECT r."organization_id"::text AS tenant FROM "tenancy_room" r WHERE r."id" = {row}."room_id"'
_MODEL_TABLES = ('GroupModelPolicy', 'ModelSelection', 'ModelAccessPolicy', 'ModelEndpoint', 'ModelEndpointTest',
                 'ModelProviderKey', 'ModelEndpointTrust', 'SpendCapPolicy')


@dataclass(frozen=True)
class PageSource:
    """``targets`` selects ``tenant`` (and ``subject`` for a member) from one row.

    ``watched`` names the attributes whose update the page shows; None watches
    every column. With ``platform``, a null tenant names the platform key."""
    name: str
    model: str
    topics: tuple
    targets: str
    member: bool = False
    watched: tuple | None = None
    platform: bool = False


SOURCES = (
    PageSource('installed_device', 'tenancy.InstalledDevice', ('devices',), _MEMBER, True, ('label', 'state', 'removed_at')),
    PageSource('installed_file_grant', 'tenancy.InstalledFileGrant', ('devices',), _DEVICE, True,
               ('label', 'access', 'expires_at', 'state')),
    PageSource('installed_command_grant', 'tenancy.InstalledCommandGrant', ('devices',), _DEVICE, True,
               ('access', 'expires_at', 'state')),
    PageSource('installed_route_selection', 'tenancy.InstalledRouteSelection', ('devices',), _DEVICE, True,
               ('standing', 'expires_at', 'state')),
    PageSource('installed_route_destination', 'tenancy.InstalledRouteDestination', ('devices',), _SELECTION, True,
               ('state',)),
    PageSource('route_private_destination', 'tenancy.RoutePrivateDestination', ('devices',), _COMPANY,
               watched=('hostname', 'port')),
    PageSource('inbound_app_request', 'tenancy.InboundAppRequest', ('apps',), _MEMBER, True, ('state', 'expires_at')),
    PageSource('inbound_app', 'tenancy.InboundApp', ('apps',), _MEMBER, True, ('state', 'stopped_at', 'stopped_reason')),
    # Every policy change bumps the company's authority revision.
    PageSource('tenant_authority', 'publication.TenantAuthority', ('apps', 'model'), _COMPANY,
               watched=('current_revision',)),
    PageSource('bot_model_choice', 'tenancy.BotModelChoice', ('model',), _MEMBER, True, ('model_key',)),
    *(PageSource('model_' + name.lower(), 'tenancy.' + name, ('model',), _COMPANY) for name in _MODEL_TABLES),
    PageSource('policy_team_membership', 'tenancy.PolicyTeamMembership', ('apps', 'model'),
               'SELECT t."organization_id"::text AS tenant, {row}."subject_id"::text AS subject FROM "tenancy_team" t '
               'WHERE t."id" = {row}."team_id"', True, ('starts_at', 'expires_at')),
    PageSource('room', 'tenancy.Room', ('rooms',), _COMPANY, watched=(
        'name', 'visibility', 'created_by_id', 'instructions', 'instructions_version', 'members_edit_instructions', 'deleted_at')),
    PageSource('room_member', 'tenancy.RoomMember', ('rooms',), _ROOM, watched=('room_id', 'membership_id', 'joined_at', 'left_at')),
    PageSource('room_bot', 'tenancy.RoomBot', ('rooms',), _ROOM, watched=(
        'owner_id', 'invited_by_id', 'bot', 'state', 'profile', 'profile_version', 'decided_at')),
    PageSource('membership', 'tenancy.Membership', ('rooms',), _COMPANY, watched=('status',)),
    PageSource('user', 'tenancy.User', ('rooms',),
               'SELECT m."organization_id"::text AS tenant FROM "tenancy_membership" m WHERE m."user_id" = {row}."id"',
               watched=('first_name', 'last_name', 'email', 'username')),
    PageSource('connector_grant', 'tenancy.ConnectorGrant', ('rooms',),
               'SELECT {row}."organization_id"::text AS tenant, {row}."subject_id"::text AS subject', True, ('status',)),
    PageSource('announcement', 'tenancy.Announcement', ('announcements',), _COMPANY, platform=True),
    PageSource('announcement_dismissal', 'tenancy.AnnouncementDismissal', ('announcements',), _MEMBER, True,
               ('revision', 'dismissed_at')),
)


def key_sql(*parts):
    """The SQL for ``stream_wake._key``: SHA-256 of the UTF-8 parts joined by NUL, 32 hex digits."""
    joined = " || '\\x00'::bytea || ".join(f"convert_to({part}, 'UTF8')" for part in parts)
    return f"left(encode(sha256({joined}), 'hex'), 32)"


def _keys(source, topic):
    if source.member:
        return key_sql("'account'", 'target.tenant', 'target.subject', f"'{topic}'")
    company = key_sql("'company'", 'target.tenant', f"'{topic}'")
    if source.platform:
        return f"CASE WHEN target.tenant IS NULL THEN {key_sql(repr('platform'), repr(topic))} ELSE {company} END"
    return company


def trigger_name(source):
    return f'page_change_{source.name}'


def statements(source, model, vendor):
    """Forward and reverse SQL; SQLite has no notices, so it installs nothing."""
    if vendor != 'postgresql':
        return [], []
    assert all(topic in TOPICS for topic in source.topics)
    columns = {field.attname: field.column for field in model._meta.concrete_fields}
    watched = columns.values() if source.watched is None else [columns[name] for name in source.watched]
    changed = ' OR '.join(f'OLD."{column}" IS DISTINCT FROM NEW."{column}"' for column in watched)
    present = '' if source.platform else ' WHERE q.tenant IS NOT NULL'
    def rows(*sides):
        return ' UNION '.join(f'SELECT * FROM ({source.targets.format(row=side)}) AS q{present}' for side in sides)
    notify = ' '.join(f"PERFORM pg_catalog.pg_notify('runtime_change', {_keys(source, topic)});" for topic in source.topics)
    loop = 'FOR target IN {} LOOP ' + notify + ' END LOOP;'
    name, table = trigger_name(source), '"' + model._meta.db_table + '"'
    function = (f'CREATE FUNCTION "{name}_fn"() RETURNS trigger LANGUAGE plpgsql AS $page$ DECLARE target record; BEGIN '
                f"IF TG_OP = 'INSERT' THEN {loop.format(rows('NEW'))} "
                f"ELSIF TG_OP = 'DELETE' THEN {loop.format(rows('OLD'))} "
                f"ELSIF {changed} THEN {loop.format(rows('OLD', 'NEW'))} "
                'END IF; RETURN NULL; END; $page$;')
    return ([function,
             f'CREATE TRIGGER "{name}" AFTER INSERT OR UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION "{name}_fn"();',
             # A new function has PUBLIC EXECUTE by default (migration 0024 of publication).
             f'REVOKE EXECUTE ON FUNCTION public."{name}_fn"() FROM PUBLIC;'],
            [f'DROP TRIGGER "{name}" ON {table};', f'DROP FUNCTION "{name}_fn"();'])
