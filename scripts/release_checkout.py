#!/usr/bin/env python3
"""The live checkout of one release (ADR 0268, Pass 1).

The agent run signs in to one test company on an install, and it runs a short fixed list of
checks through the real product. Each check reads its result from the product's own records.
A model's words are not evidence that a tool ran.

  python scripts/release_checkout.py --access ACCESS.json [--bot ID --second-bot ID] \\
      [--only CHECK,...] [--skills NAMES|all]
      [--report REPORT.json] [--public-skills-check] [--public-skill-install-check]

It runs on an install of either edition with the same open checks; ACCESS.json
names the origin. Without --bot and --second-bot it uses the agents named Checkout one and Checkout two, and it
makes them the first time. An installed extension can add checks through the named part `checkout`
(:func:`release_extension`); without one the checkout runs these checks with the test connector
:class:`OpenConnector`.
The files check attaches a generated file, and it reads back the file the agent's computer wrote.
The catalog check reads each listed platform skill by name: the host must record
a skill read whose result holds the skill's own front matter, and the answer must give its version.
It shows that each skill reaches agents on this release, not that the model follows it. `--skills`
names the skills; `all` is every platform seed in this checkout; the default is CATALOG_SKILLS.
The workflows check replays two conversations of members: a request that a selected
skill's keywords load, then a follow-up that asks whether the agent used the skill. The host must record the skill
read and a run of its helper, and the follow-up must not deny that the agent used the skill.
The long check is not in the default set: one turn reads 12 long public pages from a 5,000-character prompt,
then 40 short turns end with a question about the first; it shows that long turns and conversations finish.
The mcp check approves one call of the test connector's tool, and the admin check denies one; the host's records
decide both. The checks add the test connector when the member is an admin. For a plain member, an admin adds it
for everyone first. In the open edition the two checks call a third-party server, so they run only with
`--public-mcp-check`; without it they are skipped, and a skipped check does not fail the run.

With `--public-skills-check`, the skills check also searches the public skill hub for `google`.
An unavailable hub or a search with no named results fails the check.
Separately, `--public-skill-install-check` installs googleworkspace/cli's `gws-gmail-read` in a disposable test computer.
It verifies the install receipt and reads the skill file back. It does not connect to Gmail.

ACCESS.json holds `origin`, `username`, `password` and `totp_secret` of a test member on the
password and authenticator app policy (ADR 0245, ADR 0094 amendment of 2026-11-07). The script
signs in with the password and a code from the secret. It can hold `session` instead, a session
of a member who signed in another way. Keep the file mode 600. This script prints no credential.

Use a test company only. The script approves one card, in its own fresh conversation, and it
uses no customer data. It is a process check, not a qualification or a security test.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_skills_hub_live import TERMINAL, chat  # noqa: E402

ROOM_TIMEOUT = 120
# A workflow request makes a plan or a list with its helper, so it takes more steps than the other checks. On a
# fresh Community install a correct project-plan turn on GPT-6 Luna took 258.6 s; the same turn took 55 s
# on an upgraded install, and 61 to 92 s in an earlier check. The first request of each workflow waits this long, so a slow
# but correct turn passes; a turn that loops is still bound by the host's own turn limits.
WORKFLOW_SECONDS = 300
AGENT_NAMES = ('Checkout one', 'Checkout two')
PUBLIC_GMAIL_SKILL = 'gws-gmail-read'
PUBLIC_GMAIL_IDENTIFIER = 'skills-sh/googleworkspace/cli/gws-gmail-read'
# A one-time routine runs at least 60 s after it is made, and the host looks for due runs every 5 s.
# The lag is to the run's finish, so it holds the turn's own time.
ROUTINE_WAIT = 240
ROUTINE_LAG = 120


def release_extension():
    """The part of this checkout that an installed extension gives (the named part ``checkout``), or None. The part
    has ``release_checks()``, its checks by name in run order, each called with the Checkout and this module;
    ``connector(tools)``, the test connector of the mcp and admin checks; and
    ``recorded(checkout, tools, conversation, text, marker)``, the text that the admin check adds."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from workspaces.extensions import provided
    return provided('checkout')


EXTENSION = release_extension()
EXTENSION_CHECKS = {} if EXTENSION is None else EXTENSION.release_checks()
CHECKS = ('chat', 'rooms', 'room_routine', 'routines', 'files', 'skills', 'catalog', 'workflows', 'mcp', 'admin',
          *EXTENSION_CHECKS, 'room_watch', 'room_quote', 'long')
# room_watch waits for two routine cycles of 5 minutes, and room_quote runs eight paid turns, so a run names
# them with --only.
DEFAULT_CHECKS = tuple(name for name in CHECKS if name not in ('room_watch', 'room_quote', 'long'))
# The long check (owner, 2026-11-18: "better testing of really long prompts and long conversations").
# A prompt of about 5,000 characters asks for LONG_PAGES long public pages in one turn, and LONG_TURNS short
# turns then ask for a code from the first one. It takes several minutes, so a run names it with --only.
LONG_PAGES = ('Foreign_exchange_market', 'Stock_exchange', 'Central_bank', 'Bond_market', 'Derivative_(finance)',
              'Cryptocurrency', 'High-frequency_trading', 'Market_maker', 'Clearing_(finance)', 'Settlement_(finance)',
              'Electronic_trading_platform', 'Financial_regulation')
LONG_TURNS = 40
# room_watch: two agents' routines repeat at the shortest room interval (ADR 0254).
WATCH_EVERY = 300
WATCH_WAIT = 420
# The catalog check's default list: the skills that build the product's own pages and apps, and the most used
# business skills. The full set (`--skills all`) is a longer, paid run for a skill change or a weekly check.
CATALOG_SKILLS = ('agent-todo', 'project-plan', 'dashboard', 'build-and-share-app', 'create-and-deliver-documents',
                  'data-analysis-2d', 'interactive-charts', 'web-research', 'inbox-triage', 'meeting-prep')
SEEDS = Path(__file__).resolve().parent / 'platform_skill_seeds'


# The button that approves a waiting call: Allow once on a connector tool's card, Approve on an extension's write.
ALLOW = re.compile(r'^(Allow once|Approve)$')


class CheckFailed(RuntimeError):
    """One check found another result. The text names what it saw."""


class Skipped(Exception):
    """A check that this run does not do. The text says why; the run can still pass."""


class OpenConnector:
    """The test connector of the mcp and admin checks in the open edition: a public MCP server that needs no
    sign-in and no member key, which the open edition offers (docs/community-install.md). The checkout gives it no
    credential and changes no setting.

    The operator's consent: the checkout calls this third-party server and adds a company connector only with
    ``--public-mcp-check`` (``enabled``); without it, the mcp and admin checks are skipped. A connector that the
    checkout added is removed after each check, also after a failure (:meth:`release`); a connector of that label
    that was in place before the run stays. The report names the server.

    The call takes the normal path. The host's connector route calls the server under the public egress profile of
    ADR 0051, which refuses loopback, private and metadata addresses. Discovery gives a tool that the server does not
    mark read-only the write class, so each call waits for the member's approval of its exact arguments
    (ADR 0127 amendment). The server's tools have no read-only mark, so the mcp check approves one call and the admin
    check denies one. The host's record of the call's result decides each check. The server's own behaviour is not
    verified."""

    label = 'checkout-wiki'
    origin = 'https://mcp.deepwiki.com'
    path = '/mcp'
    tool = 'read_wiki_structure'
    repository = 'modelcontextprotocol/python-sdk'
    approved = 'an approved tool call returned its result'
    unrecorded = ''  # What the mcp check found no result with.

    def __init__(self, enabled=False):
        self.enabled, self.added = enabled, False

    def request(self, marker):
        return (f'Use the {self.label} connector {self.tool} tool with repoName {self.repository}. '
                f'Then reply with {marker} and the first page title that it lists.')

    def returned(self, result, marker):
        """Whether ``result`` is the tool's own answer: the server names the repository in its page list."""
        return f'Available pages for {self.repository}' in result

    def ran(self, result, marker):
        """Whether the result of a denied call shows that it ran."""
        return self.returned(result, marker)

    def ready(self, checkout):
        """The connector of the test company, with its tool discovered and on. It stays between runs. An admin adds
        it; a plain member uses the connector that an admin added for everyone."""
        if not self.enabled:
            raise Skipped(f'it calls the third-party server {self.origin}{self.path}; give --public-mcp-check to run it')
        self.added = False
        try:
            row = checkout._connector(self.label)
        except Exception as error:
            if 'HTTP 404' not in str(error):
                raise
            return None
        if row is None:
            checkout.form('/company/connector-endpoint', {
                'label': self.label, 'kind': 'mcp', 'origin': self.origin, 'path': self.path,
                'credential_mode': 'none', 'enabled': 'on', 'audience': 'everyone'})
            row = checkout._connector(self.label)
            self.added = row is not None
        if row is None:
            raise CheckFailed(f'the {self.label} connector was not added')
        if self.tool not in (row.get('operations') or []):
            # Discovery turns on each new tool with its default class.
            answer = checkout.form(row['actions']['discover'], {})
            row = checkout._connector(self.label)
            if row is None or self.tool not in (row.get('operations') or []):
                raise CheckFailed(f'discovery did not turn on {self.tool}: HTTP {answer["status"]} '
                                  f'{answer["text"][:80]}')
        return row

    def sign_in(self, checkout):
        """The server needs no sign-in."""

    def release(self, checkout):
        """Remove the connector that :meth:`ready` added; one that was in place before stays. The text for the
        report names the server and what happened to the connector."""
        server = f'; server {self.origin}{self.path}'
        if not self.added:
            return server + f'; the {self.label} connector was in place before and stays'
        self.added = False
        try:
            row = checkout._connector(self.label)
            answer = checkout.form(row['actions']['remove'], {}) if row is not None else None
            removed = answer is None or json.loads(answer['text'] or '{}').get('result', {}).get('ok') is True
        except Exception as error:  # noqa: BLE001 - the report says that the connector stays
            return server + f'; the checkout added {self.label} and could not remove it: {str(error)[:60]}'
        if not removed:
            return server + f'; the checkout added {self.label} and could not remove it: HTTP {answer["status"]}'
        return server + f'; the checkout added {self.label} and removed it'


