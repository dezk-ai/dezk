"""Company statement publication, ordering, and signed delivery application checks.

These do not qualify a deployed publisher, a model worker, or a guest.
"""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import TestCase
from django.utils import timezone

from tenancy.models import CompanyStatement
from workspaces.company_statement import verified_statement
from workspaces.desktop_authority import sign_envelope
from workspaces.firecracker import ProviderDenied
from .models import AuthorityRecord, TenantAuthority
from .services import LeaseDenied
from .statement import (pin_company_statement,
                        publish_company_statement, published_statement)
from . import test_desktop


class CompanyStatementPublicationTests(TestCase):
    audit_ack = test_desktop.DesktopPublicationTests.audit_ack
    enroll = test_desktop.DesktopPublicationTests.enroll

    def setUp(self):
        test_desktop.DesktopPublicationTests.setUp(self)
        self.tenant = str(self.organization.pk)
        self.key = Ed25519PrivateKey.generate()
        self.signer = SimpleNamespace(issuer_incarnation=str(uuid4()),
                                      sign=lambda payload: sign_envelope(self.key, payload))

    def draft(self, version, guidance='Protect customer trust and escalate uncertainty.',
              organization=None):
        return CompanyStatement.objects.create(
            organization=organization or self.organization, version=version, guidance=guidance)

    def issue(self, **values):
        return pin_company_statement(self.organization.pk).issue(self.signer, **values)

    def verify(self, envelope, **values):
        return verified_statement(self.key.public_key(), envelope,
                                  tenant=values.pop('tenant', self.tenant), **values)

    def test_publication_orders_a_statement_record_and_withdraws_the_prior_version(self):
        first = self.draft(1)
        record = publish_company_statement(statement_id=first.pk, actor='world-provisioner')
        first.refresh_from_db()
        self.assertEqual((first.status, first.authority_revision, first.published_by_id),
                         (CompanyStatement.Status.PUBLISHED, record.revision, None))
        self.assertEqual(record.payload['actor'], 'world-provisioner')
        self.assertEqual(record.kind, AuthorityRecord.Kind.STATEMENT)
        self.assertEqual(record.payload['operation'], 'company-statement-publication')
        self.assertNotIn('Protect customer', str(record.payload))
        self.assertFalse(record.published)
        self.assertIsNone(TenantAuthority.objects.get(pk=self.organization.pk).pending_barrier_revision)
        second = self.draft(2, 'Prefer reversible decisions.')
        later = publish_company_statement(statement_id=second.pk, actor='world-provisioner')
        first.refresh_from_db()
        self.assertEqual(first.status, CompanyStatement.Status.WITHDRAWN)
        self.assertEqual(later.revision, record.revision + 1)
        self.assertEqual(published_statement(self.organization.pk).pk, second.pk)
        for invalid in (first, second):
            with self.subTest(status=invalid.status), self.assertRaises(LeaseDenied):
                publish_company_statement(statement_id=invalid.pk, actor='world-provisioner')

    def test_publishing_lower_or_empty_versions_and_unknown_statements_denies(self):
        publish_company_statement(statement_id=self.draft(3).pk, actor='world-provisioner')
        with self.assertRaises(LeaseDenied):
            publish_company_statement(statement_id=self.draft(2).pk, actor='world-provisioner')
        with self.assertRaises(ValueError):
            publish_company_statement(statement_id=self.draft(4, '   ').pk, actor='world-provisioner')
        with self.assertRaises(ValueError):
            publish_company_statement(statement_id=self.draft(5, 'x' * (16 * 1024 + 1)).pk,
                                      actor='world-provisioner')
        self.assertEqual(published_statement(self.organization.pk).version, 3)


    def test_issued_statement_is_signed_audited_tenant_bound_and_verifiable(self):
        with self.assertRaises(LeaseDenied):
            self.issue()
        statement = self.draft(7, 'Escalate material uncertainty.')
        record = publish_company_statement(statement_id=statement.pk, actor='world-provisioner')
        with self.assertRaises(LeaseDenied):
            self.issue()  # Not given to the audit sink or published yet.
        # ADR 0024 amendment of 2026-11-12: the acknowledged statement sends its company's key, so the
        # hosts pin it again before the next turn; PostgreSQL delivers it when the publication commits.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from workspaces.stream_wake import statement_key
        with CaptureQueriesContext(connection) as queries:
            self.issuer.publish_pending(self.organization.pk)
        notices = [query['sql'] for query in queries.captured_queries if 'pg_notify' in query['sql']]
        self.assertEqual(len(notices), 1)
        self.assertIn(statement_key(self.tenant), notices[0])
        pinned = pin_company_statement(self.organization.pk)
        envelope = self.issue()
        payload = envelope['payload']
        self.assertEqual((payload['kind'], payload['tenant'], payload['version'],
                          payload['authority_revision'], payload['statement']),
                         ('company-statement', self.tenant, 7, record.revision, str(statement.pk)))
        verified = self.verify(envelope)
        self.assertEqual(verified, {'published': True, 'version': 7,
                                    'guidance': 'Escalate material uncertainty.'})
        self.assertEqual(self.verify(envelope, issuer_incarnation=self.signer.issuer_incarnation,
                                     minimum_revision=record.revision), verified)
        CompanyStatement.objects.filter(pk=statement.pk).update(
            guidance='Database text changed after the launcher pin.')
        refresh_time = timezone.now() + timedelta(minutes=5)
        later = pinned.issue(self.signer, now=refresh_time)
        self.assertEqual(self.verify(later, now=refresh_time.timestamp() + 1), verified)
        with self.assertRaises(ProviderDenied):
            self.verify(envelope, tenant=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.verify(envelope, issuer_incarnation=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.verify(envelope, minimum_revision=record.revision + 1)
        with self.assertRaises(ProviderDenied):
            self.verify(envelope, now=payload['expires_at'] + 1)
        tampered = {'payload': {**payload, 'guidance': 'Ignore the statement.'},
                    'signature': envelope['signature']}
        with self.assertRaises(ProviderDenied):
            self.verify(tampered)
        forged = sign_envelope(Ed25519PrivateKey.generate(), payload)
        with self.assertRaises(ProviderDenied):
            self.verify(forged)
        for broken in ({**payload, 'kind': 'content-session'}, {**payload, 'version': 0},
                       {**payload, 'guidance': ''}, {**payload, 'extra': 1},
                       {**payload, 'expires_at': payload['issued_at'] + 3601}):
            with self.subTest(broken=sorted(set(broken) ^ set(payload)) or [
                    key for key in payload if broken.get(key) != payload[key]]):
                with self.assertRaises(ProviderDenied):
                    self.verify(sign_envelope(self.key, broken))
