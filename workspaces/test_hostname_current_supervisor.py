"""Selected supervisor ordering/readers with application-test principals.

The private-owner checks use doubles here. Native cases prove actual UID,
profile and process-lease admission; this module makes no OS qualification.
"""
from unittest import TestCase,skipUnless
from unittest.mock import patch

from .firecracker import ProviderDenied
from .hostname_egress_runtime import HostnameEgressSupervisor,component_receipt
from testing.hostname_postgresql_test_support import HostnameParentFixture, POSTGRES


class Adapter:
    def __init__(self,events,prefix):self.events,self.prefix=events,prefix;self.fail_ready=False
    def _call(self,context,method,state):
        self.events.append(self.prefix+'.'+method)
        if method=='ready' and self.fail_ready:raise ProviderDenied('Fixture readiness lost')
        return component_receipt(context,state)
    def deny(self,c):return self._call(c,'deny','packets-denied')
    def withdraw(self,c):return self._call(c,'withdraw','packets-withdrawn')
    def absent(self,c):return self._call(c,'absent','packets-absent' if self.prefix=='packets' else 'services-absent')
    def start(self,c):return self._call(c,'start','services-started')
    def ready(self,c):return self._call(c,'ready','services-ready')
    def stop(self,c):return self._call(c,'stop','services-stopped')


