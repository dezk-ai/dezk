"""The publisher compiles only exact eligible and verified revisions."""
from tenancy.platform_skills import create_candidate, publish as publish_platform
from tenancy.test_platform_skills import stored_state
from tenancy.tenant_skills import publish as publish_tenant, stage_from_source, verify as verify_tenant
from tenancy.skill_test_fixtures import SkillCatalogFixture, bundle
from tenancy.test_platform_skills import add_evidence as verify_platform, evidence
from tenancy.models import PlatformSkill, User
from workspaces.skill_store import bundle_digest
from workspaces.service_rpc import canonical
from workspaces.skill_catalog_contract import CATALOG_REQUEST_BYTES
from workspaces.firecracker import ProviderDenied
from workspaces.connector_endpoint_registry import ConnectorEndpointRegistry, django_catalog_skill
from workspaces.skill_catalog_publication import LocalSkillCatalogPublication
from unittest import mock
import time

from .skill_catalog import exact_for_subject, selected_publication
from .content_publisher import ContentPublisher


class SelectedPublicationTests(SkillCatalogFixture):
    cutover_admin = True

    def test_ambient_guide_qualification_lifecycle_and_exact_model_do_not_fall_back(self):
        from .skill_catalog import platform_guide
        from tenancy.models import Membership
        operator = User.objects.create_user(username='guide-operator', is_staff=True)
        def candidate(models=()):
            row = create_candidate(operator=operator.username, reason='synthetic guide',
                bundle=bundle('dezk-help-admin'))
            verify_platform(operator=operator.username, reason='synthetic guide', skill_id=row.pk,
                **evidence(model_families=list(models), limitations='Model-independent text; synthetic scenarios only.'))
            return row
        first = candidate()
        self.assertIsNone(platform_guide(self.inside, profile='desktop-v1'))
        publish_platform(operator=operator.username, reason='synthetic guide', skill_id=first.pk)
        offered = selected_publication(self.inside, [], profile='desktop-v1')[1]
        self.assertEqual([(row.name, row.ambient_guide) for row in offered], [('dezk-help-admin', False)])
        same = selected_publication(self.inside, [self.ref('platform', first)], profile='desktop-v1')[1]
        self.assertEqual(len(same), 1)
        self.assertTrue(same[0].catalog_readable)
        self.assertFalse(same[0].ambient_guide)
        self.assertIsNone(platform_guide(self.inside, profile='admin-assistant-v1'))
        second = candidate(['claude-sonnet-5'])
        self.assertEqual(platform_guide(self.inside, profile='desktop-v1').digest, first.digest)
        publish_platform(operator=operator.username, reason='synthetic guide', skill_id=second.pk)
        # Owner decision 2026-10-29: evidence naming a model records the test; the guide serves every model.
        self.assertEqual(platform_guide(self.inside, profile='desktop-v1').revision, second.revision)
        self.inside.status = Membership.Status.SUSPENDED
        self.assertIsNone(platform_guide(self.inside, profile='desktop-v1'))
        self.inside.refresh_from_db()
        stored_state(PlatformSkill.objects.get(pk=second.pk), PlatformSkill.State.RETIRED)
        self.assertIsNone(platform_guide(self.inside, profile='desktop-v1'))
        self.assertEqual(selected_publication(self.inside, [], profile='desktop-v1')[1], ())


    def test_full_selected_publication_omits_distinct_ambient_but_deduplicates_same_revision(self):
        from dataclasses import replace
        from uuid import uuid4
        from workspaces.skill_catalog_contract import PublishedSkillRevision
        from workspaces.skill_store import bundle_digest
        files = {'SKILL.md': 'Product help.'}
        guide = PublishedSkillRevision(scope='platform', catalog_id=str(uuid4()), revision=1,
            name='dezk-help-admin', description='Help.', files=files, digest=bundle_digest(files),
            audience=(), state='published', required_capabilities=(), verified_profiles=('desktop-v1',), ambient_guide=True)
        refs = [{'scope': 'platform', 'catalog_id': str(uuid4()), 'revision': 1, 'digest': guide.digest} for _ in range(256)]
        def exact(member, *, scope, catalog_id, revision, profile):
            return (), replace(guide, catalog_id=catalog_id, ambient_guide=False,
                name='dezk-help-admin' if catalog_id == guide.catalog_id else 'selected-' + catalog_id)
        with mock.patch('publication.skill_catalog.readable_publication', return_value=(guide,)), mock.patch('publication.skill_catalog.exact_for_subject', side_effect=exact):
            rows = selected_publication(self.inside, refs, profile='desktop-v1')[1]
            self.assertEqual([row.catalog_id for row in rows], [ref['catalog_id'] for ref in refs])
            self.assertFalse(any(row.ambient_guide for row in rows))
            refs[-1] = {'scope': 'platform', 'catalog_id': guide.catalog_id, 'revision': 1, 'digest': guide.digest}
            rows = selected_publication(self.inside, refs, profile='desktop-v1')[1]
            self.assertEqual(len(rows), 256)
            self.assertEqual([row.catalog_id for row in rows if row.catalog_readable], [guide.catalog_id])
        # Historical revisions must not consume the budget for distinct names.
        from copy import copy
        from tenancy.models import PlatformSkill, TenantSkillRevision
        from .skill_catalog import readable_publication
        operator = User.objects.create_user(username='history-limit-operator', is_staff=True)
        history = {}
        for name in ('a-history', 'z-manual'):
            source = create_candidate(operator=operator.username, reason='history budget fixture', bundle=bundle(name))
            verify_platform(operator=operator.username, reason='history budget fixture', skill_id=source.pk,
                            **evidence(model_families=[]))
            publish_platform(operator=operator.username, reason='history budget fixture', skill_id=source.pk)
            source.refresh_from_db()
            company = stage_from_source(self.admin, source, audience='everyone', reason='history budget fixture')
            verify_tenant(self.admin, company.pk, reason='history budget fixture', **evidence(model_families=[]))
            publish_tenant(self.admin, company.pk, reason='history budget fixture')
            company.refresh_from_db()
            if name == 'a-history':
                history = {'platform': source, 'company': company}
        for row in history.values():
            revisions = []
            for revision in range(2, 258):
                item = copy(row)
                item.pk, item.revision = uuid4(), revision
                revisions.append(item)
            type(row).objects.bulk_create(revisions)
        for retired in (False, True):
            if retired:
                PlatformSkill.objects.filter(name='a-history', revision=257).update(state='retired')
                TenantSkillRevision.objects.filter(organization=self.company, name='a-history',
                    revision=257).update(state='retired')
            with self.assertNumQueries(2):
                readable = readable_publication(self.inside, teams=())
            for scope in ('platform', 'company'):
                with self.subTest(scope=scope, latest_retired=retired):
                    offered = {row.name: row.revision for row in readable if row.scope == scope}
                    self.assertEqual(offered.get('z-manual'), 1)
                    if retired:
                        self.assertNotIn('a-history', offered)
                    else:
                        self.assertEqual(offered.get('a-history'), 257)


    def ref(self, scope, record):
        return {'scope': scope, 'catalog_id': str(record.pk), 'revision': record.revision,
                'digest': record.digest}

    def test_exact_platform_and_team_revision_withdraw_without_fallback(self):
        operator = User.objects.create_user(username='catalog-publisher-operator', is_staff=True)
        platform = create_candidate(operator=operator.username, reason='synthetic fixture',
                                    bundle={'name': 'platform-plan', 'description': 'Plan.',
                                            'identifier': 'official/platform-plan', 'source': 'official',
                                            'trust_level': 'official', 'scan_verdict': 'safe',
                                            'files': {'SKILL.md': '# Plan'}})
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk,
                        **evidence(model_families=[]))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk)
        company_source = create_candidate(operator=operator.username, reason='synthetic fixture',
                                          bundle=bundle('team-plan'))
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=company_source.pk,
                        **evidence(model_families=[]))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=company_source.pk)
        company_source.refresh_from_db()
        company = stage_from_source(self.admin, company_source,
                                    audience=[str(self.engineering.pk)], reason='synthetic fixture')
        verify_tenant(self.admin, company.pk, reason='synthetic fixture', **evidence(model_families=[]))
        publish_tenant(self.admin, company.pk, reason='synthetic fixture')
        refs = [self.ref('platform', platform), self.ref('company', company)]
        teams, inside = selected_publication(self.inside, refs, profile='desktop-v1')
        self.assertEqual([item.name for item in inside if item.verified_profiles], ['platform-plan', 'team-plan'])
        self.assertEqual(inside[1].audience, (str(self.engineering.pk),))
        self.assertIn(str(self.engineering.pk), teams)
        _, authoring = exact_for_subject(self.inside, scope='company', catalog_id=str(company.pk),
                                         revision=company.revision, profile='desktop-v1')
        self.assertEqual(authoring.digest, company.digest)
        with self.assertRaises(ProviderDenied):
            exact_for_subject(self.outside, scope='company', catalog_id=str(company.pk),
                              revision=company.revision, profile='desktop-v1')
        registry = ConnectorEndpointRegistry(lambda *_: None, allowed_uids={12345},
                                             catalog_skill=django_catalog_skill())
        request = {'action': 'catalog_skill', 'tenant': str(self.company.pk),
                   'subject': str(self.inside.pk), 'scope': 'company',
                   'catalog_id': str(company.pk), 'revision': company.revision,
                   'profile': 'desktop-v1'}
        self.assertEqual(registry.handle(request, 12345)['revision']['digest'], company.digest)
        with self.assertRaises(ProviderDenied):
            registry.handle(request, 12346)
        with self.assertRaises(ProviderDenied):
            registry.handle({**request, 'subject': str(self.outside.pk)}, 12345)
        self.assertEqual([item.name for item in selected_publication(
            self.outside, refs, profile='desktop-v1')[1] if item.verified_profiles], ['platform-plan'])
        self.assertFalse(any(item.verified_profiles for item in selected_publication(self.inside, refs, profile='other-profile')[1]))
        # Owner, 2026-11-14: a selected platform skill also gets its newest published revision,
        # checked as a selection is; the newer company revision is not sent.
        newer = create_candidate(operator=operator.username, reason='synthetic fixture',
                                 bundle={'name': 'platform-plan', 'description': 'Plan.',
                                         'identifier': 'official/platform-plan', 'source': 'official',
                                         'trust_level': 'official', 'scan_verdict': 'safe',
                                         'files': {'SKILL.md': '# Plan, second revision'}})
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=newer.pk,
                        **evidence(model_families=[]))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=newer.pk)
        newer.refresh_from_db()
        self.assertGreater(newer.revision, platform.revision)
        self.assertEqual([(item.name, item.revision) for item in selected_publication(
            self.inside, refs, profile='desktop-v1')[1] if item.verified_profiles],
            [('platform-plan', platform.revision), ('team-plan', company.revision), ('platform-plan', newer.revision)])
        self.assertFalse(any(item.verified_profiles for item in selected_publication(self.inside, refs, profile='other-profile')[1]))
        stored_state(PlatformSkill.objects.get(pk=newer.pk), PlatformSkill.State.RETIRED)
        stored_state(PlatformSkill.objects.get(pk=platform.pk), PlatformSkill.State.RETIRED)
        self.assertEqual([item.name for item in selected_publication(
            self.inside, refs, profile='desktop-v1')[1] if item.verified_profiles], ['team-plan'])

    def test_model_specific_evidence_does_not_restrict_the_model(self):
        """Owner decision 2026-10-29: a skill works on every model; named models record the test."""
        operator = User.objects.create_user(username='model-specific-operator', is_staff=True)
        platform = create_candidate(operator=operator.username, reason='synthetic fixture',
                                    bundle={'name': 'model-plan', 'description': 'Plan.',
                                            'identifier': 'official/model-plan', 'source': 'official',
                                            'trust_level': 'official', 'scan_verdict': 'safe',
                                            'files': {'SKILL.md': '# Plan'}})
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk,
                        **evidence(model_families=['claude-sonnet-5']))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk)
        refs = [self.ref('platform', platform)]
        for model in ('claude-sonnet-5', 'claude-haiku-4-5-20251001', 'gpt-6-luna', None):
            with self.subTest(model=model), mock.patch(
                    'tenancy.group_model_policy.effective_group_model',
                    return_value={'available': model is not None, 'selection': model and {
                        'transport': 'endpoint', 'local_model': None, 'endpoint': {'model': model}}}):
                self.assertEqual([item.name for item in selected_publication(
                    self.inside, refs, profile='desktop-v1')[1] if item.verified_profiles], ['model-plan'])
                self.assertEqual(exact_for_subject(self.inside, scope='platform', catalog_id=str(platform.pk),
                                                   revision=platform.revision, profile='desktop-v1')[1].name,
                                 'model-plan')
        # The recorded profile still restricts.
        with self.assertRaises(ProviderDenied):
            exact_for_subject(self.inside, scope='platform', catalog_id=str(platform.pk),
                              revision=platform.revision, profile='admin-assistant-v1')
        # Owner, 2026-11-12: a platform help guide with evidence for the Admin assistant only is
        # still selectable on a member agent's profile; it grants no capability.
        guide = create_candidate(operator=operator.username, reason='synthetic guide',
                                 bundle={'name': 'dezk-help-skills', 'description': 'Skills help.',
                                         'identifier': 'official/dezk-help-skills', 'source': 'official',
                                         'trust_level': 'official', 'scan_verdict': 'safe',
                                         'files': {'SKILL.md': '# Skills help'}})
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=guide.pk,
                        **evidence(profile='admin-assistant-v1'))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=guide.pk)
        admitted = exact_for_subject(self.inside, scope='platform', catalog_id=str(guide.pk),
                                     revision=guide.revision, profile='desktop-v1')[1]
        self.assertEqual((admitted.name, admitted.required_capabilities), ('dezk-help-skills', ()))

    def test_publisher_refreshes_exact_selected_revision_and_withdraws_it(self):
        operator = User.objects.create_user(username='publication-cycle-operator', is_staff=True)
        platform = create_candidate(operator=operator.username, reason='synthetic fixture',
                                    bundle={'name': 'cycle-plan', 'description': 'Plan.',
                                            'identifier': 'official/cycle-plan', 'source': 'official',
                                            'trust_level': 'official', 'scan_verdict': 'safe',
                                            'files': {'SKILL.md': '# Plan'}})
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk,
                        **evidence(model_families=[]))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=platform.pk)
        # A revision past one request line stays out; the others still publish.
        large = create_candidate(operator=operator.username, reason='synthetic fixture',
                                 bundle={'name': 'large-plan', 'description': 'Plan.',
                                         'identifier': 'official/large-plan', 'source': 'official',
                                         'trust_level': 'official', 'scan_verdict': 'safe',
                                         'files': {'SKILL.md': '# Plan'}})
        # A stored revision from before an internal issue, which creation now refuses.
        files = {'SKILL.md': '# Plan', **{name: 'é' * 30_000 for name in ('a.md', 'b.md', 'c.md')}}
        PlatformSkill.objects.filter(pk=large.pk).update(files=files, digest=bundle_digest(files))
        large.refresh_from_db()
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=large.pk,
                        **evidence(model_families=[]))
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=large.pk)
        local = LocalSkillCatalogPublication()
        publisher = object.__new__(ContentPublisher)
        publisher.config = {'skill_catalog_profile': 'desktop-v1', 'audit_socket': '/audit'}
        publisher._skill_catalog_previous = {}
        publisher.timings, publisher._stage, publisher._entered = {}, 'startup', time.monotonic()
        calls = []

        def call(target, request):
            calls.append(request['action'])
            action = request['action']
            if len(canonical(request)) + 1 > CATALOG_REQUEST_BYTES:
                raise ProviderDenied('Skill catalog publication unavailable.')
            if action == 'skill_catalog.subject_refs':
                return ([self.ref('platform', platform), self.ref('platform', large)]
                        if request['subject'] == str(self.inside.pk) else [])
            if action == 'skill_catalog.begin':
                return local.begin(**{key: value for key, value in request.items() if key != 'action'})
            if action == 'skill_catalog.add':
                local.add(request['token'], request['revision'])
                return True
            if action == 'skill_catalog.commit':
                return local.commit(request['token'])
            if action == 'skill_catalog.confirm':
                return local.confirm(request['token'])
            raise AssertionError(action)

        publisher.call = call
        with mock.patch('publication.content_publisher.rpc', side_effect=lambda path, request: (
                str(platform.pk) if request['action'] == 'reserve' else True)):
            publisher.publish_skill_catalog({'id': 'content'}, str(self.company.pk))
            self.assertIn('skill_catalog.add', calls)
            self.assertEqual(len(local.current({'tenant': str(self.company.pk),
                                                'subject': str(self.inside.pk)}).revisions), 1)
            added = calls.count('skill_catalog.add')
            publisher.publish_skill_catalog({'id': 'content'}, str(self.company.pk))
            self.assertEqual(calls.count('skill_catalog.add'), added)
            stored_state(PlatformSkill.objects.get(pk=platform.pk), PlatformSkill.State.RETIRED)
            publisher.publish_skill_catalog({'id': 'content'}, str(self.company.pk))
        self.assertEqual(local.current({'tenant': str(self.company.pk),
                                        'subject': str(self.inside.pk)}).revisions, {})
        # With node authority the catalog worker sends the catalog, so a slow content service
        # cannot hold the publisher's node renewal; it sends it with the flags of the request.
        import threading
        from .content_publisher import CatalogWorker
        release, sent = threading.Event(), []
        def slow(content, tenant, *, unchanged, metadata_before):
            release.wait(5)
            sent.append((tenant, unchanged, metadata_before))
        publisher.catalog_worker = CatalogWorker(slow)
        self.addCleanup(publisher.catalog_worker.stop)
        publisher._unchanged_metadata, publisher._metadata_before = True, 12.5
        started = time.monotonic()
        publisher.publish_skill_catalog({'id': 'content'}, str(self.company.pk))
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(sent, [])
        release.set()
        for _ in range(200):
            if sent:
                break
            time.sleep(.01)
        self.assertEqual(sent, [(str(self.company.pk), True, 12.5)])
