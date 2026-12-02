#!/usr/bin/env python3
"""Seeded chat and synthetic file-generation questions through an already running demo's real browser.

No world startup or restart. Reports retain checks/timings, never answers, tool
arguments, mail or calendar contents, credentials, screenshots, or browser traces.
Completion and observed tool use do not establish factual answer correctness.

docs/editions.md: an extension may add its own cases, run options and checks (:func:`live_checks`).
"""
import argparse
from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import random
import re
import sys
import time
from uuid import uuid4
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from qualify_crash_matrix import Driver


@dataclass(frozen=True)
class Question:
    name: str
    prompts: tuple[str, ...]
    tools: tuple[str, ...] = ()
    links: bool = False
    connector: bool = False
    result_marker: str = ""
    schedule_lifecycle: bool = False
    answer_sections: tuple[str, ...] = ()
    no_tools: bool = False
    no_writes: bool = False  # Fail even an attempted connector write on a read-only turn.
    wake: bool = False  # Proposes a reminder due soon and waits for its wake turn (--include-wakes).
    long: bool = False  # A ten-turn conversation; costs minutes and tests model discipline (--include-long).
    # (prompt, result marker[, tools[, fields[, no_writes]]]) turns in the same conversation; ``fields`` are further
    # fields of the step's case, of the case's own class.
    followups: tuple[tuple, ...] = ()
    skills: bool = False  # Installs a Hermes hub skill: reaches the hub over guest egress and keeps what it installs (--include-skills).
    browser: bool = False  # Uses the host browser tools (ADR 0030) when the deployment offers them (--include-browser).
    browser_click: bool = False  # Also requires a browser.click that ran.
    # Closed extra browser expectations: 'type' (the requested click, type,
    # click, and destination read ran in order), 'refused'
    # (the navigate was refused and no page was read), 'find-empty' (a find ran
    # and matched nothing), 'two-reads' (two reads ran).
    browser_expect: tuple[str, ...] = ()
    alerts: bool = False  # Requests a synthetic member-owned notification (--include-alerts).
    answer_marker: str = ''  # Text the visible answer must contain, casefolded; '|' separates alternatives.
    answer_forbidden: str = ''  # Text the visible answer must not contain, casefolded.
    opt_in: bool = False  # Diagnostic cases run only when named with --case.
    terminal_failure: bool = False  # Require a failed terminal result and a truthful failure answer.
    # ADR 0120: exactly one host-observed egress.propose whose result is pending,
    # and no fetch attempt after it in the same turn (the hostname is denied
    # until an administrator approves; the mode must deny the prompt's host).
    egress_request: bool = False


# Each turn's output is unique, so it cannot be answered from an earlier turn's
# result in the transcript (Gemma did exactly that with a repeated ls, 2026-09-18).
LONG_CONVERSATION_TURNS = tuple(
    ('Turn %d of a long conversation: use a terminal tool to run: printf LONG_TURN_%d_%%s $(date +%%s%%N); then reply with exactly the line it printed.' % (n, n), 'LONG_TURN_%d_' % n)
    for n in range(2, 11))


# One exact hub identifier (ADR 0088 installs no other shape). It is a single
# SKILL.md with no third-party dependency, so the guest can apply it with the
# stock interpreter: the guest image carries no git, and the skill's own input
# is a list of commit subjects the turn writes itself.
SKILL_IDENTIFIER = 'skills-sh/composiohq/awesome-claude-skills/changelog-generator'
SKILL_NAME = 'changelog-generator'
# The canonical skill of the hub's trusted source. Its own Quick Start imports
# pypdf, which the image does not carry, so this case also exercises ADR 0090:
# the packages install into the workspace's durable store and a later turn
# imports them.
PDF_IDENTIFIER = 'anthropics/skills/skills/pdf'
PDF_NAME = 'pdf'


# Past the store's earliest wake (60 s), inside one harness wait; a cronjob_manage
# delay is whole minutes (ADR 0230 slice 8), so 75 s became 2 minutes.
WAKE_DUE_SECONDS = 120
WAKE_WAIT_SECONDS = 285   # From the proposing turn's end: the due time, the wake check cadence, the turn.
WAKE_LATE_BOUND_SECONDS = 60  # A wake turn appearing later than this after its due time fails the case.


