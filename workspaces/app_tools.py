"""Inbound app requests as guest-called host tools (ADR 0138).

The model sees ``app.publish``, ``app.list`` and ``page.publish``, which only asks the
member to confirm publishing a shown interactive page and records nothing. The host executes
each one as a content effect of the admitted turn, so the request is bound to the
tenant, subject, bot, and run that the dispatch grant names, never to anything the
model supplied. Every call is reviewed under the ``automation`` class.

A request creates one pending app that only the member approves on the platform's
page. It publishes nothing now. After the member approves and shares the app with
anyone with the link, ``app.list`` carries that public link; no other result
carries a link, and a private or company app has none.
"""
import json

from .app_contract import BOT_REFUSALS, bot_answer_checked, bot_list_checked, bot_request_checked, bot_run_checked
from .errors import ProviderDenied

RESULT_LIMIT = 8 * 1024
# Owner choice 2026-11-02: page.publish asks the member to publish an interactive page
# that this agent showed. It records and publishes nothing; the chat shows that page's Publish
# confirmation, and only the member's confirmation publishes it (ADR 0224). Claude Haiku 5.5 wrote a
# server and called app.publish for a page although descriptions and the skill said not to.
PAGE_SUFFIX = '.page.json'
PAGE_PATH_LIMIT = 512
WORKSPACE_HOME = '/run/workspace/home/'
PAGE_REQUEST_GUIDANCE = ('Nothing is published yet. Tell the user that the Publish confirmation for this page is '
                         'under your reply and that anyone with the link can open it after they confirm. If no '
                         'confirmation appears, publishing is off for their company or the page was not shown in '
                         'this conversation.')

# Haiku 5.5 read app.list, said that the app needed approval and called the list again (live run, 2026-11-06).
RUN_GUIDANCE = ('Done. The app opens beside the chat by itself; if it does not, the member can press Open under your '
                'reply. Nothing else is needed: no approval, no link. Do not call app.list or wait.')

# app.run refused with a bare `{"refused": "not-allowed"}` on a fresh Community install, where apps are off.
# GPT-6 Luna called it again with other names, then tried process_manage, file_undo and terminal servers for about
# 140 steps, and its answer did not say that the app was unavailable, although project-plan said what to do. Each
# refusal now says what it means, that it does not change in this turn, and what to do instead. The words are the
# same for each skill and each model.
RUN_REFUSAL_GUIDANCE = {
    'not-allowed': ("Apps are off for this member's company or group, so no app can start for them, and that does "
                    'not change in this turn. Do not call app.run or app.publish again, and do not start the app '
                    'another way, such as a server from the terminal. Tell the member in one sentence that the app '
                    'is not available because apps are off, and give the result another way, for example show its '
                    'file with file.show.'),
    'too-many': ('The member already has the most apps that can run. Do not call app.run again in this turn. Tell '
                 'the member that they can stop an app that they do not need, and then ask again.'),
    'unavailable': ('Apps are not available now, and that does not change in this turn. Do not call app.run again or '
                    'start the app another way. Tell the member in one sentence, and give the result another way, '
                    'for example show its file with file.show.'),
}

RUN_PROPERTIES = {
    'name': {'type': 'string', 'description': 'A short display name, at most 64 characters.'},
    'port': {'type': 'integer', 'description': 'The TCP port the app listens on, 1024 to 65535.'},
    'command': {'type': 'array', 'items': {'type': 'string'},
                'description': 'The program and its arguments, for example ["python3", "app.py"].'},
    'cwd': {'type': 'string', 'description': 'The folder to start in, relative to the home folder; '
                                             'empty for the home folder.'},
}

