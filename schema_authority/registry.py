"""Closed operator schema registry; this module carries no credentials."""
from dataclasses import dataclass
from typing import Literal, get_args


Disposition = Literal['current', 'conditional-disposable',
    'conditional-historical-operator', 'conditional-retained-operator']


@dataclass(frozen=True)
class ServiceSchema:
    service: str
    schema: str
    app: str
    version: int
    disposition: Disposition = 'current'

    def __post_init__(self):
        if self.disposition not in get_args(Disposition):
            raise ValueError('Unknown schema disposition.')

    @property
    def label(self):
        return self.app.rsplit('.', 1)[-1]


CURRENT = {service: ServiceSchema(service, schema, 'schema_authority.' + schema, 2)
    for service, schema in (('model-ledger', 'model_ledger'),
                           ('reviewer-execution', 'reviewer_execution'),
                           ('host-model-gate', 'host_model_gate'),
                           ('alert-notifier', 'alert_notifier'),
                           ('network-observation', 'network_observation'),
                           ('connector-call-log', 'connector_calls'),
                           ('content-service', 'content_service'),
                           ('hostname-state', 'hostname_state'),
                           # Owner decision: the effect journal itself moved out of the open edition.
                           # Its schema app stays a member for one release, so that an upgrade and a rollback
                           # keep its schema; the release after that removes this entry.
                           ('owner-effect-journal', 'effect_journal'),
                           ('node-process', 'node_process'),
                           ('controller-admission', 'controller_execution'))}
CURRENT['browser-execution'] = ServiceSchema('browser-execution', 'browser_execution', 'schema_authority.browser_execution', 1)

# Retained historical operator state; no runtime profile or activation path.
CURRENT['network-observation-recovery'] = ServiceSchema('network-observation-recovery',
    'network_observation_recovery', 'schema_authority.network_observation_recovery', 1,
    disposition='conditional-historical-operator')

# docs/editions.md decision 2: an operator schema whose app an extension gives comes from the dezk.schema_profiles
# plugin. Its profile class names the app (``operator_schema``), gives its version (``operator_schema_version``,
# else ``schema_version``, else 2) and may name its disposition (``operator_disposition``). The open edition has
# none, so it selects, migrates and connects to none of them. A tree with extensions but without the plugin refuses
# (``require``): the schema plan of an install upgrade must not lose a member.
from workspaces.plugins import require as _require  # noqa: E402

PLUGIN_SCHEMAS = {}
for _members in _require('schema_profiles'):
    for _service, _member in _members.items():
        if (_schema := getattr(_member[0], 'operator_schema', None)) is not None:
            PLUGIN_SCHEMAS[_service] = ServiceSchema(_service, _schema, 'schema_authority.' + _schema,
                getattr(_member[0], 'operator_schema_version', getattr(_member[0], 'schema_version', 2)),
                disposition=getattr(_member[0], 'operator_disposition', 'current'))
CURRENT.update(PLUGIN_SCHEMAS)

# An internal issue removed the conditional disposable consumer and policy families.
# An internal issue removed the regional authority, resource and enrollment families of the ADR 0153 fleet; no install had them.
# An internal issue removed the retained private AWS storage, snapshot retention and EBS formats.


def service_schema(service, version=None):
    spec = CURRENT[service]
    if version is None or type(version) is int and version == spec.version:
        return spec
    raise ValueError('Only the current service schema version is supported.')
