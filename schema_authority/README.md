# Operator schema authority

This package contains operator-only Django schema definitions.
Supported editable and wheel distributions include this package and its Python migrations for the operator commands in ADR 0210.
Distribution does not load its Django applications or grant operator authority.
Neither the web application nor a runtime service loads its Django application.
Runtime code reads generated Python metadata and uses closed record operations.

The registry in `registry.py` maps the service families of ADR 0210.
Each platform-owned runtime table uses a Django model and migrations of one of these families.
No runtime module creates its own tables.
The content-service examples below show the commands for one family; use `--service` for another.

## Generate and check

Run these commands from a checkout with its own virtual environment.

```sh
.venv/bin/python -m schema_authority.export
.venv/bin/python -m schema_authority.export --check
DJANGO_SETTINGS_MODULE=schema_authority.settings .venv/bin/python -m django makemigrations --check --dry-run
```

The exporter uses the committed migration state for columns, constraints and indexes.
The current model also defines the generated runtime grant manifest.
The generated manifest also holds the catalog fingerprint, triggers, fixed catalog queries and executable functions.
Runtime policies use this manifest through generated_service_policy.
After you migrate an isolated operator target, use the same explicit target settings to refresh its policy.

```sh
.venv/bin/python -m schema_authority.export --service content-service --refresh-policy
.venv/bin/python -m schema_authority.export --service content-service --refresh-policy --check
```

The refresh refuses pending migrations and measures the catalog in a read-only transaction.
It does not run migrations or modify the target.
The native migration test compares the generated policy with the complete freshly migrated catalog.
The offline check uses the recorded fingerprint and does not claim to measure a live database.
Do not refresh from a serving stack or repin and restart an older selected store.
A Django change that alters recorder DDL also requires a store migration or qualified rebuild.
Do not repin and automatically restart an older selected store.
A model change requires a migration and regenerated artifacts.
The native PostgreSQL tests check the complete catalog digest under the runtime search path.
A generated artifact is not a second handwritten schema authority.

## Continuous PostgreSQL test service

The PostgreSQL CI job configures its disposable postgres service with a fresh synthetic TLS certificate.
The setup helper accepts only the fixed project CI service and synthetic CI credentials.
It uses a fixture CA and a separate server leaf with SERVER_AUTH usage.
Committed tests verify DNS and IP certificate names plus CA and SERVER_AUTH leaf extensions.
The CLI stays fixed to postgres.
It verifies TLS and SCRAM before a dedicated operator test step receives the test CA path.
After the broad suite, that step runs the real migration and owner-refusal test.
It does not repeat the generated-artifact unit tests.
It does not enable the unrelated loopback-only native fixtures in the broad container run.
The helper is fixture setup, not deployment tooling or an isolation boundary.

The fixture exporter refuses non-atomic migrations.
A future concurrent-index migration needs an explicit fixture-export extension.
Shared fixture apply paths roll back an error before they reuse the operator connection.
The search-path test applies statements separately and preserves a non-default session setting.
The CI certificate builder stays local to the CI fixture.
It does not import the private host-recovery helper or change that host contract.

## Conditional historical operator tables

The registry's current catalog also names the retained network-observation-recovery entry.
Its disposition field defaults to current and does not assert deployment.
The entry has disposition conditional-historical-operator and owns the v1 network_observation_recovery.attempts PostgreSQL table.
It has no runtime bootstrap profile, runtime grant or current-service activation path.
The empty schema app and its migrations stay for one release, so that a target that holds the table stays migrated.
The open edition has no operation that reads or writes this table.
The v2 observation service remains separate.

## Retained catalog dispositions

The shared ServiceSchema.disposition field states the retained domain kind.
Current operator-managed families use current.
The v1 observation recovery journal uses conditional-historical-operator.
An internal issue removed the two disposable authority families that used conditional-disposable.
An internal issue removed the CONDITIONAL map with the last retained private table-only formats.
A current model definition does not prove a running service or a selected live database.
The disposition field does not grant a database connection or runtime privilege.
Conditional disposable families remain blocked from configured PostgreSQL operator connections.
