"""Store each distinct model tool declaration set once per store, keyed by digest."""
from django.db import migrations, models
import django.db.models.deletion
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0009_turn_previous_bindings')]
    operations = [
        migrations.CreateModel(
            name='RoundDeclarations',
            fields=[
                ('pk', models.CompositePrimaryKey('store', 'declarations_digest', blank=True, editable=False, primary_key=True, serialize=False)),
                ('declarations_digest', models.TextField()),
                ('declarations', models.TextField()),
                ('store', models.ForeignKey(db_column='store', db_index=False, on_delete=django.db.models.deletion.DO_NOTHING, to='model_ledger.configuration')),
            ],
            options={'db_table': 'round_declarations'},
        ),
        VendorSQL(
            sql={
                'postgresql': '''DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM model_ledger.rounds
        WHERE (declarations IS NULL) <> (declarations_digest IS NULL)
    ) THEN
        RAISE EXCEPTION 'model_ledger.rounds has inconsistent declarations and declarations_digest';
    END IF;
    IF EXISTS (
        SELECT 1 FROM model_ledger.rounds
        WHERE declarations IS NOT NULL
          AND encode(sha256(convert_to(declarations, 'UTF8')), 'hex') <> declarations_digest
    ) THEN
        RAISE EXCEPTION 'model_ledger.rounds declarations text does not match declarations_digest';
    END IF;
    IF EXISTS (
        SELECT 1 FROM model_ledger.rounds
        WHERE declarations IS NOT NULL
        GROUP BY store, declarations_digest
        HAVING COUNT(DISTINCT declarations) > 1
    ) THEN
        RAISE EXCEPTION 'model_ledger.rounds has conflicting declarations for one (store, declarations_digest)';
    END IF;
END $$;
INSERT INTO model_ledger.round_declarations (store, declarations_digest, declarations)
SELECT DISTINCT store, declarations_digest, declarations
FROM model_ledger.rounds
WHERE declarations IS NOT NULL AND declarations_digest IS NOT NULL
ON CONFLICT (store, declarations_digest) DO NOTHING;
ALTER TABLE model_ledger.rounds
    ADD CONSTRAINT model_ledg_rounds_decl_fk
    FOREIGN KEY (store, declarations_digest)
    REFERENCES model_ledger.round_declarations (store, declarations_digest)
    DEFERRABLE INITIALLY DEFERRED;
CREATE TRIGGER require_delete_phase
    BEFORE DELETE ON model_ledger.round_declarations
    FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
''',
            },
            reverse_sql={
                'postgresql': '''DROP TRIGGER require_delete_phase ON model_ledger.round_declarations;
ALTER TABLE model_ledger.rounds DROP CONSTRAINT model_ledg_rounds_decl_fk;
UPDATE model_ledger.rounds r
SET declarations = d.declarations
FROM model_ledger.round_declarations d
WHERE d.store = r.store AND d.declarations_digest = r.declarations_digest;
''',
            },
        ),
        migrations.RemoveField(
            model_name='rounds',
            name='declarations',
        ),
    ]
