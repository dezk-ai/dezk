"""ADR 0162 trigger registry and SQL, frozen for migration 0017.

Do not change this version after release. A schema change needs a new migration
that replaces the affected triggers. These are application guards, not a boundary.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class TriggerSource:
    name: str
    model: str
    tenants: str = 'SELECT {row}."organization_id" AS tenant'
    ignored: tuple = ()
    events: tuple = ('INSERT', 'UPDATE', 'DELETE')


_MEMBER = 'SELECT "organization_id" AS tenant FROM "tenancy_membership" WHERE "id" = {row}."membership_id"'
_ROOM = 'SELECT "organization_id" AS tenant FROM "tenancy_room" WHERE "id" = {row}."room_id"'
_TEAM = 'SELECT "organization_id" AS tenant FROM "tenancy_team" WHERE "id" = {row}."team_id"'

# Kept independent of node_sources: migrations must not change with runtime code.
SOURCES = (
    TriggerSource('organization', 'tenancy.Organization', 'SELECT {row}."id" AS tenant'),
    TriggerSource('membership', 'tenancy.Membership'),
    TriggerSource('membership_role', 'tenancy.MembershipRole', _MEMBER),
    TriggerSource('user', 'tenancy.User',
                  'SELECT "organization_id" AS tenant FROM "tenancy_membership" WHERE "user_id" = {row}."id"'),
    TriggerSource('workspace', 'workspaces.Workspace', _MEMBER.replace('membership_id', 'subject_id')),
    TriggerSource('eligibility', 'publication.DesktopEligibility', _MEMBER,
                  ('revision', 'validated_at', 'valid_until')),
    TriggerSource('session', 'sessions.Session',
                  'SELECT m."organization_id" AS tenant FROM "publication_desktopeligibility" e '
                  'JOIN "tenancy_membership" m ON m."id" = e."membership_id" '
                  'WHERE e."session_key" = {row}."session_key"', events=('DELETE',)),
    TriggerSource('schedule_authority', 'publication.ScheduleAuthority', _MEMBER),
    TriggerSource('room_turn_authority', 'publication.RoomTurnAuthority', _MEMBER),
    TriggerSource('room', 'tenancy.Room'),
    TriggerSource('room_member', 'tenancy.RoomMember', _ROOM),
    TriggerSource('room_bot', 'tenancy.RoomBot', _ROOM),
    TriggerSource('tenant_authority', 'publication.TenantAuthority',
                  ignored=('node_revision', 'pending_barrier_revision')),
    TriggerSource('authority_record', 'publication.AuthorityRecord'),
    TriggerSource('team', 'tenancy.Team'),
    TriggerSource('team_membership', 'tenancy.PolicyTeamMembership', _TEAM),
    TriggerSource('model_selection', 'tenancy.ModelSelection'),
    TriggerSource('model_endpoint', 'tenancy.ModelEndpoint'),
    TriggerSource('model_endpoint_test', 'tenancy.ModelEndpointTest'),
    TriggerSource('model_provider_key', 'tenancy.ModelProviderKey'),
    TriggerSource('model_access_policy', 'tenancy.ModelAccessPolicy'),
    TriggerSource('group_model_policy', 'tenancy.GroupModelPolicy'),
    TriggerSource('bot_model_choice', 'tenancy.BotModelChoice'),
    TriggerSource('review_policy', 'tenancy.ReviewPolicy'),
    TriggerSource('review_model_selection', 'tenancy.ReviewModelSelection'),
    TriggerSource('spend_cap_policy', 'tenancy.SpendCapPolicy'),
    TriggerSource('regulated_profile', 'tenancy.RegulatedProfileRevision'),
    TriggerSource('hostname_policy', 'tenancy.HostnamePolicyDocument'),
    TriggerSource('network_observation', 'tenancy.NetworkPolicyObservation'),
    TriggerSource('network_attachment', 'tenancy.CompanyNetworkAttachment'),
    TriggerSource('network_enrollment_key', 'tenancy.NetworkEnrollmentKey'),
    TriggerSource('member_network_profile', 'tenancy.MemberNetworkProfile'),
    TriggerSource('policy_profile', 'tenancy.PolicyProfile'),
    TriggerSource('policy_rule', 'tenancy.ManagedPolicyRule'),
    TriggerSource('policy_exception', 'tenancy.ManagedPolicyException'),
    TriggerSource('group_device_files', 'tenancy.GroupDeviceFilePolicy'),
    TriggerSource('group_device_ssh', 'tenancy.GroupDeviceSshPolicy'),
    TriggerSource('connector', 'tenancy.Connector'),
    TriggerSource('connector_grant', 'tenancy.ConnectorGrant'),
    TriggerSource('platform_skill', 'tenancy.PlatformSkill', 'SELECT NULL AS tenant'),
    TriggerSource('tenant_skill', 'tenancy.TenantSkillRevision'),
)


def trigger_names(source, vendor):
    if vendor == 'postgresql':
        return (f'authority_change_{source.name}',)
    raise NotImplementedError(f'Authority triggers do not support {vendor}.')


def statements(source, model, vendor):
    """Forward and reverse SQL for a historical model, with no live ORM imports."""
    names = trigger_names(source, vendor)
    table = '"' + model._meta.db_table + '"'
    columns = [field.column for field in model._meta.concrete_fields if field.attname not in source.ignored]
    old, new = (source.tenants.format(row=row) for row in ('OLD', 'NEW'))
    queries = {'INSERT': new, 'DELETE': old, 'UPDATE': old + ' UNION ' + new}
    changed = ' OR '.join(f'OLD."{column}" IS DISTINCT FROM NEW."{column}"' for column in columns)
    name = names[0]
    branches = []
    for index, event in enumerate(source.events):
        condition = f"TG_OP = '{event}'"
        if event == 'UPDATE':
            condition += f' AND ({changed})'
        branches.append(f'{"IF" if index == 0 else "ELSIF"} {condition} THEN '
                        f'FOR company IN {queries[event]} LOOP '
                        'INSERT INTO "publication_authoritychange" ("tenant", "source", "at") '
                        f"VALUES (company, '{source.name}', clock_timestamp()); "
                        "PERFORM pg_notify('authority_change', COALESCE(company::text, '')); END LOOP;")
    function = (f'CREATE FUNCTION "{name}_fn"() RETURNS trigger LANGUAGE plpgsql AS $authority$ '
                'DECLARE company uuid; BEGIN ' + ' '.join(branches) +
                ' END IF; RETURN NULL; END; $authority$;')
    trigger = (f'CREATE TRIGGER "{name}" AFTER {" OR ".join(source.events)} ON {table} '
               f'FOR EACH ROW EXECUTE FUNCTION "{name}_fn"();')
    return [function, trigger], [f'DROP TRIGGER "{name}" ON {table};', f'DROP FUNCTION "{name}_fn"();']
