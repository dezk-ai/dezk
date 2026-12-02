"""The connector call log keeps what each call asked and received, and nothing more."""
from uuid import uuid4

from .connector_call_log import RESULT_LIMIT
from .firecracker import ProviderDenied


class ConnectorCallLogContract:
    """The call log behavior; `test_connector_call_schema` runs it on PostgreSQL (ADR 0198)."""

    def record(self, **overrides):
        options = {"owner": self.owner, "dispatch": str(uuid4()), "provider": "example",
                   "operation": "gmail.read", "arguments": {"message_id": "m1"},
                   "outcome": "read", "citation": "gmail:message/m1@history/9",
                   "result": {"truncated": False, "fields": {"subject": "hello"}},
                   "audit_event": str(uuid4())}
        options.update(overrides)
        return self.log.record(**options)

    def page(self, **window):
        return self.log.page({"action": "calls", "tenant": self.owner["tenant"], "subjects": [self.owner["subject"]],
                              "limit": 100, **window}, response_limit=65536)

    def test_an_auditor_page_fits_the_reply_limit_and_pages_newest_first(self):
        # 2026-10-09: about 2 KB a record, so 100 rows were past the 64 KiB reply.
        for index in range(60):
            self.record(arguments={"message_id": f"m{index}"}, result={"truncated": False, "fields": {"body": "x" * 2000}})
        first = self.page(before=0)
        ids = [row["id"] for row in first["records"]]
        self.assertLess(len(ids), 60)
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual(ids[0], 60)
        self.assertTrue(first["more"])
        seen = list(ids)
        while first["more"]:
            first = self.page(before=first["cursor"])
            seen += [row["id"] for row in first["records"]]
        self.assertEqual(seen, list(range(60, 0, -1)))
        oldest = self.page(after=0)
        self.assertEqual(oldest["records"][0]["id"], 1)
        with self.assertRaises(ProviderDenied):
            self.page(after=0, before=0)

    def test_one_record_past_the_reply_limit_is_shown_without_its_result(self):
        self.record(result={"truncated": False, "fields": {"body": "y" * 90000}})
        page = self.page(before=0)
        self.assertEqual(len(page["records"]), 1)
        self.assertIsNone(page["records"][0]["result"])
        self.assertTrue(page["records"][0]["truncated"])
        empty = self.log.page({"action": "calls", "tenant": self.owner["tenant"], "subjects": [str(uuid4())],
                               "limit": 5, "before": 0}, response_limit=65536)
        self.assertEqual(empty, {"records": [], "cursor": 0, "more": False})

    def test_a_read_row_keeps_arguments_outcome_citation_and_bounded_result(self):
        self.record()
        self.clock[0] += 5
        self.record(operation="gmail.search", arguments={"query": "policy"}, outcome="empty",
                    citation=None, result={"truncated": False, "fields": {"messages": []}})
        rows = self.log.calls(self.owner["tenant"])
        self.assertEqual([r["operation"] for r in rows], ["gmail.read", "gmail.search"])
        first = rows[0]
        self.assertEqual(first["owner"], self.owner)
        self.assertEqual(first["arguments"], {"message_id": "m1"})
        self.assertEqual(first["result"], {"truncated": False, "fields": {"subject": "hello"}})
        self.assertEqual(first["citation"], "gmail:message/m1@history/9")
        self.assertEqual(first["recorded_at"], 1_789_000_000.0)
        self.assertEqual(len(first["result_sha256"]), 64)
        self.assertEqual(rows[1]["recorded_at"], 1_789_000_005.0)
        self.assertIsNone(rows[1]["citation"])

    def test_arguments_carry_the_envelope_bound_and_a_closed_refusal(self):
        # The log shadowed desktop_authority.canonical_bytes without its bound
        # and leaked TypeError for an unencodable value.
        for arguments in ({"query": "x" * 70000}, {"query": {"a", "b"}}, {"value": float("nan")}):
            with self.assertRaisesRegex(ProviderDenied, "Invalid bounded authority encoding"):
                self.record(arguments=arguments)
        self.assertEqual(self.log.calls(self.owner["tenant"]), [])

    def test_a_result_over_the_envelope_bound_is_still_kept_below_the_result_limit(self):
        self.record(result={"truncated": False, "fields": {"body": "x" * 100000}})
        (row,) = self.log.calls(self.owner["tenant"])
        self.assertEqual(row["result"]["fields"]["body"], "x" * 100000)

    def test_failures_are_rows_with_their_closed_label_and_no_result(self):
        self.record(outcome="provider-failed", failure="503", citation=None, result=None)
        self.record(outcome="throttled", citation=None, result=None)
        self.record(outcome="denied", citation=None, result=None)
        rows = self.log.calls(self.owner["tenant"])
        self.assertEqual([(r["outcome"], r["failure"], r["result"]) for r in rows],
                         [("provider-failed", "503", None), ("throttled", None, None),
                          ("denied", None, None)])

    def test_listing_is_per_tenant_optionally_per_subject_and_paged_by_id(self):
        other = {k: str(uuid4()) for k in ("tenant", "subject", "workspace")}
        colleague = dict(self.owner, subject=str(uuid4()))
        first = self.record()
        self.record(owner=other)
        self.record(owner=colleague)
        self.assertEqual(len(self.log.calls(self.owner["tenant"])), 2)
        self.assertEqual(len(self.log.calls(other["tenant"])), 1)
        mine = self.log.calls(self.owner["tenant"], subject=self.owner["subject"])
        self.assertEqual([r["id"] for r in mine], [first])
        later = self.log.calls(self.owner["tenant"], after=first)
        self.assertEqual([r["owner"]["subject"] for r in later], [colleague["subject"]])
        self.assertEqual(self.log.calls(self.owner["tenant"], limit=1)[0]["id"], first)
        for bad in ({"after": -1}, {"limit": 0}, {"limit": 100_000}):
            with self.assertRaises(ProviderDenied):
                self.log.calls(self.owner["tenant"], **bad)

    def test_an_oversized_result_is_replaced_by_a_marked_truncation_but_its_digest_kept(self):
        big = {"truncated": False, "fields": {"body": "x" * (RESULT_LIMIT + 1)}}
        self.record(result=big)
        row = self.log.calls(self.owner["tenant"])[0]
        self.assertEqual(row["result"], {"truncated": True, "fields": {}})
        self.assertTrue(row["truncated"])
        self.assertEqual(len(row["result_sha256"]), 64)

    def test_scalar_nul_is_refused_but_json_nul_content_round_trips(self):
        for field in ('dispatch', 'provider', 'operation', 'audit_event', 'failure', 'citation', 'grant'):
            with self.subTest(field=field), self.assertRaises(ProviderDenied):
                self.record(**{field:'bad\x00scalar'})
        self.assertEqual(self.log.calls(self.owner['tenant']), [])
        self.record(arguments={'message_id':'json\x00value'},
                    result={'truncated':False,'fields':{'body':'json\x00content'}})
        row, = self.log.calls(self.owner['tenant'])
        self.assertEqual(row['arguments'], {'message_id':'json\x00value'})
        self.assertEqual(row['result']['fields']['body'], 'json\x00content')

    def test_malformed_rows_are_refused(self):
        for bad in ({"outcome": "surprise"}, {"owner": {"tenant": "t"}},
                    {"arguments": ["not", "a", "dict"]}, {"result": {"fields": {}}},
                    {"failure": "x" * 65}, {"dispatch": ""}, {"audit_event": None}):
            with self.assertRaises(ProviderDenied):
                self.record(**bad)
        self.assertEqual(self.log.calls(self.owner["tenant"]), [])

    def test_alert_rows_are_expired_credentials_of_one_tenant_past_the_cursor(self):
        # ADR 0097: the notifier reads content-free rows and the cursor moves past every row.
        self.record()
        self.assertEqual(self.log.alert_rows(self.owner["tenant"], None, "example"), {"latest": 1, "rows": []})
        self.record(outcome="credential-expired", citation=None, result=None)
        self.record(owner={**self.owner, "tenant": str(uuid4())}, outcome="credential-expired", citation=None, result=None)
        self.record()
        page = self.log.alert_rows(self.owner["tenant"], 1, "example")
        self.assertEqual(page, {"latest": 4, "rows": [{"id": 2, "subject": self.owner["subject"], "provider": "example",
                                                       "outcome": "credential-expired"}]})
        self.assertEqual(self.log.alert_rows(self.owner["tenant"], 4, "example"), {"latest": 4, "rows": []})

    def test_alert_rows_name_the_grant_and_a_later_read_under_it_clears_it(self):
        # ADR 0097 amendment 2026-10-11: a read clears only a grant that expired.
        expired, healthy = str(uuid4()), str(uuid4())
        self.log.alert_rows(self.owner["tenant"], None, "example")
        self.record(grant=healthy)
        self.record(grant=expired, outcome="credential-expired", citation=None, result=None)
        self.record(grant=expired)
        self.record(grant=expired, outcome="denied", citation=None, result=None)
        rows = self.log.alert_rows(self.owner["tenant"], 0, "example")["rows"]
        self.assertEqual(rows, [
            {"id": 2, "subject": self.owner["subject"], "provider": "example", "outcome": "credential-expired", "grant": expired},
            {"id": 3, "subject": self.owner["subject"], "provider": "example", "outcome": "read", "grant": expired}])

    def test_only_the_first_read_after_an_expiry_clears_with_one_batch_lookup(self):
        # An old expiry no longer turns every later read into notifier traffic.
        expired, other = str(uuid4()), str(uuid4())
        self.log.alert_rows(self.owner["tenant"], None, "example")
        self.record(grant=expired, outcome="credential-expired", citation=None, result=None)
        self.record(grant=expired)
        self.assertEqual([row["id"] for row in self.log.alert_rows(self.owner["tenant"], 0, "example")["rows"]], [1, 2])
        for _ in range(20):
            self.record(grant=expired)
            self.record(grant=other)
        with self.trace_call_reads() as statements:
            self.assertEqual(self.log.alert_rows(self.owner["tenant"], 2, "example"), {"latest": 42, "rows": []})
        reads = [statement for statement in statements if statement.lstrip().upper().startswith(('SELECT ', 'WITH '))]
        self.assertEqual(len(reads), 2)
        # A later expiry, read on the next page, clears once more.
        self.record(grant=expired, outcome="credential-expired", citation=None, result=None)
        self.assertEqual(len(self.log.alert_rows(self.owner["tenant"], 2, "example")["rows"]), 1)
        self.record(grant=expired, outcome="empty", citation=None, result=None)
        self.record(grant=expired)
        self.assertEqual(self.log.alert_rows(self.owner["tenant"], 43, "example")["rows"], [
            {"id": 44, "subject": self.owner["subject"], "provider": "example", "outcome": "read", "grant": expired}])

    def test_distinct_grants_use_one_snapshot_batch_and_keep_the_cursor_cutoff(self):
        grants = [str(uuid4()) for _ in range(200)]
        for grant in grants:
            self.record(grant=grant, outcome='credential-expired', citation=None, result=None)
        for grant in grants:
            self.record(grant=grant)
        with self.trace_call_reads() as statements:
            page = self.log.alert_rows(self.owner['tenant'], 200, 'example')
        reads = [query for query in statements if query.lstrip().upper().startswith(('SELECT ', 'WITH '))]
        self.assertEqual(len(reads), 2)
        self.assertEqual(page['latest'], 400)
        self.assertEqual([row['grant'] for row in page['rows']], grants)
        self.assertTrue(all(row['outcome']=='read' for row in page['rows']))

    def test_retention_commits_bounded_batches_and_resumes_after_a_failed_batch(self):
        from unittest.mock import patch
        from .retention import RETENTION_SECONDS
        for _ in range(7):self.record()
        self.clock[0] += RETENTION_SECONDS + 1
        self.record()
        purge = self.log.records.purge
        batches = []
        def fail_second(cutoff,limit):
            batches.append(limit)
            if len(batches)==2:raise ProviderDenied('Synthetic purge failure')
            return purge(cutoff,limit)
        with patch('workspaces.connector_call_log.PURGE_BATCH_SIZE',3):
            with patch.object(self.log.records,'purge',side_effect=fail_second), self.assertRaises(ProviderDenied):
                self.log.purge()
            self.assertEqual(batches,[3,3])
            self.assertEqual(len(self.log.calls(self.owner['tenant'])),5)
            self.assertEqual(self.log.purge(),4)
        self.assertEqual([row['id'] for row in self.log.calls(self.owner['tenant'])],[8])
        self.assertEqual(self.record(),9)

    def test_nul_read_scope_is_an_input_refusal_on_every_adapter(self):
        tenant,subject=self.owner['tenant'],self.owner['subject']
        for options in (dict(tenant='bad\x00tenant'),dict(tenant=tenant,subject='bad\x00subject'),
                        dict(tenant=tenant,subjects=['bad\x00subject'])):
            with self.subTest(options=options), self.assertRaisesRegex(ProviderDenied,'Invalid connector call log'):
                self.log.calls(**options)
        # A grant handle that is not a string is refused before it is recorded.
        with self.assertRaises(ProviderDenied):
            self.record(grant=7)
