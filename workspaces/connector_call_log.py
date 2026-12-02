"""The log of every connector call: what the bot asked and what came back.

A connector service gives the audit sink the outcome of each web search call and
each MCP write, under which grant, with a digest of its result. This log keeps the work itself: for every
call the connector service handles, one append-only row with the operation, the
exact bounded arguments, the closed outcome, and the bounded result the caller received, so a permitted
reader of the tenant can read what the bot read.

The row holds what the manifest already bounds and the caller already sees. It
never holds the delegated token, the provider's raw response, or the provider's
error text. A logging failure is the service's own denial and never masquerades
as a provider outcome.
"""
import hashlib
import json
import time

# One canonical encoder: the arguments carry the authority envelope's bound and
# its closed refusal; an unencodable value is the log's own denial.
from .desktop_authority import canonical_bytes
from .admission_owner import owner_checked
from .firecracker import ProviderDenied
from .connector_call_records import CallObservation
from .retention import RETENTION_SECONDS, RetainedLedger


RESULT_LIMIT = 256 * 1024
# "written": an approved MCP tool write the server answered without an error
# (the amendment of ADR 0127 for an internal issue); the platform does not verify the effect.
# "repeat-skipped": a same-run repeat of a confirmed MCP write that was not sent
# again (the ADR 0127 amendment of 2026-10-22); it names the earlier audit event.
OUTCOMES = frozenset({"read", "empty", "denied", "throttled", "credential-expired",
                      "provider-failed", "unknown", "written", "repeat-skipped"})
TRUNCATED_RESULT = {"truncated": True, "fields": {}}
LIST_LIMIT = 500
PURGE_BATCH_SIZE = 1000


