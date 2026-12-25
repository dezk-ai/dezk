"""The Admin Overview setup to-do list.

Each step is set up when the company's own records show that it was ever done.
Most records are immutable revisions, so their existence is the history. For a
step whose record can disappear (a removed key, logo or provider), the summary
writes one `completed` event the first time it sees the step done, so turning a
feature Off later does not open the step again.

A member sees every step. Only a member who may do a step gets its link and may
dismiss, restore or confirm it; the others see who can. These are application
guards: each linked page keeps its own permission checks.
"""
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from .capabilities import capabilities, current_member
from .capability_contract import Capability as C
from .roles import holds_any_role, role_query

REQUIRED, RECOMMENDED, OPTIONAL = 'required', 'recommended', 'optional'
SECURITY_ADMIN = 'A security administrator'
DEZK_MANAGED_AI_ORIGIN = 'https://models.dezk.ai'


@dataclass(frozen=True)
class Step:
    key: str
    level: str
    title: str
    why: str
    who: str
    # ('tab', <Admin tab>) or ('security', <Security card id>).
    link: tuple
    review: bool = False
    # Gives the address of an outside page, or '' when this install has none; the page then shows no link.
    external_href: Callable[[], str] | None = None
    external_label: str = ''


def _managed_ai_portal():
    from .managed_ai_connect import portal_url
    return portal_url()


# The closed list of the open steps, in the order the page shows them. A new setup page adds its step here.
# The steps of an extension come from its part (docs/editions.md): see :func:`steps`.
CORE_STEPS = (
    Step('model', REQUIRED, 'Add a model', 'Agents cannot answer until the company has a model.',
         'A company administrator', ('tab', 'models')),
    Step('managed_ai', OPTIONAL, 'Set up Dezk Managed AI',
         'Use one Dezk Managed AI API key for models, voice, and web search.',
         'A company administrator', ('tab', 'models'),
         external_href=_managed_ai_portal, external_label='Get a key'),
    Step('invite_people', RECOMMENDED, 'Invite people', 'Your colleagues can then use agents with their own computers.',
         'A company or security administrator', ('tab', 'people')),
    Step('network_policy', RECOMMENDED, 'Save a network policy',
         'Agents cannot reach the internet until you choose what they may reach.',
         'A network or security administrator', ('tab', 'network')),
    Step('retention', RECOMMENDED, 'Review conversation retention',
         'Conversations are kept for 90 days unless you choose another period.',
         SECURITY_ADMIN, ('security', 'retention'), review=True),
    Step('web_search', OPTIONAL, 'Set up web search', 'Agents can then search the web and cite their sources.',
         'A company administrator', ('tab', 'connectors')),
    Step('connectors', OPTIONAL, 'Add a connector', 'Connectors let agents use your company tools.',
         'A company administrator', ('tab', 'connectors')),
    Step('groups', OPTIONAL, 'Create groups', 'Groups let you give teams different models and tools.',
         'A company or security administrator', ('tab', 'groups')),
    Step('logo', OPTIONAL, 'Add your company logo', 'Members see your logo in the app.',
         SECURITY_ADMIN, ('security', 'logo')),
    Step('skills', OPTIONAL, 'Publish company skills or plugins', 'Every member can then use the skills you approve.',
         'A company administrator', ('tab', 'skills')),
)


def _added_setup():
    from workspaces.extensions import provided
    return provided('company_setup')


def _managed_ai_host():
    raw = str(getattr(settings, 'DEZK_MANAGED_AI_GATEWAY_URL', '') or DEZK_MANAGED_AI_ORIGIN).strip()
    return (urlsplit(raw).hostname or '').lower()


