"""Control-plane Django ORM adapters for runtime registry services.

Each factory builds a callable that answers one host registry query from the
control-plane database. Django model imports stay lazy inside each returned
callable so importing this module (or re-exporting from ``workspaces``) never
requires ``django.setup()`` at import time.
"""
from dataclasses import asdict
from uuid import UUID

from workspaces.errors import ProviderDenied


def _active_member(tenant, subject, *, select_organization=False):
    from tenancy.models import Membership
    queryset = Membership.objects.select_related('organization') if select_organization else Membership.objects
    member = queryset.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
    return member if member is not None and member.status == Membership.Status.ACTIVE else None


def _active_organization_and_member(tenant, subject):
    from tenancy.models import Organization
    organization = Organization.objects.filter(pk=UUID(tenant)).first()
    member = _active_member(tenant, subject)
    if organization is None or member is None:
        return None, None
    return organization, member


def django_current_connector_endpoint():
    """The control plane's answer to a single connector endpoint lookup."""
    def current(tenant, provider):
        from tenancy.connector_endpoints import current_connector, served_answer
        from tenancy.models import Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        return served_answer(organization, current_connector(organization, provider), tenant)
    return current


def django_connector_catalog():
    """The control plane's answer to ``catalog``: current remote MCP connectors."""
    def catalog(tenant):
        from tenancy.connector_endpoints import current_connectors, served_answer
        from tenancy.models import Organization
        from workspaces.connector_manifest import route_transports
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return []
        # docs/editions.md (amendment of 2026-11-26): a connector on a route that no transport takes is not listed.
        routes = route_transports()
        return [
            served_answer(organization, record, tenant)
            for record in current_connectors(organization)
            if record.kind == 'mcp' and record.route in routes
        ]
    return catalog


def django_company_skills():
    """Retired wire actions answer empty during a rolling service upgrade."""
    def skills(tenant, subject):
        return []

    def skill(tenant, name, revision):
        return None
    return skills, skill


def django_catalog_skill():
    """One current exact curated revision for a signed-in bot authoring action."""
    def answer(tenant, subject, scope, catalog_id, revision, profile):
        from publication.skill_catalog import exact_for_subject
        from tenancy.models import Membership
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        teams, item = exact_for_subject(
            member, scope=scope, catalog_id=catalog_id, revision=revision, profile=profile,
        )
        return {'tenant': tenant, 'subject': subject, 'teams': list(teams), 'revision': asdict(item)}
    return answer


def django_company_plugins():
    """The control plane's answers to ``company_plugins`` and ``company_plugin`` (ADR 0096)."""
    def plugins(tenant, subject):
        from tenancy.company_plugins import plugin_answer, plugins_for_subject
        organization, member = _active_organization_and_member(tenant, subject)
        if organization is None:
            return []
        return [plugin_answer(record, tenant) for record in plugins_for_subject(organization, member)]

    def plugin(tenant, name, revision):
        from tenancy.company_controls import settings_for
        from tenancy.company_plugins import plugin_answer
        from tenancy.models import CompanyPlugin
        record = CompanyPlugin.objects.filter(organization_id=UUID(tenant), name=name, revision=revision).first()
        # ADR 0157 item 4: a caution revision's files are not served under the company control that refuses them.
        if record is not None and record.scan_verdict != 'safe' and settings_for(UUID(tenant))['safe_plugins_only']:
            return None
        return plugin_answer(record, tenant, files=True) if record is not None else None
    return plugins, plugin


def django_egress_requests():
    """The control plane's answers to ``egress_propose`` and ``egress_list`` (ADR 0120)."""
    def propose(tenant, subject, *, bot, run, destination, reason):
        from django.core.exceptions import ValidationError
        from tenancy.egress_requests import EgressRefused, propose as service_propose
        organization, member = _active_organization_and_member(tenant, subject)
        if organization is None:
            return {'refused': 'unavailable'}
        try:
            return service_propose(organization, member, bot=bot, run=run, destination=destination, reason=reason)
        except EgressRefused as exc:
            return {'refused': exc.code}
        except ValidationError:
            return {'refused': 'invalid-arguments'}

    def listing(tenant, subject):
        from tenancy.egress_requests import list_for_subject
        organization, member = _active_organization_and_member(tenant, subject)
        if organization is None:
            return []
        return list_for_subject(organization, member)
    return propose, listing


def django_inbound_apps():
    """The control plane's answers to ``app_propose``, ``app_list``, and ``app_run`` (ADR 0138)."""
    def propose(tenant, subject, *, bot, run, name, port, command, cwd):
        from tenancy.inbound_apps import AppRefused, bot_propose
        member = _active_member(tenant, subject)
        if member is None:
            return {'refused': 'unavailable'}
        try:
            return bot_propose(member, bot=bot, name=name, port=port, command=command, cwd=cwd)
        except AppRefused as exc:
            return {'refused': exc.code}

    def listing(tenant, subject):
        from tenancy.inbound_apps import bot_list
        member = _active_member(tenant, subject)
        return [] if member is None else bot_list(member)

    def run(tenant, subject, *, bot, name, port, command, cwd, owner_only=False):
        from tenancy.inbound_apps import AppRefused, bot_run
        member = _active_member(tenant, subject)
        if member is None:
            return {'refused': 'unavailable'}
        try:
            return bot_run(member, bot=bot, name=name, port=port, command=command, cwd=cwd, owner_only=owner_only)
        except AppRefused as exc:
            return {'refused': exc.code}
    return propose, listing, run