DECLARATIONS = {
    'app.run': {
        'description': (
            'Run an http app you built in this workspace, for the member alone. This is the default for an app '
            'that the member asked for. Nothing is shared and no approval is needed: the app opens beside the chat by itself, '
            'with an Open button under your reply as a fallback, and only the member can open it. The app must listen on 127.0.0.1 or 0.0.0.0 at '
            'the given port. Give the exact command that starts it as a list of arguments (no shell) and the '
            'folder to start it in, relative to the home folder. Use relative links only. Use app.publish only '
            'when the member asks to share it with other people. Give owner_only true when a skill\'s arguments '
            'say so; the member can then never share the app.'),
        'properties': {**RUN_PROPERTIES, 'owner_only': {
            'type': 'boolean', 'description': 'True for an app that must open only for the member, for example '
                                              'one that edits private member files. Leave it out otherwise.'}},
        'required': ['name', 'port', 'command', 'cwd']},
    'app.publish': {
        'description': (
            'Ask the user to share an http app you built in this workspace with other people, at a link for '
            'company members or anyone. For an app only the member will use, call app.run instead. The app must listen on 127.0.0.1 or 0.0.0.0 at the given port. Give the '
            'exact command that starts it as a list of arguments (no shell) and the folder to start it in, '
            'relative to the home folder; the command runs again whenever the workspace wakes for a request. '
            'Pages are served under a path prefix in a sandbox: use relative links only, and do not rely on '
            'cookies or browser storage. The call creates a request; it publishes nothing now and the result '
            'state is pending. The user approves or declines it from a card shown under your reply in this '
            'conversation, so tell them it is waiting for their approval below; do not paste approve_url. '
            'A result with a refused field names a closed reason why no request was created. Not for an '
            'interactive page (a .page.json file shown with file.show): it needs no server; call page.publish '
            'with its path instead.'),
        'properties': {
            'name': {'type': 'string', 'description': 'A short display name, at most 64 characters.'},
            'port': {'type': 'integer', 'description': 'The TCP port the app listens on, 1024 to 65535.'},
            'command': {'type': 'array', 'items': {'type': 'string'},
                        'description': 'The program and its arguments, for example ["python3", "app.py"].'},
            'cwd': {'type': 'string', 'description': 'The folder to start in, relative to the home folder; '
                                                     'empty for the home folder.'},
        },
        'required': ['name', 'port', 'command', 'cwd']},
    'page.publish': {
        'description': (
            'Ask the user to publish an interactive page (a .page.json file that you showed with file.show in this '
            'conversation) at a public link. Use it when the user asks to publish, share or get a link for a page. '
            'It publishes nothing: the chat shows the Publish confirmation for that page, and only the user '
            'confirms. The page needs no server; do not write one or call app.publish for it.'),
        'properties': {
            'path': {'type': 'string', 'description': 'The .page.json path you showed, relative to the home folder '
                                                      'or under /run/workspace/home/.'},
        },
        'required': ['path']},
    'app.list': {
        'description': ("List this user's app requests and apps with their identifiers, names, ports and states "
                        '(pending, active, paused, stopped). An active app that anyone with the link can open '
                        'also has its public link.'),
        'properties': {}, 'required': []},
}


def _declaration(name, spec):
    return {'type': 'function', 'function': {
        'name': name, 'description': spec['description'],
        'parameters': {'type': 'object', 'properties': spec['properties'], 'required': spec['required'],
                       'additionalProperties': False}}}


def _encode(result):
    encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    if len(encoded.encode('utf-8')) > RESULT_LIMIT:
        raise ProviderDenied('App tool result too large.')
    return encoded


# In a live run an agent ran `python3 -m http.server` in a page's folder, so the app listed every file
# there (2026-11-15). An app serves its own pages; a file server is refused. An application guard only: the
# command is the agent's text, and a script it writes can still serve any file of the computer.
PYTHON_FILE_SERVERS = ('http.server', 'SimpleHTTPServer')
FILE_SERVER_GUIDANCE = ('A file server shows every file of its folder as a list, so app.run does not start one. '
                        'Show a .page.json with file.show, or start the app that a skill names with its arguments.')


def _file_server(command):
    """Whether the command starts a generic file server, such as `python3 -m http.server`."""
    words = [word.rsplit('/', 1)[-1] for word in command]
    for index, word in enumerate(words):
        following = words[index + 1:index + 2]
        if (word == '-m' and following and following[0] in PYTHON_FILE_SERVERS
                or word.startswith('-m') and word[2:] in PYTHON_FILE_SERVERS
                or word in ('http-server', 'serve') and index <= 1
                or word == 'busybox' and following == ['httpd']
                or word.startswith('php') and following == ['-S']
                or word.startswith('ruby') and following == ['-run']):
            return True
    return False