class ConnectorCallLog(RetainedLedger):
    """Append-only connector observations on the PostgreSQL call records (ADR 0198)."""

    def __init__(self, *_args, **_options):
        # The call log opens only from its PostgreSQL records; it never falls back to a SQLite file.
        raise ProviderDenied('Connector call log records required.')

    @classmethod
    def from_records(cls, records, *, clock=time.time):
        value = cls.__new__(cls)
        value._configure(records, clock)
        return value

    def _configure(self, records, clock):
        self.records, self.clock = records, clock
        self._owned_factory = None
        try:
            self.maintain(self.clock())
        except BaseException:
            records.close()
            raise

    def close(self):
        try:
            self.records.close()
        finally:
            factory, self._owned_factory = self._owned_factory, None
            if factory is not None:factory.close()

    def purge(self, now=None):
        now = self.clock() if now is None else now
        cutoff, removed = float(now) - RETENTION_SECONDS, 0
        while True:
            with self.records.transaction():
                count = self.records.purge(cutoff, PURGE_BATCH_SIZE)
            removed += count
            if count < PURGE_BATCH_SIZE:
                return removed

    def record(self, *, owner, dispatch, provider, operation, arguments, outcome,
               audit_event, failure=None, citation=None, result=None, grant=None):
        """Append one call. `result` is the bounded manifest result or None."""
        owner_checked(owner)
        from .alert_changes import CHANGES
        CHANGES.mark(owner['tenant'])  # The alert notifier reads only marked tenants.
        if outcome not in OUTCOMES:
            raise ProviderDenied("Invalid connector call outcome.")
        for value, what in ((dispatch, "dispatch"), (provider, "provider"),
                            (operation, "operation"), (audit_event, "audit event")):
            if not isinstance(value, str) or not value or len(value) > 128 or '\x00' in value:
                raise ProviderDenied("Invalid connector call %s." % what)
        if failure is not None and (not isinstance(failure, str) or len(failure) > 64 or '\x00' in failure):
            raise ProviderDenied("Invalid connector call failure label.")
        if citation is not None and (not isinstance(citation, str) or len(citation) > 512 or '\x00' in citation):
            raise ProviderDenied("Invalid connector call citation.")
        if not isinstance(arguments, dict):
            raise ProviderDenied("Invalid connector call arguments.")
        if grant is not None and (not isinstance(grant, str) or not grant or len(grant) > 128 or '\x00' in grant):
            raise ProviderDenied("Invalid connector call grant.")
        encoded_arguments = canonical_bytes(arguments).decode("ascii")
        truncated, encoded_result, result_sha256 = 0, None, None
        if result is not None:
            if (not isinstance(result, dict) or not {"truncated", "fields"} <= set(result)
                    or not isinstance(result["fields"], dict)):
                raise ProviderDenied("Invalid connector call result.")
            # The untrusted marker travels with the result: the log is evidence of
            # what the bot received, and the bot received it marked.
            truncated = int(bool(result["truncated"]))
            # Unbounded here: a result over RESULT_LIMIT is truncated below, not refused.
            encoded = canonical_bytes(result, limit=None)
            result_sha256 = hashlib.sha256(encoded).hexdigest()
            if len(encoded) > RESULT_LIMIT:
                # The manifest bounds every field; this ceiling only guards the
                # log against a manifest change, and says so in the row.
                truncated, encoded = 1, canonical_bytes(TRUNCATED_RESULT)
            encoded_result = encoded.decode("ascii")
        observation = CallObservation(float(self.clock()), owner['tenant'], owner['subject'], owner['workspace'],
            dispatch, provider, operation, encoded_arguments, outcome, failure, citation, truncated,
            encoded_result, result_sha256, audit_event, grant)
        with self.records.transaction():
            return self.records.append(observation)

    def calls(self, tenant, *, subject=None, subjects=None, after=0, before=None, limit=LIST_LIMIT):
        """Rows for one tenant, oldest first, id > after; or, with ``before``,
        newest first, id < before (0 is the newest). Optionally one subject or a
        closed set of subjects (the subjects of the reader's tenant, ADR 0065)."""
        if not isinstance(tenant, str) or not tenant or '\x00' in tenant:
            raise ProviderDenied("Invalid connector call log tenant.")
        if subject is not None and (not isinstance(subject,str) or not subject or '\x00' in subject):
            raise ProviderDenied('Invalid connector call log subject.')
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= LIST_LIMIT:
            raise ProviderDenied("Invalid connector call log window.")
        if before is not None and (type(before) is not int or before < 0):
            raise ProviderDenied("Invalid connector call log window.")
        if subjects is not None and (not isinstance(subjects, list) or len(subjects) > 4096
                or any(not isinstance(s, str) or not s or '\x00' in s for s in subjects)):
            raise ProviderDenied('Invalid connector call log subjects.')
        if subjects == []:
            return []
        with self.records.transaction(readonly=True):
            rows = self.records.list_calls(tenant, subject=subject, subjects=subjects, after=after, before=before, limit=limit)
        return [self._public(row) for row in rows]

    def page(self, request, *, response_limit):
        """The reader's page as one reply that fits ``response_limit``. A call
        record is about 2 KB, so a 100-row page was past the 64 KiB RPC limit
        and the Connector calls tab could never load (2026-10-09): rows are
        dropped from the end until the reply fits, and ``more`` says so."""
        fields = {"action", "tenant", "subjects", "limit"}
        if set(request) not in (fields | {"after"}, fields | {"before"}):
            raise ProviderDenied("Invalid connector call log request.")
        tenant, subjects, limit = request["tenant"], request["subjects"], request["limit"]
        newest = "before" in request
        window = {"before": request["before"]} if newest else {"after": request["after"]}
        rows = self.calls(tenant, subjects=subjects, limit=limit, **window)
        start = request["before"] if newest else request["after"]
        def reply(rows, more):
            cursor = rows[-1]["id"] if rows else start
            return {"records": rows, "cursor": cursor, "more": more}
        more = len(rows) == limit
        size = lambda rows: len(json.dumps(reply(rows, True), separators=(",", ":")).encode()) + 64
        # The reply is framed as {"ok":true,"result":...}; keep a margin for it.
        while len(rows) > 1 and size(rows) > response_limit:
            rows.pop()
            more = True
        if rows and size(rows) > response_limit:
            # One record alone past the limit: its result is left out and marked,
            # so the reader still sees the call, its arguments and its outcome.
            rows[0] = {**rows[0], "result": None, "truncated": True}
            if size(rows) > response_limit:
                raise ProviderDenied("Connector call record exceeds the reply limit.")
        if more and len(rows) == limit:
            cursor = rows[-1]["id"]
            more = bool(self.calls(tenant, subjects=subjects, limit=1,
                                   **({"before": cursor} if newest else {"after": cursor})))
        return reply(rows, more)

    def alert_rows(self, tenant, after, provider, limit=200):
        """ADR 0097: credential-expired calls past a cursor, content-free, for the
        notifier; ``latest`` is the last row scanned, and None starts at the newest.
        A row names the grant it used (amendment 2026-10-11), and the first read
        or empty answer under a grant after it expired is a ``read`` row, so the
        notifier can clear that grant's alert. Later reads clear nothing and are
        not sent; the notifier's cursor sees every row, so it misses
        no first read. One batch query finds the last answer for each grant
        before the page."""
        with self.records.transaction(readonly=True):
            if after is None:
                latest = self.records.latest_id()
                return {'latest': latest, 'rows': []}
            scanned = self.records.alert_scan(after, limit)
            expired, pending = {}, []
            for row in scanned:
                key = (row[2], row[4])
                if row[1] == tenant and row[4] and row[3] in ('read', 'empty') and key not in expired:
                    expired[key] = False
                    pending.append(key)
                elif row[1] == tenant and row[4] and row[3] == 'credential-expired' and key not in expired:
                    expired[key] = False
            prior = self.records.grant_outcomes(tenant, pending, after)
            expired.update((key, prior.get(key) == 'credential-expired') for key in pending)
            rows = []
            for row in scanned:
                if row[1] != tenant:
                    continue
                if row[3] == 'credential-expired':
                    rows.append({'id': row[0], 'subject': row[2], 'provider': provider, 'outcome': row[3],
                                 **({'grant': row[4]} if row[4] else {})})
                    if row[4]:
                        expired[(row[2], row[4])] = True
                elif row[3] in ('read', 'empty') and row[4] and expired[(row[2], row[4])]:
                    expired[(row[2], row[4])] = False
                    rows.append({'id': row[0], 'subject': row[2], 'provider': provider, 'outcome': 'read', 'grant': row[4]})
            return {'latest': scanned[-1][0] if scanned else after, 'rows': rows}

    @staticmethod
    def _public(row):
        return {
            "id": row["id"], "recorded_at": row["recorded_at"],
            "owner": {"tenant": row["tenant"], "subject": row["subject"],
                      "workspace": row["workspace"]},
            "dispatch": row["dispatch"], "provider": row["provider"],
            "operation": row["operation"], "arguments": json.loads(row["arguments"]),
            "outcome": row["outcome"], "failure": row["failure"], "citation": row["citation"],
            "truncated": bool(row["truncated"]),
            "result": json.loads(row["result"]) if row["result"] is not None else None,
            "result_sha256": row["result_sha256"], "audit_event": row["audit_event"],
        }