def steps():
    """Every step of this edition, in the order the page shows it: each added step follows the open step that
    its part names, and an extension step with the same key replaces the open step in place."""
    found = _added_setup()
    added = found.steps() if found is not None else ()
    core_keys = {step.key for step in CORE_STEPS}
    overrides = {extra.key: extra for _after, extra in added if extra.key in core_keys}
    trailing = [(after, extra) for after, extra in added if extra.key not in core_keys]
    ordered = []
    for step in CORE_STEPS:
        ordered.append(overrides.get(step.key, step))
        ordered += [extra for after, extra in trailing if after == step.key]
    return tuple(ordered)


def _done(organization):
    """Whether each step is set up now or by its kept history. One query each."""
    from . import models as m
    from . import web_search
    org = organization
    managed_host = _managed_ai_host()
    members = m.Membership.objects.filter(organization=org).exclude(status=m.Membership.Status.DELETED)
    done = {
        'model': m.ModelEndpoint.objects.filter(organization=org).exists(),
        'managed_ai': bool(managed_host) and any(
            (urlsplit(url).hostname or '').lower() == managed_host
            for url in m.ModelEndpoint.objects.filter(organization=org, removed=False, enabled=True)
            .values_list('base_url', flat=True)
        ),
        'invite_people': (m.CohortInvitation.objects.filter(organization=org, owner_setup=False).exists()
                          or members.exclude(role_query(['company_owner'])).exists()),
        'network_policy': m.HostnamePolicyDocument.objects.filter(organization=org).exists(),
        'retention': m.RetentionPolicy.objects.filter(organization=org).exists(),
        # A validated key, or web search turned Off on purpose.
        'web_search': (m.WebSearchKey.objects.filter(organization=org, state=m.WebSearchKey.State.ACTIVE).exists()
                       or m.WebSearchSetting.objects.filter(organization=org, enabled=False).exists()),
        'connectors': m.Connector.objects.filter(organization=org).exists(),
        'groups': m.Team.objects.filter(organization=org).exists(),
        'logo': m.CompanyLogo.objects.filter(organization=org).exists(),
        'skills': (m.TenantSkillRevision.objects.filter(organization=org, state__in=('published', 'retired')).exists()
                   or m.CompanyPlugin.objects.filter(organization=org).exists()),
    }
    if not managed_host:
        done.pop('managed_ai')  # This install turned the service off, so the Models page has no place to set it up.
    found = _added_setup()
    if found is not None:
        done.update(found.done(org, members))
    if not web_search.available():
        done.pop('web_search')
    return done


def _partial(organization, done):
    """What is already started for a step that is not done, in plain words."""
    from . import models as m
    org = organization
    found = _added_setup()
    started = found.partial(org, done) if found is not None else {}
    if not done.get('managed_ai', True) and 'managed_ai' not in started:
        has_managed_key = m.ModelProviderKey.objects.filter(
            organization=org,
            state=m.ModelProviderKey.State.ACTIVE,
            named_key__provider=m.ModelProviderKey.Provider.OPENAI,
            named_key__name='Dezk Managed AI',
            named_key__deleted_at__isnull=True,
        ).exists()
        managed_host = _managed_ai_host()
        has_disabled_endpoint = bool(managed_host) and any(
            (urlsplit(url).hostname or '').lower() == managed_host
            for url in m.ModelEndpoint.objects.filter(organization=org, removed=False, enabled=False)
            .values_list('base_url', flat=True)
        )
        if has_managed_key or has_disabled_endpoint:
            started['managed_ai'] = 'Your Dezk Managed AI key is saved. Finish enabling it in Models.'
    if not done.get('web_search', True) and m.WebSearchSetting.objects.filter(organization=org, enabled=True).exists():
        started['web_search'] = 'Web search is on, but it needs a valid key.'
    if not done.get('skills', True) and m.TenantSkillRevision.objects.filter(
            organization=org, state__in=('candidate', 'verified')).exists():
        started['skills'] = 'A skill is waiting to be published.'
    return started