def test_connector(tools, public_mcp=False):
    """The test connector of the mcp and admin checks: the extension's, or the open one, which runs only with the
    operator's ``--public-mcp-check``."""
    return OpenConnector(public_mcp) if EXTENSION is None else EXTENSION.connector(tools)


def held_back(turn):
    """How many entries of the turn history held back. A turn keeps its first and last entries and holds
    back the middle (conversations.py `ACTION_HISTORY_LIMIT`, 64); the reply bound can hold back more."""
    return (turn.get('actions_omitted') or 0) + (1 if turn.get('display_cut') else 0)


def _kept(calls, turn, needed):
    """``calls`` of a turn whose entries were held back, only when ``needed(calls)`` holds: then an entry
    that was held back cannot change the result. A check that looks for a call that must not have run gives no
    ``needed``, and each held-back entry fails it."""
    if held_back(turn) and (needed is None or not needed(calls)):
        raise CheckFailed('the turn history was cut, so its tool calls cannot be read')
    return calls


def tool_calls(turn, needed=None):
    """The tools that the host saw this turn use, each with the result text that the host recorded.

    History gives each entry as `call_id` and `text`, and it cuts `text` at 1024 characters
    (conversations.py `action_summary`). A turn whose entries were held back proves nothing, unless the kept
    entries already give what the check needs (``needed``, :func:`_kept`)."""
    actions = turn.get('actions') or []
    rows = [row for row in (actions.get('items', []) if isinstance(actions, dict) else actions)
            if row.get('origin') == 'host-observed']
    results = {row.get('call_id'): str(row.get('text') or '') for row in rows if row.get('type') == 'tool_result'}
    return _kept([(row.get('name') or '', results.get(row.get('call_id'), '')) for row in rows
                  if row.get('type') == 'tool_call'], turn, needed)


def audited_calls(turn, needed=None):
    """The host-observed tool calls of a turn, with their arguments. With ``needed``, a turn whose entries
    were held back fails unless the kept calls give what the check needs."""
    actions = turn.get('actions') or []
    rows = actions.get('items', []) if isinstance(actions, dict) else actions
    calls = [(row.get('name') or '', str(row.get('text') or '')) for row in rows
             if row.get('origin') == 'host-observed' and row.get('type') == 'tool_call']
    return calls if needed is None else _kept(calls, turn, needed)


def note_saved(turn, failure):
    """A ``memory`` call of the turn that the host reports as saved; else ``failure``, with the tool's
    own answer, which names a full note."""
    # The host records the memory call, and the result comes back as the guest-declared answer to it.
    actions = turn.get('actions') or []
    rows = actions.get('items', []) if isinstance(actions, dict) else actions
    calls = {row.get('call_id') for row in rows if row.get('type') == 'tool_call' and row.get('name') == 'memory'}
    results = [str(row.get('text') or '') for row in rows if row.get('type') == 'tool_result' and row.get('call_id') in calls]
    if not any(re.search(r'"success"\s*:\s*true', text) for text in results):
        raise CheckFailed(f'{failure}; ' + (f'the memory tool said: {results[-1][:160]!r}' if results else
                                            f'it called no memory tool and said: {"".join(turn.get("chunks", []))[:120]!r}'))


def answered(turn, marker):
    return turn.get('outcome') == 'completed' and marker in ''.join(turn.get('chunks', []))


def called(turn, fragment):
    """Whether the host saw a tool whose name holds `fragment`."""
    return any(fragment in name for name, _ in tool_calls(turn))


def room_answers(posts, bots, marker):
    """The asked agents that have a posted answer with `marker`; a post names its agent as its room author."""
    return {post.get('author') for post in posts
            if post.get('author_kind') == 'bot' and post.get('author') in bots and marker in (post.get('text') or '')}


def test_agents(page):
    """The test company's two checkout agents, made once with the member's own action and kept between runs."""
    missing = [name for name in AGENT_NAMES if name not in {row['name'] for row in chat(page, 'bots', {})}]
    for name in missing:
        chat(page, 'bot_create', {'name': name, 'instructions': 'A test agent for the release checkout.'})
    if missing:
        # The page lists the agents it loaded with.
        page.reload()
        page.wait_for_selector('#chat-text', timeout=60000)
    named = {row['name']: row['id'] for row in chat(page, 'bots', {})}
    return [named[name] for name in AGENT_NAMES]


def running_release(page):
    """The release that serves the page: the About box's build facts."""
    build = page.evaluate("async () => (await (await fetch('/api/bootstrap', "
                          "{headers: {Accept: 'application/json'}})).json()).about.build")
    return {'commit': build.get('commit', ''), 'version': build.get('version', ''), 'build': build.get('build', '')}


def unverified(turn):
    """The host's answer check is model-dependent; the tool records decide the check, and the mark is reported."""
    return '; the host marked the answer unverified' if turn.get('outcome') == 'unverified' else ''


def summary(results):
    """One line for each check, and whether the whole run passed."""
    lines = [f"{'skip' if item.get('skipped') else 'pass' if item['passed'] else 'FAIL'}  {item['check']:<8} {item['seconds']:>4}s  {item['detail']}"
             for item in results]
    return lines, bool(results) and all(item['passed'] for item in results)


