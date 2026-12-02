from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError
from schema_authority.operations import VendorSQL


def refuse_google_evidence_downgrade(apps, editor):
    alias = editor.connection.alias
    if (apps.get_model('connector_calls','ProviderOperation').objects.using(alias).filter(kind='google').exists()
            or apps.get_model('connector_calls','GoogleApprovalRule').objects.using(alias).exists()):
        raise IrreversibleError('Google operation or rule evidence exists; use qualified fenced recovery, not a schema downgrade.')


class Migration(migrations.Migration):
    dependencies = [('connector_calls','0007_googleapprovalrule_and_more')]
    operations = [VendorSQL(sql={
        'postgresql': '''CREATE FUNCTION connector_calls.check_google_rule() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF TG_OP='UPDATE' AND NOT OLD.active AND NEW.active THEN
                    RAISE EXCEPTION 'Google rule revocation is permanent' USING ERRCODE='23514';
                END IF;
                IF NOT EXISTS (SELECT 1 FROM connector_calls.provider_operations
                    WHERE nonce=NEW.approval AND owner=NEW.owner AND kind='google'
                      AND (TG_OP<>'INSERT' OR state='approved')) THEN
                    RAISE EXCEPTION 'Google rule binding conflicts' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER google_rule_binding BEFORE INSERT OR UPDATE ON connector_calls.google_approval_rules
                FOR EACH ROW EXECUTE FUNCTION connector_calls.check_google_rule();
            REVOKE ALL ON ALL FUNCTIONS IN SCHEMA connector_calls FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': 'DROP TRIGGER google_rule_binding ON connector_calls.google_approval_rules; DROP FUNCTION connector_calls.check_google_rule();',
    }), migrations.RunPython(migrations.RunPython.noop,refuse_google_evidence_downgrade)]
