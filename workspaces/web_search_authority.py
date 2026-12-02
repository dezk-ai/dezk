"""The authority of the custody instance of the search provider keys (ADR 0080, ADR 0015 amendment 2026-10-24).

Custody asks before it creates, retires or releases a company's web search
key. Creation and retirement need the company to exist. A release for a call
(`web.search`) needs the dispatch to be the admitted bot run of that company's
member, and the company's current web search entry for that member to name
exactly this handle and key version. A key test (`web.search.test`) runs only
inside the connector service for a current company administrator and an exact
current or freshly reserved candidate key.

This is an application guard served on its own socket to the custody uid by
kernel peer credentials; custody stays the broker boundary for the key bytes.
"""
from .key_protocol import SEARCH_KEY_REASON, SEARCH_KEY_TEST_REASON, binding_checked
from .firecracker import ProviderDenied
from .identifiers import canonical_uuid

OPERATIONS = ('create', 'retire', 'resolve')


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid search key authority {what}.')


def _tenant_exists(tenant):
    from tenancy.models import Organization
    return Organization.objects.filter(pk=tenant).exists()


def _entry():
    from .connector_endpoint_registry import django_web_search
    return django_web_search()


class SearchKeyAuthority:
    """Answers custody for one key class; called only by the custody uid."""

    def __init__(self, dispatches, custody_uid, *, entry=None, tenant_exists=None, key_test=None):
        if not callable(getattr(dispatches, 'active', None)):
            raise ProviderDenied('Search key authority needs the admission view.')
        if type(custody_uid) is not int or type(custody_uid) is bool or custody_uid < 0:
            raise ProviderDenied('Invalid search key authority caller.')
        for callback in (entry, tenant_exists, key_test):
            if callback is not None and not callable(callback):
                raise ProviderDenied('Invalid search key authority callback.')
        self.dispatches, self.custody_uid = dispatches, custody_uid
        self.key_test = key_test
        self._entry_reader = entry
        self.tenant_exists = tenant_exists or _tenant_exists

    def entry(self, tenant, subject):
        if self._entry_reader is None:
            self._entry_reader = _entry()
        return self._entry_reader(tenant, subject)

    def handle(self, request, uid):
        if uid != self.custody_uid or not isinstance(request, dict):
            raise ProviderDenied('Search key authority caller denied.')
        operation = request.get('operation')
        reason = request.get('reason')
        expected = {'operation', 'binding', 'handle'} | (
            ({'reason', 'request', 'member'} if reason == SEARCH_KEY_TEST_REASON else {'reason', 'dispatch', 'subject'})
            if operation == 'resolve' else set())
        if operation not in OPERATIONS or set(request) != expected:
            raise ProviderDenied('Invalid search key authority request.')
        binding = binding_checked(request['binding'], 'search-provider-key')
        tenant = binding['owner']['tenant']
        handle = _uuid(request['handle'], 'handle')
        if self.tenant_exists(tenant) is not True:
            raise ProviderDenied('Search key company unknown.')
        answer = {'operation': operation, 'tenant': tenant, 'handle': handle, 'key_version': binding['key_version']}
        if operation != 'resolve':
            return answer
        if reason == SEARCH_KEY_TEST_REASON:
            request_id = _uuid(request['request'], 'request')
            member = _uuid(request['member'], 'member')
            callback = self.key_test
            if callback is None:
                from tenancy.web_search import key_test_authorized
                callback = key_test_authorized
            if callback(binding, handle, member, request_id) is not True:
                raise ProviderDenied('Search key test is unavailable.')
            return {**answer, 'reason': reason, 'request': request_id, 'member': member}
        if reason != SEARCH_KEY_REASON:
            raise ProviderDenied('Unsupported search key reason.')
        dispatch, subject = _uuid(request['dispatch'], 'dispatch'), _uuid(request['subject'], 'subject')
        row = self.dispatches.active(dispatch)
        if (row is None or type(row.get('owner')) is not dict
                or row['owner'].get('tenant') != tenant or row['owner'].get('subject') != subject):
            raise ProviderDenied('No active dispatch for this member.')
        entry = self.entry(tenant, subject)
        if (type(entry) is not dict or entry.get('handle') != handle
                or entry.get('key_version') != binding['key_version']
                or entry.get('key_id') != binding['key_id'] or entry.get('provider') != binding['provider']):
            raise ProviderDenied('Web search is not offered with this key.')
        return {**answer, 'reason': reason, 'dispatch': dispatch, 'subject': subject,
                'generation': row['generation']}