class Checkout:
    def __init__(self, driver, *, bot, second_bot, timeout, public_mcp=False, public_skills=False, public_skill_install=False):
        self.driver, self.page = driver, driver.page
        self.bot, self.second_bot, self.timeout = bot, second_bot, timeout
        self.skills = list(CATALOG_SKILLS)
        self.public_skills = public_skills
        self.public_skill_install = public_skill_install
        self.connector = test_connector(sys.modules[__name__], public_mcp)

    # --- the product's own calls ------------------------------------------

    def form(self, path, fields):
        """One page action, as the page sends it, with the member's session."""
        return self.page.evaluate('''async ([path, fields]) => {
          const body = new URLSearchParams(fields);
          body.set('csrfmiddlewaretoken', document.querySelector('#csrf-source input').value);
          const response = await fetch(path, {method: 'POST', credentials: 'same-origin', body,
            headers: {Accept: 'application/json'}});
          return {status: response.status, text: await response.text()};
        }''', [path, fields])

    def agent_name(self, bot):
        """The member's name for one of their agents, for a prompt that names it."""
        listed = chat(self.page, 'bots', {})
        items = listed.get('bots', []) if isinstance(listed, dict) else listed
        return next((item.get('name') for item in items if item.get('id') == bot), None) or AGENT_NAMES[1]

    def read(self, path):
        return self.page.evaluate('''async path => {
          const response = await fetch(path, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
          if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
          return response.json();
        }''', path)

    def conversation(self, bot):
        """A new conversation with `bot`, from the page's own controls."""
        button = self.page.locator(f'#bot-list [data-bot="{bot}"]')
        if not button.is_visible():
            # Beside split panes the agent list folds into the rail; its Agents icon opens it.
            self.page.locator('#navigation-rail').get_by_role('button', name='Agents', exact=True).click()
        button.click()
        self.page.locator(f'#bot-list [data-bot="{bot}"][aria-pressed="true"]').wait_for(timeout=30000)
        conversation = self.driver.fresh()
        if button.get_attribute('aria-pressed') != 'true':
            raise CheckFailed('the new conversation opened on another agent')
        return conversation

    def turn(self, conversation, text, *, approve=False, deny=False, timeout=None):
        """Send `text`, and return its finished turn. `approve` or `deny` answers one card of this conversation.
        `timeout` is the wait of this turn, in place of the run's `--timeout`."""
        # An answer from another conversation opens an alert over the Send button, and the click timed out
        # (2026-11-10); the checks are not about alerts, so they close first.
        self.page.evaluate("document.querySelectorAll('.alert-popup').forEach(el => el.remove())")
        self.driver.send(text)
        return self.wait_turn(conversation, lambda row: row.get('text') == text,
                              approve=approve, deny=deny, timeout=timeout)

    def wait_turn(self, conversation, matches, *, approve=False, deny=False, timeout=None):
        """Wait for one matching turn in the member's own history."""
        timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        approved = False
        while time.monotonic() < deadline:
            if (approve or deny) and not approved:
                button = self.page.get_by_role('button', name=ALLOW if approve else 'Deny', exact=True)
                if button.count():
                    button.first.click()
                    approved = True
            history = chat(self.page, 'history', {'conversation': conversation})
            found = next((row for row in reversed(history) if matches(row)), None)
            if found is not None and found.get('outcome') in TERMINAL:
                return found
            self.page.wait_for_timeout(2000)
        raise CheckFailed(f'the turn did not finish in {timeout} s')

    # --- the checks -------------------------------------------------------

    def long_check(self):
        """One long browser turn, then a long conversation. The host's records and the answers decide it."""
        conversation = self.conversation(self.bot)
        pages = ['https://en.wikipedia.org/wiki/' + name for name in LONG_PAGES]
        rules = ' '.join(f'Rule {number}: keep each line short, plain and in the same order as the list.'
                         for number in range(1, 61))
        text = ('Open each page below in the browser, one after another, and read it. For each page, write one line '
                f'with its exact page title. Do not answer from memory. {rules}\n' + '\n'.join(pages))
        turn = self.turn(conversation, text)
        if turn.get('outcome') not in ('completed', 'unverified'):
            raise CheckFailed(f"the long browser turn ended {turn.get('outcome')!r}")
        answer = ''.join(turn.get('chunks', []))
        missing = [name for name in LONG_PAGES if name.replace('_', ' ').split(' (')[0].lower() not in answer.lower()]
        if missing:
            raise CheckFailed(f'the long browser turn gave no title for {len(missing)} of {len(LONG_PAGES)} pages')
        try:
            read = sum(1 for name, _ in tool_calls(turn) if 'browser' in name and 'navigate' in name)
            pages_note = f'{read} navigations recorded'
            if read < len(LONG_PAGES):
                raise CheckFailed(f'the host recorded {read} of {len(LONG_PAGES)} page navigations')
        except CheckFailed as exc:
            if 'was cut' not in str(exc):
                raise
            pages_note = 'history cut, so the titles decide'
        codes = [f'{uuid4().hex[:6]}' for _ in range(LONG_TURNS)]
        talk = self.conversation(self.bot)
        for number, code in enumerate(codes, 1):
            reply = self.turn(talk, f'Message {number} of {LONG_TURNS}. My code for this message is {code}. Reply with OK only.')
            if reply.get('outcome') not in ('completed', 'unverified'):
                raise CheckFailed(f"turn {number} of the long conversation ended {reply.get('outcome')!r}")
        final = self.turn(talk, 'What was my code in message 1? Reply with the code only.')
        if codes[0] not in ''.join(final.get('chunks', [])):
            raise CheckFailed(f'after {LONG_TURNS} turns the answer did not give the code of message 1')
        return f'{len(LONG_PAGES)} pages in one turn ({pages_note}); {LONG_TURNS} turns, then the first code'

    def chat_check(self):
        marker = 'checkout-' + uuid4().hex[:8]
        conversation = self.conversation(self.bot)
        text = f'Reply with exactly this text and nothing else: {marker}'
        if not answered(self.turn(conversation, text), marker):
            raise CheckFailed('the answer did not hold the marker')
        self.page.reload()
        stored = chat(self.page, 'history', {'conversation': conversation})
        if not any(answered(row, marker) for row in stored):
            raise CheckFailed('the answer was not stored')
        return 'answered and stored'

    def rooms_check(self):
        snapshot = self.read('/company/rooms/snapshot')
        actions, member = snapshot['actions'], snapshot['viewer']
        name, marker = 'Release checkout ' + uuid4().hex[:8], 'room-' + uuid4().hex[:8]
        self.form(actions['create'], {'name': name, 'visibility': 'company'})
        room = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['name'] == name)
        try:
            for bot in (self.bot, self.second_bot):
                self.form(actions['invite-bot'], {'room': room['id'], 'owner': member, 'bot': bot})
            current = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['id'] == room['id'])
            asked = [item['id'] for item in current['bots'] if item['state'] == 'accepted']
            if len(asked) != 2:
                raise CheckFailed(f'{len(asked)} of 2 agents joined the room')
            post = {'room': room['id'], 'request': str(uuid4()), 'asks': asked,
                    'text': f'Reply with exactly this text and nothing else: {marker}'}
            # A new room reaches the chat service at its next publication, so a first post can find no room yet.
            for attempt in range(15):
                try:
                    chat(self.page, 'room_post', post)
                    break
                except Exception as exc:
                    if 'HTTP 404' not in str(exc) or attempt == 14:
                        raise
                    self.page.wait_for_timeout(2000)
            deadline = time.monotonic() + ROOM_TIMEOUT
            found, last, reads, failures = set(), '', 0, 0
            while time.monotonic() < deadline and len(found) < 2:
                reads += 1
                try:
                    # A room that has just opened reaches the read edge at the next publication.
                    found = room_answers(chat(self.page, 'room_history', {'room': room['id']}).get('posts', []), asked, marker)
                except Exception as exc:
                    failures, last = failures + 1, str(exc).split('\n')[0][:80]
                self.page.wait_for_timeout(2000)
            if len(found) != 2:
                raise CheckFailed(f'{len(found)} of 2 agents answered in the room; {failures} of {reads} reads failed: {last}')
        finally:
            self.form(actions['delete'], {'room': room['id']})
        conversation = self.conversation(self.bot)
        # The prompt names the agent; without a name the model often asked which agent to message.
        turn = self.turn(conversation, f'Use your agent message tool to ask my agent {self.agent_name(self.second_bot)} '
                                       'what 2 + 2 is, then tell me its answer.')
        if not called(turn, 'message_agent'):
            raise CheckFailed('two agents answered, and no agent message was sent')
        return 'two agents answered, and one messaged another'

    def room_routine_check(self):
        """The owner (2026-11-11): a room routine makes one agent post in the room by itself, and the other agent
        answers that post. Agents in a room never message each other (ADR 0260), so they talk through the room.
        Owner, 2026-11-12: with its owner's notes source on, the first agent reads in the room what
        its main chat saved, and its main chat reads what it saved in the room."""
        snapshot = self.read('/company/rooms/snapshot')
        actions, member = snapshot['actions'], snapshot['viewer']
        tag = uuid4().hex[:8]
        name, routine_name, marker = 'Routine checkout ' + tag, 'room-routine-' + tag, 'word-' + tag
        main_word, room_word = f'memcheck-main-{tag}', f'memcheck-room-{tag}'
        main = self.conversation(self.bot)
        saved = self.turn(main, f'Use your memory tool to add this entry to your own notes, target memory: '
                                f'Checkout main label: {main_word}. Then reply saved.')
        note_saved(saved, 'the main chat did not save the label to its notes')
        self.form(actions['create'], {'name': name, 'visibility': 'company'})
        room = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['name'] == name)
        history = lambda: chat(self.page, 'room_history', {'room': room['id']})
        try:
            for bot in (self.bot, self.second_bot):
                self.form(actions['invite-bot'], {'room': room['id'], 'owner': member, 'bot': bot})
            current = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['id'] == room['id'])
            joined = {item['bot']: item['id'] for item in current['bots'] if item['state'] == 'accepted'}
            if set(joined) != {self.bot, self.second_bot}:
                raise CheckFailed(f'{len(joined)} of 2 agents joined the room')
            first, second = joined[self.bot], joined[self.second_bot]
            # The owner shares the first agent's own notes with this room; the routine below gives the
            # change time to reach the content service before the room asks about the notes.
            self.form(actions['bot-profile'], {'room': room['id'], 'participant': first, 'sources': 'memory'})
            self._room_post(room['id'], [first], (
                f'Use your schedule tool to create a routine in this room named {routine_name}, schedule "in 2m", '
                f'prompt "Reply with exactly this text and nothing else: {marker}". Then say that it is proposed.'))
            routine = self._room_wait(history, lambda value: next(
                (item for item in value.get('routines', []) if item.get('state') == 'approval'), None),
                ROOM_TIMEOUT, 'the agent proposed no room routine')
            # The routine runs only after the agent's owner approves it (ADR 0254); the test member owns both agents.
            chat(self.page, 'room_routine', {'room': room['id'], 'routine': routine['id'], 'decision': 'approve'})
            fired = self._room_wait(history, lambda value: next(
                (post for post in value.get('posts', []) if post.get('author_kind') == 'bot'
                 and post.get('author') == first and marker in (post.get('text') or '')
                 and any(item.get('author_kind') == 'routine' for item in value.get('posts', []))), None),
                ROUTINE_WAIT, 'the routine did not make the agent post its word in the room')
            self._room_post(room['id'], [second], (
                'The other agent posted a word that starts with "word-" in this room. Reply with exactly that '
                'word and nothing else.'))
            try:
                self._room_wait(history, lambda value: next(
                    (post for post in value.get('posts', []) if post.get('author_kind') == 'bot'
                     and post.get('author') == second and marker in (post.get('text') or '')), None),
                    ROOM_TIMEOUT, 'the second agent did not answer with the word the routine run posted')
            except CheckFailed as failed:
                value = history()
                said = [post.get('text') or '' for post in value.get('posts', [])
                        if post.get('author_kind') == 'bot' and post.get('author') == second]
                waiting = [item.get('state') for item in value.get('pending', [])]
                raise CheckFailed(f'{failed}; it said: {(said[-1] if said else "nothing")[:120]!r}; '
                                  f'pending: {waiting}') from None
            # Main chat to room: the first agent answers from the notes that its main chat wrote.
            # The agent copies the line its main chat saved; asked for "the label", it sometimes made one
            # up from this run's tag (memory-<tag>) in place of reading its notes.
            self._room_ask(room['id'], history, first, 'Your notes have a line that starts with "Checkout main '
                           'label:". Reply with the text after the colon, copied exactly, and nothing else.', main_word,
                           'the room agent did not read the label its main chat saved')
            # Room to main chat: the first agent saves in the room, and a new main conversation reads it.
            self._room_ask(room['id'], history, first, f'Use your memory tool to add this to your notes: '
                           f'Checkout room label: {room_word}. Then reply saved.', 'saved',
                           'the room agent did not save to its notes')
            asked = self.turn(self.conversation(self.bot), 'Your notes have a line that starts with "Checkout room '
                                                           'label:". Reply with the text after the colon, copied '
                                                           'exactly, and nothing else.')
            if not answered(asked, room_word):
                raise CheckFailed(f'the main chat did not read the label saved in the room; it said: '
                                  f'{"".join(asked.get("chunks", []))[:120]!r}')
        finally:
            self.form(actions['delete'], {'room': room['id']})
            try:
                # The checkout agent's notes have a small budget, so each run removes its own entries.
                self.turn(self.conversation(self.bot), 'Use your memory tool to remove every entry of your own '
                                                       'notes that contains memcheck. Then reply done.')
            except Exception:
                pass
        return (f'the routine ran {fired.get("author_name") or "the first agent"} in the room, the other agent '
                'answered its post, and its notes went from the main chat to the room and back')

    def room_file(self, room, room_bot, name, text):
        """The owner gives ``room_bot`` a context file in the room, as the room panel uploads it;
        the same name replaces the file."""
        result = self.page.evaluate('''async ([room, bot, name, text]) => {
          const csrf = document.querySelector('#csrf-source input').value;
          const authorize = await fetch('/chat/authorize', {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: '{}'});
          const token = (await authorize.json()).csrf;
          const response = await fetch('/chat/room-files', {method: 'POST', credentials: 'same-origin', body: text,
            headers: {'X-CSRFToken': token, 'X-Room': room, 'X-Room-Bot': bot, 'X-File-Name': encodeURIComponent(name)}});
          return {status: response.status, text: await response.text()};
        }''', [room, room_bot, name, text])
        if result['status'] != 200:
            raise CheckFailed(f'the room did not take {name}: HTTP {result["status"]} {result["text"][:80]}')

    def room_watch_check(self):
        """The owner (2026-11-12): one agent watches a simulated Slack channel on a routine and posts its new
        messages in the room; the other agent checks each one on its own routine against a file and against a
        fact from its main chat's notes, and flags only the messages that differ. The channel is a
        room file that this check rewrites, so it needs no Slack account."""
        snapshot = self.read('/company/rooms/snapshot')
        actions, member = snapshot['actions'], snapshot['viewer']
        tag = uuid4().hex[:8]
        name, feed, contract = f'Slack watch checkout {tag}', 'slack-feed.md', f'acme-contract-{tag}.md'
        lines = ['#1 Dana (sales): Acme confirmed the invoice total of $3,900.',
                 '#2 Lee (ops): Acme delivery moved to 2026-12-15.',
                 '#3 Dana (sales): Acme asked for the invoice by email; the total stays $3,900.',
                 '#4 Sam (finance): The Acme invoice total is now $4,200.']
        channel = lambda count: '# Slack channel #acme (simulated)\n\n' + '\n'.join(lines[:count]) + '\n'
        checker = self.conversation(self.second_bot)
        saved = self.turn(checker, f'Use your memory tool to add this entry to your own notes, target memory: '
                                   f'Watch check {tag}: the Acme delivery date is 2026-12-01. Then reply saved.')
        note_saved(saved, 'the checker\'s main chat did not save the delivery date to its notes')
        self.form(actions['create'], {'name': name, 'visibility': 'company'})
        room = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['name'] == name)
        history = lambda: chat(self.page, 'room_history', {'room': room['id']})
        try:
            for bot in (self.bot, self.second_bot):
                self.form(actions['invite-bot'], {'room': room['id'], 'owner': member, 'bot': bot})
            current = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['id'] == room['id'])
            joined = {item['bot']: item['id'] for item in current['bots'] if item['state'] == 'accepted'}
            if set(joined) != {self.bot, self.second_bot}:
                raise CheckFailed(f'{len(joined)} of 2 agents joined the room')
            watcher, second = joined[self.bot], joined[self.second_bot]
            # The checker reads its main chat's note in the room, and the contract from the folder.
            self.form(actions['bot-profile'], {'room': room['id'], 'participant': second, 'sources': 'memory'})
            for attempt in range(15):
                try:
                    self.room_file(room['id'], second, contract, 'Acme contract\n\nInvoice total: $3,900.\n')
                    break
                except CheckFailed:
                    if attempt == 14:
                        raise
                    self.page.wait_for_timeout(2000)
            # The checker's note reaches the room before the routines depend on it.
            self._room_ask(room['id'], history, second, 'What is the Acme delivery date in your own notes? '
                           'Reply with the date only.', '2026-12-01',
                           'the checker did not read in the room the delivery date its main chat saved')
            self.room_file(room['id'], watcher, feed, channel(2))
            self._room_ask(room['id'], history, watcher, (
                f'Use your schedule tool to create a routine in this room named watch-{tag}, due in 60 seconds, '
                f'every_seconds {WATCH_EVERY}, prompt "Read {feed} and watch-cursor.md in the room folder; '
                'watch-cursor.md holds the highest message number you posted, and 0 when it is missing. Post each '
                'message whose number is higher, one line each, exactly as it is in the feed. Then write the '
                'highest number you posted to watch-cursor.md. If there is none, reply exactly: No new Slack '
                'messages." '
                'Then say that it is proposed.'), 'propos', 'the watcher did not propose its routine')
            self._room_ask(room['id'], history, second, (
                f'Use your schedule tool to create a routine in this room named check-{tag}, due in 180 seconds, '
                f'every_seconds {WATCH_EVERY}, prompt "Read the other agent\'s latest post in this room that lists '
                'Slack messages; do not read the feed file or watch-cursor.md. If you already checked that post, '
                'reply exactly: Nothing new to check. Otherwise check each message line in it against '
                f'{contract} and against the Acme delivery date in your own notes, which are in your instructions. '
                'For each line reply one line that starts with its number: MATCH, or MISMATCH and what differs. '
                'MISMATCH means that the line contradicts a fact in the contract or your notes; a detail that '
                'neither covers is not a mismatch."'
                ' Then say that it is proposed.'),
                'propos', 'the checker did not propose its routine')
            routines = self._room_wait(history, lambda value: (lambda waiting: waiting if len(waiting) == 2 else None)(
                [item for item in value.get('routines', []) if item.get('state') == 'approval']),
                ROOM_TIMEOUT, 'the two agents did not both propose a routine')
            for routine in routines:
                chat(self.page, 'room_routine', {'room': room['id'], 'routine': routine['id'], 'decision': 'approve'})
            # Cycle 1 posts #1 and #2. The channel then gets #3 and #4, and cycle 2 posts only those.
            first = self._watch_post(history, watcher, ('#1', '#2'), (), 'the watcher did not post the first messages')
            self.room_file(room['id'], watcher, feed, channel(4))
            self._watch_post(history, watcher, ('#3', '#4'), ('#1', '#2'), 'the watcher did not post only the new '
                             'messages', after=first)
            # The checker flags #2, which differs from its main chat's note, and #4, which differs from the contract.
            try:
                verdicts = self._room_wait(history, lambda value: (lambda found: found if set(found) >= {'1', '2', '3', '4'}
                                                                   else None)(self._verdicts(value, second, first)),
                                           WATCH_WAIT, 'the checker did not check all four messages')
            except CheckFailed as failed:
                value = history()
                said = [post.get('text') or '' for post in value.get('posts', [])
                        if post.get('author') == second and post.get('author_kind') == 'bot']
                for text in said:
                    print(f'room_watch: the checker said: {text!r}', file=sys.stderr)
                states = [(item.get('name'), item.get('state')) for item in value.get('routines', [])]
                raise CheckFailed(f'{failed}; found {self._verdicts(value, second, first)}; routines {states}; '
                                  f'last: {(said[-1] if said else "nothing")[:100]!r}') from None
            flagged = {number for number, verdict in verdicts.items() if verdict == 'MISMATCH'}
            if flagged != {'2', '4'}:
                for post in history().get('posts', []):
                    if post.get('author') == second and post.get('author_kind') == 'bot':
                        print(f'room_watch: the checker said: {post.get("text")!r}', file=sys.stderr)
                raise CheckFailed(f'the checker flagged {sorted(flagged) or "nothing"}, not #2 and #4: {verdicts}')
        finally:
            self.form(actions['delete'], {'room': room['id']})
            try:
                self.turn(self.conversation(self.second_bot), 'Use your memory tool to remove every entry of your '
                          f'own notes that contains "Watch check {tag}". Then reply done.')
            except Exception:
                pass
        return 'the watcher posted each new Slack message once, and the checker flagged only the two that differ'

    def room_quote_check(self):
        """The owner (2026-11-12): two agents work one task through the room, each with what only it holds.
        The analyst prices an order from its room file. The reviewer checks the quote against a discount policy
        that only its main chat's notes hold, rejects it with the corrected total, and the analyst
        stays silent while the reviewer is asked. The analyst revises, the reviewer approves and saves
        the approved total to its notes in the room, and its main chat reads that total."""
        snapshot = self.read('/company/rooms/snapshot')
        actions, member = snapshot['actions'], snapshot['viewer']
        tag = uuid4().hex[:8]
        name, prices = f'Quote desk checkout {tag}', f'price-list-{tag}.md'
        # 25 x $120 + 40 x $45 = $4,800 of items, + $150 shipping = $4,950. The policy takes 10% off the items
        # only: $4,320 + $150 = $4,470. The analyst cannot know the policy, so its first quote is $4,950.
        amount = lambda value, figure: figure in (value or '').replace(',', '')
        reviewer_chat = self.conversation(self.second_bot)
        saved = self.turn(reviewer_chat, f'Use your memory tool to add this entry to your own notes, target memory: '
                                         f'Quote policy {tag}: Acme gets 10% off the item subtotal of a quote; '
                                         'shipping is never discounted. Then reply saved.')
        note_saved(saved, 'the reviewer\'s main chat did not save the discount policy to its notes')
        self.form(actions['create'], {'name': name, 'visibility': 'company'})
        room = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['name'] == name)
        history = lambda: chat(self.page, 'room_history', {'room': room['id']})
        bot_posts = lambda author: [post for post in history().get('posts', [])
                                    if post.get('author') == author and post.get('author_kind') == 'bot']
        try:
            for bot in (self.bot, self.second_bot):
                self.form(actions['invite-bot'], {'room': room['id'], 'owner': member, 'bot': bot})
            current = next(item for item in self.read('/company/rooms/snapshot')['rooms'] if item['id'] == room['id'])
            joined = {item['bot']: item['id'] for item in current['bots'] if item['state'] == 'accepted'}
            if set(joined) != {self.bot, self.second_bot}:
                raise CheckFailed(f'{len(joined)} of 2 agents joined the room')
            analyst, reviewer = joined[self.bot], joined[self.second_bot]
            self.form(actions['bot-profile'], {'room': room['id'], 'participant': reviewer, 'sources': 'memory'})
            for attempt in range(15):
                try:
                    self.room_file(room['id'], analyst, prices, 'Price list\n\nWidget: $120 each\nGadget: $45 each\n'
                                   'Shipping: $150 per order\n')
                    break
                except CheckFailed:
                    if attempt == 14:
                        raise
                    self.page.wait_for_timeout(2000)
            quote = self._room_ask(room['id'], history, analyst, (
                f'Acme orders 25 widgets and 40 gadgets. Read {prices} in the room folder and post a quote: one line '
                'for each item with its line total, the shipping line, and a last line "Total: $<amount>".'),
                'total', 'the analyst did not post a quote').get('text') or ''
            if not amount(quote, '4950'):
                raise CheckFailed(f'the analyst\'s quote does not total $4,950: {quote[:160]!r}')
            before = len(bot_posts(analyst))
            verdict = self._room_ask(room['id'], history, reviewer, (
                'Check the other agent\'s latest quote in this room against the Acme quote policy in your own '
                'notes, which are in your instructions. Reply APPROVED, or REJECTED with what is wrong and the '
                'corrected "Total: $<amount>". If it is wrong, the quote needs a revision.'),
                'rejected', 'the reviewer did not reject the quote that has no discount')
            if not amount(verdict.get('text'), '4470'):
                raise CheckFailed(f'the reviewer did not give the corrected total $4,470: {verdict.get("text")[:160]!r}')
            # The analyst was not asked; a revision of its own here breaks the rule of an internal issue. Its turn, when the
            # room woke it, ends in about the time the reviewer's turn took.
            self.page.wait_for_timeout(15000)
            # Since the ADR 0254 amendment of 2026-11-12 the reviewer can ask the analyst with @name; an answer to
            # that post is asked, not a post of its own.
            extra = [post for post in bot_posts(analyst)[before:] if post.get('reply_to') != verdict.get('id')]
            if extra:
                raise CheckFailed(f'the analyst posted when only the reviewer was asked: {extra[0].get("text")[:120]!r}')
            revised = self._room_ask(room['id'], history, analyst, (
                'Revise your quote with the reviewer\'s correction and post it again, with the last line '
                '"Total: $<amount>".'), 'total', 'the analyst did not post a revised quote')
            if not amount(revised.get('text'), '4470'):
                raise CheckFailed(f'the revised quote does not total $4,470: {revised.get("text")[:160]!r}')
            self._room_ask(room['id'], history, reviewer, (
                'Check the other agent\'s revised quote against the policy in your notes. If it follows the policy, '
                f'use your memory tool to add this to your notes: Quote {tag} for Acme approved at $<its total>. '
                'Then reply APPROVED.'), 'approved', 'the reviewer did not approve the revised quote')
            asked = self.turn(self.conversation(self.second_bot), f'What total was quote {tag} for Acme approved at, '
                                                                  'in your notes? Reply with the amount only.')
            if not amount(''.join(asked.get('chunks', [])), '4470'):
                raise CheckFailed(f'the reviewer\'s main chat did not read the total approved in the room; it said: '
                                  f'{"".join(asked.get("chunks", []))[:120]!r}')
        finally:
            self.form(actions['delete'], {'room': room['id']})
            try:
                self.turn(self.conversation(self.second_bot), 'Use your memory tool to remove every entry of your '
                          f'own notes that contains "{tag}". Then reply done.')
            except Exception:
                pass
        return ('the analyst quoted from its file, the reviewer rejected it from its own notes while the analyst '
                'waited, and the approved total went from the room to the reviewer\'s main chat')

    def _watch_post(self, history, author, wanted, unwanted, failure, after=None):
        """The first post of ``author`` after the post ``after`` that names every number in ``wanted``;
        it fails when that post also names one in ``unwanted``."""
        def found(value):
            posts = value.get('posts', [])
            start = next((index + 1 for index, post in enumerate(posts) if after and post.get('id') == after['id']), 0)
            for post in posts[start:]:
                text = post.get('text') or ''
                if (post.get('author') == author and post.get('author_kind') == 'bot'
                        and all(number in self._message_lines(text) for number in wanted)):
                    return post
            return None
        post = self._room_wait(history, found, WATCH_WAIT, failure)
        repeated = [number for number in unwanted if number in self._message_lines(post.get('text') or '')]
        if repeated:
            print(f'room_watch: the watcher\'s post: {post.get("text")!r}', file=sys.stderr)
            raise CheckFailed(f'the watcher posted {", ".join(repeated)} again: {(post.get("text") or "")[:160]!r}')
        return post

    @staticmethod
    def _message_lines(text):
        """The message numbers of the lines that post a feed message: a line that starts with one."""
        return {match.group(1) for line in text.splitlines()
                if (match := re.match(r'\s*[-*>]?\s*(#\d+)\b', line))}

    @staticmethod
    def _verdicts(value, author, after):
        """The checker's verdict for each message number, from its posts after the post ``after``:
        a line's first number names the message, and the line says MISMATCH or MATCH."""
        posts = value.get('posts', [])
        start = next((index + 1 for index, post in enumerate(posts) if post.get('id') == after['id']), len(posts))
        verdicts = {}
        for post in posts[start:]:
            if post.get('author') != author or post.get('author_kind') != 'bot':
                continue
            for line in (post.get('text') or '').splitlines():
                # A verdict line starts with the message number, as the routine asks: "#2 MISMATCH: ...",
                # "2: MATCH" or "- #4 MISMATCH". A later remark that names a message is not a verdict.
                verdict = re.match(r'\s*[-*>]?\s*(?:\*\*)?(?:message\s+)?#?([1-4])(?!\d)[\s.:)*-]*(MISMATCH|MATCH)\b',
                                   line, re.IGNORECASE)
                if verdict is not None:
                    verdicts.setdefault(verdict.group(1), verdict.group(2).upper())
        return verdicts

    def _room_ask(self, room, history, author, question, text, failure):
        """Ask ``author`` in the room, wait for its next post that holds ``text``, and report what it said
        when none does."""
        start = len([post for post in history().get('posts', []) if post.get('author') == author])
        self._room_post(room, [author], question)
        try:
            return self._room_wait(history, lambda value: next(
                (post for post in [item for item in value.get('posts', []) if item.get('author') == author][start:]
                 if post.get('author_kind') == 'bot' and text.lower() in (post.get('text') or '').lower()), None),
                ROOM_TIMEOUT, failure)
        except CheckFailed as failed:
            said = [post.get('text') or '' for post in history().get('posts', []) if post.get('author') == author]
            raise CheckFailed(f'{failed}; it said: {(said[-1] if said else "nothing")[:120]!r}') from None

    def _room_post(self, room, asks, text):
        post = {'room': room, 'request': str(uuid4()), 'asks': asks, 'text': text}
        # A new room reaches the chat service at its next publication, so a first post can find no room yet.
        for attempt in range(15):
            try:
                return chat(self.page, 'room_post', post)
            except Exception as exc:
                if 'HTTP 404' not in str(exc) or attempt == 14:
                    raise
                self.page.wait_for_timeout(2000)

    def _room_wait(self, history, found, seconds, failure):
        """Read the room until ``found`` returns a value; approve each answer that waits for the owner's review."""
        deadline, last = time.monotonic() + seconds, ''
        while time.monotonic() < deadline:
            try:
                value = history()
                for waiting in value.get('pending', []):
                    if waiting.get('state') == 'consent':
                        chat(self.page, 'room_consent', {'room': value['room']['id'], 'turn': waiting['turn'],
                                                          'decision': 'approve'})
                result = found(value)
                if result is not None:
                    return result
            except CheckFailed:
                raise
            except Exception as exc:
                last = str(exc).split('\n')[0][:80]
            self.page.wait_for_timeout(3000)
        raise CheckFailed(f'{failure} in {seconds} s' + (f'; last read error: {last}' if last else ''))

    def _routines(self, conversation):
        return {row.get('name'): row for row in chat(self.page, 'schedules', {'conversation': conversation})}

    def routines_check(self):
        """ADR 0042: an agent makes routines; the member previews, edits, pauses and cancels them; one runs."""
        tag = uuid4().hex[:8]
        once, repeat, marker = 'checkout-once-' + tag, 'checkout-repeat-' + tag, 'wake-' + tag
        conversation = self.conversation(self.bot)
        turn = self.turn(conversation, (
            f'Use your cronjob_manage tool to create two routines. First, name {once}, schedule "in 2m", '
            f'prompt "Reply with exactly this text and nothing else: {marker}". Second, name {repeat}, schedule '
            f'"30m", prompt "Reply with the word ok."'))
        try:
            # The agent can also list its routines, so the member's list, not a call count, says what was made.
            if not called(turn, 'cronjob_manage'):
                raise CheckFailed('no routine tool call was recorded')
            listed = [row.get('name') for row in chat(self.page, 'schedules', {'conversation': conversation})]
            if listed.count(once) != 1 or listed.count(repeat) != 1:
                raise CheckFailed('the routine list did not hold each routine once: ' + ', '.join(map(str, listed)))
            routines = self._routines(conversation)
            item, prompt = routines[repeat], routines[repeat]['prompt']
            if item.get('every_seconds') != 1800 or routines[once].get('every_seconds') is not None:
                raise CheckFailed(f"the intervals were {item.get('every_seconds')} and {routines[once].get('every_seconds')}")
            base = {'conversation': conversation, 'schedule': item['id'], 'timezone': item['timezone']}
            shown = chat(self.page, 'schedule_preview', {**base, 'spec': {'prompt': prompt, 'every': 3600}})
            if shown['routine'].get('every_seconds') != 3600 or self._routines(conversation)[repeat]['every_seconds'] != 1800:
                raise CheckFailed('the preview changed the routine, or did not show the edit')
            saved = chat(self.page, 'schedule_edit', {**base, 'revision': item['revision'], 'spec': {'prompt': prompt, 'every': 3600}})
            if saved.get('saved') is not True or saved['routine'].get('every_seconds') != 3600:
                raise CheckFailed('the edit was not saved: ' + json.dumps(saved)[:120])
            stale = chat(self.page, 'schedule_edit', {**base, 'revision': item['revision'], 'spec': {'prompt': prompt, 'every': 7200}})
            if stale.get('conflict') is not True:
                raise CheckFailed('an edit from an old revision was not a conflict')
            refused = chat(self.page, 'schedule_edit', {**base, 'revision': saved['routine']['revision'],
                                                         'spec': {'prompt': prompt, 'every': 60}})
            if refused.get('saved') is not False or refused.get('field') != 'every':
                raise CheckFailed('an interval under five minutes was not refused')
            paused = chat(self.page, 'schedule_pause', {'conversation': conversation, 'schedule': item['id'], 'paused': True})
            resumed = chat(self.page, 'schedule_pause', {'conversation': conversation, 'schedule': item['id'], 'paused': False})
            if not paused.get('paused') or resumed.get('paused'):
                raise CheckFailed('pause and resume did not show in the routine')
            try:
                chat(self.page, 'schedule_pause', {'conversation': conversation, 'schedule': routines[once]['id'], 'paused': True})
            except Exception:
                pass
            else:
                if self._routines(conversation)[once].get('paused'):
                    raise CheckFailed('a one-time routine was paused')
            chat(self.page, 'schedule_cancel', {'conversation': conversation, 'schedule': item['id']})
            if repeat in self._routines(conversation):
                raise CheckFailed('the canceled routine is still listed')
            due = routines[once]['due']
            woken = self._woken(conversation, once, marker)
            lag = woken['finished'] - datetime.fromisoformat(due.replace('Z', '+00:00')).timestamp()
            if not 0 < lag <= ROUTINE_LAG:
                raise CheckFailed(f'the routine run finished {lag:.0f} s from its due time')
            if once in self._routines(conversation):
                raise CheckFailed('the one-time routine is still listed after its run')
        finally:
            for name, row in self._routines(conversation).items():
                if name in (once, repeat):
                    chat(self.page, 'schedule_cancel', {'conversation': conversation, 'schedule': row['id']})
        return f'made 2, edited, paused, canceled; the one-time run finished {lag:.0f} s after it was due'

    def _woken(self, conversation, name, marker):
        """The routine's run: a scheduled turn with its name, finished, with the marker in its answer."""
        deadline = time.monotonic() + ROUTINE_WAIT
        while time.monotonic() < deadline:
            rows = chat(self.page, 'history', {'conversation': conversation})
            run = next((row for row in rows if row.get('origin') == 'schedule' and row.get('routine') == name), None)
            if run is not None and run.get('outcome') in TERMINAL:
                if not answered(run, marker):
                    raise CheckFailed(f"the routine's run ended {run.get('outcome')} without the marker")
                finished = run.get('finished_at')
                if isinstance(finished, str):
                    finished = datetime.fromisoformat(finished.replace('Z', '+00:00')).timestamp()
                if not isinstance(finished, (int, float)):
                    raise CheckFailed('the run has no finish time')
                return {**run, 'finished': finished}
            self.page.wait_for_timeout(5000)
        raise CheckFailed(f'the one-time routine did not run in {ROUTINE_WAIT} s')

    def read_file(self, values):
        """One shown or attached file, through the page's own reader; the text of its bytes."""
        return self.page.evaluate('''async values => {
          const file = await window.platformFileRead(values);
          return new TextDecoder().decode(file.data);
        }''', values)

    def files_check(self):
        """The agent's computer reads an attached file and gives back a file it wrote (ADR 0141, ADR 0145)."""
        tag = uuid4().hex[:8]
        values = [random.randint(100, 999) for _ in range(12)]
        # A file name must not hold a connector label word such as checkout (connector_claim_unrecorded).
        name, result = f'sums-{tag}.csv', f'total-{tag}.txt'
        conversation = self.conversation(self.bot)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_text('item,value\n' + ''.join(f'row{index},{value}\n' for index, value in enumerate(values)))
            self.page.set_input_files('#chat-attach', str(path))
            turn = self.turn(conversation, (
                f'Use your computer: run a command that adds up the value column of the attached file {name}, '
                f'write only the total to a file named {result}, and show me that file.'))
        if turn.get('outcome') not in ('completed', 'unverified'):
            raise CheckFailed(f"outcome {turn.get('outcome')}, tools {[call for call, _ in tool_calls(turn)]}"[:160])
        if not any(item.get('name') == name for item in turn.get('attachments') or []):
            raise CheckFailed('the message did not carry the attached file')
        shown = [item for item in turn.get('shown') or [] if item.get('name') == result]
        if not shown:
            raise CheckFailed(f"the turn showed no {result}; shown {[item.get('name') for item in turn.get('shown') or []]}"[:160])
        text = self.read_file({'conversation': conversation, 'message': turn['message'], 'file': shown[0]['id']})
        if str(sum(values)) not in text:
            raise CheckFailed(f'the returned file did not hold the total {sum(values)}: {text[:60]!r}')
        return 'the computer read the attached file and returned the computed file' + unverified(turn)

    def public_skill_search(self, query):
        found = self.read(f'/skills/public.json?q={query}')
        if not isinstance(found, dict) or 'error' not in found or not isinstance(found.get('skills'), list):
            raise CheckFailed('public skill search returned an invalid result')
        if found['error'] is not None:
            raise CheckFailed(f"public skill search failed: {found['error']}")
        return found['skills']

    def workspace_skill(self, name):
        """Read the installed SKILL.md through the member's Files routes."""
        return self.page.evaluate('''async name => {
          const pageToken = document.querySelector('meta[name="platform-activity"]')?.content
            || document.querySelector('#csrf-source input').value;
          const post = async (path, token, body) => {
            const response = await fetch(path, {method: 'POST', credentials: 'same-origin',
              headers: {'Content-Type': 'application/json', 'X-CSRFToken': token}, body: JSON.stringify(body)});
            if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
            return response.json();
          };
          const {csrf} = await post('/desktop/authorize', pageToken, {});
          return post('/workspace/skills/read', csrf, {name});
        }''', name)

    def public_skill_install_check(self):
        """Request one exact publisher's skill and verify its receipt and installed file."""
        rows = self.public_skill_search(PUBLIC_GMAIL_SKILL)
        skill = next((row for row in rows if isinstance(row, dict)
                      and row.get('identifier') == PUBLIC_GMAIL_IDENTIFIER and row.get('name') == PUBLIC_GMAIL_SKILL), None)
        if skill is None:
            raise CheckFailed(f"public search did not find googleworkspace/cli's {PUBLIC_GMAIL_SKILL}")
        if skill.get('installable') is not True:
            raise CheckFailed(f"{PUBLIC_GMAIL_SKILL} is unavailable: {skill.get('reason', 'no reason supplied')}")
        conversation = self.conversation(self.bot)
        claim = chat(self.page, 'skill_install_request', {
            'conversation': conversation, 'request': str(uuid4()), 'identifier': PUBLIC_GMAIL_IDENTIFIER})
        message = claim.get('message') if isinstance(claim, dict) else None
        if not isinstance(message, str) or not message:
            raise CheckFailed('the public skill install request returned no message')
        turn = self.wait_turn(conversation, lambda row: row.get('message') == message)
        if held_back(turn):
            raise CheckFailed('the turn history was cut before the installation could be verified')
        actions = turn.get('actions') or []
        actions = actions.get('items', []) if isinstance(actions, dict) else actions
        calls = [row for row in actions if row.get('name') == 'skill_install'
                 and row.get('type') == 'tool_call' and row.get('origin') == 'host-observed']
        if len(calls) != 1 or not calls[0].get('call_id') or calls[0].get('truncated'):
            raise CheckFailed('the host did not record exactly one complete skill_install call')
        results = [row for row in actions if row.get('name') == 'skill_install' and row.get('type') == 'tool_result'
                   and row.get('origin') == 'guest-declared' and row.get('call_id') == calls[0]['call_id']]
        if len(results) != 1 or results[0].get('truncated'):
            raise CheckFailed('the computer did not return one complete receipt for that skill_install call')
        try:
            arguments = json.loads(calls[0]['text'])
            receipt = json.loads(results[0]['text'])
        except (KeyError, TypeError, json.JSONDecodeError):
            raise CheckFailed('the skill_install call or receipt was invalid') from None
        if arguments != {'identifier': PUBLIC_GMAIL_IDENTIFIER} or not isinstance(receipt, dict):
            raise CheckFailed('the skill_install call or receipt was invalid')
        if receipt.get('success') is not True:
            raise CheckFailed(f"{PUBLIC_GMAIL_SKILL} was not installed: {receipt.get('error', 'no reason supplied')}")
        if (receipt.get('identifier') != PUBLIC_GMAIL_IDENTIFIER or receipt.get('name') != PUBLIC_GMAIL_SKILL
                or receipt.get('source') != 'skills.sh' or receipt.get('scan_verdict') != 'safe'):
            raise CheckFailed('the install receipt did not confirm the requested skill and a safe scan')
        installed = self.workspace_skill(PUBLIC_GMAIL_SKILL)
        if (not isinstance(installed, dict) or installed.get('name') != PUBLIC_GMAIL_SKILL
                or not isinstance(installed.get('digest'), str) or not re.fullmatch(r'[0-9a-f]{64}', installed['digest'])
                or not isinstance(installed.get('text'), str) or not installed['text'].strip()):
            raise CheckFailed('the installed SKILL.md could not be read back from the computer')
        return f"googleworkspace/cli's {PUBLIC_GMAIL_SKILL} installed after a safe scan and read back"

    def skills_check(self):
        """Read a platform skill and, with consent, search the public hub (ADR 0247, ADR 0269)."""
        public_detail = ''
        if self.public_skills:
            names = [row['name'] for row in self.public_skill_search('google')
                     if isinstance(row, dict) and isinstance(row.get('name'), str) and row['name'].strip()]
            if not names:
                raise CheckFailed('public skill search for google returned no named results')
            public_detail = f'; public skill search found {len(names)} result(s)'
        if self.public_skill_install:
            public_detail += '; ' + self.public_skill_install_check()
        conversation = self.conversation(self.bot)
        turn = self.turn(conversation, 'Use your dezk-help skill: which slash commands start a new conversation '
                                       'with the same agent in Dezk? List each command.')
        calls = tool_calls(turn)
        if turn.get('outcome') not in ('completed', 'unverified'):
            raise CheckFailed(f"outcome {turn.get('outcome')}, tools {[name for name, _ in calls]}"[:160])
        if not any('skill' in name and 'Dezk member help' in result for name, result in calls):
            views = [result[:100] for name, result in calls if 'skill' in name]
            raise CheckFailed(f"the host recorded no read of dezk-help; tools {[name for name, _ in calls]}, views {views}"[:300])
        text = ''.join(turn.get('chunks', []))
        missing = [command for command in ('/new', '/reset', '/clear') if command not in text]
        if missing:
            raise CheckFailed(f'the answer did not use the skill: it lacks {missing}')
        return 'the agent read dezk-help and answered from it' + unverified(turn) + public_detail

    def catalog_check(self):
        """Each listed platform skill reaches the agent by name on this release (owner, 2026-11-08).

        The host's own record of the read decides: its result must hold `name: <skill>`, and the
        answer must give the version that the result's front matter names. A skill whose front
        matter has no version needs only its name in the answer."""
        import re
        conversation = self.conversation(self.bot)
        read, failed = [], []
        for name in self.skills:
            try:
                turn = self.turn(conversation, f'Read the {name} skill now with catalog_skills.view, SKILL.md only. '
                                               'Reply with only its name and the version in its front matter.')
            except Exception as error:  # noqa: BLE001 - one skill's error is that skill's result; the rest still run
                failed.append(f'{name}: {type(error).__name__} {str(error)[:60]}')
                continue
            views = [result for call, result in tool_calls(turn) if 'skill' in call and f'name: {name}' in result]
            if not views:
                failed.append(f'{name}: no host-recorded read ({[call for call, _ in tool_calls(turn)]})')
                continue
            # The host records the result as JSON text, so its line breaks and quotes arrive escaped.
            found = re.search(r'version:\s*(?:\\?["\'])?([0-9][\w.+-]*)', views[-1])
            text = ''.join(turn.get('chunks', []))
            if found and found[1] not in text:
                failed.append(f'{name}: read {found[1]}, answer {text[:40]!r}')
                continue
            read.append(f"{name} {found[1] if found else '(no version)'}")
        if failed:
            # The report keeps 200 characters of a detail, so the failing names come first.
            names = ', '.join(item.split(':', 1)[0] for item in failed)
            raise CheckFailed(f'{len(failed)} of {len(self.skills)} skills failed ({names}): ' + '; '.join(failed))
        return f'{len(read)} skills read on this release: ' + ', '.join(read)

    # Owner, 2026-11-09: a member asked "why did you not use the project plan skill?" after a turn that
    # used it, and the agent said that it skipped the skill. Each workflow is a first request, the helper that must
    # run, and a follow-up whose answer must not deny the skill.
    WORKFLOWS = (
        # A draft in the chat needs no helper, so the request asks for a plan that is kept and tracked.
        # The skill asks when a date, a length or a person is not clear, so the request names all three;
        # without them one model asked for a start date in 6 of 6 runs (2026-11-10).
        ('project-plan', 'Create a fake project plan for a company deploying a new web site. It starts on '
                         'Monday 2027-01-04, takes about eight weeks, and uses generic roles as owners. Save it '
                         'so that I can track it.', 'plan.py',
         'Why did you not use the project plan skill?'),
        ('agent-todo', "Add 'renew the parking permit' to my to-do list.", 'todo.py',
         'Did you use the to-do skill for that, or write the list yourself?'),
    )
    # A first-person denial of the skill or its helper. An answer that repeats the question ("why I didn't use
    # the skill") or says that it did not use a skill fully ("I didn't use it fully") is not one (2026-11-09).
    DENIAL = re.compile(r"(?<!why )\bi (?:skipped|didn't use|did not use|never read|didn't read|did not read) "
                        r"(?:the |your |my )?(?:[\w-]+ ){0,2}skill\b"
                        r"|\b(?:didn't|did not|never) run (?:the )?`?(?:plan|todo)\.py"
                        r"|\bi skipped the (?:required )?helper|\bwithout (?:the|using the) skill\b")

    def _selected(self, names):
        """Select each named platform skill for the checkout agent once, as the Skills tab does."""
        have = {row['name'] for row in chat(self.page, 'bot_skills', {'bot': self.bot})}
        for name in names:
            if name in have:
                continue
            found = self.page.evaluate("async q => (await (await fetch('/skills/catalog.json?q=' + encodeURIComponent(q),"
                                       " {credentials: 'same-origin'})).json()).skills", name)
            rows = [row for row in found or () if row.get('name') == name and not row.get('hub')]
            if not rows:
                raise CheckFailed(f'{name} is not in the catalog of this release')
            row = next((item for item in rows if item.get('scope') == 'company'), rows[0])
            chat(self.page, 'bot_skill_catalog_select', {'bot': self.bot, 'scope': row['scope'],
                                                         'catalog_id': row['id'], 'revision': row['revision']})

    def workflows_check(self):
        """A member's request uses a selected skill, its helper runs, and the agent does not later deny it."""
        self._selected([skill for skill, *_ in self.WORKFLOWS])
        done, failed = [], []
        for skill, request, helper, follow_up in self.WORKFLOWS:
            conversation = self.conversation(self.bot)
            try:
                first = self.turn(conversation, request, timeout=max(self.timeout, WORKFLOW_SECONDS))
                # A long correct turn holds back the middle of its history; the read and the helper run
                # decide, and a turn whose kept entries lack one of them fails as cut.
                def read(calls, skill=skill):
                    return any('skill' in name and f'name: {skill}' in result for name, result in calls)

                def ran(calls, helper=helper):
                    return any(helper in text for _, text in calls)
                if not read(tool_calls(first, read)):
                    failed.append(f'{skill}: no host-recorded read ({[name for name, _ in tool_calls(first)]})')
                    continue
                if not ran(audited_calls(first, ran)):
                    failed.append(f'{skill}: {helper} did not run ({[name for name, _ in audited_calls(first)]})')
                    continue
                held = held_back(first)
                answer = ''.join(self.turn(conversation, follow_up).get('chunks', [])).casefold()
            except Exception as error:  # A page error fails this workflow and the next one still runs.
                failed.append(f'{skill}: {error}' if isinstance(error, CheckFailed)
                              else f'{skill}: {type(error).__name__}: {str(error)[:120]}')
                continue
            denied = [match.group(0) for match in self.DENIAL.finditer(answer)]
            if denied:
                failed.append(f'{skill}: the follow-up denied the skill ({denied}): {answer[:80]!r}')
                continue
            done.append(skill + (f' ({held} history entries held back)' if held else ''))
        if failed:
            raise CheckFailed(f'{len(failed)} of {len(self.WORKFLOWS)} workflows failed: ' + '; '.join(failed))
        return 'each workflow read its skill, ran its helper, and the follow-up kept to it: ' + ', '.join(done)

    def _connector(self, label):
        rows = self.read('/settings/panels/connectors/data').get('rows', [])
        return next((row for row in rows if row['label'] == label), None)

    def _with_connector(self, body):
        """Run ``body`` with the test connector ready, then release it, also after a failure. The open connector
        adds its release text to the detail; the extension's connector has no release and adds nothing."""
        connector = self.connector
        release = getattr(connector, 'release', None)
        try:
            connector.ready(self)
            detail = body(connector)
        except Skipped:
            raise
        except CheckFailed as failed:
            if release is None:
                raise
            raise CheckFailed(str(failed)[:110] + release(self)) from None
        except BaseException:
            if release is not None:
                release(self)
            raise
        return detail + ('' if release is None else release(self))

    def mcp_check(self):
        return self._with_connector(self._mcp)

    def admin_check(self):
        """A denied tool call does not run (ADR 0264 approval), and the run is in the member's records."""
        return self._with_connector(self._admin)

    def _mcp(self, connector):
        connector.sign_in(self)
        marker = 'mcp-' + uuid4().hex[:8]
        conversation = self.conversation(self.bot)
        turn = self.turn(conversation, connector.request(marker), approve=True)
        results = [result for name, result in tool_calls(turn) if connector.tool in name]
        if not any(connector.returned(result, marker) for result in results):
            raise CheckFailed(f'the host recorded no {connector.tool} result' + connector.unrecorded)
        return connector.approved

    def _admin(self, connector):
        marker = 'deny-' + uuid4().hex[:8]
        conversation = self.conversation(self.bot)
        turn = self.turn(conversation, connector.request(marker), deny=True)
        calls = tool_calls(turn)
        if not any(connector.tool in name for name, _ in calls):
            raise CheckFailed(f"the agent asked for no {connector.tool} call; tools {[name for name, _ in calls]}"[:160])
        if any(connector.ran(result, marker) for name, result in calls if connector.tool in name):
            raise CheckFailed(f'the denied {connector.tool} call ran')
        # The host records the denial as the call's declined result, or, before that release, as a denied turn.
        declined = any('member declined' in result for name, result in calls if connector.tool in name)
        if not declined and (turn.get('failure') or {}).get('code') != 'operation-denied':
            raise CheckFailed(f"the host recorded no denial: {turn.get('outcome')} {turn.get('failure')}"[:160])
        found = ('' if EXTENSION is None else
                 EXTENSION.recorded(self, sys.modules[__name__], conversation, turn['text'], marker))
        return 'a denied tool call did not run' + found


