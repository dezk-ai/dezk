# An internal issue, ADR 0227 section 3: the ceiling may rise and never fall, and the runtime role of the row cannot change it.
# A role other than the runtime role that has the UPDATE right on the row can raise it. Existing rows rise to the new ceiling.

from django.db import migrations, models
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):

    dependencies = [
        ('controller_execution', '0007_unbooted_turn_generation'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='configuration',
            name='controller_configuration_c0',
        ),
        migrations.AlterField(
            model_name='configuration',
            name='policy_capacity',
            field=models.BigIntegerField(db_default=2097152),
        ),
        migrations.AddConstraint(
            model_name='configuration',
            constraint=models.CheckConstraint(condition=models.Q(('epoch__gt', 0), ('policy_capacity__gte', 65536), ('repair_capacity', 1024), ('schema_version', 2), ('singleton', True)), name='controller_configuration_c0'),
        ),
        VendorSQL(sql={'postgresql': "CREATE OR REPLACE FUNCTION controller_execution.preserve_configuration() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN /* current_user is the caller only while this function runs with the rights of the caller: never make it SECURITY DEFINER. */ IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.database_identity IS DISTINCT FROM OLD.database_identity) OR (NEW.singleton IS DISTINCT FROM OLD.singleton) OR (NEW.schema_version IS DISTINCT FROM OLD.schema_version) OR (NEW.epoch IS DISTINCT FROM OLD.epoch) OR (NEW.runtime_role IS DISTINCT FROM OLD.runtime_role) OR (NEW.policy_capacity < OLD.policy_capacity) OR (NEW.policy_capacity <> OLD.policy_capacity AND current_user::text = OLD.runtime_role) OR (NEW.repair_capacity IS DISTINCT FROM OLD.repair_capacity) THEN RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;\nUPDATE controller_execution.configuration SET policy_capacity=2097152 WHERE policy_capacity<2097152;"}, reverse_sql={'postgresql': "CREATE OR REPLACE FUNCTION controller_execution.preserve_configuration() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.database_identity IS DISTINCT FROM OLD.database_identity) OR (NEW.singleton IS DISTINCT FROM OLD.singleton) OR (NEW.schema_version IS DISTINCT FROM OLD.schema_version) OR (NEW.epoch IS DISTINCT FROM OLD.epoch) OR (NEW.runtime_role IS DISTINCT FROM OLD.runtime_role) OR (NEW.policy_capacity IS DISTINCT FROM OLD.policy_capacity) OR (NEW.repair_capacity IS DISTINCT FROM OLD.repair_capacity) THEN RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;"}),
    ]
