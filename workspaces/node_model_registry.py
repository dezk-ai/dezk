"""Published model settings; references only, never provider secrets."""
from collections.abc import Mapping
from functools import partial

# The node model settings field that carries each provider's current key.
SETTINGS_KEY_FIELDS = {'key': 'anthropic', 'openai_key': 'openai', 'openai_api_key': 'openai-api',
                       'aws_bedrock_key': 'aws-bedrock'}
# ADR 0199: the most named model keys one company publishes.
MAX_MODEL_KEYS = 64
# ADR 0083 amendment 2026-10-11: the most bot picks one subject publishes.
MAX_BOT_PICKS = 64


# The optional entries of the document, and of each subject entry, that the core reads itself.
OPEN_ENTRIES = frozenset({*SETTINGS_KEY_FIELDS, 'model_keys', 'subjects', 'assistant', 'prices'} - {'key'})
OPEN_SUBJECT_ENTRIES = frozenset({'review', 'review_model', 'bots', 'jobs'})
# The prefix of a reader of a subject entry field (``policy.reading``).
SUBJECT_READER = 'subjects.'
CORE_FIELDS = OPEN_ENTRIES | {'selection', 'key'}
CORE_SUBJECT_FIELDS = OPEN_SUBJECT_ENTRIES | {'state', 'selection'}


def _readers():
    """Check the reader names against the model part's independent canonical fields and value checks."""
    from .edition import EditionRefused
    from .extensions import required_contribution
    from .model_class import model_calls
    entries = required_contribution('policy.reading', reserved=CORE_FIELDS)
    model = model_calls()
    if model is None and not entries:
        return {}
    fields = getattr(model, 'setting_fields', None)
    contract = fields() if callable(fields) else None
    if not isinstance(contract, Mapping) or not contract or contract.keys() != entries.keys():
        raise EditionRefused('The model settings readers do not match the declared fields.')
    readers = {}
    for name, read in entries.items():
        entry = contract[name]
        if (type(name) is not str or not name or not callable(read) or type(entry) is not tuple or len(entry) != 2
                or type(entry[0]) is not str or not entry[0] or not callable(entry[1])):
            raise EditionRefused('Invalid model settings reader.')
        output, check = entry
        if name.startswith(SUBJECT_READER):
            field = name[len(SUBJECT_READER):]
            if not field or field in CORE_SUBJECT_FIELDS or output != field:
                raise EditionRefused('Invalid model subject settings reader.')
            readers[name] = partial(_subject_entry, read, check)
        else:
            if output in CORE_FIELDS or output.startswith(SUBJECT_READER) or output not in entries:
                raise EditionRefused('Invalid model settings reader.')
            readers[name] = partial(_document_entry, output, read, check)
    return readers


def _same_value(expected, actual):
    """Compare published JSON values without treating a boolean as an integer or a string subclass as text."""
    if type(expected) is dict:
        return (isinstance(actual, Mapping) and expected.keys() == actual.keys()
                and all(type(key) is str and _same_value(expected[key], item) for key, item in actual.items()))
    if type(expected) is list:
        return type(actual) is list and len(expected) == len(actual) and all(map(_same_value, expected, actual))
    return type(actual) is type(expected) and actual == expected


def _checked_result(expected, actual):
    from .edition import EditionRefused
    if type(expected) is not dict or not expected or not _same_value(expected, actual):
        raise EditionRefused('A model settings reader did not give the checked field value.')
    return expected


def _subject_entry(read, check, value):
    expected = check(value)
    return _checked_result(expected, read(value))


def _document_entry(field, read, check, value, document, checked):
    """Read one field. The reader sees the names of the document and subject fields for cross-field checks."""
    from .edition import EditionRefused
    if field in checked:
        raise EditionRefused('Two model settings readers give the same field.')
    expected = check(value)
    subject_fields = (entry.keys() for entry in checked.get('subjects', {}).values())
    answer = read(value, document.keys(), subject_fields)
    if (not isinstance(answer, Mapping) or len(answer) != 1 or type(next(iter(answer))) is not str
            or field not in answer):
        raise EditionRefused('A model settings reader did not give its declared field.')
    return {field: _checked_result(expected, answer[field])}


def _bot_picks_checked(bots, state, tenant):
    from uuid import UUID
    from .errors import ProviderDenied
    from .model_selection_registry import selection_checked
    if state != 'selected' or type(bots) is not dict or not bots or len(bots) > MAX_BOT_PICKS:
        raise ProviderDenied('Invalid node model subject settings.')
    picks = {}
    for bot, pick in bots.items():
        try:
            if str(UUID(bot)) != bot:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied('Invalid node model subject settings.') from None
        picks[bot] = selection_checked(pick, tenant)
    return picks