def _wrong_arguments(name):
    """Sonnet 5.5 found app.run with tool_search and called it with no arguments (live run, 2026-11-09).
    The refusal names the arguments, so the model can correct the call."""
    return {'refused': 'invalid-arguments',
            'guidance': f"Call {name} again with exactly these arguments: "
                        + ', '.join(sorted(DECLARATIONS[name]['required']))
                        + '. A skill helper that prints arguments for app.run gives them; tool_describe gives their form.'}


class AppToolExecutor:
    """Run-bound execution: ``content(grant, action, **values)`` is the worker session's
    content effect call, which binds the run and rechecks its grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('App tool content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('App tool binding denied.') from exc
        if name not in DECLARATIONS or not isinstance(arguments, dict):
            raise ProviderDenied('Unknown app tool.')
        # Only app.run has an optional argument, owner_only.
        if not set(DECLARATIONS[name]['required']) <= set(arguments) <= set(DECLARATIONS[name]['properties']):
            return _encode(_wrong_arguments(name))
        if name == 'app.publish':
            try:
                values = bot_request_checked(arguments['name'], arguments['port'], arguments['command'],
                                             arguments['cwd'])
            except ProviderDenied:
                return _encode(_wrong_arguments(name))
            if _file_server(values[2]):
                return _encode({'refused': 'invalid-arguments', 'guidance': FILE_SERVER_GUIDANCE})
            result = self.content(
                grant, 'app.propose', **dict(zip(('name', 'port', 'command', 'cwd'), values, strict=True)))
            try:
                result = bot_answer_checked(result)
            except ProviderDenied:
                raise ProviderDenied('Invalid app request result.') from None
            if 'refused' in result and result['refused'] not in BOT_REFUSALS:
                raise ProviderDenied('Invalid app request result.')
        elif name == 'app.run':
            try:
                values = bot_request_checked(arguments['name'], arguments['port'], arguments['command'],
                                             arguments['cwd'])
            except ProviderDenied:
                return _encode(_wrong_arguments(name))
            if _file_server(values[2]):
                return _encode({'refused': 'invalid-arguments', 'guidance': FILE_SERVER_GUIDANCE})
            owner_only = arguments.get('owner_only', False)
            if type(owner_only) is not bool:
                return _encode(_wrong_arguments(name))
            result = self.content(
                grant, 'app.run', **dict(zip(('name', 'port', 'command', 'cwd'), values, strict=True)),
                owner_only=owner_only)
            try:
                result = bot_run_checked(result)
            except ProviderDenied:
                raise ProviderDenied('Invalid app run result.') from None
            if 'refused' not in result:
                result = {**result, 'guidance': RUN_GUIDANCE}
            elif result['refused'] in RUN_REFUSAL_GUIDANCE:
                result = {**result, 'guidance': RUN_REFUSAL_GUIDANCE[result['refused']]}
            else:
                result = _wrong_arguments(name)
        elif name == 'page.publish':
            path = arguments['path']
            if type(path) is str and path.startswith(WORKSPACE_HOME):
                path = path[len(WORKSPACE_HOME):]
            if (type(path) is not str or not path.endswith(PAGE_SUFFIX) or len(path) > PAGE_PATH_LIMIT
                    or not path.isprintable() or '\\' in path
                    or any(part in ('', '.', '..') for part in path.split('/'))):
                return _encode({'refused': 'invalid-arguments',
                                'guidance': 'Give the .page.json path that you showed with file.show.'})
            result = {'state': 'awaiting_user', 'path': path, 'guidance': PAGE_REQUEST_GUIDANCE}
        else:
            try:
                result = bot_list_checked(self.content(grant, 'app.list'))
            except ProviderDenied:
                raise ProviderDenied('Invalid app list.') from None
        return _encode(result)


def app_host_tools(executor):
    """The closed host tool table for the ModelBroker: reviewed automation, guest-called."""
    if not isinstance(executor, AppToolExecutor):
        raise ProviderDenied('App tool executor unavailable.')
    return {name: {'declaration': _declaration(name, spec), 'execute': executor.execute,
                   'action_class': 'automation', 'execution': 'guest-called'}
            for name, spec in DECLARATIONS.items()}
