"""ADR 0133 first slice: rooms, membership, and bot invitation and acceptance."""
from contextlib import contextmanager
from copy import copy
from unittest import skipUnless
from uuid import uuid4

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from testing.edition_test_support import open_edition
from .models import Membership, Organization, Room, RoomBot, RoomMember, User
from .rooms import rooms_snapshot


@contextmanager
def saved_rows(*models):
    """Capture, in order, a copy of each row of ``models`` that a save writes, with the attributes it carried."""
    from django.db.models.signals import post_save
    rows = []
    receiver = lambda sender, instance, **kwargs: rows.append(copy(instance))
    for model in models:
        post_save.connect(receiver, sender=model, weak=False, dispatch_uid=f'saved_rows.{model.__name__}')
    try:
        yield rows
    finally:
        for model in models:
            post_save.disconnect(sender=model, dispatch_uid=f'saved_rows.{model.__name__}')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class RoomTests(TestCase):
    # docs/editions.md: the provider grant of the room source check and a source that it could offer. The open
    # edition has no provider connector, so a neutral provider stands in. An extension's suite names its own.
    PROVIDER, PROVIDER_SOURCE = 'research', 'research'

    def provider_source_checks(self, sources, room, participant):
        """docs/editions.md: the reads of a provider connector come from an extension, so a provider grant offers no
        room source in the open edition. An extension's suite gives its own checks."""
        self.assertNotIn(self.PROVIDER_SOURCE, sources)
        self.assertIn('only sources your own connections offer', self.notice(
            self.post('bot-profile', room=str(room.pk), participant=str(participant.pk), sources=self.PROVIDER_SOURCE)))

    def setUp(self):
        self.company = Organization.objects.create(name='Room Company', slug='rooms')
        self.other = Organization.objects.create(name='Elsewhere', slug='rooms-elsewhere')
        self.sales = self.member('sales')
        self.finance = self.member('finance')
        self.auditor = self.member('auditor', role=Membership.Role.AUDITOR)
        self.stranger = self.member('stranger', organization=self.other)
        self.login('sales')

    def member(self, name, organization=None, **fields):
        user = User.objects.create_user(username=f'room-{name}', password='x', first_name=name.title())
        return Membership.objects.create(user=user, organization=organization or self.company, **fields)

    def login(self, name):
        self.client.login(username=f'room-{name}', password='x')

    def post(self, action, **data):
        return self.client.post(reverse(f'room-{action}'), data)

    def notice(self, response):
        self.assertEqual(response.status_code, 302)
        return self.client.session['room_notice']

    def room(self, name='Deals', **fields):
        from .rooms import create_room
        return create_room(self.sales, name, fields.pop('visibility', 'company'), **fields)

    def snapshot(self, member=None):
        return rooms_snapshot(member or Membership.objects.get(pk=self.sales.pk))

    def test_a_member_creates_a_room_and_is_its_first_member(self):
        notice = self.notice(self.post('create', name='  Deals   desk ', visibility='company'))
        self.assertEqual(notice, 'Room "Deals desk" created. You are its first member.')
        room = Room.objects.get()
        self.assertEqual((room.name, room.created_by, room.instructions_version), ('Deals desk', self.sales, 0))
        self.assertEqual([row.membership for row in room.members.all()], [self.sales])
        self.assertIn('already exists', self.notice(self.post('create', name='deals DESK')))
        self.assertIn('name of up to 64', self.notice(self.post('create', name='x' * 65)))
        self.assertIn('who may join', self.notice(self.post('create', name='Other', visibility='public')))
        self.assertEqual(Room.objects.count(), 1)
        # Concurrent creations wait on the company row before the name check, so two names that differ only in
        # case cannot both pass it (the database constraint is case-sensitive).
        with CaptureQueriesContext(connection) as queries:
            self.notice(self.post('create', name='Other'))
        statements = [query['sql'] for query in queries]
        lock = next(i for i, sql in enumerate(statements) if sql.startswith('SELECT') and '"tenancy_organization"' in sql
                    and sql.endswith('FOR NO KEY UPDATE'))
        self.assertLess(lock, next(i for i, sql in enumerate(statements) if 'UPPER("tenancy_room"."name"' in sql))

    def test_anyone_in_the_company_may_join_a_company_room_and_leave_it(self):
        room = self.room()
        self.login('finance')
        self.assertEqual(self.notice(self.post('join', room=str(room.pk))), 'You joined "Deals".')
        self.assertIn('already in', self.notice(self.post('join', room=str(room.pk))))
        joined = RoomMember.objects.get(room=room, membership=self.finance)
        self.assertEqual((joined.added_by_id, joined.left_at), (None, None))
        self.assertIn('You left', self.notice(self.post('leave', room=str(room.pk))))
        joined.refresh_from_db()
        self.assertEqual((joined.left_at is not None, joined.removed_by_id), (True, None))
        self.assertEqual(self.client.post(reverse('room-leave'), {'room': str(room.pk)}).status_code, 404)
        # Rejoining starts a new row, so history keeps both spans.
        self.post('join', room=str(room.pk))
        self.assertEqual(RoomMember.objects.filter(room=room, membership=self.finance).count(), 2)

    def test_an_invitation_only_room_does_not_exist_for_those_outside_it(self):
        room = self.room('Board', visibility='invitation')
        self.login('finance')
        self.assertEqual([row['name'] for row in self.snapshot(self.finance)['rooms']], [])
        for action, data in (('join', {}), ('leave', {}), ('add-member', {'person': 'room-finance'}),
                             ('invite-bot', {'owner': str(self.sales.pk)}), ('instructions', {'instructions': 'x'})):
            with self.subTest(action=action):
                self.assertEqual(self.post(action, room=str(room.pk), **data).status_code, 404)
        self.login('sales')
        self.assertEqual(self.client.post(reverse('room-join'), {'room': str(room.pk)}).status_code, 404)
        self.assertIn('is now in "Board"', self.notice(self.post('add-member', room=str(room.pk),
                                                                 person='room-finance')))
        added = RoomMember.objects.get(room=room, membership=self.finance)
        self.assertEqual(added.added_by_id, self.sales.pk)
        self.assertEqual([row['name'] for row in self.snapshot(self.finance)['rooms']], ['Board'])

    def test_another_companys_rooms_and_members_do_not_exist(self):
        room = self.room()
        self.login('stranger')
        self.assertEqual(self.snapshot(self.stranger)['rooms'], [])
        for action in ('join', 'leave', 'add-member', 'invite-bot', 'instructions'):
            with self.subTest(action=action):
                self.assertEqual(self.post(action, room=str(room.pk), person='room-sales',
                                           owner='room-sales').status_code, 404)
        self.login('sales')
        self.assertEqual(self.post('add-member', room=str(room.pk), person='room-stranger').status_code, 404)
        self.assertEqual(self.post('invite-bot', room=str(room.pk), owner='room-stranger').status_code, 404)
        self.assertEqual(self.post('join', room=str(uuid4())).status_code, 404)
        self.assertEqual(self.post('join', room='not-a-room').status_code, 404)
        self.assertEqual(self.post('add-member', room=str(room.pk), person='').status_code, 404)
        self.assertEqual(self.post('add-member', room=str(room.pk), person=str(self.finance.pk)).status_code, 404)
        self.assertEqual(RoomMember.objects.filter(room=room).count(), 1)

    def test_an_invitation_leaves_the_bot_outside_until_its_owner_accepts(self):
        room = self.room()
        self.post('add-member', room=str(room.pk), person='room-finance')
        self.assertIn('is not in this room', self.notice(self.post('invite-bot', room=str(room.pk),
                                                                   owner='room-auditor')))
        self.assertIn('has been asked', self.notice(self.post('invite-bot', room=str(room.pk),
                                                              owner='room-finance')))
        self.assertIn('already has an invitation', self.notice(self.post('invite-bot', room=str(room.pk),
                                                                         owner='room-finance')))
        invitation = RoomBot.objects.get()
        self.assertEqual((invitation.state, invitation.bot, invitation.invited_by), ('invited', None, self.sales))
        bot = uuid4()
        # The asker cannot accept for the owner.
        self.assertEqual(self.post('accept-bot', room=str(room.pk), invitation=str(invitation.pk),
                                   bot=str(bot)).status_code, 404)
        self.assertEqual(self.post('decline-bot', room=str(room.pk), invitation=str(invitation.pk)).status_code, 404)
        self.assertEqual([b['state'] for b in self.snapshot()['rooms'][0]['bots']], ['invited'])
        self.login('finance')
        self.assertIn('Choose one of your agents', self.notice(self.post('accept-bot', room=str(room.pk),
                                                                       invitation=str(invitation.pk), bot='mine')))
        self.assertIn('Your agent is in "Deals"', self.notice(self.post('accept-bot', room=str(room.pk),
                                                                      invitation=str(invitation.pk), bot=str(bot))))
        invitation.refresh_from_db()
        self.assertEqual((invitation.state, invitation.bot, invitation.profile_version), ('accepted', bot, 0))
        self.assertIsNotNone(invitation.decided_at)
        self.assertEqual(invitation.owner_id, self.finance.pk)
        self.assertEqual(self.post('accept-bot', room=str(room.pk), invitation=str(invitation.pk),
                                   bot=str(bot)).status_code, 404)

    def test_the_owner_may_decline_or_remove_their_bot_and_leaving_takes_bots_along(self):
        room = self.room()
        self.post('add-member', room=str(room.pk), person='room-finance')
        self.post('invite-bot', room=str(room.pk), owner='room-finance')
        invitation = RoomBot.objects.get()
        self.login('finance')
        self.assertIn('declined', self.notice(self.post('decline-bot', room=str(room.pk), invitation=str(invitation.pk))))
        invitation.refresh_from_db()
        self.assertEqual(invitation.state, 'declined')
        self.assertEqual(self.snapshot(self.finance)['rooms'][0]['bots'], [])
        # A declined invitation may be renewed, and an owner may add their own bot.
        self.assertIn('Choose which of your agents', self.notice(self.post('invite-bot', room=str(room.pk),
                                                                         owner='room-finance')))
        renewed = RoomBot.objects.get(state='invited')
        self.post('accept-bot', room=str(room.pk), invitation=str(renewed.pk), bot=str(uuid4()))
        self.assertIn('Its earlier posts keep their audience',
                      self.notice(self.post('remove-bot', room=str(room.pk), participant=str(renewed.pk))))
        renewed.refresh_from_db()
        self.assertEqual(renewed.state, 'removed')
        self.assertEqual(self.post('remove-bot', room=str(room.pk), participant=str(renewed.pk)).status_code, 404)
        self.post('invite-bot', room=str(room.pk), owner='room-finance')
        again = RoomBot.objects.get(state='invited')
        self.post('accept-bot', room=str(room.pk), invitation=str(again.pk), bot=str(uuid4()))
        self.assertIn('Your agents left with you', self.notice(self.post('leave', room=str(room.pk))))
        again.refresh_from_db()
        self.assertEqual(again.state, 'removed')

    def test_an_owner_adds_their_own_bot_at_once_and_cannot_add_anothers(self):
        room = self.room()
        self.post('add-member', room=str(room.pk), person='room-finance')
        bot = uuid4()
        self.assertIn('Your agent is in', self.notice(self.post('invite-bot', room=str(room.pk), owner='room-sales',
                                                              bot=str(bot))))
        added = RoomBot.objects.get()
        self.assertEqual((added.state, added.bot, added.owner_id), ('accepted', bot, self.sales.pk))
        self.assertIn('already in this room', self.notice(self.post('invite-bot', room=str(room.pk), owner='room-sales',
                                                                    bot=str(bot))))
        # Naming a bot for a colleague is refused; they are asked instead.
        self.assertIn('Only an agent', self.notice(self.post('invite-bot', room=str(room.pk), owner='room-finance',
                                                          bot=str(uuid4()))))
        self.assertEqual(RoomBot.objects.count(), 1)
        # A colleague's waiting request is answered by the bot its owner adds.
        self.post('invite-bot', room=str(room.pk), owner='room-finance')
        self.login('finance')
        answer = uuid4()
        self.post('invite-bot', room=str(room.pk), owner='room-finance', bot=str(answer))
        self.assertEqual(list(RoomBot.objects.filter(owner=self.finance).values_list('state', 'bot')), [('accepted', answer)])
        bots = self.snapshot(self.finance)['rooms'][0]['bots']
        self.assertEqual(sorted((item['mine'], item['invited_by_me']) for item in bots), [(False, False), (True, False)])

    def test_a_suspended_owners_bots_leave_every_room(self):
        from .rooms import accept_bot, invite_bot, join_room
        self.member('admin', role=Membership.Role.SECURITY_ADMIN)
        rooms = [self.room('One'), self.room('Two')]
        for room in rooms:
            join_room(self.finance, room)
            accept_bot(self.finance, room, invite_bot(self.sales, room, self.finance).pk, uuid4())
        self.login('admin')
        self.client.post(reverse('people-status'), {'membership': str(self.finance.pk), 'action': 'suspend'})
        self.assertEqual(Membership.objects.get(pk=self.finance.pk).status, 'suspended')
        self.assertEqual(list(RoomBot.objects.values_list('state', flat=True)), ['removed', 'removed'])
        self.assertEqual(RoomMember.objects.filter(membership=self.finance, left_at=None).count(), 2)

    def test_an_owner_sets_their_bots_room_profile_from_their_own_sources(self):
        from .models import ConnectorGrant
        from .rooms import accept_bot, invite_bot, available_sources
        room = self.room()
        self.post('add-member', room=str(room.pk), person='room-finance')
        participant = invite_bot(self.sales, room, self.finance)
        accept_bot(self.finance, room, participant.pk, uuid4())
        self.login('finance')
        # The agent's own notes are a source without a connection, and alone do not wait for review.
        self.assertEqual([item['value'] for item in available_sources(self.finance)], ['memory'])
        # An enabled MCP connector that the host calls, with a Read tool, is a room source.
        from .models import Connector
        from workspaces.mcp_tools import tool_records
        tools = tool_records([{'name': name, 'description': name, 'inputSchema': {'type': 'object'}}
                              for name in ('read_channel', 'post')])
        mcp = lambda label, **fields: Connector.objects.create(**{'tools': tools,
            'organization': self.company, 'label': label, 'kind': 'mcp', 'revision': 1,
            'origin': 'https://mcp.example.test', 'path': '/mcp', 'ca': 'system', 'audience': 'everyone',
            'operations': ['read_channel', 'post'], 'effects': {'read_channel': 'read', 'post': 'write'},
            'enabled': True, 'route': Connector.Route.DIRECT_HOST, 'created_by': self.finance, **fields})
        mcp('slack')
        mcp('writes', effects={'read_channel': 'write', 'post': 'write'})
        mcp('off', enabled=False)
        self.assertEqual(available_sources(self.finance)[1:], [{'value': 'mcp:slack', 'label': 'slack (read tools)'}])
        # ADR 0292: a published platform skill whose newest revision pins room helpers is a source; an
        # older pinned revision and a skill with no pins are not.
        from .models import PlatformSkill
        from workspaces.skill_store import bundle_digest
        pinned = {'SKILL.md': '---\nname: crm-room\ndescription: CRM.\nmetadata:\n  dezk:\n    room_helpers: '
                              '{crm.py: %s}\n    room_files: crm-\n    room_views: {crm-board.html: Pipeline}\n---\n' % ('a' * 64),
                  'crm.py': 'print(1)\n'}
        plain = {'SKILL.md': '---\nname: plain\ndescription: Plain.\n---\n'}
        for name, revision, files in (('crm-room', 1, pinned), ('plain', 1, plain), ('dropped', 1, pinned), ('dropped', 2, plain)):
            PlatformSkill.objects.create(name=name, revision=revision, description='x', identifier=f'platform:{name}',
                source='platform', trust_level='platform', scan_verdict='safe', files=files, digest=bundle_digest(files),
                state=PlatformSkill.State.PUBLISHED, created_by=self.finance.user)
        # With its file prefix and its views, for the room panel.
        self.assertEqual(available_sources(self.finance)[-1], {'value': 'skill:crm-room', 'label': 'crm-room (skill helpers)',
                                                               'files': 'crm-', 'views': [{'file': 'crm-board.html', 'title': 'Pipeline'}]})
        self.assertNotIn('skill:dropped', [item['value'] for item in available_sources(self.finance)])
        notice = self.notice(self.post('bot-profile', room=str(room.pk), participant=str(participant.pk), sources='memory'))
        self.assertIn('your other chats see', notice)
        self.assertNotIn('waits for your review', notice)
        self.post('bot-profile', room=str(room.pk), participant=str(participant.pk))
        self.assertIn('only sources your own connections offer',
                      self.notice(self.post('bot-profile', room=str(room.pk), participant=str(participant.pk),
                                            sources=self.PROVIDER_SOURCE)))
        ConnectorGrant.objects.create(subject=self.finance, organization=self.company, provider=self.PROVIDER,
                                      account='finance@example.com', scopes=[])
        sources = [item['value'] for item in available_sources(self.finance)]
        self.provider_source_checks(sources, room, participant)

    def test_room_instructions_are_versioned_and_edited_only_by_those_allowed(self):
        room = self.room(instructions='Answer briefly.')
        self.assertEqual(room.instructions_version, 1)
        self.post('add-member', room=str(room.pk), person='room-finance')
        self.login('finance')
        self.assertEqual(self.post('instructions', room=str(room.pk), instructions='Be rude.').status_code, 404)
        self.assertFalse(self.snapshot(self.finance)['rooms'][0]['can_edit_instructions'])
        self.login('sales')
        self.assertIn('version 2', self.notice(self.post('instructions', room=str(room.pk),
                                                         instructions='Answer in French.', members_edit='on')))
        room.refresh_from_db()
        self.assertEqual((room.instructions, room.instructions_version, room.members_edit_instructions),
                         ('Answer in French.', 2, True))
        self.assertIn('unchanged', self.notice(self.post('instructions', room=str(room.pk),
                                                         instructions='Answer in French.', members_edit='on')))
        self.login('finance')
        self.assertIn('version 3', self.notice(self.post('instructions', room=str(room.pk), instructions='Answer in German.')))
        room.refresh_from_db()
        self.assertEqual((room.instructions_version, room.members_edit_instructions), (3, True))
        self.assertIn('limited to 4,000', self.notice(self.post('instructions', room=str(room.pk), instructions='x' * 4001)))

    def test_the_snapshot_shows_what_the_viewer_may_see_and_nothing_more(self):
        room = self.room()
        self.room('Board', visibility='invitation')
        self.post('add-member', room=str(room.pk), person='room-finance')
        self.post('invite-bot', room=str(room.pk), owner='room-finance')
        snapshot = self.snapshot(self.finance)
        self.assertEqual([row['name'] for row in snapshot['rooms']], ['Deals'])
        deals = snapshot['rooms'][0]
        self.assertEqual([person['name'] for person in deals['members']], ['Sales', 'Finance'])
        self.assertEqual((deals['bots'][0]['mine'], deals['bots'][0]['state'], deals['bots'][0]['owner_name']),
                         (True, 'invited', 'Finance'))
        self.assertEqual([person['name'] for person in snapshot['colleagues']], ['Sales', 'Auditor'])
        # A member's page names colleagues by handle, never by subject identifier.
        self.assertNotIn(str(self.sales.pk), str(snapshot))
        self.assertEqual(snapshot['colleagues'][0]['handle'], 'room-sales')
        self.assertEqual(set(snapshot['actions']), {'create', 'join', 'leave', 'delete', 'remove-member', 'add-member',
                                                    'invite-bot', 'accept-bot', 'decline-bot', 'remove-bot', 'instructions',
                                                    'bot-profile'})
        self.assertIsNone(rooms_snapshot(None))
        suspended = self.member('suspended', status=Membership.Status.SUSPENDED)
        self.assertIsNone(rooms_snapshot(suspended))
        self.login('suspended')
        self.assertEqual(self.post('create', name='Mine').status_code, 404)


    def test_the_chat_page_gets_json_with_the_notice_and_a_fresh_snapshot(self):
        response = self.client.post(reverse('room-create'), {'name': 'Deals', 'visibility': 'company'},
                                    HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['notice'], 'Room "Deals" created. You are its first member.')
        self.assertEqual([room['name'] for room in body['snapshot']['rooms']], ['Deals'])
        self.assertEqual(self.client.get(reverse('room-snapshot'), HTTP_ACCEPT='application/json').json()['rooms'][0]['joined'], True)
        self.assertEqual(self.client.post(reverse('room-create'), {'name': 'Deals'}, HTTP_ACCEPT='application/json').json()['notice'],
                         'A room with that name already exists.')
        self.assertEqual(self.client.post(reverse('room-join'), {'room': str(uuid4())}, HTTP_ACCEPT='application/json').status_code, 404)
        self.login('stranger')
        self.assertEqual(self.client.get(reverse('room-snapshot')).json()['rooms'], [])


    def test_the_creator_removes_a_member_and_their_bots(self):
        from .rooms import join_room
        room = self.room('Board', visibility='invitation')
        join_room(self.finance, room, added_by=self.sales)
        join_room(self.auditor, room, added_by=self.sales)
        bot = RoomBot.objects.create(room=room, owner=self.finance, invited_by=self.finance, bot=uuid4(),
                                     state=RoomBot.State.ACCEPTED)
        people = {item['handle']: item['removable'] for item in self.snapshot()['rooms'][0]['members']}
        self.assertEqual(people, {'room-sales': False, 'room-finance': True, 'room-auditor': True})
        # Another member may neither remove people nor see the control.
        self.login('auditor')
        self.assertIn('Only the person who created', self.notice(self.post('remove-member', room=str(room.pk), person='room-finance')))
        self.assertFalse(any(item['removable'] for item in self.snapshot(self.auditor)['rooms'][0]['members']))
        self.login('sales')
        self.assertIn('Use Leave room', self.notice(self.post('remove-member', room=str(room.pk), person='room-sales')))
        with saved_rows(RoomBot) as saved:
            response = self.post('remove-member', room=str(room.pk), person='room-finance')
        self.assertEqual(self.notice(response),
                         'Finance is no longer in "Board". Their agents left with them, and their earlier posts keep their audience.')
        row = RoomMember.objects.get(room=room, membership=self.finance)
        self.assertEqual((row.left_at is not None, row.removed_by), (True, self.sales))
        bot.refresh_from_db()
        self.assertEqual(bot.state, RoomBot.State.REMOVED)
        # The bot's removal names the creator who removed its owner.
        self.assertEqual([row._removed_by for row in saved if row.state == RoomBot.State.REMOVED],
                         [str(self.sales.pk)])
        self.assertIn('is not in "Board"', self.notice(self.post('remove-member', room=str(room.pk), person='room-finance')))
        # Someone outside the company, or a room the creator is not in, is not found.
        self.assertEqual(self.post('remove-member', room=str(room.pk), person='room-stranger').status_code, 404)
        self.login('finance')
        self.assertEqual(self.post('remove-member', room=str(room.pk), person='room-auditor').status_code, 404)

    def test_the_creator_deletes_a_room_for_everyone(self):
        from .rooms import join_room
        room = self.room('Board', visibility='invitation')
        join_room(self.finance, room, added_by=self.sales)
        self.assertTrue(self.snapshot()['rooms'][0]['can_delete'])
        # Another member may not delete it, and a stranger cannot find it.
        self.login('finance')
        self.assertFalse(self.snapshot(self.finance)['rooms'][0]['can_delete'])
        self.assertIn('Only the person who created', self.notice(self.post('delete', room=str(room.pk))))
        self.login('stranger')
        self.assertEqual(self.post('delete', room=str(room.pk)).status_code, 404)
        self.login('sales')
        self.assertEqual(self.notice(self.post('delete', room=str(room.pk))),
                         '"Board" is deleted. Its people and agents left, and its routines ended.')
        room.refresh_from_db()
        self.assertEqual((room.deleted_at is not None, room.deleted_by), (True, self.sales))
        # Gone for everyone; its history stays; its name is free again.
        self.assertEqual(self.snapshot()['rooms'], [])
        self.assertEqual(self.snapshot(self.finance)['rooms'], [])
        self.assertEqual(self.post('leave', room=str(room.pk)).status_code, 404)
        self.assertEqual(self.post('delete', room=str(room.pk)).status_code, 404)
        self.assertEqual(RoomMember.objects.filter(room=room).count(), 2)
        self.assertIn('created', self.notice(self.post('create', name='Board')))

    def test_deleting_a_room_closes_its_members_and_bots_with_audit(self):
        """The people and bots the notice says left are closed, each with the creator as its actor."""
        from .rooms import invite_bot, join_room
        room = self.room('Board', visibility='invitation')
        join_room(self.finance, room, added_by=self.sales)
        join_room(self.auditor, room, added_by=self.sales)
        accepted = invite_bot(self.finance, room, self.finance, uuid4())
        invite_bot(self.sales, room, self.auditor)  # a waiting invitation
        with saved_rows(Room, RoomMember, RoomBot) as saved:
            self.assertIn('is deleted', self.notice(self.post('delete', room=str(room.pk))))
        self.assertFalse(RoomMember.objects.filter(room=room, left_at=None).exists())
        # A waiting invitation lapses with the room, unchanged (ADR 0133).
        self.assertEqual(sorted(RoomBot.objects.filter(room=room).values_list('state', flat=True)),
                         ['invited', 'removed'])
        members = sorted((str(row.membership_id), row.removed_by_id) for row in saved if isinstance(row, RoomMember))
        self.assertEqual(members, sorted([(str(self.sales.pk), None), (str(self.finance.pk), self.sales.pk),
                                          (str(self.auditor.pk), self.sales.pk)]))
        self.assertEqual([(row.bot, row._removed_by) for row in saved if isinstance(row, RoomBot)],
                         [(accepted.bot, str(self.sales.pk))])
        self.assertEqual((type(saved[-1]), saved[-1].deleted_by_id), (Room, self.sales.pk))

    def test_the_last_member_deletes_a_room_once_its_creator_has_left(self):
        room = self.room()
        self.login('finance')
        self.post('join', room=str(room.pk))
        self.assertFalse(self.snapshot(self.finance)['rooms'][0]['can_delete'])
        self.login('sales')
        self.post('leave', room=str(room.pk))
        self.login('finance')
        self.assertTrue(self.snapshot(self.finance)['rooms'][0]['can_delete'])
        self.assertIn('is deleted', self.notice(self.post('delete', room=str(room.pk))))
        self.assertIsNotNone(Room.objects.get(pk=room.pk).deleted_at)

    def place_record_hold(self):
        """Hold the records of the company and give the refusal that its rooms answer. The open edition places no
        hold, so the record holds of an extension (``tenancy.record_purges.record_holds``) stand in here; an
        extension's suite places its own hold."""
        from types import SimpleNamespace
        from unittest import mock
        notice = 'A hold keeps the rooms of this company.'
        holds = SimpleNamespace(room_hold_reason=lambda organization_id: notice if organization_id == self.company.pk else None)
        self.enterContext(mock.patch('tenancy.record_purges.record_holds', return_value=holds))
        return notice

    def test_a_record_hold_keeps_every_room(self):
        room = self.room()
        notice = self.place_record_hold()
        self.assertIn(notice, self.notice(self.post('delete', room=str(room.pk))))
        self.assertIsNone(Room.objects.get(pk=room.pk).deleted_at)

    def service_removal_checks(self, room):
        """The open edition has no directory service. An extension's suite checks here that a directory service that
        removes an owner is named on their bots."""

    def test_an_administrator_or_the_directory_removing_an_owner_is_named_on_their_bots(self):
        """Suspension by an administrator or by a directory service names that actor, not the bot owner."""
        from .rooms import join_room, remove_member_bots_everywhere
        room = self.room('Board', visibility='invitation')
        join_room(self.finance, room, added_by=self.sales)
        RoomBot.objects.create(room=room, owner=self.finance, invited_by=self.finance, bot=uuid4(),
                               state=RoomBot.State.ACCEPTED)
        with saved_rows(RoomBot) as saved:
            remove_member_bots_everywhere(self.finance, actor=self.auditor)
        self.assertEqual([row._removed_by for row in saved], [str(self.auditor.pk)])
        self.service_removal_checks(room)
        # An owner removing their own bot is still the actor.
        own = RoomBot.objects.create(room=room, owner=self.finance, invited_by=self.finance, bot=uuid4(),
                                     state=RoomBot.State.ACCEPTED)
        with saved_rows(RoomBot) as saved:
            remove_member_bots_everywhere(self.finance)
        self.assertEqual([(row._removed_by, row.room_id, row.owner_id, row.bot) for row in saved],
                         [(str(self.finance.pk), room.pk, self.finance.pk, own.bot)])


    def test_a_suspended_member_does_not_keep_the_room_alive(self):
        """The last active member may not leave a room of suspended members."""
        from django.core.exceptions import ValidationError
        from .rooms import join_room, leave_room, may_delete
        room = self.room('Board', visibility='invitation')
        join_room(self.finance, room, added_by=self.sales)
        self.finance.status = Membership.Status.SUSPENDED
        self.finance.save(update_fields=['status'])
        with self.assertRaisesMessage(ValidationError, 'You are the last person in "Board"'):
            leave_room(self.sales, room)
        self.assertTrue(may_delete(self.sales, room))
        self.finance.status = Membership.Status.ACTIVE
        self.finance.save(update_fields=['status'])
        self.assertTrue(leave_room(self.sales, room))

    def test_skill_sources_cache_returns_copies_and_preserves_evicted_batch_entries(self):
        from unittest import mock
        from workspaces.skill_store import bundle_digest
        from .models import PlatformSkill
        from .rooms import _SKILL_SOURCE_CACHE, _SKILL_SOURCE_CACHE_LOCK, skill_sources

        for suffix in ('a', 'b'):
            name = f'helper-{suffix}'
            prefix = f'h{suffix}-'
            files = {
                'SKILL.md': (
                    f'---\nname: {name}\ndescription: Helper.\nmetadata:\n  dezk:\n'
                    f'    room_helpers: {{h{suffix}.py: {"a" * 64}}}\n    room_files: {prefix}\n'
                    f'    room_views: {{{prefix}board.html: View {suffix.upper()}}}\n---\n'
                ),
                f'h{suffix}.py': 'print(1)\n',
            }
            PlatformSkill.objects.create(
                name=name, revision=1, description='x', identifier=f'platform:{name}',
                source='platform', trust_level='platform', scan_verdict='safe',
                files=files, digest=bundle_digest(files), state=PlatformSkill.State.PUBLISHED,
                created_by=self.finance.user,
            )
        with _SKILL_SOURCE_CACHE_LOCK:
            _SKILL_SOURCE_CACHE.clear()
        with mock.patch('tenancy.rooms._SKILL_SOURCE_CACHE_LIMIT', 1):
            first = skill_sources(self.sales)
        self.assertEqual([item['value'] for item in first], ['skill:helper-a', 'skill:helper-b'])
        first[0]['views'].append({'file': 'extra.html', 'title': 'Mutated'})
        second = skill_sources(self.sales)
        self.assertEqual([len(item['views']) for item in second], [1, 1])
