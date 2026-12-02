"""Display-only catalog bootstrap; existing POST handlers authorize every action."""
from django.urls import reverse
from django.utils import timezone

from workspaces.extensions import contribute

from .people import display_name


def _not_routed(record=None):
    """A connector route that no extension serves (``connector.route``) is not available and not testable."""
    return False


def connector_catalog_snapshot(context):
    from workspaces.extensions import around
    routed = around('connector.route', _not_routed)
    if 'connectors' not in context['company_tabs']:
        return None
    rows = []
    for item in context['connector_endpoints']:
        record, test = item['registration'], item['last_test']
        row = {key: item[key] for key in ('label', 'kind', 'kind_label', 'source', 'origin', 'path',
               'audience', 'credential_mode', 'operations', 'tools', 'discovered', 'form', 'test_text', 'route')}
        row['revision'] = record.revision if record else None
        row['enabled'] = record.enabled if record else None
        row['registered'] = (f"{timezone.localtime(record.created_at):%b %d, %H:%M %Z} by "
                             + display_name(record.created_by.user)) if record else ''
        row['test_outcome'] = test.outcome if test else ''
        row['tested'] = (f"{test.origin} · {timezone.localtime(test.tested_at):%b %d, %H:%M %Z} by "
                         + display_name(test.tested_by.user)) if test else ''
        row['actions'] = dict(enable=reverse('connector-enable', args=[item['label']]) if record else None,
                              discover=reverse('connector-discover', args=[item['label']]) if record and item['kind'] == 'mcp' else None,
                              operations=reverse('connector-operations', args=[item['label']]) if record and item['kind'] == 'mcp' else None,
                              remove=reverse('connector-remove', args=[item['label']]) if record and item['kind'] == 'mcp' else None)
        # An extension may add sections to a connector card, and the test of a route that it serves
        # (``connector.card``); it reads its own entries of the page context.
        row.update(contribute('connector.card', record=record, context=context,
                              route=row['route'], label=item['label'], test=test, member=context['selected']))
        rows.append(row)
    # An extension may add fields of its own routes (the part 'connector_catalog' of tenancy.bootstrap_view.extended).
    from .bootstrap_view import extended
    return extended('connector_catalog', dict(company=context['selected'].organization.name, rows=rows,
                update=reverse('connector-endpoint-update'), test=reverse('connector-endpoint-test'),
                # The page reads the catalog again after a change made outside it.
                refresh=reverse('settings-panel-data', args=['connectors']),
                teams=context['connector_teams'], trust_stores=context['trust_stores'],
                credential_modes=context['connector_credential_modes'],
                private_offered=context['private_origin_offered'] or routed(),
                direct_private_offered=context['private_origin_offered'],
                web_search=web_search_snapshot(context['selected']),
                result=context.get('connector_result')), context)


def web_search_snapshot(member):
    """ADR 0080: the web search card, only where this deployment runs web search."""
    from . import web_search
    if not web_search.available():
        return None
    return {**web_search.page_state(member),
            'actions': {'save': reverse('web-search-save'), 'key': reverse('web-search-key'),
                        'remove': reverse('web-search-key-remove'), 'test': reverse('web-search-key-test')}}
