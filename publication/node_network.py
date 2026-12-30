"""Control-plane node compilation with an explicit optional world operation ceiling."""

from tenancy.capability_contract import Capability as C
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from tenancy.hostname_policy import current_hostname_policy, generation_policy_source
from tenancy.network_observation import candidate_document, current_observation, expire_observations
from tenancy.models import Membership, Organization
from workspaces.service_rpc import canonical
from workspaces.hostname_policy import MAX_TIMESTAMP, HostnamePolicyError
from workspaces.hostname_egress_generation_policy import compile_hostname_policy
from workspaces.network_platform_ranges import platform_address_rules, platform_hostname_rules, platform_ranges
from workspaces.node_authority import MAX_SESSIONS, SubjectAuthority
from workspaces.errors import ProviderDenied
from .desktop import source_is_current
from .models import DesktopEligibility, DesktopEligibilityPublication
from .node_authority import (_decode_stored, _published, extension_inputs, publish_node_authority,
                             renew_node_authority, unchanged_publication)


def _publication_inputs(company, subjects, inputs_part):
    """Current inputs for this exact build; the audit check reads them again. docs/editions.md: the inputs of the
    inputs of an extension (``inputs_part.inputs``) are among them; the open edition has none."""
    from tenancy.capabilities import for_roles
    from tenancy.models import PolicyProfile
    members = {str(row.pk): row for row in Membership.objects.filter(
        organization=company, pk__in=subjects, status=Membership.Status.ACTIVE,
        user__is_active=True, organization__locked_at__isnull=True
    ).select_related('user', 'organization').prefetch_related('role_assignments')}
    if set(members) != subjects:
        raise ProviderDenied('Current publication members are unavailable.')
    permissions = {subject: for_roles(row.assigned_roles)
                   for subject, row in members.items()}
    profile = PolicyProfile.objects.filter(organization=company).exists()
    sources = inputs_part.inputs(company) if inputs_part is not None else None
    return members, permissions, profile, sources


def _provider_write(operation):
    """Whether ``operation`` has the stored form of a provider write operation of a connector,
    ``connector:<provider>:<operation>``; the open operations of a connector have two parts."""
    return operation.startswith('connector:') and operation.count(':') >= 2