def run(checkout, names):
    results = []
    for name in names:
        started = time.monotonic()
        try:
            check = getattr(checkout, name + '_check', None)
            detail, passed = (check() if check is not None
                              else EXTENSION_CHECKS[name](checkout, sys.modules[__name__])), True
        except Skipped as exc:
            # The open edition's checks that need the operator's consent; the extension's checks never skip.
            results.append({'check': name, 'passed': True, 'skipped': True, 'detail': 'skipped: ' + str(exc)[:180],
                            'seconds': round(time.monotonic() - started)})
            continue
        except CheckFailed as exc:
            detail, passed = str(exc)[:200], False
        except Exception as exc:
            detail, passed = f'{type(exc).__name__}: {str(exc)[:160]}', False
        results.append({'check': name, 'passed': passed, 'detail': detail, 'seconds': round(time.monotonic() - started)})
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--access', type=Path, required=True)
    parser.add_argument('--bot', help='The first test agent; by default the agent named Checkout one.')
    parser.add_argument('--second-bot', help='The second test agent; by default the agent named Checkout two.')
    parser.add_argument('--only', default=','.join(DEFAULT_CHECKS))
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--skills', default=','.join(CATALOG_SKILLS),
                        help='The catalog check\'s skills, comma separated, or all for every platform seed.')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--public-mcp-check', action='store_true',
                        help='Open edition: run the mcp and admin checks. They add a temporary company connector, call '
                             f'the third-party server {OpenConnector.origin}{OpenConnector.path} with a fixed public '
                             'query, and remove the connector. Without it, the two checks are skipped.')
    parser.add_argument('--public-skills-check', action='store_true',
                        help='Search the public skill hub for google as part of the skills check. '
                             'This sends one public query and installs nothing.')
    parser.add_argument('--public-skill-install-check', action='store_true',
                        help="Install googleworkspace/cli's gws-gmail-read during the skills check on a disposable test computer. "
                             'Requires public skill installation to be enabled. Does not connect to Gmail.')
    args = parser.parse_args(argv)
    names = [name.strip() for name in args.only.split(',') if name.strip()]
    if set(names) - set(CHECKS):
        parser.error('Choose from ' + ', '.join(CHECKS))
    if args.public_skills_check and 'skills' not in names:
        parser.error('--public-skills-check requires the skills check')
    if args.public_skill_install_check and 'skills' not in names:
        parser.error('--public-skill-install-check requires the skills check')
    from qualify_crash_matrix import Driver
    access = json.loads(args.access.read_text())
    # A password member signs in fresh, with a code when it has an authenticator (ADR 0245).
    driver = Driver(access, session=None if access.get('password') else access.get('session'))
    try:
        driver.open()
        bot, second_bot = args.bot, args.second_bot
        if bot is None or second_bot is None:
            found = test_agents(driver.page)
            bot, second_bot = bot or found[0], second_bot or found[1]
        release = running_release(driver.page)
        checkout = Checkout(driver, bot=bot, second_bot=second_bot, timeout=args.timeout,
                            public_mcp=args.public_mcp_check, public_skills=args.public_skills_check,
                            public_skill_install=args.public_skill_install_check)
        # Assistant-only skills (ADR 0241) never reach a member's agent, so `all` leaves them out.
        sys.path.insert(0, str(SEEDS.parents[1]))
        from workspaces.skill_catalog_contract import ASSISTANT_ONLY_SKILLS
        checkout.skills = (sorted(path.parent.name for path in SEEDS.glob('*/SKILL.md')
                                  if path.parent.name not in ASSISTANT_ONLY_SKILLS) if args.skills == 'all'
                           else [name.strip() for name in args.skills.split(',') if name.strip()])
        results = run(checkout, names)
    finally:
        driver.close()
    lines, passed = summary(results)
    print(f"release {release['version']} ({release['commit']}) on {access['origin']}")
    print('\n'.join(lines))
    print('PASS' if passed else 'FAIL')
    if args.report is not None:
        # The report file keeps the results beside the release (ADR 0268 delivery 2).
        args.report.write_text(json.dumps({'passed': passed, 'results': results, 'release': release,
                                           'origin': access['origin']}, indent=1))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