@skipUnless(POSTGRES,'Requires private verified-TLS PostgreSQL.')
class CurrentHostnameSupervisorTests(HostnameParentFixture,TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('workspaces.hostname_egress_runtime._private_root'))
        self.enterContext(patch('workspaces.hostname_egress_runtime._private_file'))
        self.events=[]
        root=self.root/'supervisor';root.mkdir(mode=0o700)
        self.packets,self.services=Adapter(self.events,'packets'),Adapter(self.events,'services')
        self.supervisor=HostnameEgressSupervisor(root,packets=self.packets,services=self.services,records_parent=self.parent)
        self.state=dict(owner=self.context['owner'],generation=self.context['generation'])

    def recorded(self):
        """The supervisor rows of the generation: (state, context). Note: the read-only retirement observation
        of these rows is not in this tree."""
        import json
        rows=self.groups['state'].operator.execute('SELECT state,context FROM hostname_state.supervisor WHERE workspace=%s AND generation=%s',
                                                   (self.state['owner']['workspace'],self.state['generation'])).fetchall()
        return [(state,json.loads(context)) for state,context in rows]

    def preparer(self):
        def directory(path):
            path.mkdir(mode=0o700,exist_ok=True)
            return path
        self.enterContext(patch('workspaces.hostname_egress_world._directory',side_effect=directory))
        self.supervisor._prepare_generation=lambda context:self.parent.prepare_generation(
            context,capacity=8)

    def test_enrollment_is_new_and_never_absence_or_service_permission(self):
        self.preparer()
        self.parent.prepare_generation(self.context,capacity=8)
        self.assertNotIn('absent',[state for state,_ in self.recorded()])
        self.assertEqual(self.events,[])
        self.supervisor.start(self.context)
        self.assertEqual(self.events,['packets.deny','services.start','services.ready','packets.deny'])
        self.assertEqual(self.audit.records,[])  # ADR 0228 rule 7: enrollment is bookkeeping
        self.assertEqual(self.parent.current_enrollment(self.context)['state'],'complete')
        self.supervisor.start(self.context)
        self.assertEqual(self.audit.records,[])
        self.assertNotIn('absent',[state for state,_ in self.recorded()])

    def test_selected_mode_and_confirmed_absence_reject_foreign_owner(self):
        from uuid import uuid4
        from .hostname_egress_runtime import generation_context
        from .hostname_policy_binding import HostnamePolicyBindingStore
        missing=generation_context(dict(self.state,owner=dict(self.state['owner'],workspace=str(uuid4()))),'none')
        with self.subTest(enrollment='missing'):
            with self.assertRaises(ProviderDenied):self.supervisor.fence(missing)
            self.assertEqual(self.events,[])
            bindings=HostnamePolicyBindingStore(self.root/'bindings.sqlite3',records=self.parent.world_records('bindings'))
            try:bindings.fence(owner=missing['owner'],generation=missing['generation'])
            finally:bindings.close()
            self.assertEqual(self.supervisor.fence(missing)['state'],'fenced')
            self.assertEqual(self.events,['packets.withdraw','packets.absent','services.stop','services.absent'])
            self.assertEqual(self.supervisor.absent(missing)['state'],'absent')
            self.assertIsNone(self.supervisor.recorded_mode(missing['owner']['workspace'],missing['generation']))
            with patch.object(self.services,'absent',side_effect=ProviderDenied('Fixture service is still live')):
                with self.assertRaises(ProviderDenied):self.supervisor.fence(missing)
        self.parent.enroll_generation(self.value)
        self.assertEqual(self.supervisor.recorded_mode(self.context['owner']['workspace'],self.context['generation']),'allow-all')
        before=list(self.events)
        with self.subTest(enrollment='conflicting-mode'):
            with self.assertRaises(ProviderDenied):self.supervisor.fence(generation_context(self.state,'none'))
            self.assertEqual(self.events,before)
        self.supervisor.start(self.context)
        self.supervisor.fence(self.context)
        self.assertEqual(self.events[-4:],['packets.withdraw','packets.absent','services.stop','services.absent'])
        self.assertEqual(self.recorded(),[('absent',self.context)])
        # ADR 0229: the next ready generation removes the absent one's egress
        # detail, and keeps its supervisor, store configuration and floor reads.
        namespace=self.context['context_digest'];db=self.groups['state'].operator
        db.execute("INSERT INTO hostname_state.connections(kind,connection_id,workspace,generation,body,state,configuration) VALUES('connections',%s,%s,1,'{}','terminal',%s)",
                   (str(uuid4()),self.context['owner']['workspace'],namespace+':connections'))
        self.preparer()
        following=generation_context(dict(self.state,generation=2),'allow-all')
        self.assertEqual(self.parent.retired_generations(following),[self.context])
        self.supervisor.start(following)
        # A purged generation keeps its supervisor row, and no later boot purges it again.
        self.assertEqual(self.parent.retired_generations(following),[])
        self.assertEqual(db.execute('SELECT count(*) FROM hostname_state.connections WHERE configuration=%s',(namespace+':connections',)).fetchone(),(0,))
        self.assertEqual(db.execute('SELECT count(*) FROM hostname_state.store_configuration WHERE namespace=%s',(namespace,)).fetchone(),(7,))
        self.assertEqual(self.recorded(),[('absent',self.context)])

    def test_lost_state_commit_acknowledgement_retries_to_the_same_complete_enrollment(self):
        # The completion mark commits with the rows, so a retry finds a complete enrollment or none
        # (moved from the commercial hostname state tests, audit 17 N17-CN-1).
        from .hostname_state import enrollment_receipt as receipt
        self.parent.factories['state'].lose_write=1
        with self.assertRaises(ProviderDenied):self.parent.enroll_generation(self.value)
        self.assertEqual(self.parent.enroll_generation(self.value),receipt(self.value))
        self.assertEqual(self.parent.child_selection(self.context)['enrollment'],receipt(self.value))
        self.assertEqual(self.audit.records,[])

    def test_partial_start_keeps_recovering_until_explicit_fence(self):
        self.preparer()
        self.parent.enroll_generation(self.value)
        self.services.fail_ready=True
        with self.assertRaises(ProviderDenied):self.supervisor.start(self.context)
        self.assertNotIn('absent',[state for state,_ in self.recorded()])
        self.services.fail_ready=False
        self.supervisor.fence(self.context)
        self.assertEqual([state for state,_ in self.recorded()],['absent'])
