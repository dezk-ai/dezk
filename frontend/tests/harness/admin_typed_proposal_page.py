"""Test harness, not served: print the real review page of a marked high-risk proposal.

ADR 0209 section 4: a member-role proposal prepared after the assistant read a
skill. The page is rendered by the real view helper and template. No database,
model, guest, or credential is used. Run it with the worktree's Django virtual
environment.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')

import django  # noqa: E402

django.setup()

from django.contrib.auth.models import AnonymousUser  # noqa: E402
from django.test import RequestFactory  # noqa: E402

from tenancy.admin_command_service import TYPED_PHRASES  # noqa: E402
from tenancy.admin_commands import Action  # noqa: E402
from tenancy.admin_proposal_views import _page  # noqa: E402

now = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)
marked = sys.argv[1] == 'marked' if len(sys.argv) > 1 else True
preview = {'action': 'set_member_roles', 'capability': 'roles.manage', 'target': {'name': 'Bob Example'},
           'before': {'roles': ['member']}, 'after': {'roles': ['company_admin']}}
if marked:
    preview.update(outside_content=['skill'], typed_confirmation=TYPED_PHRASES[Action.SET_MEMBER_ROLES])
receipt = {'action': 'set_member_roles', 'state': 'pending', 'outcome': None,
           'expires_at': (now + timedelta(minutes=15)).isoformat(), 'preview': preview}
request = RequestFactory().get('/company/assistant/proposals/fixture/')
request.user = AnonymousUser()
sys.stdout.write(_page(request, receipt).content.decode())
