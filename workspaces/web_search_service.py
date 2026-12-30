"""The host web tools behind the broker (ADR 0080, ADR 0259).

One `web.search` or `web.extract` call runs in this order and fails closed at each step:
validate the closed arguments; give the audit sink a reservation that names the
query digest (never its text); ask the connector authority whether the dispatch is the
admitted bot run for this owner; ask the endpoint registry for the company's
web search entry for this member; reserve one unit of the company daily cap;
resolve the company key from custody for this call only (a keyless provider,
SearXNG, has none); call the provider;
bound and clean the result; give the closed outcome to the audit sink;
append one call log row with the query and the bounded result.

The key lives in this process only for one call and never enters a result,
an error, the call log or what the audit sink receives. This module is an
application guard; the service's peer-credential check and custody are the
broker boundary. The audit sink is not a boundary.
"""
import base64
from datetime import datetime, timezone
import hashlib
import time

from .connector_call_log import ConnectorCallLog
from .edition import audit_accepted
from .errors import ProviderDenied
from .service_rpc import caller_denied
from .identifiers import canonical_uuid, workspace_owner
from .provider_headers import headers_checked
from .web_search_contract import (CAPABILITY, CUSTODY_CLASS, DAILY_CAP_MAX, EXTRACT_OPERATION, KEYED_PROVIDERS,
                                  OPERATION, PROVIDERS,
                                  SearchArgumentsDenied, SearchFailed, bound_extract, bound_result, classify,
                                  validate_arguments, validate_extract_arguments, key_test_request_checked,
                                  KEY_TEST_QUERY, KEY_TEST_LIMIT, EXTRACT_MIN_CHARS)

PROVIDER = 'web-search'
REQUEST_FIELDS = {'action', 'owner', 'dispatch', 'operation', 'arguments'}
ENTRY_FIELDS = {'provider', 'handle', 'key_version', 'key_id', 'daily_cap'}


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid web search {what}.')


def entry_checked(value):
    """The registry's answer for one member: None, or the closed entry.
    A keyless provider's entry names no key: its handle, key id and version are None."""
    if value is None:
        return None
    if (type(value) is not dict or set(value) != ENTRY_FIELDS or value['provider'] not in PROVIDERS
            or type(value['daily_cap']) is not int or not 1 <= value['daily_cap'] <= DAILY_CAP_MAX):
        raise ProviderDenied('Invalid web search entry.')
    if value['provider'] not in KEYED_PROVIDERS:
        if any(value[name] is not None for name in ('handle', 'key_id', 'key_version')):
            raise ProviderDenied('Invalid web search entry.')
        return dict(value)
    if type(value['key_version']) is not int or value['key_version'] < 1:
        raise ProviderDenied('Invalid web search entry.')
    return {**value, 'handle': _uuid(value['handle'], 'key handle'), 'key_id': _uuid(value['key_id'], 'key id')}


def key_request(owner, dispatch, entry):
    """The custody release of the company key named by `entry` for one call of `dispatch`.

    Custody's search key authority (`web_search_authority`) admits it only for the
    admitted bot run of that member and the company's current entry for that member.
    """
    binding = {'class': CUSTODY_CLASS, 'owner': {'tenant': owner['tenant']}, 'provider': entry['provider'],
               'key_id': entry['key_id'], 'key_version': entry['key_version']}
    return {'action': 'resolve', 'handle': entry['handle'], 'binding': binding, 'reason': 'web.search',
            'dispatch': dispatch, 'subject': owner['subject']}


def search_records():
    """The record composer of the web tools' audit events: None in an open tree, whose sink (NullAudit) takes the
    outcome fields and records nothing; in a commercial tree its named part of the web tool records, and a
    missing part refuses (``EditionRefused``). The tree decides, not the environment. The service resolves it when it
    is made, before any effect. This composes no authority: the reservation before
    the key release and the provider call stays with the service."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from .extensions import provided
    records = provided('web_search_records', {'DEZK_EDITION': COMMERCIAL})
    # A part without a callable composer refuses too, so a missing composer never reads as the open tree.
    if not callable(getattr(records, 'web_search_record', None)):
        raise EditionRefused('The web tool record part is malformed.')
    return records


def _elapsed(started):
    return max(0, round((time.monotonic() - started) * 1000))


class CapExhausted(ProviderDenied):
    """The company's daily web search cap is reached."""