def settings_checked(value, tenant):
    from .errors import ProviderDenied
    from .model_key_registry import current_checked
    from .model_selection_registry import selection_checked
    from .review_model import published_review_model_checked
    from .review_modes import review_modes_checked
    readers = _readers()
    extended = {name for name in readers if not name.startswith(SUBJECT_READER)}
    fields = {name[len(SUBJECT_READER):] for name in readers if name.startswith(SUBJECT_READER)}
    if type(value) is not dict or set(value) - OPEN_ENTRIES - extended != {'selection', 'key'}:
        raise ProviderDenied('Invalid node model settings.')
    selection = selection_checked(value['selection'], tenant)
    key = value['key']
    if type(key) is not dict or set(key) != {'state', 'current'}:
        raise ProviderDenied('Invalid node model key state.')
    if key['state'] not in ('never-registered', 'active', 'retired'):
        raise ProviderDenied('Invalid node model key state.')
    current = current_checked(key['current'], tenant)
    if (key['state'] == 'active') != (current is not None):
        raise ProviderDenied('Conflicting node model key state.')
    result = {'selection': selection, 'key': {'state': key['state'], 'current': current}}
    if 'subjects' in value:
        from uuid import UUID
        subjects = value['subjects']
        if type(subjects) is not dict:
            raise ProviderDenied('Invalid node model subject settings.')
        checked = {}
        for subject, entry in subjects.items():
            try:
                if str(UUID(subject)) != subject:
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                raise ProviderDenied('Invalid node model subject settings.') from None
            # A document written before ADR 0083 review settings has no `review`
            # entry, and one written before the review model amendment
            # (2026-10-02) has no `review_model` entry, which means none selected.
            if (type(entry) is not dict or set(entry) - OPEN_SUBJECT_ENTRIES - fields != {'state', 'selection'}
                    or entry['state'] not in ('selected', 'unavailable')):
                raise ProviderDenied('Invalid node model subject settings.')
            item = selection_checked(entry['selection'], tenant)
            if entry['state'] == 'unavailable' and item is not None:
                raise ProviderDenied('Invalid node model subject settings.')
            checked[subject] = {'state': entry['state'], 'selection': item}
            if 'review' in entry:
                checked[subject]['review'] = review_modes_checked(entry['review'])
            if 'review_model' in entry:
                checked[subject]['review_model'] = published_review_model_checked(entry['review_model'])
            # ADR 0083 amendment 2026-10-11: bots whose pick differs from the
            # subject's selection; an absent entry means every bot uses it.
            # ADR 0316: `jobs` names the bots whose background jobs have their own model.
            for field in ('bots', 'jobs'):
                if field in entry:
                    checked[subject][field] = _bot_picks_checked(entry[field], entry['state'], tenant)
            for field in sorted(fields.intersection(entry)):
                checked[subject][field] = readers[SUBJECT_READER + field](entry[field])
        result['subjects'] = checked
    # The entries that an extension publishes, in the order of its readers.
    for name in [name for name in readers if name in extended and name in value]:
        result.update(readers[name](value[name], value, result))
    # docs/editions.md decision 2g: the open edition's company prices.
    if 'prices' in value:
        from .model_prices import company_rates_checked
        if not value['prices']:
            raise ProviderDenied('Invalid node model prices.')
        result['prices'] = company_rates_checked(value['prices'])
    # ADR 0076: `openai_key` is the OpenAI-compatible bearer and
    # `openai_api_key` the OpenAI API key (amendment 2026-09-26); each is
    # checked against its own provider, and an absent entry is never registered.
    for field, provider in SETTINGS_KEY_FIELDS.items():
        if provider == 'anthropic' or field not in value:
            continue
        item = value[field]
        if (type(item) is not dict or set(item) != {'state', 'current'}
                or item['state'] not in ('never-registered', 'active', 'retired')):
            raise ProviderDenied('Invalid node model key state.')
        current = current_checked(item['current'], tenant, provider)
        if (item['state'] == 'active') != (current is not None):
            raise ProviderDenied('Conflicting node model key state.')
        result[field] = {'state': item['state'], 'current': current}
    if 'model_keys' in value:
        result['model_keys'] = model_keys_checked(value['model_keys'], tenant)
    # ADR 0209 phase 2: each qualifying subject's assistant call key and
    # assistant summary; absent while the assistant bots are off.
    if 'assistant' in value:
        result['assistant'] = assistant_checked(value['assistant'])
    return result


