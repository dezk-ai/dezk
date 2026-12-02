"""Content deliveries keep no policy decision (ADR 0275 amendment of 2026-11-12), and since
No code reads or writes the table. control_plane/release_migration_class.py reviews the dropped rows."""
from importlib import import_module

from django.db import migrations
from schema_authority.operations import VendorSQL

# The reverse recreates the trigger exactly as migration 0011 created it, after DeleteModel's reverse
# has recreated the table, so a migration back to an earlier state and forward again is exact.
_TRANSITIONS = import_module('schema_authority.content_service.migrations.0011_delivery_transitions')


class Migration(migrations.Migration):
    dependencies = [('content_service', '0024_turn_ledger_ceiling')]
    operations = [
        VendorSQL(sql=_TRANSITIONS.Migration.operations[0].reverse_sql,
                  reverse_sql=_TRANSITIONS.Migration.operations[0].sql),
        migrations.DeleteModel(name='DeliveryDecision'),
    ]
