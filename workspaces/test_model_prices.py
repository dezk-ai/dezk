"""ADR 0148: list-price estimates, periods in the organization's time zone, and member spend."""
from datetime import datetime
import time
from unittest import TestCase
from uuid import uuid4
from zoneinfo import ZoneInfo

from .firecracker import ProviderDenied
from .model_prices import RATE_FIELDS, cost_tiers, default_rates, round_cost


def at(text, tz='UTC'):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz)).timestamp()


# The rates of the commercial list price table on 2026-10-10, as a test table: a round's cost does not depend on
# which edition gives the rates.
SONNET_TABLE = ({'models': ('claude-sonnet-5',), 'from': '2026-01-01', 'input': 2_000_000, 'output': 10_000_000,
                 'cache_read': 200_000, 'cache_write': 2_500_000},)
provider_list = (
    {'models': ('claude-haiku-4-5',), 'from': '2026-01-01',
     'input': 1_000_000, 'output': 5_000_000, 'cache_read': 100_000, 'cache_write': 1_250_000},
    {'models': ('claude-sonnet-5-5',), 'from': '2026-01-01',
     'input': 2_000_000, 'output': 10_000_000, 'cache_read': 200_000, 'cache_write': 2_500_000},
    {'models': ('claude-opus-5-5',), 'from': '2026-01-01',
     'input': 4_000_000, 'output': 20_000_000, 'cache_read': 200_000, 'cache_write': 5_000_000})


class PriceTests(TestCase):
    def test_a_round_is_costed_from_exact_tokens_and_rounded_up(self):
        rates = {field: SONNET_TABLE[0][field] for field in RATE_FIELDS}
        # 1,000,000 input of which 600,000 cache reads and 100,000 cache writes, 10,000 output:
        # 300,000 x $2 + 600,000 x $0.20 + 100,000 x $2.50 + 10,000 x $10 per million = $1.07.
        self.assertEqual(round_cost(rates, 1_000_000, 10_000, 600_000, 100_000), 1_070_000)
        self.assertEqual(round_cost(rates, 1, 0), 2)
        self.assertEqual(round_cost({**rates, 'input': 1_000_000, 'output': 5_000_000}, 1, 1), 6)
        for bad in ((1, 0, 2, 0), (-1, 0, 0, 0), (1.5, 0, 0, 0)):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                round_cost(rates, *bad)

    def test_a_model_without_rates_and_a_round_before_the_table_have_no_price(self):
        self.assertIsNone(default_rates('qwen3.8-flash-next', at('2026-10-10T12:00')))
        self.assertIsNone(default_rates('claude-sonnet-5', at('2025-12-31T12:00', 'UTC')))
        # Tiers are relative to the models compared, from (3 x input + output) / 4 on a log scale:
        # the cheapest $, the dearest $$$$, the lower half of the range $$ and the upper half (and the middle) $$$.
        day = at('2026-10-10T12:00')
        # docs/editions.md owner decision of 2026-11-25: the default rates are of an extension. Without them a model has a
        # price, and so a tier, only at the company's own rate.
        from testing.edition_test_support import as_open_edition
        with as_open_edition():
            listed = {model: default_rates(model, day) for model in ('claude-haiku-4-5', 'claude-sonnet-5-5', 'claude-opus-5-5')}
        self.assertEqual(set(listed.values()), {None})
        self.assertEqual(cost_tiers({**listed, 'qwen3.8-flash-next': None}), dict.fromkeys(
            [*listed, 'qwen3.8-flash-next'], ''))
        listed = {model: {field: entry[field] for field in RATE_FIELDS}
                  for entry in provider_list for model in entry['models']}
        self.assertEqual(cost_tiers({**listed, 'qwen3.8-flash-next': None}), {
            'claude-haiku-4-5': '$', 'claude-sonnet-5-5': '$$$', 'claude-opus-5-5': '$$$$', 'qwen3.8-flash-next': ''})
        flat = lambda price: {'input': price, 'output': price}
        self.assertEqual(cost_tiers({'a': flat(1_000_000), 'b': flat(1_900_000), 'c': flat(2_100_000), 'd': flat(4_000_000)}),
                         {'a': '$', 'b': '$$', 'c': '$$$', 'd': '$$$$'})
        # One price, or one priced model, gives nothing to compare.
        self.assertEqual(cost_tiers({'a': flat(1_000_000), 'b': flat(1_000_000), 'c': None}), {'a': '', 'b': '', 'c': ''})
        self.assertEqual(cost_tiers({'a': flat(0), 'b': flat(1)}), {'a': '$', 'b': '$$$$'})