def assistant_checked(value):
    from uuid import UUID
    from .assistant_contract import AssistantContractError, key_checked, summary_checked
    from .errors import ProviderDenied
    try:
        # Each qualifying subject has its own call key (finding 8): the same
        # subjects in both maps, and no key for a subject with no summary.
        # Upgrade rule: a node older than this shape refuses the whole document,
        # so every node runs this release before ASSISTANT_BOTS_ENABLED goes on.
        # A call recorded under an older key cannot verify a newer answer; it
        # expires at its deadline and the turn ends plainly (fails closed).
        if (type(value) is not dict or set(value) != {'keys', 'subjects'} or type(value['subjects']) is not dict
                or type(value['keys']) is not dict or set(value['keys']) != set(value['subjects'])
                or not value['subjects']):
            raise AssistantContractError('invalid')
        subjects, keys = {}, {}
        for subject, entry in value['subjects'].items():
            if type(subject) is not str or str(UUID(subject)) != subject:
                raise AssistantContractError('invalid')
            subjects[subject] = summary_checked(entry)
            keys[subject] = key_checked(value['keys'][subject])
        return {'keys': keys, 'subjects': subjects}
    except (AssistantContractError, ValueError, AttributeError):
        raise ProviderDenied('Invalid assistant settings.') from None


def model_keys_checked(value, tenant):
    """ADR 0199: the company's named keys, each with its current version when active."""
    from uuid import UUID
    from .errors import ProviderDenied
    from .model_key_registry import current_checked
    if type(value) is not list or len(value) > MAX_MODEL_KEYS:
        raise ProviderDenied('Invalid node model keys.')
    result, names, versions, defaults = [], set(), set(), set()
    for item in value:
        if (type(item) is not dict or set(item) != {'key', 'provider', 'default', 'state', 'current'}
                or type(item['default']) is not bool or item['state'] not in ('active', 'retired')
                or item['provider'] not in set(SETTINGS_KEY_FIELDS.values())):
            raise ProviderDenied('Invalid node model key.')
        try:
            key = str(UUID(item['key']))
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied('Invalid node model key.') from None
        current = current_checked(item['current'], tenant, item['provider'])
        if key != item['key'] or (item['state'] == 'active') != (current is not None):
            raise ProviderDenied('Conflicting node model key state.')
        version = None if current is None else (item['provider'], current['binding']['key_version'])
        if key in names or (version is not None and version in versions) or (
                item['default'] and item['provider'] in defaults):
            raise ProviderDenied('Conflicting node model keys.')
        names.add(key)
        if version is not None:
            versions.add(version)
        if item['default']:
            defaults.add(item['provider'])
        result.append({'key': key, 'provider': item['provider'], 'default': item['default'],
                       'state': item['state'], 'current': current})
    return result


