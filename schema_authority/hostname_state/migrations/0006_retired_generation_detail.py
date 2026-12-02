"""Carry DELETE on the egress detail tables for retired generations (ADR 0229).

The schema does not change.
A release grants the runtime role the generated contract after a member's pending migrations,
so this migration makes each existing database receive the new DELETE privileges.
"""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('hostname_state', '0005_enrollment_guard')]
    operations = []
