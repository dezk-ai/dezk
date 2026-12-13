"""The PostgreSQL test flush leaves the state that Django's flush leaves."""
import unittest
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase

from tenancy.models import Membership, Organization, User

from . import test_database_flush as flush


@unittest.skipUnless(connection.vendor == 'postgresql', 'The fast flush applies only to PostgreSQL.')
class FastFlushTests(TransactionTestCase):
    def setUp(self):
        saved = dict(flush._SEEDED), dict(flush._REPLICA_DELETE)
        self.addCleanup(lambda: [(state.clear(), state.update(copy))
                                 for state, copy in zip((flush._SEEDED, flush._REPLICA_DELETE), saved, strict=True)])
        flush._SEEDED.clear()
        call_command('flush', verbosity=0, interactive=False, reset_sequences=False, inhibit_post_migrate=False)
        flush.record_seed(connection)
        self.seed = dict(flush._SEEDED[connection.alias])

    def contents(self):
        return flush._contents(connection, flush._tables(connection), self.seed)

    def test_seed_is_post_migrate_rows_only(self):
        self.assertIn(ContentType._meta.db_table, self.seed)
        self.assertIn(Permission._meta.db_table, self.seed)
        self.assertNotIn(User._meta.db_table, self.seed)

    def write(self):
        user = User.objects.create_user(username='flush-user', password='x')
        group = Group.objects.create(name='flush-group')
        group.permissions.add(Permission.objects.first())
        user.groups.add(group)
        session = SessionStore()
        session['user'] = str(user.pk)
        session.create()
        # The membership table has an authority change trigger that a DELETE would fire.
        Membership.objects.create(user=user, organization=Organization.objects.create(name='Flush', slug='flush'))
        self.assertGreater(len(self.contents()), len(self.seed))

    def test_superuser_test_database_deletes_in_replica_mode(self):
        self.assertTrue(flush._REPLICA_DELETE[connection.alias])
        self.write()
        with patch.object(connection.ops, 'execute_sql_flush') as truncate:
            self.assertTrue(flush.clear_written_tables(connection))
        truncate.assert_not_called()
        self.assertEqual(self.contents(), self.seed)
        with connection.cursor() as cursor:
            cursor.execute('SHOW session_replication_role')
            self.assertEqual(cursor.fetchone()[0], 'origin')

    def test_truncate_without_replica_delete_gives_same_state(self):
        flush._REPLICA_DELETE[connection.alias] = False
        self.write()
        self.assertTrue(flush.clear_written_tables(connection))
        self.assertEqual(self.contents(), self.seed)

    def test_cascade_reaches_empty_referencing_tables(self):
        User.objects.create_user(username='flush-parent', password='x')
        self.assertTrue(flush.clear_written_tables(connection))
        self.assertEqual(self.contents(), self.seed)
        User.objects.create_user(username='flush-parent', password='x')

    def test_changed_seed_needs_django_flush(self):
        Permission.objects.filter(pk=Permission.objects.first().pk).delete()
        self.assertFalse(flush.clear_written_tables(connection))
        Permission.objects.update(name='renamed')
        self.assertFalse(flush.clear_written_tables(connection))

    def test_emptied_seed_table_needs_django_flush(self):
        Permission.objects.all().delete()
        self.assertFalse(flush.clear_written_tables(connection))

    def test_teardown_restores_seed_after_change(self):
        permissions = Permission.objects.count()
        Permission.objects.all().delete()
        User.objects.create_user(username='flush-user', password='x')
        flush.fast_fixture_teardown(self)
        self.assertEqual(Permission.objects.count(), permissions)
        self.assertFalse(User.objects.exists())
        self.assertEqual(flush._SEEDED[connection.alias], self.contents())

    def test_unrecorded_database_needs_django_flush(self):
        flush._SEEDED.clear()
        self.assertFalse(flush.clear_written_tables(connection))

    def test_reference_from_kept_table_disables_fast_flush(self):
        flush._SEEDED.clear()
        with patch.object(flush, '_references_outside', return_value=True):
            flush.record_seed(connection)
        self.assertIs(flush._SEEDED[connection.alias], flush.DISABLED)
        self.assertFalse(flush.clear_written_tables(connection))

    def test_reference_check_reads_the_target_table(self):
        self.assertTrue(flush._references_outside(connection, {Permission._meta.db_table}))
        self.assertFalse(flush._references_outside(connection, set(self.seed)))
