"""Control-plane queries are counted per caller label."""
from types import SimpleNamespace

from django.test import RequestFactory, TestCase

from tenancy.models import Organization
from workspaces.service_rpc import _label_queries

from . import query_volume


class QueryVolumeTests(TestCase):
    def setUp(self):
        query_volume.take()
        self.addCleanup(query_volume.labelled, 'other')

    def test_queries_are_counted_under_the_current_label(self):
        query_volume.labelled('publisher:node-authority')
        list(Organization.objects.all())
        list(Organization.objects.all())
        query_volume.labelled('web:home')
        list(Organization.objects.all())
        counts = query_volume.take()
        self.assertEqual((counts['publisher:node-authority'], counts['web:home']), (2, 1))
        self.assertEqual(query_volume.take(), {})
        report = query_volume.line({'a': 1, 'b': 5})
        self.assertIn('Query volume: 6 in 60 s; b=5, a=1', report)
