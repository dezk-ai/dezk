"""Current runtime source coverage; each migration keeps its own frozen list."""
from .authority_triggers import SOURCES as BASE_SOURCES
from .authority_triggers_0018 import SOURCES as ASSIGNMENT_SOURCES

from .authority_triggers_0019 import SOURCES as MEMBER_CONNECTION_SOURCES

from .authority_triggers_0020 import SOURCES as PERMISSION_POLICY_SOURCES

from .authority_triggers_0021 import SOURCES as ENDPOINT_TRUST_SOURCES

from .authority_triggers_0022 import SOURCES as NAMED_MODEL_KEY_SOURCES

from .authority_triggers_0023 import SOURCES as ASSISTANT_SUMMARY_SOURCES

from .authority_triggers_0026 import SOURCES as APP_WAKE_SOURCES

SOURCES = (PERMISSION_POLICY_SOURCES + BASE_SOURCES + ASSIGNMENT_SOURCES + MEMBER_CONNECTION_SOURCES + ENDPOINT_TRUST_SOURCES
           + NAMED_MODEL_KEY_SOURCES + ASSISTANT_SUMMARY_SOURCES + APP_WAKE_SOURCES)
