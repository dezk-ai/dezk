# An internal issue, ADR 0227 section 3: the ceiling may rise and never fall, and the runtime role of the row cannot change it.
# A role other than the runtime role that has the UPDATE right on the row can raise it. Existing rows rise to the new ceiling.

from django.db import migrations, models
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0023_namespace_keys'),
    ]

    operations = [
        migrations.AlterField(
            model_name='configuration',
            name='delivery_capacity',
            field=models.BigIntegerField(db_default=8388608),
        ),
        VendorSQL(sql={'postgresql': "CREATE OR REPLACE FUNCTION content_service.preserve_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN /* current_user is the caller only while this function runs with the rights of the caller: never make it SECURITY DEFINER. */ IF ROW(NEW.singleton,NEW.database_identity,NEW.store,NEW.epoch,NEW.schema_version,NEW.runtime_role) IS DISTINCT FROM ROW(OLD.singleton,OLD.database_identity,OLD.store,OLD.epoch,OLD.schema_version,OLD.runtime_role) OR NEW.delivery_capacity < OLD.delivery_capacity OR (NEW.delivery_capacity <> OLD.delivery_capacity AND current_user::text = OLD.runtime_role) THEN RAISE EXCEPTION 'Content binding changed' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;\nUPDATE content_service.configuration SET delivery_capacity=8388608 WHERE delivery_capacity<8388608;"}, reverse_sql={'postgresql': "CREATE OR REPLACE FUNCTION content_service.preserve_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN IF ROW(NEW.singleton,NEW.database_identity,NEW.store,NEW.epoch,NEW.schema_version,NEW.runtime_role,NEW.delivery_capacity) IS DISTINCT FROM ROW(OLD.singleton,OLD.database_identity,OLD.store,OLD.epoch,OLD.schema_version,OLD.runtime_role,OLD.delivery_capacity) THEN RAISE EXCEPTION 'Content binding changed' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;"}),
    ]
