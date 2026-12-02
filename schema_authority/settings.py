"""Operator-only schema settings; no DDL credential may select plaintext TLS."""
import os
import re
from django.core.exceptions import ImproperlyConfigured
from django.db.backends.signals import connection_created
from .registry import PLUGIN_SCHEMAS, service_schema
from .instances import resolve_instance

SECRET_KEY = 'offline-schema-metadata-only'
# docs/editions.md: no default service.
if not os.environ.get('SCHEMA_SERVICE'):
    raise ImproperlyConfigured('An explicit operator schema service is required.')
SCHEMA_SPEC = service_schema(os.environ['SCHEMA_SERVICE'], int(os.environ['SCHEMA_VERSION']) if 'SCHEMA_VERSION' in os.environ else None)
SCHEMA_INSTANCE = os.environ.get('SCHEMA_INSTANCE')
try:
    SCHEMA_NAMESPACE = resolve_instance(SCHEMA_SPEC, SCHEMA_INSTANCE).target_schema
except (TypeError, ValueError) as error:
    raise ImproperlyConfigured('Invalid fixed operator schema instance.') from error
# Keep the operator exception explicit; a registry entry alone cannot grant it. A commercial member's schema comes
# from the dezk.schema_profiles plugin with its profile class (docs/editions.md); the open edition has none.
if SCHEMA_SPEC.schema not in {spec.schema for spec in PLUGIN_SCHEMAS.values()} | ({'model_ledger', 'reviewer_execution', 'host_model_gate',
                              'alert_notifier', 'network_observation', 'network_observation_recovery', 'connector_calls',
                              'content_service', 'effect_journal', 'browser_execution', 'node_process', 'controller_execution',
                              'hostname_state'}):
    raise ImproperlyConfigured('No operator-connection contract exists for this schema.')
INSTALLED_APPS = [SCHEMA_SPEC.app]
configured = any(key.startswith('SCHEMA_DATABASE_') for key in os.environ)
login = os.environ.get('SCHEMA_DATABASE_USER', '')
owner = os.environ.get('SCHEMA_DATABASE_ROLE', '')
SCHEMA_MIGRATION_LOGIN = login
SCHEMA_OWNER = owner
if configured:
    if 'SCHEMA_VERSION' not in os.environ:
        raise ImproperlyConfigured('An explicit operator schema version is required.')
    required = ('NAME', 'USER', 'PASSWORD', 'HOST', 'PORT', 'CA', 'ROLE')
    if any(not os.environ.get('SCHEMA_DATABASE_' + key) for key in required):
        raise ImproperlyConfigured('Explicit operator target, CA, login and owner role are required.')
    if any(key.startswith('PG') for key in os.environ):
        raise ImproperlyConfigured('Ambient PostgreSQL settings are not accepted for operator connections.')
    if not re.fullmatch('[A-Za-z0-9_.:-]+', os.environ['SCHEMA_DATABASE_HOST']):
        raise ImproperlyConfigured('One network host is required for verified-TLS migrations.')
    if (not re.fullmatch('[a-z][a-z0-9_]{0,62}', owner)
            or not re.fullmatch('[a-z][a-z0-9_]{0,62}', login) or owner == login):
        raise ImproperlyConfigured('Distinct migration login and schema owner role are required.')
options = {'options': '-csearch_path=' + SCHEMA_NAMESPACE, 'connect_timeout': 5,
           'sslmode': 'verify-full', 'require_auth': 'scram-sha-256',
           'gssencmode': 'disable', 'sslcertmode': 'disable'}
if configured:
    options.update(sslrootcert=os.environ['SCHEMA_DATABASE_CA'])
    options['options'] += ' -crole=' + owner
DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql',
    'NAME': os.environ.get('SCHEMA_DATABASE_NAME', 'offline_metadata'),
    'USER': login, 'PASSWORD': os.environ.get('SCHEMA_DATABASE_PASSWORD', ''),
    'HOST': os.environ.get('SCHEMA_DATABASE_HOST', '127.0.0.1'),
    'PORT': os.environ.get('SCHEMA_DATABASE_PORT', '1'), 'OPTIONS': options}}
if not configured:
    DATABASES = {'default': {'ENGINE': 'django.db.backends.dummy'}}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


def verify_operator_owner(sender, connection, **kwargs):
    """An operator-tool application guard; failed connections cannot be reused."""
    try:
        if not configured:
            raise ImproperlyConfigured('An explicit operator target is required before connecting.')
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_user,session_user')
            if cursor.fetchone() != (owner, login):
                raise ImproperlyConfigured('Operator login or selected owner role conflicts.')
            cursor.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname=%s", (SCHEMA_NAMESPACE,))
            if cursor.fetchone() != (owner,):
                raise ImproperlyConfigured('The operator target schema must use the schema owner.')
            cursor.execute("SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind IN ('r','p','S') AND pg_get_userbyid(c.relowner)<>%s)", (SCHEMA_NAMESPACE, owner))
            if cursor.fetchone()[0]:
                raise ImproperlyConfigured('Operator target table ownership conflicts.')
    except Exception:
        connection.close()
        raise


connection_created.connect(verify_operator_owner, weak=False)
