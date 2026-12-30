"""A member's model pick for each of their bots (ADR 0083 amendment 2026-10-11)."""
import json
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase
from unittest import skipUnless
from testing.edition_test_support import open_edition

from publication.models import TenantAuthority
from publication.node_authority import _model_settings
from workspaces.model_selection_registry import django_current_model_selection
from workspaces.node_model_registry import MAX_BOT_PICKS
from .bot_model import choose, choose_effort, snapshot
from .groups import save_group
from .model_endpoints import revise_model_endpoint
from .group_model_policy import bot_model, bot_selections, effective_group_model, save_group_model_policy
from .models import BotModelChoice, Membership, Organization, PolicyProfile, Room, RoomBot, User
from .model_selection import select_model
from testing.membership_test_fixtures import cutover_roles


def register(admin, label, model, origin):
    from .model_endpoints import register_model_endpoint
    return register_model_endpoint(admin, label=label, kind='openai', base_url=origin, model=model,
                                   context_tokens=131072, max_output_tokens=4096)


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class BotModelChoiceTests(TestCase):
    def save_prices(self, revision, rates):
        """docs/editions.md owner decision of 2026-11-25: Community, which has no spend caps, keeps the company prices on the
        company row (tenancy.company_prices). An extension's suite saves them its own way."""
        from .models import Organization
        Organization.objects.filter(pk=self.org.pk).update(model_prices=rates, model_prices_revision=revision)
        self.person.organization.refresh_from_db()

    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = cutover_roles(Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin')))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='member'))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        # ADR 0200: registered endpoints only; the company model is the `spark` one.
        self.qwen_endpoint = register(self.admin, 'qwen', 'qwen3.8-flash-next', 'https://qwen.example.test')
        self.spark_endpoint = register(self.admin, 'spark', 'spark-model', 'https://spark.example.test')
        self.qwen, self.spark = f'endpoint:{self.qwen_endpoint.pk}', f'endpoint:{self.spark_endpoint.pk}'
        select_model(self.admin, transport='endpoint', endpoint=self.spark_endpoint.pk)
        self.group = save_group(self.admin, name='Research', subjects=[str(self.person.pk)])
        self.bot, self.other = str(uuid4()), str(uuid4())

    def allow(self, models, default=''):
        current = self.group.model_policies.order_by('-revision').first()
        return save_group_model_policy(self.admin, self.group, allowed_models=models, default_model=default,
                                       expected_revision=None if current is None else current.revision)


    def test_each_bot_has_its_own_pick_and_resets_to_the_default(self):
        # A group that inherits the company catalog offers every model the company serves.
        current, third = django_current_model_selection(), str(uuid4())
        self.assertEqual(effective_group_model(self.person)['choosable'], sorted([self.qwen, self.spark]))
        choose(self.person, third, self.qwen)
        self.assertEqual(current(str(self.org.pk), str(self.person.pk), third)['endpoint']['label'], 'qwen')
        choose(self.person, third, '')
        self.allow([self.qwen, self.spark], default=self.qwen)
        row = choose(self.person, self.bot, self.spark)
        self.assertEqual(bot_model(self.person, self.bot)['key'], self.spark)
        self.assertEqual(bot_model(self.person, self.other)['key'], self.qwen)
        self.assertEqual(list(bot_selections(self.person)), [self.bot])
        # The run names its bot; the subject's own answer stays the default.
        current = django_current_model_selection()
        label = lambda *bot: current(str(self.org.pk), str(self.person.pk), *bot)['endpoint']['label']
        self.assertEqual(label(self.bot), 'spark')
        self.assertEqual(label(self.other), 'qwen')
        self.assertEqual(label(), 'qwen')
        self.assertEqual((row.membership_id, str(row.bot), row.model_key, row.effort, row.revision),
                         (self.person.pk, str(self.bot), self.spark, '', 1))
        choose(self.person, self.bot, '')
        self.assertEqual(bot_model(self.person, self.bot)['source'], 'group-default')
        self.assertEqual(bot_selections(self.person), {})
        self.assertEqual(BotModelChoice.objects.get(membership=self.person, bot=self.bot).revision, 2)
        # ADR 0316: the bot's background jobs may have their own model; without one they use the bot's own.
        choose(self.person, self.bot, self.spark, field='job_model_key')
        self.assertEqual((label(self.bot), label(self.other)), ('qwen', 'qwen'))
        job_label = lambda bot: current(str(self.org.pk), str(self.person.pk), bot, job=True)['endpoint']['label']
        self.assertEqual((job_label(self.bot), job_label(self.other)), ('spark', 'qwen'))
        # The node reads the published pick. A model that the groups no longer allow is not published, and the page says so.
        published = lambda: json.loads(_model_settings(str(self.org.pk), [str(self.person.pk)]))['subjects'][str(self.person.pk)]
        self.assertEqual({bot: pick['endpoint']['label'] for bot, pick in published()['jobs'].items()}, {self.bot: 'spark'})
        self.assertNotIn('bots', published())
        shown = lambda: tuple(snapshot(self.person, self.bot)[key] for key in ('job_choice', 'job_choice_dropped'))
        self.assertEqual(shown(), (self.spark, False))
        self.allow([self.qwen], default=self.qwen)
        self.assertEqual((published().get('jobs'), job_label(self.bot), shown()), (None, 'qwen', ('', True)))
        self.allow([self.qwen, self.spark], default=self.qwen)
        # A new revision of the model takes the pick with it.
        self.spark_endpoint = revise_model_endpoint(self.admin, self.spark_endpoint, kind='openai',
                                                    base_url='https://spark.example.test', model='spark-model',
                                                    context_tokens=65536, max_output_tokens=4096)
        self.spark = f'endpoint:{self.spark_endpoint.pk}'
        self.assertEqual(shown(), (self.spark, False))
        choose(self.person, self.bot, '', field='job_model_key')
        self.assertEqual((job_label(self.bot), published().get('jobs')), ('qwen', None))
        BotModelChoice.objects.filter(bot=self.bot).update(revision=2)
        # Each bot may run its model at its own effort, among the levels that model accepts.
        sol_endpoint = register(self.admin, 'sol', 'gpt-6.1-sol', 'https://api.openai.com')
        sol = f'endpoint:{sol_endpoint.pk}'
        self.allow([self.qwen, self.spark, sol], default=sol)
        with self.assertRaisesRegex(ValidationError, 'listed effort levels'):
            choose_effort(self.person, self.bot, 'extreme')
        choose_effort(self.person, self.bot, 'high')
        effort = lambda *bot: current(str(self.org.pk), str(self.person.pk), *bot)['endpoint'].get('effort')
        self.assertEqual((label(self.bot), effort(self.bot), effort(self.other), effort()), ('sol', 'high', None, None))
        self.assertEqual({key: snapshot(self.person, self.bot)[key] for key in ('effort', 'efforts', 'effort_dropped')},
                         {'effort': 'high', 'efforts': ['low', 'medium', 'high', 'xhigh'], 'effort_dropped': False})
        # The list says on which models a member can choose an effort. ADR 0289 section 9: a self-hosted
        # model with no family (spark) offers the chat levels; Qwen's measured family offers none.
        self.assertEqual({choice['key']: choice['effort'] for choice in snapshot(self.person, self.bot)['choices']},
                         {self.qwen: False, self.spark: True, sol: True})
        # The owner (2026-11-21): each choice also names the model alone, so a list line stays short,
        # and choices are sorted case-insensitively by display name.
        self.assertEqual([choice['name'] for choice in snapshot(self.person, self.bot)['choices']],
                         ['qwen', 'sol', 'spark'])
        self.assertEqual({choice['label'] for choice in snapshot(self.person, self.bot)['choices']},
                         {f"{choice['name']} · {choice['model']}" for choice in snapshot(self.person, self.bot)['choices']})
        # Each choice has a cost tier at the rate the company pays; a model with no price has none.
        tiers = lambda: {choice['key']: choice['tier'] for choice in snapshot(self.person, self.bot)['choices']}
        self.assertEqual(tiers(), {self.qwen: '', self.spark: '', sol: ''})
        rate = lambda price: {'input': price, 'output': price, 'cache_read': 0, 'cache_write': 0}

        price = self.save_prices
        price(1, {'spark-model': rate(12_000_000)})
        self.assertEqual(tiers(), {self.qwen: '', self.spark: '', sol: ''})
        price(2, {'spark-model': rate(12_000_000), 'qwen3.8-flash-next': rate(1_000_000)})
        self.assertEqual(tiers(), {self.qwen: '$', self.spark: '$$$$', sol: ''})
        self.assertEqual({choice['key']: choice['rates'] for choice in snapshot(self.person, self.bot)['choices']}[self.spark],
                         {'input': 12_000_000, 'output': 12_000_000})
        # The owner (2026-11-21): the line below the message box shows the current model's tier too.
        answer = snapshot(self.person, self.bot)
        self.assertEqual(answer['current_tier'], {choice['key']: choice['tier'] for choice in answer['choices']}[answer['current']])
        # The owner, 2026-11-10: the picker names the level the model runs at by default, its family's here.
        self.assertEqual(snapshot(self.person, self.bot)['effort_default'], 'medium')
        self.assertEqual({key: getattr(BotModelChoice.objects.get(bot=self.bot), key) for key in ('model_key', 'effort', 'revision')},
                         {'model_key': '', 'effort': 'high', 'revision': 3})
        # A model that does not accept the level runs at its own setting, and the picker says so.
        choose(self.person, self.bot, self.qwen)
        self.assertEqual((label(self.bot), effort(self.bot)), ('qwen', None))
        self.assertEqual({key: snapshot(self.person, self.bot)[key] for key in ('effort', 'efforts', 'effort_dropped')},
                         {'effort': '', 'efforts': [], 'effort_dropped': True})
        with self.assertRaisesRegex(ValidationError, 'listed effort levels'):
            choose_effort(self.person, self.bot, 'high')
        choose_effort(self.person, self.bot, '')
        choose(self.person, self.bot, '')
        self.assertEqual(bot_selections(self.person), {})
        # Jobs on the bot's own model keep the bot's effort.
        choose_effort(self.person, self.bot, 'high')
        choose(self.person, self.bot, sol, field='job_model_key')
        self.assertEqual(current(str(self.org.pk), str(self.person.pk), self.bot, job=True)['endpoint']['effort'], 'high')
        # Renamed endpoints expose both registration_label and display name (including single-model companies).
        sol_endpoint = revise_model_endpoint(
            self.admin, sol_endpoint, kind='openai', base_url='https://api.openai.com', model='gpt-6.1-sol',
            context_tokens=131072, max_output_tokens=4096, display_name='Sol Display')
        choose(self.person, self.bot, sol)
        renamed = snapshot(self.person, self.bot)
        self.assertEqual(
            {c['key']: (c['name'], c['registration_label']) for c in renamed['choices']}[sol],
            ('Sol Display', 'sol'))
        self.assertEqual((renamed['current_label'], renamed['current_registration_label']), ('Sol Display', 'sol'))
        self.allow([sol], default=sol)
        single = snapshot(self.person, self.bot)
        self.assertEqual(single['choices'], [])
        self.assertEqual((single['current_label'], single['current_registration_label']), ('Sol Display', 'sol'))


    def test_the_picker_says_plainly_when_the_company_has_no_model(self):
        """ADR 0200: without a company model the composer line says so."""
        from .models import ModelSelection
        ModelSelection.objects.create(organization=self.org, revision=2, transport='default', created_by=None)
        answer = snapshot(self.person, self.bot)
        self.assertEqual((answer['current'], answer['default']), ('', ''))
        self.assertEqual(answer['no_model'],
                         'Your company has no model yet. An administrator can add one in Admin \u203a Models.')
        self.allow([self.qwen], default=self.qwen)
        self.assertEqual(snapshot(self.person, self.bot)['no_model'], '')


    def test_a_key_or_bot_outside_the_choices_is_refused(self):
        self.allow([self.qwen, self.spark])
        for key in ('anthropic-direct', 'runtime-default', 'endpoint:00000000-0000-4000-8000-000000000000',
                    'x' * 300, None):
            with self.assertRaises(ValidationError):
                choose(self.person, self.bot, key)
        for bot in ('not-a-bot', None, self.bot.upper()):
            with self.assertRaises(ValidationError):
                choose(self.person, bot, self.spark)
        self.assertFalse(BotModelChoice.objects.exists())

        # Lifecycle guards: reject retired and reject switching onto legacy/retiring (#1971).
        from types import SimpleNamespace
        from unittest.mock import patch
        from .managed_ai_connect import is_managed_endpoint
        from .model_endpoints import endpoint_lifecycles
        from .model_selection import select_model
        from .models import ModelEndpoint, ModelSelection
        self.assertTrue(is_managed_endpoint(SimpleNamespace(kind=ModelEndpoint.Kind.OPENAI, base_url='https://models.dezk.ai')))
        self.assertTrue(is_managed_endpoint(SimpleNamespace(kind=ModelEndpoint.Kind.OPENAI, base_url='https://models.dezk.ai/v1')))
        self.assertFalse(is_managed_endpoint(SimpleNamespace(kind=ModelEndpoint.Kind.OPENAI, base_url='https://models.dezk.ai/v2')))
        self.assertFalse(is_managed_endpoint(SimpleNamespace(kind=ModelEndpoint.Kind.OPENAI, base_url='https://other.example.test/v1')))
        bad_raw = {
            str(self.spark_endpoint.pk): {
                'lifecycle': 'retiring', 'retires_on': 'next Tuesday',
                'replacement': 'bad id with spaces', 'replacement_label': 'Line1\nLine2',
            }
        }
        with patch('workspaces.extensions.around', side_effect=lambda _ev, _fn: (lambda *_a, **_k: bad_raw)):
            sanitized = endpoint_lifecycles(self.org, [self.spark_endpoint])[str(self.spark_endpoint.pk)]
        self.assertEqual(sanitized, {
            'lifecycle': 'legacy', 'retires_on': '', 'replacement': '', 'replacement_label': '',
        })
        lc_retiring = {self.spark.removeprefix('endpoint:'): {
            'lifecycle': 'retiring', 'retires_on': '2027-01-30',
            'replacement': self.qwen, 'replacement_label': 'Qwen'}}
        with patch('tenancy.model_endpoints.endpoint_lifecycles', return_value=lc_retiring):
            with self.assertRaisesRegex(ValidationError, 'retiring on 2027-01-30'):
                choose(self.person, self.bot, self.spark)
            snap = snapshot(self.person, self.bot)
            spark_choice = next(c for c in snap['choices'] if c['key'] == self.spark)
            self.assertEqual((spark_choice['lifecycle'], spark_choice['retires_on']), ('retiring', '2027-01-30'))
            # Re-selecting the already-selected company default (spark) is allowed (carry-over).
            select_model(self.admin, transport=ModelSelection.Transport.ENDPOINT,
                         endpoint=self.spark.removeprefix('endpoint:'))
        lc_retired = {self.spark.removeprefix('endpoint:'): {
            'lifecycle': 'retired', 'retires_on': '2026-12-01',
            'replacement': self.qwen, 'replacement_label': 'Qwen'}}
        with patch('tenancy.model_endpoints.endpoint_lifecycles', return_value=lc_retired):
            with self.assertRaisesRegex(ValidationError, 'retired|Model choice is unavailable'):
                choose(self.person, self.bot, self.spark)
        # Company default and group policy reject switching onto retiring/retired qwen.
        self.allow([self.spark])
        lc_qwen_retiring = {self.qwen.removeprefix('endpoint:'): {
            'lifecycle': 'retiring', 'retires_on': '2027-01-30',
            'replacement': self.spark, 'replacement_label': 'Spark'}}
        with patch('tenancy.model_endpoints.endpoint_lifecycles', return_value=lc_qwen_retiring):
            with self.assertRaisesRegex(ValidationError, 'retiring on 2027-01-30'):
                select_model(self.admin, transport=ModelSelection.Transport.ENDPOINT,
                             endpoint=self.qwen.removeprefix('endpoint:'))
            with self.assertRaises(ValidationError):
                self.allow([self.qwen, self.spark])
            with self.assertRaises(ValidationError):
                self.allow([self.spark], default=self.qwen)
        # Carried retiring key in an existing group policy remains savable.
        self.allow([self.qwen, self.spark], default=self.qwen)
        with patch('tenancy.model_endpoints.endpoint_lifecycles', return_value=lc_qwen_retiring):
            self.allow([self.qwen, self.spark], default=self.qwen)
        lc_qwen_retired = {self.qwen.removeprefix('endpoint:'): {
            'lifecycle': 'retired', 'retires_on': '2026-12-01',
            'replacement': self.spark, 'replacement_label': 'Spark'}}
        with patch('tenancy.model_endpoints.endpoint_lifecycles', return_value=lc_qwen_retired):
            with self.assertRaisesRegex(ValidationError, 'retired'):
                select_model(self.admin, transport=ModelSelection.Transport.ENDPOINT,
                             endpoint=self.qwen.removeprefix('endpoint:'))


    def test_the_number_of_bots_with_their_own_model_is_bounded(self):
        self.allow([self.qwen, self.spark], default=self.qwen)
        bots = [str(uuid4()) for _ in range(MAX_BOT_PICKS)]
        for bot in bots:
            choose(self.person, bot, self.spark)
        choose(self.person, bots[1], self.spark, field='job_model_key')
        # Picks of deleted agents once filled every place and refused each new choice.
        # A new pick returns the least recently changed one to the default instead.
        choose(self.person, self.bot, self.spark)
        self.assertEqual(len(bot_selections(self.person)), MAX_BOT_PICKS)
        self.assertEqual((bot_model(self.person, bots[0])['key'], bot_model(self.person, self.bot)['key']),
                         (self.qwen, self.spark))
        # A deleted agent's pick holds no place. Owner, 2026-11-11: it also leaves its rooms, so a room
        # no longer offers or asks it; another agent of the same owner stays.
        room = Room.objects.create(organization=self.person.organization, name='Ops', created_by=self.person)
        gone, kept = (RoomBot.objects.create(room=room, owner=self.person, invited_by=self.person, bot=bot,
                                             state=RoomBot.State.ACCEPTED) for bot in (bots[1], bots[2]))
        self.client.force_login(self.person.user)
        forgot = self.client.post('/account/model/api/', json.dumps({'bot': bots[1], 'forget': True}),
                                  content_type='application/json')
        self.assertEqual(forgot.status_code, 200)
        self.assertEqual(len(bot_selections(self.person)), MAX_BOT_PICKS - 1)
        self.assertEqual(BotModelChoice.objects.get(bot=bots[1]).job_model_key, '')
        gone.refresh_from_db(); kept.refresh_from_db()
        self.assertEqual((gone.state, kept.state), (RoomBot.State.REMOVED, RoomBot.State.ACCEPTED))
        self.assertEqual(self.client.post('/account/model/api/', json.dumps({'bot': bots[1], 'forget': False}),
                                          content_type='application/json').status_code, 400)


    def test_the_api_is_the_signed_in_members_own_and_rechecks_every_pick(self):
        self.allow([self.qwen, self.spark], default=self.qwen)
        url = '/account/model/api/'
        self.assertEqual(self.client.get(url, {'bot': self.bot}).status_code, 404)
        self.client.force_login(self.person.user)
        self.assertEqual(self.client.get(url).status_code, 400)
        answer = self.client.get(url, {'bot': self.bot}).json()
        self.assertEqual((answer['bot'], answer['current'], answer['default'], len(answer['choices'])),
                         (self.bot, self.qwen, self.qwen, 2))
        post = lambda body: self.client.post(url, json.dumps(body), content_type='application/json')
        self.assertEqual(post({'bot': self.bot, 'model': 'anthropic-direct'}).status_code, 409)
        self.assertEqual(post({'bot': self.bot, 'model': 'runtime-default'}).status_code, 409)
        self.assertEqual(post({'model': self.spark}).status_code, 400)
        self.assertEqual(post({'bot': self.bot, 'job_model': 'anthropic-direct'}).status_code, 409)
        self.assertEqual(post({'bot': self.bot, 'job_model': self.spark}).json()['job_choice'], self.spark)
        self.assertEqual(post({'bot': self.bot, 'model': self.spark, 'subject': str(self.admin.pk)}).status_code, 400)
        answer = post({'bot': self.bot, 'model': self.spark}).json()
        self.assertEqual((answer['current'], answer['choice']), (self.spark, self.spark))
        self.assertEqual(self.client.get(url, {'bot': self.other}).json()['current'], self.qwen)
        self.assertFalse(BotModelChoice.objects.filter(membership=self.admin).exists())