class NodeNetworkPublisher:
    def __init__(self, binding, audit, *, operations=()):
        self.binding, self.audit = binding, audit
        self.compiled = {}
        self.operations = operations
        self.source_bound = None
        self.document = None
        self.source_evidence = None

    def _unchanged_state(self, now):
        evidence = self.source_evidence
        if evidence is None:
            sources, stored, due = unchanged_publication(self.binding, now, stored_document=self.document)
            entry = None
        else:
            from .models import NodeAuthorityPublication
            from .node_authority import _renewal_due
            row = NodeAuthorityPublication.objects.filter(organization_id=self.binding.tenant,
                                                         node=self.binding.node).first()
            entry = evidence.get(self.binding, bytes(row.document), now) if row is not None else None
            sources, stored, due = None, None, False
            if entry is not None:
                sources = entry.sources
                stored = _decode_stored(bytes(row.document), self.binding, self.document)
                if stored.binding != self.binding:
                    stored = None
                else:
                    due = _renewal_due(stored, int(now.timestamp() * 1000))
        # The driver can wake when a source changes with time and no write.
        # Driven work retains the source bounds until observed invalidation.
        self.source_bound = sources.bound if sources is not None else now
        if stored is not None:
            # The full build can have an earlier compiled-policy deadline than
            # the raw source timestamps. Keep it across unchanged renewals.
            expires = evidence.expiry(entry) if evidence is not None else _published[self.binding].expires
            self.source_bound = min(self.source_bound, expires) if self.source_bound is not None else expires
        return sources, stored, due

    def _try_reuse_or_renew(self, now):
        evidence = self.source_evidence
        sources, stored, due = self._unchanged_state(now)
        if stored is not None and not due:
            self.document = stored
            return stored, sources
        if stored is not None:
            entry = evidence.entries[self.binding] if evidence is not None else _published[self.binding]
            expires = evidence.expiry(entry) if evidence is not None else entry.expires
            try:
                renewed = renew_node_authority(self.binding, stored, now=now, sources=sources, sources_since=now,
                                               sources_expire=expires)
            except ProviderDenied:
                renewed = None  # rolled back; the full build below decides
            if renewed is not None:
                self.document = renewed
                if evidence is not None:
                    evidence.renewed(self.binding, renewed.encode())
                return renewed, sources
        return None, sources

    def _refresh_evidence_sources(self, now, sources):
        evidence = self.source_evidence
        if evidence is None:
            return sources, None, None
        evidence.changed(self.binding.tenant)
        token = evidence.version(self.binding.tenant)
        source_at = evidence.monotonic()
        try:
            with transaction.atomic():
                sources = evidence.read(self.binding.tenant, now)
        except Exception:
            sources = None  # no retained evidence; the complete build decides
        self.source_bound = sources.bound if sources is not None else now
        return sources, token, source_at

    @staticmethod
    def _observed_candidate(company, document, now):
        # ADR 0120 observe mode: expire first so an expired candidate stops
        # within one cycle, then read the tenant's observed candidate before
        # assembly so the publisher's lock order (eligibility rows, sessions,
        # tenant authority last) is unchanged. A candidate observed beside an
        # older revision is not published: its delta no longer holds.
        expire_observations(company, now=now)
        observation = current_observation(company, now=now)
        if observation is not None and document is not None and observation.base_revision == document.revision:
            try:
                return candidate_document(company, revision=document.revision + 1, **observation.candidate)
            except ValidationError:
                return None
        return None

    @staticmethod
    def _eligible_subjects(company, now):
        live = list(DesktopEligibility.objects.select_for_update(of=('self',)).select_related(
            'membership__organization', 'user', 'workspace', 'schedule', 'room_turn', 'app_wake').filter(
            membership__organization=company, revoked_at__isnull=True).order_by('session_digest')[:MAX_SESSIONS + 1])
        # Lock the same bounded eligibility set as the candidate before taking
        # any session lock, including rows that have already expired.
        if len(live) > MAX_SESSIONS:
            raise ProviderDenied('Node authority sessions exceed their bound.')
        live = [row for row in live if row.valid_until > now]
        # Only the live eligibilities' publications, as publication/node_authority.py reads them:
        # the whole company history was once 904,369 rows and two thirds of the publisher's CPU.
        published = set(DesktopEligibilityPublication.objects.filter(
            organization=company, audit_acknowledged=True, published=True,
            eligibility_id__in=[row.pk for row in live]).values_list('eligibility_id', 'revision'))
        from .renewals import SourceBatch
        source_batch = SourceBatch([row for row in live if (row.pk, row.revision) in published])
        return {
            str(row.membership_id) for row in live
            if (row.pk, row.revision) in published and source_is_current(row, now, sources=source_batch)
        }

    def _load_build_inputs(self, company, now):
        # docs/editions.md: the inputs of an extension give the connector grants of each member's policy, and
        # the operations that need them. The open edition publishes no connector grant.
        inputs_part = extension_inputs()
        grant_publication = inputs_part.publication(company) if inputs_part is not None else None
        # docs/editions.md: further fields of each member's policy that the inputs of an
        # extension give; the open edition gives none.
        subject_fields = grant_publication.subject_fields() if grant_publication is not None else {}
        # ADR 0157: the company controls that restrict work, read once per publication.
        from tenancy.company_control_guards import restricting
        from tenancy.company_controls import row_controls
        security_controls = row_controls(restricting(company.pk))
        document = current_hostname_policy(company)
        observed = self._observed_candidate(company, document, now)
        subjects = self._eligible_subjects(company, now)
        members, permissions_by_subject, has_profile, grant_inputs = _publication_inputs(company, subjects, inputs_part)
        return {
            'inputs_part': inputs_part,
            'grant_publication': grant_publication,
            'subject_fields': subject_fields,
            'security_controls': security_controls,
            'document': document,
            'observed': observed,
            'subjects': subjects,
            'members': members,
            'permissions_by_subject': permissions_by_subject,
            'has_profile': has_profile,
            'grant_inputs': grant_inputs,
        }

    def _compile_policy(self, key, source_document, member, at, platform_rules, retained, fresh_compilations, bounds):
        platform_denials, mandatory_mediation, platform_address_denials, mandatory_address_mediation = platform_rules
        source = generation_policy_source(
            source_document, member, evaluated_at=at,
            expires_at=MAX_TIMESTAMP, platform_revision=1,
            platform_denials=platform_denials,
            mandatory_mediation=mandatory_mediation,
            platform_address_denials=platform_address_denials,
            mandatory_address_mediation=mandatory_address_mediation)
        semantic = {name: value for name, value in source.items() if name not in ('evaluated_at', 'expires_at')}
        prior = self.compiled.get(key)
        if prior is not None and prior[0] == semantic and at < prior[1]['expires_at']:
            policy = prior[1]
        else:
            source_key = canonical(source)
            if source_key not in fresh_compilations:
                fresh_compilations[source_key] = compile_hostname_policy(source)
            policy = fresh_compilations[source_key]
        retained[key] = (semantic, policy)
        bounds.append(policy['expires_at'])
        return canonical(policy).encode('ascii')

    def _subject_operations(self, member, permissions_by_subject, subject, has_profile, extension, now, bounds):
        # Network-only mode has no broker permissions. Full mode uses its launch ceiling.
        operations = self.operations
        destinations, allowed_grants = (), None
        if not operations:
            return operations, destinations, allowed_grants
        permissions = permissions_by_subject[subject]
        # docs/editions.md: an extension names the ceiling operations that only a capability publishes.
        gated = () if extension is None else extension.CEILING_GATED
        operations = tuple(op for op in operations if op not in {'activity:read', 'activity:stop', *gated})
        # docs/editions.md: an extension adds the operations of its own capabilities.
        if extension is not None:
            operations = tuple(sorted({*operations, *extension.granted(permissions, self.operations)}))
        # ADR 0178: the company activity view, for the Activity viewer role only.
        if C.ACTIVITY in permissions:
            operations = tuple(sorted({*operations, 'activity:read'}))
        # ADR 0195: Stop run from that view, with the management of ordinary members.
        if C.ACTIVITY in permissions and C.PEOPLE in permissions:
            operations = tuple(sorted({*operations, 'activity:stop'}))
        if not has_profile:
            return operations, destinations, allowed_grants
        from tenancy.managed_policy import resolve_subject_policy
        resolved = resolve_subject_policy(member, evaluation_time=now).policy
        # The build below refuses a policy due for reevaluation within 30 s.
        bounds.append(resolved.next_reevaluation_ms / 1000 - 30)
        dimensions = {d.name: d for d in resolved.dimensions}
        # Only implemented dimensions may enter this deployment.
        if ('operations' not in dimensions or set(dimensions) - {'operations', 'destinations', 'connector-grants'}
                or dimensions['operations'].kind != 'allowed-set'
                or resolved.next_reevaluation_ms < int((now.timestamp() + 30) * 1000)):
            raise ProviderDenied('Node world policy dimensions or lifetime unsupported.')
        allowed = set(dimensions['operations'].value)
        # docs/editions.md: an extension adds the operations that a profile saved before its own
        # operations admits.
        if extension is not None:
            allowed = extension.admitted(allowed)
        # ADR 0195, 2026-10-19: a profile saved before activity:stop existed admits
        # it where it admits activity:read; a profile without that view removes it.
        if 'activity:read' in allowed:
            allowed.add('activity:stop')
        operations = tuple(sorted(set(operations) & allowed))
        for name, kind in (('destinations', 'destination-set'), ('connector-grants', 'allowed-set')):
            if name in dimensions and dimensions[name].kind != kind:
                raise ProviderDenied('Node connector policy dimension unavailable.')
        if 'destinations' in dimensions:
            destinations = tuple(sorted(dimensions['destinations'].value))
        if 'connector-grants' in dimensions:
            allowed_grants = set(dimensions['connector-grants'].value)
        return operations, destinations, allowed_grants

    def _compile_subject_authorities(self, inputs, now, at):
        policies, retained, fresh_compilations, bounds = [], {}, {}, []
        try:
            platform_rules = (
                platform_hostname_rules(settings.PLATFORM_DENIALS),
                platform_hostname_rules(settings.MANDATORY_MEDIATION),
                platform_address_rules(platform_ranges(settings.NETWORK_PLATFORM_RANGES)),
                platform_address_rules(settings.MANDATORY_ADDRESS_MEDIATION),
            )
        except HostnamePolicyError as exc:
            raise ProviderDenied('Platform network policy configuration is invalid.') from exc
        # docs/editions.md: the operations of an extension's capabilities (the named part ``node_role_operations``).
        # The launch ceiling never gives them; the open edition has none.
        from workspaces.extensions import provided
        extension = provided('node_role_operations')
        document, observed = inputs['document'], inputs['observed']
        grant_publication, security_controls = inputs['grant_publication'], inputs['security_controls']
        for subject in sorted(inputs['subjects']):
            member = inputs['members'][subject]
            raw = self._compile_policy(
                subject, document, member, at, platform_rules, retained, fresh_compilations, bounds
            ) if document is not None else None
            observed_raw = self._compile_policy(
                (subject, 'observed'), observed, member, at, platform_rules, retained, fresh_compilations, bounds
            ) if document is not None and observed is not None else None
            operations, destinations, allowed_grants = self._subject_operations(
                member, inputs['permissions_by_subject'], subject, inputs['has_profile'], extension, now, bounds)
            grants = ()
            if grant_publication is not None:
                operations, grants = grant_publication.subject(
                    member, operations, destinations, allowed_grants,
                    inputs['grant_inputs'], connector_writes=security_controls['connector_writes'])
            else:
                # Without grant sources no provider write operation of a connector (the stored form
                # connector:<provider>:<operation>) is published: a launch ceiling alone never authorizes one.
                operations = tuple(op for op in operations if not _provider_write(op))
            # ADR 0157 items 3, 4 and 6: a restricting profile turns off remembered
            # approvals, Hermes hub skills, and the durable package install target.
            policies.append(SubjectAuthority(
                subject, operations, destinations, (), (), raw, grants, observed_raw,
                remembered_approvals=(security_controls['remember_approvals'] and security_controls['connector_writes'] == 'allowed'),
                hub_skills=security_controls['skill_hub'],
                package_installs=security_controls['package_installation'],
                # Off by default, and never past an off hub switch.
                hub_skill_install=(security_controls['hub_skill_install'] and security_controls['skill_hub']),
                **inputs['subject_fields']))
        expire = None
        if bounds:
            from datetime import datetime, timezone as datetime_timezone
            expire = datetime.fromtimestamp(min(min(bounds), MAX_TIMESTAMP), datetime_timezone.utc)
        return tuple(policies), retained, expire

    @transaction.atomic
    def publish(self):
        from django.utils import timezone
        now = timezone.now()
        at = int(now.timestamp())
        # ADR 0157 option C: due scheduled restarts and confirmations, once per cycle. The
        # restart tick is not part of the document; it runs even when nothing is built.
        from tenancy.company_control_guards import tick as regulated_tick
        regulated_tick(self.binding.tenant, now=now)
        # ADR 0159: when the company's sources and the stored document stand
        # unchanged, the full build would only renew the stored document, so build nothing.
        reused, sources = self._try_reuse_or_renew(now)
        if reused is not None:
            return reused
        sources, token, source_at = self._refresh_evidence_sources(now, sources)
        company = Organization.objects.get(pk=self.binding.tenant)
        inputs = self._load_build_inputs(company, now)
        policies, retained, expire = self._compile_subject_authorities(inputs, now, at)
        if expire is not None:
            self.source_bound = min(self.source_bound, expire) if self.source_bound is not None else expire

        def checked_audit(candidate):
            event = self.audit(candidate)
            _, current_permissions, current_profile, current_inputs = _publication_inputs(
                company, inputs['subjects'], inputs['inputs_part'])
            if (current_permissions, current_profile, current_inputs) != (
                    inputs['permissions_by_subject'], inputs['has_profile'], inputs['grant_inputs']):
                raise ProviderDenied('Publication inputs changed during audit.')
            return event

        result = publish_node_authority(
            self.binding, policies, checked_audit, now=now,
            sources=sources, sources_since=now, sources_expire=expire,
            stored_document=self.document)
        evidence = self.source_evidence
        if evidence is not None:
            transaction.on_commit(lambda: evidence.remember(
                self.binding, sources, now, result, expire, expected=token, observed_at=source_at))
        self.compiled = retained
        self.document = result
        return result