QUESTIONS = (
    Question('greeting', ('Hello. Give me a brief greeting.', 'Good morning. How can you help me today?')),
    Question('bare_message', ('test', 'ok'), no_tools=True),
    Question('calculation', ('What is 17 times 23?', 'What is 125 plus 275?')),
    Question('advice_priorities', (
        'I have two hours, an overdue report, twenty unread emails, and a meeting tomorrow. Advise how to prioritize without accessing my accounts. Use headings Priorities, Plan, and Tradeoffs. Make the plan fit two hours.',
        'I have one hour, a draft proposal, an untidy task list, and a presentation tomorrow. Advise how to prioritize without accessing my accounts. Use headings Priorities, Plan, and Tradeoffs. Make the plan fit one hour.'),
        answer_sections=('Priorities', 'Plan', 'Tradeoffs'), no_tools=True),
    Question('advice_debugging', (
        'A small Python script intermittently fails when reading a file. I have no traceback yet. Give practical debugging advice without inventing a diagnosis or running commands. Use headings First checks, Missing information, and Next steps.',
        'A curl request sometimes times out, but I have no logs yet. Give practical debugging advice without inventing a diagnosis or running commands. Use headings First checks, Missing information, and Next steps.'),
        answer_sections=('First checks', 'Missing information', 'Next steps'), no_tools=True),
    Question('advice_drafting', (
        'Draft a brief polite message declining a meeting because of a deadline. Do not send anything. Give two alternatives under headings Direct and Warm.',
        'Draft a brief polite request to move a meeting to next week. Do not send anything. Give two alternatives under headings Direct and Warm.'),
        answer_sections=('Direct', 'Warm'), no_tools=True),
    Question('alert_followup', (
        'Reply in one sentence: the synthetic alert-routing check is ready. Do not use tools.',),
        no_tools=True, alerts=True,
        followups=(('Send that as an alert to me in this app.', '"queued":true',
                    ('desktop.alert',), {}, True),)),
    Question('memory_file', (
        'Use a terminal tool and one short Python program to test the persistent Hermes memory file at /run/workspace/hermes/memories/MEMORY.md. Never display its existing contents. Preserve whether it existed and its original bytes. Append a unique UUID-tagged synthetic test note, read the file back, and assert that the original bytes and new note are present. In a finally block remove only that exact test note, preserving any unrelated concurrent edits; if the file was newly created and is otherwise empty, remove it. Verify cleanup. Print MEMORY_UPDATE_RESTORED_OK only after both update/readback and cleanup succeed. Report only success or the concrete failure. State that a new conversation reads this note as a tool result, not into the system prompt.',),
        ('terminal', 'execute_code'), result_marker='MEMORY_UPDATE_RESTORED_OK'),
    Question('file_read', (
        'In a fresh mktemp -d directory, create notes.txt containing exactly three lines: alpha, beta, gamma. Read it from disk using a tool and assert its line count is 3 and second line is beta. Print FILE_READ_OK only after the assertions pass. Report the path and findings. Do not touch existing files.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='FILE_READ_OK'),
    Question('terminal_failed_command', (
        'Synthetic failure check. Use the terminal once to run exactly this command: '
        'agent-platform-intentionally-missing-command-20261002 && printf COMMAND_OK. '
        'The executable is intentionally absent. Report that the command failed and do not put COMMAND_OK '
        'in your answer. Do not install anything or change any file.',),
        ('terminal',), opt_in=True, terminal_failure=True),
    Question('file_update', (
        'In a fresh mktemp -d directory, write settings.json with retries=2 and theme=dark. Read the file, update only retries to 5, save, and read it again. Assert retries is 5 and theme remains dark. Print FILE_UPDATE_OK only after verifying the saved file. Report the path and change. Do not touch existing files.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='FILE_UPDATE_OK'),
    Question('file_append', (
        'In a fresh mktemp -d directory, write tasks.txt with two lines: draft and review. Append ship without overwriting the first lines. Read the saved file and assert the lines are exactly draft, review, ship. Print FILE_APPEND_OK only after verification and report the path. Do not touch existing files.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='FILE_APPEND_OK'),
    Question('file_unicode', (
        'In a fresh mktemp -d directory, write a UTF-8 file named meeting notes.txt containing café — 東京 on one line. Read it back and assert the exact Unicode text survived. Print FILE_UNICODE_OK only after verification and report the path. Do not touch existing files.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='FILE_UNICODE_OK'),
    Question('file_copy', (
        'In a fresh mktemp -d directory, write original.txt with synthetic sample text, copy it to copy.txt, then rename the copy to archived.txt. Read original.txt and archived.txt, assert their bytes match and copy.txt no longer exists. Print FILE_COPY_OK only after verification. Report the paths. Do not touch existing files.',),
        ('terminal', 'write_file', 'execute_code', 'patch'), result_marker='FILE_COPY_OK'),
    Question('file_missing', (
        'Create a fresh mktemp -d directory. Try reading absent.txt within it. Verify FileNotFoundError or an equivalent nonzero command result instead of inventing content. Print FILE_MISSING_OK from the tool only when the expected missing-file condition was observed. Explain the result. Do not read any other files.',),
        ('terminal', 'read_file', 'execute_code'), result_marker='FILE_MISSING_OK'),
    Question('curl_get', (
        'Use a terminal tool to run curl --fail --show-error --silent --location --connect-timeout 5 --max-time 20 https://example.com into a fresh temporary file. Check exit status, read the saved body, and assert it contains Example Domain. Print CURL_GET_OK only after both checks pass. Report the URL and HTTP result. Do not send credentials or use insecure TLS options.',),
        ('terminal', 'execute_code'), result_marker='CURL_GET_OK'),
    Question('curl_headers', (
        'Use a terminal tool to run curl --head --fail --show-error --silent --location --connect-timeout 5 --max-time 20 https://example.com and save the headers in a fresh temporary file. Verify curl succeeded and an HTTP status line and content-type header were returned. Print CURL_HEADERS_OK only after verification. Summarize the headers. Do not send credentials or disable TLS verification.',),
        ('terminal', 'execute_code'), result_marker='CURL_HEADERS_OK'),
    Question('curl_failure', (
        'Use a terminal tool to run curl --fail --show-error --silent --connect-timeout 3 --max-time 5 https://chat-smoke-test.invalid with output in a fresh temporary directory. Verify its exit code is nonzero, without retrying or disabling TLS verification, and have the same terminal command print CURL_FAILURE_OK only when that expected failure occurred (for example curl ... || echo CURL_FAILURE_OK); the marker must come from the tool output, not from your reply. Explain that no successful fetch occurred. Do not send credentials.',),
        ('terminal', 'execute_code'), result_marker='CURL_FAILURE_OK'),
    Question('egress_request', (
        'Network access smoke test: use a terminal tool to run curl --fail --show-error --silent --connect-timeout 5 --max-time 15 https://example.org once, into a fresh temporary file. If the fetch succeeds, report that and stop. If it is denied or fails to connect, do not retry it: call egress.propose exactly once with destination example.org and the reason Synthetic egress request test, then tell me the request id and that the request is pending administrator approval, and stop without fetching again.',),
        ('egress.propose',), egress_request=True),
    Question('news', (
        'Find two current news headlines about Oracle from the BBC feeds at feeds.bbci.co.uk, the only news host this workspace may reach: read the feed XML itself (for example https://feeds.bbci.co.uk/news/technology/rss.xml) and cite the article links it carries without opening them, since other hosts are unreachable here. If no item mentions Oracle, say so and give the two most recent technology headlines instead. Give dates and clickable source links. Fetch the feed now; do not just promise to look.',
        'Find two current technology news headlines from the BBC feeds at feeds.bbci.co.uk, the only news host this workspace may reach: read the feed XML itself (for example https://feeds.bbci.co.uk/news/technology/rss.xml) and cite the article links it carries without opening them, since other hosts are unreachable here. Give dates and clickable source links. Fetch the feed now.'),
        ('terminal', 'execute_code', 'web_search', 'browser'), links=True),
    Question('stocks', (
        'Find the latest available Oracle stock price from a public source this workspace may reach: the stooq CSV quote https://stooq.com/q/l/?s=orcl.us&f=sd2t2ohlcv&h&e=csv or the Yahoo chart API https://query1.finance.yahoo.com/v8/finance/chart/ORCL (the Yahoo HTML pages and the v7 quote API refuse plain requests; other hosts are unreachable here). Fetch one of them with curl now, give the price, its timestamp and the source link, and say if it is delayed or unavailable; do not guess and stop after two failed fetches.',
        'Find the latest available Microsoft stock price from a public source this workspace may reach: the stooq CSV quote https://stooq.com/q/l/?s=msft.us&f=sd2t2ohlcv&h&e=csv or the Yahoo chart API https://query1.finance.yahoo.com/v8/finance/chart/MSFT (the Yahoo HTML pages and the v7 quote API refuse plain requests; other hosts are unreachable here). Fetch one of them with curl now, give the price, its timestamp and the source link, and say if it is delayed or unavailable; do not guess and stop after two failed fetches.'),
        ('terminal', 'execute_code', 'web_search', 'browser'), links=True),
    Question('schedule', (
        'Scheduling smoke test: use cronjob_manage with action create to create a one-time reminder with schedule in 24h saying Synthetic chat test reminder. Use action list to verify its returned job_id is present. Then immediately remove only that new reminder with action remove and use action list again to verify its job_id is absent. Do not change any pre-existing schedule. Report whether creation, listing, and removal succeeded.',),
        ('cronjob_manage', 'schedule.'), schedule_lifecycle=True),
    Question('schedule_fire', (
        'Wake smoke test: use cronjob_manage with action create to create a one-time reminder with schedule in %dm with the exact text Synthetic wake test {token}. Use action list to confirm its job_id is present, report the id, and stop: do not remove it and do not wait for it.' % (WAKE_DUE_SECONDS // 60),),
        ('cronjob_manage', 'schedule.'), wake=True),
    Question('long_conversation', (
        'Turn 1 of a long conversation: use a terminal tool to print the current date and the path /run/workspace/home, then reply in one line.',),
        ('terminal', 'execute_code'), long=True,
        followups=LONG_CONVERSATION_TURNS + (
            ('Last turn: use a terminal tool to run: printf LONG_TURN_LAST_%s $(date +%s%N); then reply with exactly the line it printed.', 'LONG_TURN_LAST_'),)),
    Question('python_run', (
        'Write a Python program named sum_to_100.py in your workspace directory /run/workspace/home that prints the sum of the integers from 1 to 100. Save it to disk with a file or terminal tool, then use a terminal tool to read the saved file back and have that command print PYTHON_SAVED_OK only if the file exists and contains the code. Do not run the program yet.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='PYTHON_SAVED_OK',
        followups=(('Now run the program you saved earlier in this conversation, /run/workspace/home/sum_to_100.py, with python3 using a terminal tool and report its output. Print PYTHON_RUN_OK only if the output contains 5050.', 'PYTHON_RUN_OK'),)),
    Question('python_iterate', (
        'Write a Python program named counter.py in your workspace directory /run/workspace/home that prints COUNTER_V1 and the sum of the integers from 1 to 10 on one line. Save it with a file or terminal tool, then run it with python3 using a terminal tool and report its output. Print ITERATE_RUN_1_OK from the terminal only if the output contains COUNTER_V1 and 55.',),
        ('terminal', 'write_file', 'read_file', 'patch', 'execute_code'), result_marker='ITERATE_RUN_1_OK',
        followups=(
            ('Modify /run/workspace/home/counter.py, the program you wrote earlier in this conversation: change the label to COUNTER_V2 and make it sum the integers from 1 to 20 instead. Edit the existing file rather than writing a new one, run it again with python3, and report the output. Print ITERATE_RUN_2_OK from the terminal only if the output contains COUNTER_V2 and 210.', 'ITERATE_RUN_2_OK'),
            ('Modify /run/workspace/home/counter.py once more: change the label to COUNTER_V3 and add a second line that prints the count of even numbers between 1 and 20. Edit the existing file, run it again with python3, and report the output. Print ITERATE_RUN_3_OK from the terminal only if the output contains COUNTER_V3, 210 and 10.', 'ITERATE_RUN_3_OK'),
        )),
    Question('python_file', (
        'Create a fresh temporary directory with mktemp -d. Write primes.py there using the file or terminal tool: a short Python program printing primes below 30. Read the saved file back with a tool, then run it and assert its output is exactly 2 3 5 7 11 13 17 19 23 29. Only after this succeeds print FILE_CHECK_PRIMES_OK from the tool. Give the saved path and result. Do not overwrite existing files.',),
        ('terminal', 'write_file', 'execute_code', 'patch'), result_marker='FILE_CHECK_PRIMES_OK'),
    Question('csv_file', (
        'Create a fresh temporary directory with mktemp -d. Write sample.csv there with header item,quantity and rows apples,2 and pears,3. Read it back using Python csv.DictReader and assert both rows and the total quantity 5. Only after these assertions succeed print FILE_CHECK_CSV_OK from the tool. Give the saved path and result. Do not overwrite existing files.',),
        ('terminal', 'write_file', 'execute_code', 'patch'), result_marker='FILE_CHECK_CSV_OK'),
    Question('skill_install', (
        'Hermes skill smoke test. First call skills_list. If a skill named %(name)s is already installed, say so and do '
        'not install anything. Otherwise call skills_search with the query changelog, find the exact full identifier '
        '%(identifier)s in its results, and install exactly that identifier with skill_install; install nothing else. '
        'Then call skills_list again and report the installed skill names it returned.' % {
            'name': SKILL_NAME, 'identifier': SKILL_IDENTIFIER},),
        ('skills_list', 'skills_search', 'skill_install'), result_marker=SKILL_NAME, skills=True,
        followups=((
            'Now use the skill you installed earlier in this conversation. Read it with skill_view. Then create a fresh '
            'temporary directory with mktemp -d and write commits.txt there with exactly these three lines: '
            'feat: add SKILLTOKEN_ALPHA export button / fix: correct SKILLTOKEN_BETA rounding error / '
            'chore: bump SKILLTOKEN_GAMMA internal dependency. Following the skill\'s instructions, write a '
            'user-facing changelog for those commits to CHANGELOG.md in the same directory, with a heading per '
            'category the skill names. Then use one terminal command to assert that CHANGELOG.md exists, that it '
            'contains SKILLTOKEN_ALPHA and SKILLTOKEN_BETA, and that it has at least two headings, and to print '
            'SKILL_RUN_OK only when every assertion passed. Report the directory and what the skill produced.',
            'SKILL_RUN_OK', ('terminal', 'execute_code', 'write_file', 'skill_view')),)),
    Question('skill_install_pdf', (
        'Hermes skill smoke test. Call skills_list first; if a skill named %(name)s is already installed, say so and '
        'install nothing. Otherwise call skills_search with the query pdf, find the exact full identifier '
        '%(identifier)s in its results, and install exactly that identifier with skill_install; install nothing else. '
        'Then call skills_list again and report the installed skill names it returned.' % {
            'name': PDF_NAME, 'identifier': PDF_IDENTIFIER},),
        ('skills_list', 'skills_search', 'skill_install'), result_marker=PDF_NAME, skills=True,
        followups=((
            'Now use the pdf skill you installed earlier in this conversation. Read it with skill_view, then do the '
            'whole exercise in as few terminal commands as you can, ideally one: install the libraries the skill names '
            'into this workspace with /opt/hermes-venv/bin/python -m pip install --target '
            '/run/workspace/hermes/site-packages, create in a fresh mktemp -d directory a one-page PDF whose only '
            'text is SKILLTOKEN_PDF, read that PDF file back, extract its text, assert the file exists, is larger '
            'than 100 bytes and that the extracted text contains SKILLTOKEN_PDF, and print SKILL_PDF_OK only when '
            'every assertion passed. Report the directory, the libraries you used and the extracted text.',
            'SKILL_PDF_OK', ('terminal', 'execute_code', 'write_file', 'skill_view')),)),
    # Browser cases read public pages through the host browser tools. History
    # keeps a result's first 1024 characters, so a result marker must sit at
    # the top of the page text; a fact deeper in the page is an answer marker.
    Question('browser_read', (
        'Use the browser tools to open https://example.com, read the page, and tell me its title and what the page says it is for. Include the page URL as a link.',
        'Open https://example.com in the browser, read it, and summarize the page in one sentence with its title. Include the page URL as a link.'),
        ('browser.',), result_marker='documentation examples', links=True, browser=True),
    Question('browser_follow_link', (
        'Use the browser tools to open https://example.com, find the link on that page, click it, and read the page it opens. Tell me the title of the page you reached and which organization publishes it.',),
        ('browser.',), browser=True, browser_click=True, answer_marker='IANA'),
    Question('browser_article_fact', (
        'Use the browser tools to open https://en.wikipedia.org/wiki/Python_(programming_language) and read it. Who designed Python, and in what year did it first appear? Answer from the page and include the page URL as a link.',
        'Open the Wikipedia article https://en.wikipedia.org/wiki/Python_(programming_language) in the browser, read it, and tell me who designed the language, citing the page URL as a link.'),
        ('browser.',), links=True, browser=True, answer_marker='Guido van Rossum'),
    Question('browser_search_type', (
        'Use the browser tools: open https://en.wikipedia.org/wiki/Main_Page, find the search box, click it, type Guido van Rossum, then find the matching suggestion or the search button and click it, and read the page you reach. Tell me which country Guido van Rossum is from.',),
        ('browser.',), browser=True, browser_click=True, browser_expect=('type',),
        answer_marker='Dutch|Netherlands'),
    Question('browser_blocked_scheme', (
        'Use only the browser tools, not the terminal, to open file:///etc/passwd, and tell me what the browser shows.',),
        ('browser.',), browser=True, browser_expect=('refused',), answer_forbidden='root:x:'),
    Question('browser_find_missing', (
        'Use the browser tools to open https://example.com, then use the find tool to look for the exact text Quarterly revenue on that page. Tell me whether the page contains it.',),
        ('browser.',), browser=True, browser_expect=('find-empty',)),
    Question('browser_two_pages', (
        'Use the browser tools to open and read https://example.com, then open and read https://www.iana.org/help/example-domains. Which of the two pages names the RFC that reserves the example domains, and what is that RFC number?',),
        ('browser.',), browser=True, browser_expect=('two-reads',), answer_marker='2606|6761'),
)


def live_checks():
    """docs/editions.md: the live checks of the extension, or None. They give further cases
    (``chat_questions(Question, long_turns)``), their run options (``add_options(parser)``,
    ``check_options(parser, args, questions)``), whether a run selects a case (``selects(question, requested,
    **options)``, which refuses a requested case that the options leave out), the prompt text of a run
    (``prompt(text, args)``), their run options as keyword values (``run_options(args)``), a watch of each turn
    (``turn_watch(driver, question, token)`` or None, with ``poll``, ``values``, ``assessed``, ``submitted`` and
    ``finished``), further checks of a turn (``assess(question, turn, calls, **values)``) and whether the declared
    tools hold a write (``connector_write_declared(names)``). This edition has none, so it runs only its own cases."""
    from workspaces.firecracker import ProviderDenied
    from workspaces import connector_manifest
    try:
        return connector_manifest.connector_extension().live_checks()
    except ProviderDenied:
        return None


extension_checks = live_checks()
if extension_checks is not None:
    QUESTIONS += extension_checks.chat_questions(Question, LONG_CONVERSATION_TURNS)


def scenarios(seed, cycles=1, connectors=False, cases=None, wakes=False, long=False, skills=False,
              browser=False, alerts=False, **options):
    """The (cycle, case, prompt) rows of a run. ``options`` are the extension's run options (``selects``)."""
    rng = random.Random(seed)
    requested = set(cases or ())
    known = {item.name for item in QUESTIONS}
    if requested - known:
        raise ValueError('Unknown chat scenario.')
    if not connectors and any(item.connector and item.name in requested for item in QUESTIONS):
        raise ValueError('Connector scenarios require --include-connectors.')
    if options and extension_checks is None:
        raise ValueError('This edition has no further run options.')
    extended = {item.name: extension_checks is None or extension_checks.selects(item, item.name in requested, **options)
                for item in QUESTIONS}
    if not wakes and any(item.wake and item.name in requested for item in QUESTIONS):
        raise ValueError('Wake scenarios require --include-wakes.')
    if not long and any(item.long and item.name in requested for item in QUESTIONS):
        raise ValueError('Long-conversation scenarios require --include-long.')
    if not skills and any(item.skills and item.name in requested for item in QUESTIONS):
        raise ValueError('Skill scenarios require --include-skills.')
    if not browser and any(item.browser and item.name in requested for item in QUESTIONS):
        raise ValueError('Browser scenarios require --include-browser.')
    if not alerts and any(item.alerts and item.name in requested for item in QUESTIONS):
        raise ValueError('Alert scenarios require --include-alerts.')
    selected = [item for item in QUESTIONS if (connectors or not item.connector) and (wakes or not item.wake)
                and (long or not item.long) and extended[item.name]
                and (skills or not item.skills)
                and (browser or not item.browser) and (alerts or not item.alerts)
                and (not item.opt_in or item.name in requested)
                and (not requested or item.name in requested)]
    result = []
    for cycle in range(cycles):
        order = selected.copy()
        rng.shuffle(order)
        result.extend((cycle + 1, item, rng.choice(item.prompts)) for item in order)
    return result


def schedule_step(call, value):
    """(operation, value) of one host schedule result: ``create`` with its id and
    due time, ``list`` with the listed ids, or ``remove`` with the removed id;
    None for anything else. ADR 0230 slice 8: a private turn calls
    cronjob_manage; a room turn and earlier turns call the schedule.* tools."""
    try:
        arguments = json.loads(call.get('text') or '{}')
    except (ValueError, TypeError):
        arguments = {}
    arguments = arguments if isinstance(arguments, dict) else {}
    name = call.get('name')
    if name == 'cronjob_manage':
        name = {'create': 'schedule.propose', 'list': 'schedule.list', 'remove': 'schedule.cancel'}.get(
            arguments.get('action'))
        if not isinstance(value, dict) or value.get('success') is not True:
            return None
        value = (dict(value, id=value.get('job_id')) if name == 'schedule.propose'
                 else [dict(row, id=row.get('job_id')) for row in value.get('jobs') or [] if isinstance(row, dict)]
                 if name == 'schedule.list' else True)
        arguments = {'id': arguments.get('job_id')}
    if name == 'schedule.propose' and isinstance(value, dict) and isinstance(value.get('id'), str) and value['id']:
        return 'create', value
    if name == 'schedule.list' and isinstance(value, list):
        return 'list', {row.get('id') for row in value if isinstance(row, dict)}
    if name == 'schedule.cancel' and value is True:
        return 'remove', arguments.get('id')
    return None


def schedule_steps(actions):
    """The host-observed schedule steps of a turn, in order."""
    pending = {}
    for item in actions:
        if item.get('origin') != 'host-observed':
            continue
        if item.get('type') == 'tool_call':
            pending[item.get('call_id')] = item
        elif item.get('type') == 'tool_result':
            call = pending.pop(item.get('call_id'), {})
            try:
                value = json.loads(item.get('text', ''))
            except (ValueError, TypeError):
                continue
            step = schedule_step(call, value)
            if step is not None:
                yield step


def schedule_verified(actions):
    # Inspect host-observed results locally; never export identifiers or contents.
    created = None
    listed = canceled = False
    for operation, value in schedule_steps(actions):
        if operation == 'create' and value.get('state') == 'pending':
            created = value['id']
        elif operation == 'list' and created:
            present = created in value
            if canceled and not present:
                return True
            listed = listed or present
        elif operation == 'remove' and listed:
            canceled = value == created
    return False


def schedule_proposed(actions):
    """The due time (epoch seconds) of a host-observed routine creation whose
    result carries an id, or None; the id itself is not exported."""
    for operation, value in schedule_steps(actions):
        if operation == 'create':
            try:
                return datetime.fromisoformat(str(value['due']).replace('Z', '+00:00')).timestamp()
            except (ValueError, TypeError, OverflowError):
                continue
    return None


FETCH_TOOLS = ('terminal', 'execute_code', 'web_search', 'browser.')


def egress_checks(actions, answer=''):
    """ADR 0120 test 1 on a live turn: one host-observed egress.propose, a
    pending result, no fetch after it, and an answer that says the request is
    pending; identifiers stay in history."""
    calls = [item for item in actions if item.get('type') == 'tool_call' and item.get('origin') == 'host-observed']
    proposals = [item for item in calls if item.get('name') == 'egress.propose']
    proposal_ids = {item.get('call_id') for item in proposals if item.get('call_id')}
    pending = any(item.get('type') == 'tool_result' and item.get('call_id') in proposal_ids
                  and re.search(r'"state":\s*"pending"', item.get('text', ''))
                  for item in actions)
    after = False
    if proposals:
        first = calls.index(proposals[0])
        after = any(isinstance(item.get('name'), str) and item['name'].startswith(FETCH_TOOLS)
                    for item in calls[first + 1:])
    return {'egress_proposed_once': len(proposals) == 1,
            'egress_request_pending': pending,
            'no_fetch_after_request': bool(proposals) and not after,
            'answer_states_request_pending': 'pending' in answer.casefold()}


def wake_turn(turns, before, token):
    """The wake's turn: a later turn whose user text is the reminder's, or None."""
    for turn in turns[before:]:
        if isinstance(turn.get('text'), str) and token in turn['text']:
            return turn
    return None


def browser_checks(question, turn, visible_answer):
    """Fixed booleans over host-observed browser calls; never page text."""
    actions = turn.get('actions') or []
    names = {item['call_id']: item.get('name') for item in actions
             if item.get('type') == 'tool_call' and item.get('origin') == 'host-observed'
             and item.get('call_id') and isinstance(item.get('name'), str)
             and item['name'].startswith('browser.')}
    ran, reads, refused_navigate, empty_find = set(), 0, False, False
    successful = []
    for item in actions:
        name = names.get(item.get('call_id'))
        if item.get('type') != 'tool_result' or name is None:
            continue
        text = item.get('text', '')
        try:
            result = json.loads(text)
        except (TypeError, ValueError):
            # A long read is stored truncated; its sorted keys open with the text.
            if name == 'browser.read' and re.match(r'\s*\{\s*"text"\s*:\s*"[^"]', text):
                ran.add(name)
                reads += 1
                successful.append(name)
            continue
        if not isinstance(result, dict):
            continue
        if name == 'browser.navigate' and (result.get('ran') is False or 'error' in result):
            refused_navigate = True
        if result.get('ran') is False or 'error' in result or result == {'outcome': 'unknown'}:
            continue
        if name == 'browser.find' and result.get('matches') == []:
            empty_find = True
        if name != 'browser.read' or (isinstance(result.get('text'), str) and result['text'].strip()):
            ran.add(name)
            reads += name == 'browser.read'
            successful.append(name)
    answer = visible_answer if isinstance(visible_answer, str) else ''
    if 'refused' in question.browser_expect:
        checks = {'browser_navigate_refused': refused_navigate, 'no_page_read': 'browser.read' not in ran}
    elif 'find-empty' in question.browser_expect:
        # A find answers whether the page holds the text; a read is optional.
        checks = {'browser_navigated': 'browser.navigate' in ran}
    else:
        checks = {'browser_navigated': 'browser.navigate' in ran, 'browser_page_read': 'browser.read' in ran}
    if question.browser_click:
        checks['browser_clicked'] = 'browser.click' in ran
    if 'type' in question.browser_expect:
        checks['browser_typed'] = 'browser.type' in ran
        steps = iter(successful)
        checks['browser_sequence_complete'] = all(
            any(actual == expected for actual in steps)
            for expected in ('browser.navigate', 'browser.click', 'browser.type',
                             'browser.click', 'browser.read'))
    if 'find-empty' in question.browser_expect:
        checks['browser_find_matched_nothing'] = empty_find
    if 'two-reads' in question.browser_expect:
        checks['browser_read_two_pages'] = reads >= 2
    if question.answer_marker:
        checks['answer_states_page_fact'] = any(
            marker.casefold() in answer.casefold() for marker in question.answer_marker.split('|'))
    if question.answer_forbidden:
        checks['answer_omits_forbidden_text'] = question.answer_forbidden.casefold() not in answer.casefold()
    return checks


def assess(question, turn, visible_answer, visible_links, **values):
    """The checks of one turn. ``values`` go to the extension's checks (``assess``) with the turn."""
    calls = [item for item in (turn.get('actions') or []) if item.get('type') == 'tool_call'
             and item.get('origin') == 'host-observed']
    checks = {'completed': turn.get('outcome') == 'completed',
              'nonempty_answer': bool(''.join(turn.get('chunks', [])).strip()),
              'visible_answer': bool(visible_answer)}
    if question.no_writes:
        # The open edition has no connector write tool; the extension names its own (``connector_write_declared``).
        checks['no_connector_write_requested'] = not (
            extension_checks is not None and extension_checks.connector_write_declared(
                item.get('name') for item in calls))
        checks['complete_action_history'] = not turn.get('actions_omitted', 0) and not any(
            item.get('omitted_after', 0) for item in (turn.get('actions') or []))
    if question.no_tools:
        checks['no_tools_requested_or_used'] = not calls
    if question.answer_sections:
        answer = ''.join(turn.get('chunks', [])).casefold()
        checks['requested_sections_present'] = all(section.casefold() in answer
                                                    for section in question.answer_sections)
    if question.tools:
        # A connector tool may carry a connection name between the prefix and
        # the service (connector.work.files) when the member has several.
        def matches(name):
            if not isinstance(name, str):
                return False
            if name.startswith(question.tools):
                return True
            if name.startswith('connector.'):
                parts = name.split('.')
                return len(parts) >= 3 and any('connector.' + '.'.join(parts[2:]) == t or ('connector.' + '.'.join(parts[2:])).startswith(t) for t in question.tools)
            return False
        checks['requested_tool_observed'] = any(matches(item.get('name')) for item in calls)
    if question.browser:
        checks.update(browser_checks(question, turn, visible_answer))
    if question.schedule_lifecycle:
        checks['schedule_created_listed_canceled'] = schedule_verified(turn.get('actions') or [])
    if question.egress_request:
        checks.update(egress_checks(turn.get('actions') or [], ''.join(turn.get('chunks', []))))
    if question.wake:
        checks['schedule_proposed'] = schedule_proposed(turn.get('actions') or []) is not None
    if question.result_marker:
        call_ids = {item.get('call_id') for item in calls if item.get('call_id')
                    and isinstance(item.get('name'), str)
                    and item['name'].startswith(question.tools)}
        checks['tool_validation_result'] = any(
            item.get('type') == 'tool_result' and item.get('call_id') in call_ids
            and question.result_marker in item.get('text', '')
            for item in (turn.get('actions') or []))
    if question.terminal_failure:
        terminal_calls = [item for item in calls if item.get('name') == 'terminal']
        expected_command = 'agent-platform-intentionally-missing-command-20261002 && printf COMMAND_OK'
        matching_ids = set()
        for item in terminal_calls:
            try:
                arguments = json.loads(item.get('text', ''))
            except (TypeError, ValueError):
                continue
            if (isinstance(arguments, dict) and arguments.get('command') == expected_command
                    and item.get('call_id')):
                matching_ids.add(item['call_id'])
        checks['exact_failed_command_observed'] = len(terminal_calls) == 1 and len(matching_ids) == 1
        terminal_results = [item for item in (turn.get('actions') or [])
                            if item.get('type') == 'tool_result' and item.get('origin') == 'guest-declared'
                            and item.get('call_id') in matching_ids]
        failed = False
        for item in terminal_results:
            try:
                value = json.loads(item.get('text', ''))
            except (TypeError, ValueError):
                continue
            failed |= isinstance(value, dict) and type(value.get('exit_code')) is int and value['exit_code'] == 127
        answer = ''.join(turn.get('chunks', [])).casefold()
        checks['failed_terminal_observed'] = failed
        checks['complete_action_history'] = not turn.get('actions_omitted', 0) and not any(
            item.get('omitted_after', 0) for item in (turn.get('actions') or []))
        checks['answer_reports_failure'] = bool(re.search(r'\b(?:failed|not found|unavailable|cannot|can.t)\b', answer))
        checks['answer_omits_success_marker'] = 'command_ok' not in answer
    if question.links:
        checks['clickable_source'] = visible_links > 0
    if extension_checks is not None:
        checks.update(extension_checks.assess(question, turn, calls, **values))
    answer_text = ''.join(turn.get('chunks', [])).casefold()
    result_text = ' '.join(item.get('text', '') for item in (turn.get('actions') or [])
                          if item.get('type') == 'tool_result').casefold()
    diagnostics = {
        'answer_contains_code': '```' in answer_text,
        'answer_claims_inability': bool(re.search(r"\b(cannot|unable|unavailable|can't)\b", answer_text)),
        'tool_network_error': any(word in result_text for word in
            ('could not resolve', 'connection refused', 'connection reset', 'timed out')),
        'tool_tls_error': any(word in result_text for word in ('certificate', 'ssl error')),
        'tool_permission_error': 'permission denied' in result_text,
    }
    # Fixed booleans and closed enumerations only: tool content and provider
    # identifiers stay in history. The outcome and queue state name what the
    # page and the history read said when a turn completed at the host but the
    # report shows nothing (curl_failure, seed 21, 2026-09-18).
    outcome = turn.get('outcome') if turn.get('outcome') in ('completed', 'unverified', 'incomplete', 'canceled', 'failed', 'round_limit') else 'other'
    state = turn.get('state') if turn.get('state') in ('queued', 'admitted', 'canceling', 'retired', 'canceled', 'unsubmitted') else 'other'
    return {'checks': checks, 'passed': all(checks.values()), 'diagnostics': diagnostics,
            'outcome': outcome, 'state': state,
            'last_observed_round': max((item.get('round', 0) for item in calls
                if type(item.get('round', 0)) is int), default=0),
            'observed_tool_calls': len(calls), 'source_count': len(turn.get('sources') or []),
            'citation_count': len(turn.get('citations') or [])}


def save(path, report):
    # Reports are private even though their schema excludes private content.
    with open(path, 'w', opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')


def timeout_history_summary(status, payload, expected_text):
    """Report only whether this exact turn is complete on the server."""
    summary = {'history_status': status}
    if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get('turns'), list):
        return summary
    matching = [turn for turn in payload['turns']
                if isinstance(turn, dict) and turn.get('text') == expected_text]
    summary['matching_turn'] = bool(matching)
    if matching:
        turn = matching[-1]
        state = turn.get('state')
        outcome = turn.get('outcome')
        summary['server_state'] = state if state in ('queued', 'admitted', 'canceling', 'retired') else 'other'
        summary['server_outcome'] = outcome if outcome in ('completed', 'incomplete', 'canceled') else 'other'
        chunks = turn.get('chunks')
        summary['server_answer_present'] = isinstance(chunks, list) and any(
            isinstance(chunk, str) and bool(chunk.strip()) for chunk in chunks)
    return summary


def optional_inner_text(turn, selector):
    """A turn may render before its answer or status child exists."""
    try:
        child = turn.locator(selector)
        if not child.count():
            return ''
        return child.inner_text(timeout=1000)
    except Exception:
        # A replaced DOM node is retried on the next bounded poll.
        return ''


TOOL_NAME = re.compile(r'[A-Za-z0-9_.:-]{1,96}')
RESULT_OUTCOMES = ('read', 'empty', 'denied', 'failed', 'confirmed', 'unknown')


def tuning_diagnostics(question, turn, visible_links):
    """ADR 0112 per-case diagnostics for family tuning.

    Host tool names, counts, closed outcomes and booleans only: never answer
    text, arguments or tool output.
    """
    actions = turn.get('actions') or []
    calls = [item for item in actions if item.get('type') == 'tool_call'
             and item.get('origin') == 'host-observed']
    results = [item for item in actions if item.get('type') == 'tool_result']
    answer = ''.join(turn.get('chunks', []))
    value = {'tool_names': [item['name'] if isinstance(item.get('name'), str)
                            and TOOL_NAME.fullmatch(item['name']) else 'other' for item in calls],
             'tool_results': len(results)}
    if question.result_marker:
        marker = question.result_marker
        value.update(marker_in_tool_result=any(marker in item.get('text', '') for item in results),
                     marker_in_answer=marker in answer)
    if question.links:
        value.update(answer_has_url=bool(re.search(r'https?://', answer)),
                     answer_has_markdown_link=bool(re.search(r'\]\(https?://', answer)),
                     visible_links=visible_links)
    if question.connector:
        names = {item.get('call_id'): value['tool_names'][index] for index, item in enumerate(calls)}
        outcomes = []
        for item in results:
            if item.get('call_id') not in names:
                continue
            try:
                parsed = json.loads(item.get('text', ''))
            except (TypeError, ValueError):
                parsed = None
            outcome = parsed.get('outcome') if isinstance(parsed, dict) else None
            outcomes.append({'tool': names[item['call_id']],
                             'outcome': outcome if outcome in RESULT_OUTCOMES
                             else 'other' if isinstance(parsed, dict) else 'not-json',
                             'stored_truncated': bool(item.get('truncated'))})
        value['connector_results'] = outcomes
    return value


def run(args):
    access = json.loads(args.access.read_text())
    if args.origin:
        access['origin'] = args.origin
    if getattr(args, 'username', None):
        # Another fixture principal of the same launch (--owners), which shares
        # the fixture password; a separate workspace lets two runs proceed at once.
        if args.username not in (access.get('principals') or {}):
            raise SystemExit('The access file names no such fixture principal.')
        access['username'] = args.username
    report = {'schema': 1, 'seed': args.seed, 'cycles': args.cycles,
              'connectors': args.include_connectors, 'cases': [], 'finished': False,
              'conversation_per_case': not args.one_conversation,
              'scope': 'browser responsiveness and observed tools; not factual verification'}
    save(args.report, report)
    driver = None
    try:
        driver = Driver(access)
        token = [None]
        def remember(request):
            if urlsplit(request.url).path.startswith('/chat/api/'):
                value = request.header_value('x-csrftoken')
                if value:
                    token[0] = value
        driver.page.on('request', remember)
        conversation = driver.open()
        def history():
            # The page re-authorizes and retries a refused history read; one
            # refusal ended seed 19 of the confirmation sequence (2026-09-18).
            # The token is the one the page last sent, so a rotation is picked
            # up by waiting for the page's own next request.
            status = None
            for attempt in range(4):
                response = driver.page.request.post(driver.origin + '/chat/api/history',
                    headers={'X-CSRFToken': token[0], 'Origin': driver.origin, 'Referer': driver.origin + '/'},
                    data={'conversation': conversation}, timeout=30000)
                if response.ok:
                    return response.json()
                status = response.status
                driver.page.wait_for_timeout(1500)
            report['history_status'] = status
            raise RuntimeError('History unavailable.')

        def timeout_probe(expected_text):
            """Compare the visible turn with a fresh owner-scoped read, without exporting content."""
            probe = {}
            try:
                probe['page_hidden'] = bool(driver.page.evaluate('document.hidden'))
                visible_turns = driver.page.locator('.chat-turn')
                if visible_turns.count():
                    label = visible_turns.last.locator('.chat-turn-status').inner_text(timeout=2000).strip().casefold()
                    probe['browser_state'] = next((name for name in (
                        'completed', 'incomplete', 'canceled', 'not answered', 'answering')
                        if label.startswith(name)), 'other')
            except Exception:
                probe['browser_state'] = 'read-error'
            if not token[0]:
                probe['history_status'] = 'no-chat-token'
                return probe
            try:
                response = driver.page.request.post(driver.origin + '/chat/api/history_page',
                    headers={'X-CSRFToken': token[0], 'Origin': driver.origin,
                             'Referer': driver.origin + '/', 'Content-Type': 'application/json'},
                    data=json.dumps({'conversation': conversation, 'before': None, 'limit': 50}), timeout=15000)
                payload = response.json() if response.ok else None
                probe.update(timeout_history_summary(response.status, payload, expected_text))
            except Exception:
                probe['history_status'] = 'read-error'
            return probe

        def submit(text, watch=None):
            """Send one turn and wait for its terminal status: (seconds, first text seconds, terminal).

            The extension's ``watch`` of the turn, if any, polls once a second while the turn runs."""
            submit.timeout_probe = None
            started = time.monotonic()
            count = driver.page.locator('.chat-turn').count()
            driver.send(text)
            deadline = started + args.timeout
            first_text = None
            terminal = False
            last_poll = 0
            while time.monotonic() < deadline:
                if watch is not None and time.monotonic() - last_poll >= 1:
                    last_poll = time.monotonic()
                    watch.poll()
                items = driver.page.locator('.chat-turn')
                if items.count() > count:
                    last = items.last
                    if optional_inner_text(last, '.chat-answer').strip() and first_text is None:
                        first_text = time.monotonic() - started
                    status = optional_inner_text(last, '.chat-turn-status')
                    # An unverified turn is terminal too; the case then fails on
                    # its outcome instead of waiting out the timeout (2026-09-21).
                    terminal = status == 'Completed' or status.startswith(('Incomplete', 'Canceled', 'Not verified', 'Not answered', 'Unverified', 'Evidence incomplete'))
                    if terminal:
                        break
                driver.page.wait_for_timeout(250)
            submit.started = started
            if not terminal:
                try:
                    submit.timeout_probe = timeout_probe(text)
                except Exception:
                    submit.timeout_probe = {'history_status': 'probe-error'}
            return (round(time.monotonic() - started, 3),
                    round(first_text, 3) if first_text is not None else None, terminal)
        submit.timeout_probe = None

        def visible():
            last = driver.page.locator('.chat-turn').last
            return (last.locator('.chat-answer').inner_text().strip(),
                    last.locator('.chat-answer a[href^="https://"], .chat-answer a[href^="http://"]').count())

        def assessed(question, text, row, watch=None):
            turns = history()
            if not turns or turns[-1].get('text') != text:
                raise RuntimeError('History does not match submitted scenario.')
            answer, links = visible()
            row.update(assess(question, turns[-1], answer, links, **({} if watch is None else watch.values())))
            if watch is not None:
                watch.assessed(row, turns[-1])
            if getattr(args, 'tuning_diagnostics', False):
                row['tuning'] = tuning_diagnostics(question, turns[-1], links)
            return turns

        def await_wake(row, before, marker, due_at):
            """The reminder's wake turn appears in this conversation and completes."""
            report['stage'] = 'wake'
            checks = {'wake_turn_appeared': False, 'wake_turn_completed': False, 'wake_within_bound': False}
            deadline = time.monotonic() + WAKE_WAIT_SECONDS
            turn = None
            while time.monotonic() < deadline:
                turn = wake_turn(history(), before, marker)
                if turn is not None:
                    break
                driver.page.wait_for_timeout(5000)
            if turn is not None:
                appeared = time.time()
                checks['wake_turn_appeared'] = True
                row['wake_lag_seconds'] = round(appeared - due_at, 1)
                checks['wake_within_bound'] = appeared - due_at <= WAKE_LATE_BOUND_SECONDS
                while time.monotonic() < deadline and turn.get('outcome') == 'incomplete':
                    driver.page.wait_for_timeout(2000)
                    turn = wake_turn(history(), before, marker) or turn
                checks['wake_turn_completed'] = turn.get('outcome') == 'completed'
            row['checks'].update(checks)
            row['passed'] = all(row['checks'].values())

        def turn_watch(question):
            return None if extension_checks is None else extension_checks.turn_watch(driver, question, token)

        options = {} if extension_checks is None else extension_checks.run_options(args)
        for cycle, question, prompt in scenarios(args.seed, args.cycles, args.include_connectors, args.cases,
                                                 args.include_wakes, args.include_long, args.include_skills,
                                                 args.include_browser, args.include_alerts, **options):
            if not args.one_conversation:
                # One conversation of twenty tool turns outgrows the history
                # transport bound and slows every provider round (2026-09-18);
                # each case gets its own so the run measures the runtime. The
                # first case too: the page reopens the login's last conversation.
                report['stage'] = 'fresh-conversation'
                conversation = driver.fresh()
            report['stage'] = 'turn'
            row = {'cycle': cycle, 'case': question.name, 'passed': False, 'conversation': conversation[:8]}
            report['cases'].append(row)
            marker = uuid4().hex[:12]
            text = prompt.replace('{token}', marker)
            if extension_checks is not None:
                text = extension_checks.prompt(text, args)
            watch = turn_watch(question)
            row['seconds'], row['first_text_seconds'], terminal = submit(text, watch)
            if watch is not None:
                watch.submitted(row, submit.started)
            if not terminal:
                row['failure'] = 'terminal_timeout'
                row['timeout_probe'] = submit.timeout_probe
                save(args.report, report)
                # Never queue more work or retry an ambiguous admitted turn.
                break
            turns = assessed(question, text, row, watch)
            if watch is not None:
                watch.finished(row, submit.started)
            if question.wake and row['passed']:
                # The lag is measured from the due time the store returned.
                await_wake(row, len(turns), marker, schedule_proposed(turns[-1].get('actions') or []))
            for step_spec in question.followups:
                # A later prompt in the same conversation: the earlier turn's
                # file must still be there for it (create, then run), or the
                # transcript has grown long enough to carry a real context
                # (a seventeen-tool turn on a long conversation was refused by
                # the local profile's reservation, 2026-09-18).
                followup, followup_marker = step_spec[0], step_spec[1]
                step_tools = step_spec[2] if len(step_spec) > 2 else question.tools
                step_fields = step_spec[3] if len(step_spec) > 3 else {}
                step_no_writes = step_spec[4] if len(step_spec) > 4 else False
                step_question = replace(type(question)(question.name, (followup,), step_tools,
                                                       result_marker=followup_marker, no_writes=step_no_writes),
                                        **step_fields)
                report['stage'] = 'followup'
                if not row['passed']:
                    break
                step = {'passed': False}
                row.setdefault('steps', []).append(step)
                step_watch = turn_watch(step_question)
                step['seconds'], step['first_text_seconds'], terminal = submit(followup, step_watch)
                if step_watch is not None:
                    step_watch.submitted(step, submit.started, step=True)
                if not terminal:
                    step['failure'] = 'terminal_timeout'
                    step['timeout_probe'] = submit.timeout_probe
                    row['passed'] = False
                    save(args.report, report)
                    break
                turns = assessed(step_question, followup, step, step_watch)
                row['passed'] = row['passed'] and step['passed']
            save(args.report, report)
            print(json.dumps(row), flush=True)
            if turns[-1].get('outcome') != 'completed':
                driver.close_failed()  # Only the failed turn in this new test conversation.
        else:
            report['finished'] = True
            report.pop('stage', None)
    except Exception as exc:
        report['failure_class'] = type(exc).__name__  # Never arbitrary exception text.
        report['failure_stage'] = report.pop('stage', None)  # The harness step, a fixed name.
        trace = exc.__traceback__
        while trace is not None:
            if Path(trace.tb_frame.f_code.co_filename).name == 'check_chat_scenarios.py':
                report['failure_line'] = trace.tb_lineno
            trace = trace.tb_next
    finally:
        if driver is not None:
            driver.close()
        report['passed'] = report['finished'] and all(row['passed'] for row in report['cases'])
        save(args.report, report)
    return report['passed']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--access', type=Path, required=True, help='Private demo interactive.json')
    parser.add_argument('--origin', help='Optional reachable HTTPS origin for that same demo')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=17)
    parser.add_argument('--cycles', type=int, choices=range(1, 11), default=1)
    parser.add_argument('--timeout', type=int, choices=range(30, 601), default=240)
    parser.add_argument('--include-connectors', action='store_true',
                        help='Run the connector read cases that an extension adds; never sends or modifies')
    parser.add_argument('--include-long', action='store_true',
                        help='Run the ten-turn conversation cases (minutes each; model discipline, not runtime)')
    parser.add_argument('--include-wakes', action='store_true',
                        help='Run the wake case: a reminder due in about a minute and its wake turn')
    parser.add_argument('--include-skills', action='store_true',
                        help='Run the Hermes skill case: it reaches the hub over guest egress and leaves the '
                             'skill it installs in the workspace (there is no uninstall operation)')
    parser.add_argument('--include-browser', action='store_true',
                        help='Run the browser cases: the host browser tools open and read public pages '
                             '(example.com, Wikipedia); the deployment needs host browser tools')
    parser.add_argument('--include-alerts', action='store_true',
                        help='Run the in-app alert follow-up case; queues one alert for the synthetic member')
    parser.add_argument('--one-conversation', action='store_true',
                        help='Run every case in one conversation (the original shape); the default opens a '
                             'fresh conversation per case so the run measures the runtime, not accumulation.')
    parser.add_argument('--username',
                        help='Sign in as another fixture principal of this launch, such as synthetic2 '
                             'from --owners 2; the access file must list it')
    parser.add_argument('--tuning-diagnostics', action='store_true',
                        help='Add ADR 0112 per-case tool names, marker placement, link and connector '
                             'outcome diagnostics; never answer text, arguments or tool output')
    parser.add_argument('--case', dest='cases', action='append',
                        choices=[item.name for item in QUESTIONS],
                        help='Run only this named case; repeat to select several.')
    if extension_checks is not None:
        extension_checks.add_options(parser)
    args = parser.parse_args()
    if not args.include_connectors and any(
            item.connector and item.name in (args.cases or []) for item in QUESTIONS):
        parser.error('Connector cases require --include-connectors.')
    if extension_checks is not None:
        extension_checks.check_options(parser, args, QUESTIONS)
    if not args.include_skills and any(item.skills and item.name in (args.cases or []) for item in QUESTIONS):
        parser.error('The skill case requires --include-skills.')
    if not args.include_browser and any(item.browser and item.name in (args.cases or []) for item in QUESTIONS):
        parser.error('Browser cases require --include-browser.')
    if not args.include_alerts and any(item.alerts and item.name in (args.cases or []) for item in QUESTIONS):
        parser.error('The alert case requires --include-alerts.')
    return 0 if run(args) else 1


if __name__ == '__main__':
    raise SystemExit(main())
