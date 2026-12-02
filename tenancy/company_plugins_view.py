"""Display-only company plugin library bootstrap."""
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from .people import display_name


def company_plugins_snapshot(context, member):
    """Display-only plugin library bootstrap (ADR 0096) in the Skills tab."""
    import json
    from .company_plugins import HOOKS, audience_names as plugin_audience_names, current_company_plugins
    from .models import CompanyPlugin
    if 'skills' not in context['company_tabs'] or member is None:
        return None
    rows = []
    for record in current_company_plugins(member.organization):
        rows.append({'name': record.name, 'version': record.version, 'description': record.description,
                     'revision': record.revision, 'enabled': record.enabled, 'digest': record.digest[:12],
                     'scan_verdict': record.scan_verdict, 'acknowledged': record.acknowledged,
                     'findings': [f"{item['severity']} {item['id']} in {item['file']}" for item in record.scan_findings[:10]],
                     'files': sorted(record.files),
                     'tools': [{'name': tool['name'], 'action_class': tool['action_class']} for tool in record.tools],
                     'tools_json': json.dumps(record.tools, indent=1), 'hooks': list(record.hooks),
                     'audience': 'Everyone' if record.audience == CompanyPlugin.EVERYONE else ', '.join(plugin_audience_names(record)),
                     'audience_value': 'everyone' if record.audience == CompanyPlugin.EVERYONE else 'teams',
                     'team_ids': record.team_ids,
                     'registered': f"{timezone.localtime(record.created_at):%b %d, %H:%M %Z} by "
                                   + display_name(record.created_by.user),
                     'enable': reverse('company-plugin-enable', args=[record.name]),
                     'update': reverse('company-plugin-update', args=[record.name])})
    return dict(company=context['selected'].organization.name, rows=rows, add=reverse('company-plugin-add'),
                teams=context['connector_teams'], hooks=list(HOOKS), scanner=bool(settings.SKILL_HUB))