def django_shared_files():
    """ADR 0280: whether an active member's share follows a shown file, and its update."""
    def follows(tenant, subject, conversation, path):
        from tenancy.published_pages import follows as share_follows
        member = _active_member(tenant, subject)
        return member is not None and share_follows(member, conversation, path)

    def update(tenant, subject, conversation, path, name, data):
        from tenancy.published_pages import PageRefused, update_shares
        member = _active_member(tenant, subject)
        if member is None:
            return {'updated': 0, 'kept': 0}
        try:
            return update_shares(member, conversation, path, name, data)
        except PageRefused:
            return {'updated': 0, 'kept': 0}
    return follows, update


def django_computer_size():
    """The control plane's answer to ``computer_size`` for an active member."""
    def size(tenant, subject):
        from tenancy.computer_sizes import answer
        member = _active_member(tenant, subject, select_organization=True)
        if member is None:
            raise ProviderDenied('Computer size unavailable.')
        return answer(member)
    return size


def django_web_search_test():
    def key_test(request):
        from tenancy.web_search import key_test_entry
        return key_test_entry(request)
    return key_test


def django_web_search():
    """The control plane's answer to ``web_search`` (ADR 0080 amendment 2026-10-24)."""
    def web_search(tenant, subject):
        from tenancy.web_search import offered
        return offered(UUID(tenant), UUID(subject))
    return web_search


def django_team_memberships():
    """The control plane's answer to ``memberships`` for an active member."""
    def memberships(tenant, subject):
        from tenancy.connector_endpoints import active_team_ids
        member = _active_member(tenant, subject)
        if member is None:
            return []
        return active_team_ids(member)
    return memberships


def django_current_model_selection():
    """The control plane's answer to the current model selection lookup."""
    def current(tenant, subject=None, bot=None, *, job=False):
        from tenancy.model_selection import current_model_selection
        from tenancy.models import Membership, Organization
        from workspaces.model_selection_registry import DiagnosticDenied
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        if subject is not None:
            from tenancy.group_model_policy import bot_selections, effective_group_model
            member = Membership.objects.filter(
                pk=UUID(subject), organization=organization, status=Membership.Status.ACTIVE,
            ).first()
            if member is None:
                raise ProviderDenied('Effective group model is unavailable.')
            effective = effective_group_model(member)
            if not effective['available']:
                raise DiagnosticDenied('model-unavailable')
            if bot is not None:
                if job:
                    from django.utils import timezone
                    from tenancy.group_model_policy import job_selections, picked_rows
                    from tenancy.models import BotModelChoice
                    from tenancy.policy_sources import MemberPolicySources
                    rows = picked_rows(BotModelChoice.objects.filter(membership=member, bot=bot)).values_list(
                        'bot', 'model_key', 'effort', 'job_model_key')
                    picked = job_selections(effective, rows, MemberPolicySources(member, timezone.now())).get(bot)
                    if picked is not None:
                        return picked
                return bot_selections(member, effective).get(bot, effective['selection'])
            return effective['selection']
        record = current_model_selection(organization)
        if record is None or record.transport != 'endpoint':
            return None  # ADR 0200: a removed built-in selection is no selection.
        from tenancy.model_endpoints import endpoint_answer
        return {
            'tenant': tenant,
            'revision': record.revision,
            'transport': 'endpoint',
            'local_model': None,
            'endpoint': endpoint_answer(record.endpoint),
        }
    return current


def django_current_model_key(provider='anthropic'):
    """The control plane's answer to the current model provider key lookup."""
    def current(tenant, provider=provider):
        from tenancy.model_provider_keys import current_key, key_binding
        from tenancy.models import Organization
        from workspaces.model_key_registry import MODEL_PROVIDERS
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied('Invalid model-key provider.')
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        record = current_key(organization, provider)
        if record is None:
            return None
        return {'handle': str(record.handle), 'binding': key_binding(record)}
    return current


def django_current_model_key_for():
    """ADR 0199: the control plane's current version of the named key holding one version."""
    def current_for(tenant, provider, key_version):
        from tenancy.model_provider_keys import current_for as named_current, key_binding
        from tenancy.models import Organization
        from workspaces.model_key_registry import MODEL_PROVIDERS, _version
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied('Invalid model-key provider.')
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        record = named_current(organization, provider, _version(key_version))
        if record is None:
            return None
        return {'handle': str(record.handle), 'binding': key_binding(record)}
    return current_for
