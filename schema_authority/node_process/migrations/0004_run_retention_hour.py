"""Let the runtime delete a retired run one hour after it retired (ADR 0281 amendment 7).

A new grant needs a run deadline in the next 900 seconds, so a replayed admit of a deleted run is refused.
"""
from django.db import migrations
from schema_authority.operations import VendorSQL


def tombstone_guard(seconds):
    return f'''CREATE OR REPLACE FUNCTION node_process.preserve_run_tombstone() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
IF (NOT OLD.retired OR OLD.retired_at IS NULL OR OLD.retired_at > extract(epoch FROM clock_timestamp()) - {seconds}) THEN RAISE EXCEPTION 'Node run tombstone retained' USING ERRCODE='23514'; END IF;
RETURN OLD;
END; $$;
REVOKE ALL ON FUNCTION node_process.preserve_run_tombstone() FROM PUBLIC;'''


class Migration(migrations.Migration):
    dependencies = [('node_process', '0003_run_retention')]
    operations = [VendorSQL(sql={'postgresql': tombstone_guard(3600)},
                            reverse_sql={'postgresql': tombstone_guard(2764800)})]
