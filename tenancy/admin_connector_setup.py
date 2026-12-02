"""The first steps of a remote MCP server, as proposals of the Admin assistant.

Each step calls the function that the Admin page calls, so it has the same checks. A person
confirms each one. A server that is not on the platform network, and a token, stay on the page.
Application guards, not boundaries.
"""
from django.core.exceptions import ValidationError

from .admin_commands import Action, AdminCommandError, Failure, digest
from .models import Connector


def _direct(member, label, revision):
    from .admin_setup_helpers import connector
    record = connector(member, label, revision)
    if record.kind != 'mcp' or record.route != Connector.Route.DIRECT_HOST or record.allow_private:
        from .edition_text import text
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, text('admin.connector_page'))
    return record


def setup_preview(member, action, call):
    from .admin_command_service import _audience_view
    from .connector_endpoints import current_connector
    from .teams import audience_team_ids
    changes = call.arguments['changes']
    if action is not Action.REGISTER_CONNECTOR:
        record = _direct(member, call.arguments['target'], call.arguments['expected_revision'])
        target, state = {'name': f'connector {record.label}'}, {'connector': record.label, 'revision': record.revision}
        return digest(state), {'target': target, 'after': {'origin': record.origin},
            'warning': 'This contacts the server. It turns on no tool.',
            'consequence': 'The tool list shows on the Connectors tab. Choose the tools in a later step.'}
    current = current_connector(member.organization, changes['label'])
    if current is not None and not current.removed:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'This label is in use. Choose another label, or change the server on the Connectors tab.')
    audience = changes['audience']
    if audience != 'everyone':
        try:
            audience = audience_team_ids(member.organization_id, audience, carried=())
        except ValidationError as error:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, error.messages[0]) from None
    authentication = dict(Connector.CredentialMode.choices)[changes['credential_mode']]
    return digest({'register': changes['label'], 'revision': current.revision if current else 0}), {
        'target': {'name': f'connector {changes["label"]}'},
        'after': {'origin': changes['origin'], 'path': changes['path'] or '/mcp', 'authentication': authentication,
                  'audience_names': _audience_view(member.organization_id, audience)['audience_names']},
        'warning': 'Check the origin. Member credentials go to this server.',
        'consequence': 'The server has no tools until its tools are discovered and chosen.'}


def apply_setup(member, action, arguments):
    from .connector_endpoints import discover_connector, register_connector
    if action is Action.REGISTER_CONNECTOR:
        changes = arguments['changes']
        record = register_connector(member, label=changes['label'], origin=changes['origin'], path=changes['path'],
                                    credential_mode=changes['credential_mode'], audience=changes['audience'],
                                    enabled=True, route=Connector.Route.DIRECT_HOST)
        return {'saved_revision': record.revision, 'label': record.label, 'publication': 'pending'}
    record = _direct(member, arguments['target'], arguments['expected_revision'])
    # The assistant's discovery turns no tool on; a later proposal does.
    record, summary = discover_connector(member, record, enable_defaults=False)
    return {'saved_revision': record.revision, 'tools': summary['tools'], 'suspended': summary['suspended'],
            'publication': 'pending'}