class RoundBudgetTests(TestCase):
    def test_the_broker_reserves_input_at_the_cache_write_rate_and_output_at_the_output_rate(self):
        from types import SimpleNamespace
        from .model_broker import ModelBroker
        broker = SimpleNamespace(profile=SimpleNamespace(model='claude-sonnet-5'), round_limits=None, turn_route=None)
        # docs/editions.md: without round terms, a round's reservation has no company rate from them.
        self.assertNotIn('rates', ModelBroker._round_reservation(broker, {'m': 1}, 10, 20))
        # docs/editions.md decision 2g: an open worker gives each call's tokens to the per-turn usage record, at the rate that
        # the node published for the company; another worker sets no record (the target of its records checks it).
        from unittest.mock import Mock
        from .worker_assembly import set_turn_usage
        records, own = [], {field: SONNET_TABLE[0][field] for field in ('input', 'output', 'cache_read', 'cache_write')}
        session = SimpleNamespace(record_turn_usage=records.append)
        commercial = SimpleNamespace()
        set_turn_usage(commercial, {'spend_caps': None}, session)
        self.assertEqual(vars(commercial), {})
        for config in ({'edition': 'open', 'company_rates': {'m': {'input': -1}}},):
            with self.subTest(config=config), self.assertRaises(ProviderDenied):
                set_turn_usage(SimpleNamespace(), config, session)
        set_turn_usage(broker, {'edition': 'open', 'company_rates': {'claude-sonnet-5': own}}, session)
        usage, event = {'input_tokens': 9, 'output_tokens': 2}, str(uuid4())
        for model in ('claude-sonnet-5', 'qwen3.8-flash-next'):
            broker.profile.model = model
            ModelBroker._record_turn_usage(broker, event, usage, {'read': 4, 'write': 0})
        self.assertEqual(records, [
            {'event': event, 'model': 'claude-sonnet-5', 'usage': usage, 'cache': {'read': 4, 'write': 0}, 'rates': own},
            {'event': event, 'model': 'qwen3.8-flash-next', 'usage': usage, 'cache': {'read': 4, 'write': 0}}])
        # The record is an estimate: a failed write is logged and the turn goes on; a call with no usage sends none.
        broker.turn_usage = Mock(side_effect=OSError('down'))
        with self.assertLogs('workspaces.model_broker', 'WARNING'):
            ModelBroker._record_turn_usage(broker, event, usage)
        ModelBroker._record_turn_usage(broker, event, None)
        self.assertEqual(broker.turn_usage.call_count, 1)

    def test_a_reservation_names_its_payer_and_a_refusal_at_a_cap_pauses_the_turn(self):
        from types import SimpleNamespace
        from .denials import DiagnosticDenied
        from .model_broker import ModelBroker
        # docs/editions.md: without round terms and a route, the reservation has only its metadata, also for a profile
        # that names whose key pays; the route adds its own fields.
        broker = SimpleNamespace(profile=SimpleNamespace(model='claude-sonnet-5', key_source='company'),
                                 round_limits=None, turn_route=None)
        self.assertEqual(ModelBroker._round_reservation(broker, {'m': 1}, 10, 20),
                         {'action': 'reserve', 'metadata': {'m': 1}})
        broker.turn_route = SimpleNamespace(reservation_fields=lambda: {'route': 1})
        self.assertEqual(ModelBroker._round_reservation(broker, {'m': 1}, 10, 20)['route'], 1)
        # An observer of the model calls adds its own fields; one that gives no field dict refuses.
        from .edition import EditionRefused
        observer = SimpleNamespace(reservation_fields=lambda broker, grant, metadata: {'observed': grant['g']})
        broker.ledger = SimpleNamespace(call_observer=observer)
        self.assertEqual(ModelBroker._round_reservation(broker, {'m': 1}, 10, 20, grant={'g': 2})['observed'], 2)
        for given in (None, {'metadata': {}}):
            observer.reservation_fields = lambda broker, grant, metadata: given
            with self.subTest(given=given), self.assertRaisesRegex(EditionRefused, 'observer part is malformed'):
                ModelBroker._round_reservation(broker, {'m': 1}, 10, 20, grant={'g': 2})
        # Without round terms, no refusal is read as a pause at a limit.
        self.assertFalse(ModelBroker._reservation_refused(broker, DiagnosticDenied('budget-exhausted'), 2))


class SpendAdmissionTests(TestCase):
    """The open edition has no cost limits: a turn has no limit and charges no member (docs/editions.md decision 2c)."""


    def test_a_payer_is_another_member_of_the_run(self):
        from types import SimpleNamespace
        from django.core.exceptions import ValidationError
        from testing.edition_test_support import as_open_edition
        from . import extensions
        from .model_prices import limit_checks
        from .worker_assembly import set_round_settings
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        asker = str(uuid4())
        caps = {'revision': 1, 'organization_monthly': None, 'caps': {'monthly': None, 'weekly': None, 'daily': 5}}
        broker, mode = SimpleNamespace(), SimpleNamespace(transport='endpoint', endpoint=None)

        def set_spend_caps(broker, config):
            set_round_settings(broker, config, mode)
        # Note: the tree decides the cost limit part, so the open tree is part of the open edition here.
        from unittest.mock import patch
        with as_open_edition(), patch('workspaces.edition.open_tree', return_value=True):
            set_spend_caps(broker, {'spend_caps': None, 'spend_payer': asker, 'binding': {'owner': owner}})
            # docs/editions.md: Community has no spend caps and no round.admit hook. A turn has no cap and charges no
            # member; a value that names a cap refuses, and so does a cap change or any other spend cap call.
            # R5-W: it has no cost limit part, and an Admin assistant grant that names a cost limit refuses.
            from .admin_model_round import GRANT_FIELDS, grant_checked
            self.assertEqual((broker.round_limits, broker.turn_route, limit_checks()), (None, None, None))
            with self.assertRaisesRegex(extensions.NotOffered, r'^This is not offered in this edition\.$'):
                set_spend_caps(broker, {'spend_caps': caps, 'binding': {'owner': owner}})
            now = int(time.time())
            grant = {'company': str(uuid4()), 'membership': str(uuid4()), 'role_revision': 0, 'selection_revision': 1,
                     'task': 't' * 24, 'round': 1, 'reserve_micro_usd': 1, 'expires_at': now + 30}
            self.assertEqual((set(grant), grant_checked(grant, now)), (GRANT_FIELDS, grant))
            for limits in ({'caps': {}, 'organization_monthly': None}, {'caps': caps['caps']}, {'organization_monthly': 0}):
                with self.subTest(limits=limits), self.assertRaisesRegex(ProviderDenied,
                                                                         r'^Invalid administrative round grant\.$'):
                    grant_checked({**grant, **limits}, now)
