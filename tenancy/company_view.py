"""Credential-free Company display data; POST handlers remain authoritative."""
from django.urls import reverse
from .capability_contract import Capability as C
from .capabilities import role_summaries, for_roles, labels
from .edition_features import offers_role
from .invitations import invitation_sign_in, pending_rows
from .models import Team


def company_snapshot(context, user):
    from .bootstrap_view import extended
    if not context['company_tabs']:
        return None
    member = context['selected']
    from .capabilities import capabilities
    permissions = context.get('company_capabilities')
    if permissions is None:
        permissions = capabilities(member)
    tabs = context['company_tabs']
    policy = context['hostname_policy']
    people = None
    if 'people' in context['company_tabs']:
        # An extension adds the entries of its own invitation choices at their places (the part 'people' of
        # tenancy.bootstrap_view.extended); the open edition has none.
        people = extended('people', dict(rows=[dict(row, protected_reason=(
            'Your membership is managed by another security administrator.' if row['id'] == str(member.pk)
            else 'A Company owner or Security administrator manages this protected membership.')
            if not row['editable'] else '') for row in context['people']],
            # A company on password and authenticator sign-in invites without a sign-in provider.
            roles=context['membership_roles'], invitations=context['provider_invitations'] or invitation_sign_in(
                member.organization) == 'password',
            # The sign-in that a default invitation link opens, so the form names it.
            invitation_sign_in=invitation_sign_in(member.organization),
            # Invitations that can still be accepted, which an administrator may revoke.
            pending=pending_rows(member.organization_id),
            # docs/editions.md: only the roles that this edition offers.
            role_capabilities={role: names for role, names in role_summaries().items() if offers_role(role)},
            can_manage_roles=(C.ROLES in permissions), can_manage_sizes=(C.SIZES in permissions),
            can_manage_groups=(C.SECURITY in permissions),
            groups=([{'id': str(team.pk), 'name': team.name}
                     for team in Team.objects.filter(organization=member.organization, active=True).order_by('name')]
                    if C.SECURITY in permissions else []),
            # An extension gives the addresses of its own People actions at their places (the part 'people_actions' of
            # tenancy.bootstrap_view.extended); the open edition has none.
            actions=extended('people_actions', dict(
                roles=reverse('people-roles'),ownership=reverse('people-ownership'), status=reverse('people-status'), invite=reverse('people-invite'),
                revoke_invitation=reverse('people-invitation-revoke'),
                size=reverse('people-computer-size'), default_size=reverse('company-computer-size'),
                reset_computer=reverse('people-computer-reset') if C.PEOPLE in permissions else ''),
                {'selected': member, 'company_capabilities': permissions}),
            # ADR 0139: the closed size catalog and the company default.
            sizes=dict(choices=context['computer_size']['choices'], default=context['computer_size']['default'],
                       applies=context['computer_size']['applies'])), {'selected': member})
        if not (C.ROLES in permissions):
            people['actions'].update(roles='',ownership='')
        known = labels()
        for row in people['rows']:
            row['capabilities']=[known[value] for value in sorted(for_roles(row['roles']))]
            # An extension adds the entries of its own features to the end of a row (the part 'people_card' of
            # tenancy.bootstrap_view.extended).
            row.update(extended('people_card', {}, {'selected': member, 'row': row}))
    # The Security page admits a member whose composed roles give the security
    # capability (role_query over security_admin, which includes company_owner),
    # so its links follow the same capability and never lead to a 404.
    security = reverse('security') if C.SECURITY in permissions else ''
    # An extension adds the notices of its own network setup to the card (the part 'company_network' of
    # tenancy.bootstrap_view.extended).
    from .bootstrap_view import extended
    network = extended('company_network', network_card(policy), context) if 'network' in tabs else None
    size = context['computer_size']
    # An extension adds the cards of its own features to the end (the part 'company_overview' of
    # tenancy.bootstrap_view.extended).
    return extended('company_overview', dict(company=member.organization.name, viewer=context['display_name'], email=user.email,
                role=member.get_role_display(),
                computer_size=size['own'] + (' (company default)' if size['own_default'] else ''),
                teams=context['policy_teams'],
                # ADR 0178 amendment 2026-10-21: each Overview card only for a viewer who has its tab.
                model=model_card(context['model_selection']) if 'models' in tabs else None,
                connectors=connector_cards(context['connector_endpoints']) if 'connectors' in tabs else None,
                network=network,
                people=people,
                # ADR 0102: security administrators manage sign-in on the Security page.
                security=security,
                # Every member sees the logo; its administrators
                # manage it on the Security page.
                logo=logo_url(context['company_logo']), logo_manage=f'{security}#logo' if security else ''),
        {'selected': member, 'security': security})


def logo_url(logo):
    """The member's own company logo address, versioned by its digest; '' without one."""
    return f"{reverse('company-logo')}?v={logo.sha256[:12]}" if logo is not None else ''


def model_card(record):
    """The company default model for the Overview card, in plain words: the endpoint's
    display name and whose key pays, with the entries of an extension's own model features
    (tenancy.bootstrap_view.extended); an empty name when there is no model.
    The model id, the provider kind, and the address stay on the Models tab."""
    from .bootstrap_view import extended
    if record is None or record.transport != 'endpoint' or record.endpoint is None:
        return extended('model_card', dict(name='', key_source=''), {'endpoint': None})
    endpoint = record.endpoint
    return extended('model_card', dict(name=endpoint.name, key_source='company' if endpoint.key_id is not None else ''),
                    {'endpoint': endpoint})


CONNECTOR_STATES = {'disabled': 'turned off', 'unavailable': 'not available for your company', 'none': 'not set up'}


def connector_cards(rows):
    """Each connector's name and audience, and a state only when it does not run; no address. An extension gives the
    state of a source of its own route (tenancy.edition_text)."""
    from .edition_text import text
    states = {**CONNECTOR_STATES, **text('connectors.route_states')}
    return [dict(name=row['label'], audience=row['audience'], state=states.get(row['source'], ''))
            for row in rows]


def network_card(policy):
    """When the current network policy was saved; an empty time when none is saved."""
    return dict(saved_at=policy.created_at.isoformat() if policy else '')
