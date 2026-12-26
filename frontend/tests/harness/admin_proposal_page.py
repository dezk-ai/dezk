"""Test harness, not served: print the real review page of an admin proposal.

Supports announcement proposals (ADR 0155 amendment 2026-10-23) and marked or
unmarked high-risk member-role proposals (ADR 0209 section 4). The page is
rendered by the real view helper and template. No database, model, guest, or
credential is used; any member is an unsaved fixture. Run it with the
worktree's Django virtual environment.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')

import django  # noqa: E402

django.setup()

from django.contrib.auth.models import AnonymousUser  # noqa: E402
from django.test import RequestFactory  # noqa: E402

from tenancy.admin_announcements import bind  # noqa: E402
from tenancy.admin_assistant import command  # noqa: E402
from tenancy.admin_command_service import TYPED_PHRASES  # noqa: E402
from tenancy.admin_commands import Action, checked_call  # noqa: E402
from tenancy.admin_proposal_views import _page  # noqa: E402
from tenancy.models import Membership, Organization, User  # noqa: E402

now = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)
if len(sys.argv) < 2:
    raise SystemExit('usage: admin_proposal_page.py <marked|unmarked|announcement <json>|<json>>')
mode = sys.argv[1]
if mode in ('marked', 'unmarked'):
    preview = {'action': 'set_member_roles', 'capability': 'roles.manage', 'target': {'name': 'Bob Example'},
               'before': {'roles': ['member']}, 'after': {'roles': ['company_admin']}}
    if mode == 'marked':
        preview.update(outside_content=['skill'], typed_confirmation=TYPED_PHRASES[Action.SET_MEMBER_ROLES])
    receipt = {'action': 'set_member_roles', 'state': 'pending', 'outcome': None,
               'expires_at': (now + timedelta(minutes=15)).isoformat(), 'preview': preview}
else:
    if mode == 'announcement':
        if len(sys.argv) < 3:
            raise SystemExit('usage: admin_proposal_page.py announcement <json>')
        raw_args = sys.argv[2]
    else:
        raw_args = mode
    arguments = json.loads(raw_args)
    company = Organization(name='Page Co')
    member = Membership(organization=company, user=User(username='page-admin', first_name='Ada', last_name='Admin'))
    call = checked_call(command('propose_announcement', arguments))
    _, preview = bind(member, call, now)
    receipt = {'action': 'create_announcement', 'state': 'pending', 'outcome': None,
               'expires_at': (now + timedelta(minutes=15)).isoformat(),
               'preview': {'action': 'create_announcement', 'capability': 'people.manage', **preview}}
request = RequestFactory().get('/company/assistant/proposals/fixture/')
request.user = AnonymousUser()
sys.stdout.write(_page(request, receipt).content.decode())