class NodeModelRegistry:
    def __init__(self, config):
        from .conversation_node_authority import NodeConversationAuthority
        self.reader = NodeConversationAuthority(config)

    def _settings(self, tenant):
        from dataclasses import asdict
        import time
        from .service_rpc import rpc, RPC_MAX_RESPONSE_LIMIT
        from .errors import ProviderDenied
        from .node_authority import _closed, _digest, _integer
        from .node_authority_runtime import current_company_binding, held
        # ADR 0107: each company's settings come from its own journal.
        binding = current_company_binding(self.reader.path, launch=self.reader.binding,
                                          server_uid=self.reader.server_uid, tenant=tenant,
                                          refusal='Node model settings tenant conflicts.')
        request = {'action': 'node.models', 'minimum_revision': 0}
        if binding != self.reader.binding:
            request['tenant'] = tenant
        def read():
            value = rpc(self.reader.path, request,
                        expected_uid=self.reader.server_uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
            _closed(value, {'applied', 'settings'})
            applied = value['applied']
            _closed(applied, {'binding', 'revision', 'restriction_high_water', 'digest', 'expires_at_ms'})
            if applied['binding'] != asdict(binding):
                raise ProviderDenied('Node model settings binding conflicts.')
            _integer(applied['revision'], 1)
            _integer(applied['restriction_high_water'])
            _integer(applied['expires_at_ms'], 1)
            _digest(applied['digest'])
            if (applied['restriction_high_water'] > applied['revision']
                    or time.time_ns() // 1_000_000 >= applied['expires_at_ms']):
                raise ProviderDenied('Node model settings expired.')
            return settings_checked(value['settings'], tenant)
        return held(read)

    def selection(self, tenant, subject=None, bot=None, *, job=False):
        """The subject's selection, or `bot`'s own pick where the document
        names one (ADR 0083 amendment 2026-10-11). With ``job``, the model that
        `bot` names for its background jobs comes first (ADR 0316)."""
        from .denials import DiagnosticDenied
        settings = self._settings(tenant)
        if subject is None:
            return settings['selection']
        subjects = settings.get('subjects')
        if subjects is None:
            return settings['selection']
        if type(subjects) is not dict or subject not in subjects:
            raise DiagnosticDenied('model-unavailable')
        item = subjects[subject]
        if item['state'] != 'selected':
            raise DiagnosticDenied('model-unavailable')
        if job and bot is not None and bot in item.get('jobs', {}):
            return item['jobs'][bot]
        if bot is not None and bot in item.get('bots', {}):
            return item['bots'][bot]
        return item['selection']

    def bot_selections(self, tenant, subject):
        """The subject's bots' own picks, {bot: selection}; empty when none."""
        subjects = self._settings(tenant).get('subjects') or {}
        item = subjects.get(subject)
        return dict(item.get('bots', {})) if item is not None else {}

    def turn_settings(self, tenant, subject, **options):
        """One current document for the review settings and the turn entries of an extension (``policy.turn``),
        each given the checked document, the subject and the further ``options`` of the turn."""
        from .denials import DiagnosticDenied
        from .extensions import required_contribution
        settings = self._settings(tenant)
        subjects = settings.get('subjects')
        if subjects is not None and subject not in subjects:
            raise DiagnosticDenied('model-unavailable')
        entry = {} if subjects is None else subjects[subject]
        # Audit 17 (P2H-1): a tree with extensions that lacks a turn hook refuses; it never uses the open answer.
        # Note: a turn entry never replaces the review settings or the company prices.
        turn = required_contribution('policy.turn', settings=settings, subject=subject,
                                     reserved=frozenset({'review_modes', 'review_model', 'prices'}), **options)
        # docs/editions.md decision 2g: the open edition's company prices, only when the document has them.
        prices = {'prices': settings['prices']} if 'prices' in settings else {}
        return {'review_modes': entry.get('review'), 'review_model': entry.get('review_model'), **turn, **prices}

    def assistant(self, tenant, subject):
        """ADR 0209 phase 2: the subject's own assistant call key and assistant
        summary, or (None, None) while the assistant bots are off or when the
        subject does not qualify."""
        value = self._settings(tenant).get('assistant')
        if value is None:
            return None, None
        return value['keys'].get(subject), value['subjects'].get(subject)

    def key(self, tenant, provider="anthropic"):
        from .errors import ProviderDenied
        fields = {provider: field for field, provider in SETTINGS_KEY_FIELDS.items()}
        if provider not in fields:
            raise ProviderDenied('Invalid model-key provider.')
        settings = self._settings(tenant)
        key = settings.get(fields[provider], {'state': 'never-registered', 'current': None})
        if key['state'] == 'retired':
            raise ProviderDenied('Registered model key is retired.')
        return key['current']

    def key_for(self, tenant, provider, key_version):
        """ADR 0199: the current version of the named key that holds `key_version`.

        Settings list each named key's current version only, so a published
        current version answers itself and any other version answers none.
        A document without `model_keys` knows only the provider's legacy entry."""
        from .errors import ProviderDenied
        if provider not in set(SETTINGS_KEY_FIELDS.values()):
            raise ProviderDenied('Invalid model-key provider.')
        settings = self._settings(tenant)
        if 'model_keys' not in settings:
            return self.key(tenant, provider)
        for item in settings['model_keys']:
            current = item['current']
            if (item['provider'] == provider and current is not None
                    and current['binding']['key_version'] == key_version):
                return current
        return None

    def serves(self, tenant):
        """ADR 0070 amendment 2026-10-12: True when this node holds the
        company's journal, which it does only for a company ready in its
        world; anything else refuses. It reads no key state, so a company
        whose key is retired may still register a new one."""
        from .node_authority_runtime import current_company_binding
        current_company_binding(self.reader.path, launch=self.reader.binding,
                                server_uid=self.reader.server_uid, tenant=tenant,
                                refusal='Model-key company is not served by this world.')
        return True
