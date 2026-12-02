"""Behavior checks for the guest skill's observed-anchor extractor."""
import importlib.util
from pathlib import Path
import unittest
from urllib.request import Request

SOURCE = Path(__file__).resolve().parents[1] / 'scripts/platform_skill_seeds/stock-quotes-news/news_links.py'
spec = importlib.util.spec_from_file_location('stock_skill_news_links', SOURCE)
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


class StockArticleLinkTests(unittest.TestCase):
    def test_observed_href_wins_over_headline_slug(self):
        html = ('<a href="/blog/telecom-operators-open-models/">'
                '<h2>Why Telecom Operators Are Building Their AI Strategy on Open Models</h2></a>'
                '<a href="https://foreign.test/blog/telecom/">Telecom</a>'
                '<a href="/blog/category/telecom/">Telecom</a>'
                '<a href="/blog/telecom-operators-open-models/#share">Telecom duplicate</a>')
        result = links.extract_links(html, 'https://blogs.nvidia.com/', query='telecom')
        self.assertEqual(result, [{'title': 'Why Telecom Operators Are Building Their AI Strategy on Open Models',
                                  'url': 'https://blogs.nvidia.com/blog/telecom-operators-open-models/'}])

    def test_credentials_long_urls_and_large_index_are_refused(self):
        with self.assertRaises(ValueError):
            links.index_url('https://@issuer.test/')
        self.assertEqual(links.extract_links('<a href="https://u:p@issuer.test/blog/article">Article</a>',
                                            'https://issuer.test/'), [])
        html = '<a href="/blog/' + 'x' * 1100 + '">Article</a>'
        self.assertEqual(links.extract_links(html, 'https://issuer.test/'), [])
        with self.assertRaises(ValueError):
            links.extract_links('x' * (links.MAX_BYTES + 1), 'https://issuer.test/')
        # market.py keeps the shared quotes file; it refuses a number the page did not show in full, keys a
        # quote by its symbol, and `need` names only the tickers to read again.
        import json, os, subprocess, sys, tempfile
        market = SOURCE.with_name('market.py')
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, 'MARKET_QUOTES': f'{home}/quotes.json'}
            run = lambda *args: subprocess.run([sys.executable, '-I', str(market), *args], capture_output=True, text=True, env=env)
            page = 'https://www.google.com/finance/quote/NVDA:NASDAQ'
            for refused in (('--percent', '2.04%'), ('--as-of', '2026-11-12 16:00'), ('--source', 'http://x.test')):
                values = {'--price': '182.10', '--percent': '-2.04%', '--as-of': '2026-11-12T16:00:00-05:00', '--source': page,
                          refused[0]: refused[1]}
                with self.subTest(refused=refused):
                    self.assertEqual(run('put', 'NVDA:NASDAQ', *[item for pair in values.items() for item in pair]).returncode, 1)
            self.assertEqual(run('put', 'NVDA:NASDAQ', '--price', '182.10', '--percent', '-2.04%',
                                 '--as-of', '2026-11-12T16:00:00-05:00', '--source', page).returncode, 0)
            run('miss', 'BE', '--source', 'https://www.google.com/finance/quote/BE:NYSE')
            self.assertEqual(json.loads(run('need', 'NVDA,BE:NYSE,AAPL').stdout)['read'], ['AAPL'])
            shown = json.loads(run('show', 'NVDA').stdout)['NVDA']
            self.assertEqual((shown['price'], shown['exchange']), ('182.10', 'NASDAQ'))

    def test_result_count_is_bounded_and_redirect_cannot_change_host(self):
        html = ''.join(f'<a href="/blog/article-{i}">Article {i}</a>' for i in range(40))
        self.assertEqual(len(links.extract_links(html, 'https://issuer.test/')), links.MAX_LINKS)
        with self.assertRaises(ValueError):
            links.SameHostRedirects().redirect_request(Request('https://issuer.test/'), None, 302,
                                                       'Found', {}, 'https://foreign.test/')
