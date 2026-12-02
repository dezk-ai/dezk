"""Synthetic application-guard checks for an internal issue; no provider access."""
from copy import deepcopy
import json
import unittest

from .citation_evidence import citation_details, details_checked, has_unread_citations
from .firecracker import ProviderDenied

# docs/editions.md: the connector citation forms are an extension's; these checks use recorded web
# sources, and the suite of the extension checks its forms.
NOTES = 'https://example.org/notes'


class CitationEvidenceTests(unittest.TestCase):


    def test_long_identifiers_cannot_exceed_the_history_detail_byte_budget(self):
        from .citation_evidence import DETAIL_BYTE_LIMIT
        from .conversation_service import bounded_history_page
        source = 'https://example.org/' + 'x' * 400
        text = (source + '.\n') * 100
        details = citation_details(text, [source])
        self.assertLessEqual(len(json.dumps(details, separators=(',', ':')).encode()), DETAIL_BYTE_LIMIT)
        self.assertGreater(details['omitted'], 0)
        self.assertFalse(has_unread_citations(text, [source]))
        result = bounded_history_page({'turns': [{'cursor': 1, 'text': 'Question', 'chunks': [text],
            'outcome': 'completed', 'sources': [source], 'citation_details': details}], 'next_before': None},
            response_limit=2000)['turns'][0]
        self.assertTrue(result['display_cut'])
        self.assertNotIn('citation_details', result)
        self.assertLessEqual(len(json.dumps(result).encode()), 2000)


    def test_malformed_details_and_foreign_source_bindings_fail_closed(self):
        text = '😀 ' + NOTES
        good = citation_details(text, [NOTES])
        changes = ({'extra': True}, {'omitted': True}, {'omitted': -1}, {'references': 'wrong'})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                details_checked({**good, **change}, text, [NOTES])
        for change in ({'source': 'https://example.org/foreign'}, {'reason': 'guessed'},
                       {'start': 1}, {'end': 9000}, {'reason': 'unread'}, {'citation': '<script>'}):
            bad = deepcopy(good)
            bad['references'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                details_checked(bad, text, [NOTES])
        # docs/editions.md: the connector citation forms, the Graph routes and the cards come from an extension. The open
        # edition knows no connector reference, so a stored one does not pass the check.
        from testing.edition_test_support import as_open_edition
        read = 'microsoft:%2Fv1.0%2Fme%2Fmessages%2Fmessage-1'
        with as_open_edition():
            answer = 'Source: ' + read + '.'
            self.assertEqual(citation_details(answer, [read]), {'references': [], 'omitted': 0})
            self.assertFalse(has_unread_citations('Source: microsoft:/v1.0/me/messages/message-2.', [read]))
            stored = {'references': [{'start': 8, 'end': 8 + len(read), 'citation': read, 'source': read,
                                      'reason': None}], 'omitted': 0}
            with self.assertRaises(ProviderDenied):
                details_checked(stored, answer, [read])
        # Text that leaves the chat names each reference by its service; the references and their
        # service names come from an extension, so the open edition keeps the text.
        from .connector_route_sources import readable_citations
        text = f'Source: {read} (work); microsoft:/v1.0/me/messages/message-1.'
        with as_open_edition():
            self.assertEqual(readable_citations(text), text)


class WebCitationTests(unittest.TestCase):
    def test_a_returned_url_is_a_source_and_another_url_is_no_reference(self):
        sources = ['https://example.org/notes']
        answer = ('Version 9 shipped (https://example.org/notes). See also https://other.example/x and '
                  '[notes](https://example.org/notes).')
        details = citation_details(answer, sources)
        self.assertEqual([(item['citation'], item['source']) for item in details['references']],
                         [('https://example.org/notes', 'https://example.org/notes'),
                          ('https://example.org/notes', 'https://example.org/notes')])
        self.assertFalse(has_unread_citations(answer, sources))
        encoded = answer.encode('utf-16-le')
        for item in details['references']:
            self.assertEqual(encoded[item['start'] * 2:item['end'] * 2].decode('utf-16-le'), item['citation'])
        # Without the search result, the URL is no source and no unread claim.
        self.assertEqual(citation_details('See https://example.org/notes.', [])['references'], [])

    def test_details_round_trip_through_the_checker(self):
        sources = ['https://example.org/notes']
        answer = '😀 Read https://example.org/notes.'
        details = citation_details(answer, sources)
        self.assertEqual(details_checked(details, answer, sources), details)