def _may(current, held, step):
    """Whether this member may do the step: the same check its page makes."""
    security_admin = holds_any_role(current, ('security_admin',))
    allowed = {
        'model': C.MODELS in held, 'managed_ai': C.MODELS in held, 'invite_people': C.PEOPLE in held,
        'network_policy': C.NETWORK in held, 'retention': security_admin,
        'web_search': C.CATALOG in held, 'connectors': C.CATALOG in held, 'groups': C.GROUPS in held,
        'logo': security_admin, 'skills': C.CATALOG in held,
    }
    found = _added_setup()
    if found is not None:
        allowed.update(found.may(current, held))
    return allowed[step.key]


def _href(step):
    kind, target = step.link
    return f"{reverse('security')}#{target}" if kind == 'security' else f'#drawer=settings&tab={target}'


def summary(member):
    """The steps of the member's company, with their state for this member."""
    from .models import SetupStepEvent
    current = current_member(member)
    if current is None:
        raise ValidationError('Current company membership required.')
    organization = current.organization
    held = capabilities(current)
    events = list(SetupStepEvent.objects.filter(organization=organization).order_by('created_at')
                  .values_list('step', 'action'))
    marked = {step for step, action in events if action in ('completed', 'confirmed')}
    dismissed = {}
    for step, action in events:
        if action in ('dismissed', 'restored'):
            dismissed[step] = action == 'dismissed'
    done = _done(organization)
    seen = [key for key, value in done.items() if value and key not in marked]
    if seen:
        SetupStepEvent.objects.bulk_create([SetupStepEvent(organization=organization, step=key, action='completed')
                                            for key in seen])
    finished = {key for key in done if done[key] or key in marked}
    started = _partial(organization, {key: key in finished for key in done})
    rows = []
    for step in steps():
        if step.key not in done:
            continue
        state = ('done' if step.key in finished
                 else 'dismissed' if dismissed.get(step.key) and step.level != REQUIRED
                 else 'partial' if step.key in started else 'open')
        may = _may(current, held, step)
        external = step.external_href() if may and step.external_href else ''
        rows.append({'key': step.key, 'level': step.level, 'title': step.title, 'why': step.why,
                      'state': state, 'detail': started.get(step.key, '') if state == 'partial' else '',
                      'review': step.review, 'may': may,
                      'href': _href(step) if may else '', 'who': '' if may else step.who,
                      'security': step.link[0] == 'security',
                      'external_href': external,
                      'external_label': step.external_label if external else ''})
    count = sum(1 for row in rows if row['state'] in ('open', 'partial') and row['level'] != OPTIONAL and row['may'])
    main = [row for row in rows if row['level'] != OPTIONAL]
    return {'steps': rows, 'open': count, 'done': sum(1 for row in main if row['state'] == 'done'), 'total': len(main)}


@transaction.atomic
def act(member, key, action):
    """Dismiss, restore or confirm one step for the member's company, as that member."""
    from .models import Organization, SetupStepEvent
    step = next((item for item in steps() if item.key == key), None)
    if step is None or action not in ('dismiss', 'restore', 'confirm'):
        raise ValidationError('Unknown setup step or action.')
    current = current_member(member)
    if current is None or not _may(current, capabilities(current), step):
        raise ValidationError('You cannot change this setup step.')
    Organization.objects.select_for_update().filter(pk=current.organization_id).first()
    row = next((item for item in summary(current)['steps'] if item['key'] == key), None)
    if row is None:
        raise ValidationError('This setup step is not available.')
    if action == 'dismiss' and (step.level == REQUIRED or row['state'] not in ('open', 'partial')):
        raise ValidationError('This step cannot be dismissed.')
    if action == 'restore' and row['state'] != 'dismissed':
        raise ValidationError('This step is not dismissed.')
    if action == 'confirm' and (not step.review or row['state'] not in ('open', 'partial')):
        raise ValidationError('Only an open review step can be confirmed.')
    SetupStepEvent.objects.create(organization_id=current.organization_id, step=key, actor=current,
                                  action={'dismiss': 'dismissed', 'restore': 'restored', 'confirm': 'confirmed'}[action])
