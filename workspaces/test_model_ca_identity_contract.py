"""Closed CA identity fake; no native or TLS enforcement claim."""
from unittest import TestCase

from .firecracker import ProviderDenied


class PublicCAProbeFake:
    def __init__(self, *, readable_group=None, public=False):
        self.readable_group = readable_group
        self.public = public
        self.events = []

    def deliver(self, *, expected_uid, expected_gid=None, supplementary_groups=()):
        valid = lambda value: type(value) is int and 0 < value < 2**32 - 1
        if (not valid(expected_uid) or type(supplementary_groups) is not tuple
                or any(not valid(group) for group in supplementary_groups)
                or expected_gid is None and supplementary_groups
                or expected_gid is not None and not valid(expected_gid)):
            raise ProviderDenied('Malformed trusted identity.')
        gid = expected_uid if expected_gid is None else expected_gid
        identity = (expected_uid, gid, supplementary_groups)
        self.events += [('profile-open',), ('public-probe', identity)]
        if not self.public and self.readable_group not in (gid, *supplementary_groups):
            raise ProviderDenied('CA unavailable under the admitted identity.')
        self.events.append(('deliver',))
        return identity


class ModelCAIdentityContractTests(TestCase):


    def test_malformed_or_partial_identity_refuses_before_profile_and_child(self):
        for changes in ({'expected_uid': None}, {'expected_uid': True}, {'expected_gid': 0},
                        {'expected_gid': True}, {'supplementary_groups': (202,)},
                        {'expected_gid': 202, 'supplementary_groups': [303]},
                        {'expected_gid': 202, 'supplementary_groups': (False,)}):
            fake = PublicCAProbeFake(public=True)
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                fake.deliver(**({'expected_uid': 101} | changes))
            self.assertEqual(fake.events, [])

    def test_repeated_root_calls_use_the_same_frozen_identity(self):
        fake = PublicCAProbeFake(readable_group=303)
        identity = {'expected_uid': 101, 'expected_gid': 202, 'supplementary_groups': (303,)}
        for _ in range(3):
            fake.deliver(**identity)
        self.assertEqual([event[1] for event in fake.events if event[0] == 'public-probe'],
                         [(101, 202, (303,))] * 3)