class CompanyDailyCap:
    """Durable per-day search count per company (UTC days); the cap comes per call.

    The count is on the web search provider's PostgreSQL bookkeeping database only (ADR 0198).
    """

    def __init__(self, records, *, clock=time.time):
        self.clock, self._records = clock, records

    @classmethod
    def from_records(cls, records, *, clock=time.time):
        return cls(records, clock=clock)

    def close(self):
        self._records.close()

    def _day(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime('%Y-%m-%d')

    def reserve(self, tenant, cap):
        day = self._day()
        if not self._records.reserve(day, tenant, cap):
            raise CapExhausted('Web search daily cap reached.')
        return day

    def release(self, tenant, day):
        """Give back one unit of the day it was reserved on: the call never reached
        the provider, or the provider refused the key."""
        self._records.release(day, tenant)

    def maintain(self):
        """Drop earlier days at most hourly (ADR 0078 cadence); only today's count is ever read."""
        now = self.clock()
        if now - getattr(self, '_purged', float('-inf')) < 3600:
            return
        self._records.maintain(self._day())
        self._purged = now

    def used(self, tenant):
        return self._records.used(self._day(), tenant)


def _log_result(result):
    """The call log's result shape (`truncated`, `fields`) around the bound result."""
    return {'untrusted': True, 'truncated': result['truncated'],
            'fields': {'provider': result['provider'], 'outcome': result['outcome'], 'web': result['data']['web']}}


class WebSearchService:
    """`audit(request)` is the audit rpc; `custody(request)` the custody rpc of the search keys;
    `authorize(owner, dispatch, capability)` the connector authority's dispatch answer;
    `entry(tenant, subject)` the registry's web search entry; `transports` maps a
    provider name to its SearchTransport."""

    def __init__(self, *, audit, custody, authorize, entry, cap, transports, call_log=None,
                 export_uid=None, allowed_uid=0, clock=time.time, test_uid=None, test_entry=None):
        for callback in (audit, custody, authorize, entry):
            if not callable(callback):
                raise ProviderDenied('Web search service callbacks required.')
        if not isinstance(cap, CompanyDailyCap):
            raise ProviderDenied('Web search cap ledger required.')
        if (type(transports) is not dict or not transports or set(transports) - set(PROVIDERS)
                or any(not callable(getattr(transport, 'search', None)) for transport in transports.values())):
            raise ProviderDenied('Invalid web search transports.')
        if call_log is not None and not isinstance(call_log, ConnectorCallLog):
            raise ProviderDenied('Invalid web search call log.')
        for uid in (allowed_uid, export_uid):
            if uid is not None and (type(uid) is not int or type(uid) is bool or uid < 0):
                raise ProviderDenied('Invalid web search caller identity.')
        if export_uid is not None and (call_log is None or export_uid == allowed_uid):
            raise ProviderDenied('Invalid web search call log export identity.')
        if test_uid is not None and (type(test_uid) is not int or test_uid < 0
                or test_uid == allowed_uid or not callable(test_entry)):
            raise ProviderDenied('Invalid web search key test adapter.')
        self.test_uid, self.test_entry = test_uid, test_entry
        self.audit, self.custody, self.authorize, self.entry = audit, custody, authorize, entry
        self.cap, self.transports, self.call_log = cap, dict(transports), call_log
        self.export_uid, self.allowed_uid, self.clock = export_uid, allowed_uid, clock
        self.provider = PROVIDER
        self.records = search_records()

    def record(self, kind, fields):
        """The audit metadata of the event ``kind`` from its outcome ``fields``: the fields in an open tree, and the
        record that the composer resolved when the service was made (``records``) composes in a commercial tree."""
        from .edition import EditionRefused, open_tree
        if open_tree():
            return dict(fields)
        # The tree decides, not the composer: a commercial tree never sends the bare fields.
        if self.records is None:
            raise EditionRefused('The web tool record part is malformed.')
        return self.records.web_search_record(kind, fields)

    @property
    def quota(self):
        """The host's provider thread closes `quota` like the other services'."""
        return self.cap

    def handle(self, req, uid):
        if isinstance(req, dict) and req.get('action') == 'test':
            if self.test_uid is None or uid != self.test_uid:
                raise caller_denied('Web search key test caller denied.', self.test_uid)
            return self._test(req, uid)
        if isinstance(req, dict) and req.get('action') == 'calls':
            if self.export_uid is None or uid != self.export_uid:
                raise caller_denied('Connector call log reader denied.', self.export_uid)
            from .service_rpc import RPC_RESPONSE_LIMIT
            return self.call_log.page({**req, 'tenant': _uuid(req.get('tenant'), 'tenant')},
                                      response_limit=RPC_RESPONSE_LIMIT)
        if uid != self.allowed_uid:
            raise caller_denied('Connector caller denied.', self.allowed_uid)
        return self._call(req, uid)

    def _test(self, req, uid):
        req = key_test_request_checked(req)
        owner = req['owner']
        event = self.audit({'action': 'reserve', 'metadata': self.record('test', {
            'caller_uid': uid, 'request': req['request'], 'owner': owner, 'daily_cap': req['daily_cap'],
            'query_sha256': hashlib.sha256(KEY_TEST_QUERY.encode()).hexdigest(), 'limit': KEY_TEST_LIMIT})})
        event = _uuid(event, 'audit reservation')
        outcome, reserved = 'denied', None
        key = encoded = None
        def note(label):
            if not audit_accepted(self._note(event, label)):
                raise ProviderDenied('Web search key test audit label is unconfirmed.')
        try:
            try:
                entry = entry_checked(self.test_entry(dict(req)))
                if entry is None or any(entry[name] != req[name]
                        for name in ('provider', 'handle', 'key_id', 'key_version')):
                    raise ProviderDenied('Web search key test is unavailable.')
                transport = self.transports.get(req['provider'])
                if transport is None:
                    raise ProviderDenied('Web search provider is unavailable.')
                reserved = self.cap.reserve(owner['tenant'], entry['daily_cap'])
                if req['provider'] in KEYED_PROVIDERS:
                    binding = {'class': CUSTODY_CLASS, 'owner': {'tenant': owner['tenant']},
                        'provider': req['provider'], 'key_id': req['key_id'], 'key_version': req['key_version']}
                    encoded = self.custody({'action': 'resolve', 'handle': req['handle'], 'binding': binding,
                        'reason': 'web.search.test', 'request': req['request'], 'member': req['member']})
                    key = base64.b64decode(encoded, validate=True)
                    if not key:
                        raise ProviderDenied('Web search key is unavailable.')
                if entry_checked(self.test_entry(dict(req))) != entry:
                    raise ProviderDenied('Web search key test authority changed.')
            except (ProviderDenied, ValueError, TypeError, OSError) as error:
                if reserved is not None:
                    self.cap.release(owner['tenant'], reserved)
                label = 'throttled' if isinstance(error, CapExhausted) else 'denied'
                note(label)
                return {'outcome': label}
            outcome = 'unknown'
            started = time.monotonic()
            try:
                raw = transport.search(KEY_TEST_QUERY, KEY_TEST_LIMIT, key)
            except Exception as error:
                label = classify(error)
                if label == 'credential-expired':
                    self.cap.release(owner['tenant'], reserved)
                if label != 'unknown':
                    outcome = 'denied'
                note(label)
                return {'outcome': label}
            try:
                result = bound_result(req['provider'], raw, KEY_TEST_LIMIT)
            except (SearchFailed, ValueError, TypeError):
                outcome = 'denied'
                note('provider-failed')
                return {'outcome': 'provider-failed'}
            outcome = 'read'
            note(result['outcome'])
            first = result['data']['web'][0] if result['data']['web'] else None
            # The admin sees what an agent would get, in plain numbers.
            report = {'outcome': result['outcome'], 'search': {
                'results': len(result['data']['web']), 'title': first['title'] if first else '',
                'url': first['url'] if first else '', 'ms': _elapsed(started)},
                'extract': (self._test_extract(owner['tenant'], entry, transport, first, key, event)
                            if req['read_page'] else None)}
            report.update(used=self.cap.used(owner['tenant']), cap=entry['daily_cap'])
            return report
        finally:
            del key, encoded
            if not audit_accepted(self.audit({'action': 'finish', 'event': event, 'outcome': outcome})):
                raise ProviderDenied('Web search key test audit outcome is unconfirmed.')

    def _test_extract(self, tenant, entry, transport, first, key, event):
        """Read the first result page once where the provider has extract; None otherwise.
        It spends one more unit of the daily cap, and a refusal before the provider gives it back."""
        if first is None or not callable(getattr(transport, 'extract', None)):
            return None
        started, label, title = time.monotonic(), 'throttled', ''
        try:
            day = self.cap.reserve(tenant, entry['daily_cap'])
        except CapExhausted:
            day = None
        if day is not None:
            try:
                raw = transport.extract([first['url']], key)
            except Exception as error:
                label = classify(error)
                if label == 'credential-expired':
                    self.cap.release(tenant, day)
            else:
                try:
                    page = bound_extract(entry['provider'], raw, [first['url']], EXTRACT_MIN_CHARS)
                    label, title = page['outcome'], page['data']['results'][0]['title']
                except (SearchFailed, ValueError, TypeError):
                    label = 'provider-failed'
        if not audit_accepted(self.audit({'action': 'annotate', 'event': event,
                                              'metadata': self.record('extract-outcome', {'outcome': label})})):
            raise ProviderDenied('Web search key test audit label is unconfirmed.')
        return {'outcome': label, 'title': title, 'ms': _elapsed(started)}

    def _validate(self, req):
        if (not isinstance(req, dict) or set(req) - {'headers'} != REQUEST_FIELDS or req['action'] != 'call'
                or req['operation'] not in (OPERATION, EXTRACT_OPERATION)):
            raise ProviderDenied('Invalid web search request.')
        owner = workspace_owner(req['owner'], ProviderDenied, 'Invalid web search owner.')
        dispatch = _uuid(req['dispatch'], 'dispatch')
        try:
            if req['operation'] == EXTRACT_OPERATION:
                return owner, dispatch, *validate_extract_arguments(req['arguments'])
            return owner, dispatch, *validate_arguments(req['arguments'])
        except SearchArgumentsDenied as exc:
            raise ProviderDenied('Invalid web search arguments.') from exc

    def _call(self, req, uid):
        owner, dispatch, query, limit = self._validate(req)
        further = headers_checked(req.get('headers'))
        operation = req['operation']
        extract = operation == EXTRACT_OPERATION
        arguments = {'urls': query} if extract else {'query': query, 'limit': limit}
        digest = hashlib.sha256(('\n'.join(query) if extract else query).encode('utf-8')).hexdigest()
        event = self.audit({'action': 'reserve', 'metadata': self.record('call', {
            'caller_uid': uid, 'operation': operation, 'dispatch': dispatch, 'owner': owner, 'query_sha256': digest,
            'limit': limit})})
        # The reservation names its event before any effect; a malformed answer refuses here.
        event = _uuid(event, 'audit reservation')
        # `outcome` is the closed outcome for the audit sink; the reply and the
        # call log row carry the web search label of the contract.
        outcome = 'denied'
        reserved = None  # the cap day of this call's unit, once reserved
        logged = {'outcome': 'denied', 'failure': 'dispatch-denied'}
        try:
            try:
                if self.authorize(dict(owner), dispatch, CAPABILITY) is not True:
                    raise ProviderDenied('Web search dispatch authority denied.')
                logged['failure'] = 'endpoint-denied'
                entry = entry_checked(self.entry(owner['tenant'], owner['subject']))
                transport = None if entry is None else self.transports.get(entry['provider'])
                if transport is None or extract and not callable(getattr(transport, 'extract', None)):
                    raise ProviderDenied('Web search is not offered.')
                try:
                    reserved = self.cap.reserve(owner['tenant'], entry['daily_cap'])
                except CapExhausted:
                    logged = {'outcome': 'throttled', 'failure': 'quota-local'}
                    self._note_accepted(event, 'throttled')
                    return {'outcome': 'throttled'}
                logged['failure'] = 'grant-unavailable'
                key = encoded = None
                if entry['provider'] in KEYED_PROVIDERS:
                    encoded = self.custody(key_request(owner, dispatch, entry))
                    try:
                        key = base64.b64decode(encoded, validate=True)
                        if not key:
                            raise ValueError
                    except (ValueError, TypeError) as exc:
                        raise ProviderDenied('Web search key unavailable.') from exc
            except ProviderDenied:
                if logged['outcome'] == 'throttled':
                    # The audit sink refused the throttled label: that refusal is the reply, with no second label.
                    raise
                # A call refused before the provider uses no unit of the daily cap.
                if reserved:
                    self.cap.release(owner['tenant'], reserved)
                self._note_accepted(event, 'denied')
                return {'outcome': 'denied'}
            try:
                outcome, logged = 'unknown', {'outcome': 'unknown'}
                try:
                    # Only a transport that takes the further headers of the turn gets them.
                    more = {'headers': further} if further and getattr(transport, 'takes_headers', False) else {}
                    raw = transport.extract(query, key) if extract else transport.search(query, limit, key, **more)
                except Exception as exc:
                    label = classify(exc)
                    if label == 'credential-expired':
                        # A refused key is the key's fault, not a search; it does not
                        # spend the cap, so the bot reports the key, not the limit.
                        self.cap.release(owner['tenant'], reserved)
                    if label != 'unknown':
                        outcome, logged = 'denied', {'outcome': label, 'failure': 'provider-' + label}
                    self._note_accepted(event, label)
                    return {'outcome': label}
            finally:
                del key, encoded
            try:
                result = (bound_extract(entry['provider'], raw, query, limit) if extract
                          else bound_result(entry['provider'], raw, limit))
            except (SearchFailed, ValueError, TypeError):
                outcome, logged = 'denied', {'outcome': 'provider-failed', 'failure': 'result-unusable'}
                self._note_accepted(event, 'provider-failed')
                return {'outcome': 'provider-failed'}
            outcome = 'read'
            logged = {'outcome': result['outcome'], **({} if extract else {'result': _log_result(result)})}
            if not audit_accepted(self.audit({'action': 'annotate', 'event': event, 'metadata': self.record('results', {
                    'outcome': result['outcome'], 'results': len(result['data']['results' if extract else 'web'])})})):
                raise ProviderDenied('Web search audit label is unconfirmed.')
            return {'outcome': result['outcome'], 'result': result}
        finally:
            finished = self.audit({'action': 'finish', 'event': event, 'outcome': outcome})
            if self.call_log is not None:
                # After the audit outcome; the key is already deleted.
                self.call_log.record(owner=dict(owner), dispatch=dispatch, provider=PROVIDER, operation=operation,
                                     arguments=arguments, audit_event=event, **logged)
            if not audit_accepted(finished):
                raise ProviderDenied('Web search audit outcome is unconfirmed.')

    def _note(self, event, label):
        return self.audit({'action': 'annotate', 'event': event, 'metadata': self.record('outcome', {'outcome': label})})

    def _note_accepted(self, event, label):
        """Give the outcome label of a call to the audit sink; an answer that ``audit_accepted`` refuses denies the
        call. This is an application guard, not an audit control."""
        if not audit_accepted(self._note(event, label)):
            raise ProviderDenied('Web search audit label is unconfirmed.')
