"""docs/editions.md: the core controller runtime role has no right on the host link tables and does not
bind or drain a fleet.

The core reads and writes none of ``link_hosts``, ``link_placements``, ``link_replays`` and ``link_egress_records``,
and it changes no ``incarnation`` or ``drain`` of ``fleet_admission``; an extension adds those rights. The migration
revokes every right on the four host link tables, and the column updates ``drain`` and ``incarnation`` of
``fleet_admission``, from every role but the table owner. SELECT and the ``next_turn_position`` update of
``fleet_admission`` stay: the core admission reads the fleet and advances the turn position.
The grant step of this release then grants the rights of its contract, with those that an extension adds
(workspaces.runtime_postgresql_schema.runtime_rights). So the runtime role of an edition whose extension adds the
writes gets them back, and the role of the core alone does not. The tables, their rows and their guard triggers do
not change, so the catalog fingerprint does not change and a rollback to the release before grants the rights
again. The migration changes no row."""
from django.db import migrations
from schema_authority.operations import VendorSQL

REVOKE = '''DO $$
DECLARE target text;
BEGIN
FOR target IN SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname='controller_execution' AND c.relname IN ('link_hosts','link_placements','link_replays','link_egress_records','fleet_admission') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE ALL ON controller_execution.link_hosts, controller_execution.link_placements, controller_execution.link_replays, controller_execution.link_egress_records FROM %I', target);
  EXECUTE format('REVOKE UPDATE (drain, incarnation) ON controller_execution.fleet_admission FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0015_drop_measurement_tables')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
