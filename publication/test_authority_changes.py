"""ADR 0162: database writes record invalidations, including raw SQL writes."""
from uuid import uuid4
from unittest import skipUnless

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from .models import AuthorityChange, TenantAuthority


@skipUnless(connection.vendor == 'postgresql', 'PostgreSQL commit notifications')
class PostgreSQLNotificationTests(TransactionTestCase):
    def listener(self):
        import psycopg
        listener = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(listener.close)
        listener.execute('LISTEN authority_change')
        return listener

    def test_notification_and_log_commit_together_and_rollback_is_silent(self):
        from tenancy.models import Organization
        listener = self.listener()
        with transaction.atomic():
            company = Organization.objects.create(name='Commit', slug='commit')
            self.assertEqual(list(listener.notifies(timeout=0.02, stop_after=1)), [])
        notices = list(listener.notifies(timeout=1, stop_after=1))
        self.assertEqual([notice.payload for notice in notices], [str(company.pk)])
        self.assertTrue(AuthorityChange.objects.filter(tenant=company.pk, source='organization').exists())
        with transaction.atomic():
            Organization.objects.filter(pk=company.pk).update(name='Rollback')
            transaction.set_rollback(True)
        self.assertEqual(list(listener.notifies(timeout=0.02, stop_after=1)), [])
        self.assertEqual(AuthorityChange.objects.filter(tenant=company.pk, source='organization').count(), 1)
        # Each trigger names each column of its table, so a change of only a later column, such as the
        # company's own model prices or a retired conversation key, wakes the publisher at once.
        Organization.objects.filter(pk=company.pk).update(model_prices={'m': {'input': 1}}, model_prices_revision=1)
        self.assertEqual([notice.payload for notice in listener.notifies(timeout=1, stop_after=1)], [str(company.pk)])
        from tenancy.models import Membership, User
        member = Membership.objects.create(organization=company, user=User.objects.create(username='later-column'))
        self.assertEqual([notice.payload for notice in listener.notifies(timeout=1, stop_after=1)], [str(company.pk)])
        Membership.objects.filter(pk=member.pk).update(conversation_key_retired_at=timezone.now())
        self.assertEqual([notice.payload for notice in listener.notifies(timeout=1, stop_after=1)], [str(company.pk)])
        # The guard: a migration that adds a column must install the table's change triggers again.
        from django.apps import apps
        from tenancy.page_change_triggers_0167 import SOURCES as PAGE_SOURCES, trigger_name
        from .authority_trigger_registry import SOURCES
        from .authority_triggers import trigger_names
        watched = [(trigger_names(source, 'postgresql')[0], source.model, source.ignored)
                   for source in SOURCES if 'UPDATE' in source.events]
        watched += [(trigger_name(source), source.model, ()) for source in PAGE_SOURCES if source.watched is None]
        missing = {}
        with connection.cursor() as cursor:
            for function, label, ignored in watched:
                cursor.execute('SELECT pg_get_functiondef(%s::regproc)', [function + '_fn'])
                body = cursor.fetchone()[0]
                missing[function] = [field.column for field in apps.get_model(label)._meta.concrete_fields
                                     if field.attname not in ignored and f'OLD."{field.column}"' not in body]
        self.maxDiff = None  # Name each column that a trigger misses.
        self.assertEqual({function: columns for function, columns in missing.items() if columns}, {})

    def test_ignored_columns_do_not_notify(self):
        from tenancy.models import Organization
        from tenancy.page_change_triggers_0167 import key_sql
        from workspaces.stream_wake import account_key, company_key
        company = Organization.objects.create(name='Renewal', slug='renewal')
        TenantAuthority.objects.create(organization=company)
        listener = self.listener()
        listener.execute('LISTEN runtime_change')
        AuthorityChange.objects.all().delete()
        TenantAuthority.objects.filter(pk=company.pk).update(node_revision=20, pending_barrier_revision=None)
        self.assertFalse(AuthorityChange.objects.exists())
        self.assertEqual(list(listener.notifies(timeout=0.02, stop_after=1)), [])
        # ADR 0225: a policy change wakes the company's apps and model surfaces with the edge's keys.
        TenantAuthority.objects.filter(pk=company.pk).update(current_revision=7)
        pages = [notice.payload for notice in listener.notifies(timeout=1, stop_after=3) if notice.channel == 'runtime_change']
        self.assertEqual(pages, [company_key(str(company.pk), 'apps'), company_key(str(company.pk), 'model')])
        member = str(uuid4())
        with connection.cursor() as cursor:
            cursor.execute('SELECT ' + key_sql("'account'", '%s', '%s', "'devices'"), [str(company.pk), member])
            self.assertEqual(cursor.fetchone()[0], account_key(str(company.pk), member, 'devices'))
