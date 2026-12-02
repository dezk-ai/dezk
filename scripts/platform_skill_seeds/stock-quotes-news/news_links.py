#!/usr/bin/env python3
"""Read a public issuer index and print bounded, same-host article anchors.

This guest helper does not verify articles or grant network access.
It sends no cookies, authentication headers, or downloaded code to a runtime.
"""
import argparse
from html.parser import HTMLParser
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_BYTES = 1024 * 1024
MAX_LINKS = 12


def index_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port not in (None, 443)):
        raise ValueError('Use an HTTPS index without credentials or a custom port.')
    return parsed


class SameHostRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        if index_url(url).hostname != index_url(request.full_url).hostname:
            raise ValueError('The index redirected to another hostname.')
        return super().redirect_request(request, response, code, message, headers, url)


class ArticleLinks(HTMLParser):
    def __init__(self, base, prefix, query):
        super().__init__(convert_charrefs=True)
        self.base, self.host = base, index_url(base).hostname
        self.prefix, self.query = prefix, query.casefold()
        self.href, self.label, self.links, self.seen = None, [], [], set()

    def handle_starttag(self, tag, attributes):
        if tag == 'a':
            values = dict(attributes)
            self.href = values.get('href')
            self.label = [values.get('aria-label', '')]

    def handle_data(self, text):
        if self.href is not None and sum(map(len, self.label)) < 1024:
            self.label.append(text[:1024])

    def handle_endtag(self, tag):
        if tag != 'a' or self.href is None:
            return
        title = ' '.join(' '.join(self.label).split())[:240]
        try:
            candidate = urlsplit(urljoin(self.base, self.href))
            valid = (index_url(candidate.geturl()).hostname == self.host
                     and candidate.path.startswith(self.prefix)
                     and candidate.path.rstrip('/') != self.prefix.rstrip('/')
                     and not any(part in candidate.path for part in ('/tag/', '/category/', '/page/', '/feed/'))
                     and len(candidate.geturl()) <= 1024
                     and bool(title) and (not self.query or self.query in title.casefold()))
            url = urlunsplit(candidate._replace(fragment=''))
            if valid and url not in self.seen and len(self.links) < MAX_LINKS:
                self.seen.add(url)
                self.links.append({'title': title, 'url': url})
        except ValueError:
            pass
        self.href, self.label = None, []


def extract_links(html, base, prefix='/blog/', query=''):
    if len(html.encode('utf-8')) > MAX_BYTES:
        raise ValueError('Index exceeds the size limit.')
    parser = ArticleLinks(base, prefix, query)
    parser.feed(html)
    return parser.links


def main():
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument('index')
    arguments.add_argument('--query', default='')
    arguments.add_argument('--path-prefix', default='/blog/')
    options = arguments.parse_args()
    try:
        index_url(options.index)
        if (not options.path_prefix.startswith('/') or len(options.path_prefix) > 128
                or len(options.query) > 240):
            raise ValueError('Invalid link filter.')
        request = Request(options.index, headers={'User-Agent': 'Dezk-SkillLinkCheck/1.0'})
        with build_opener(SameHostRedirects()).open(request, timeout=15) as response:
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('Index exceeds the size limit.')
            final = response.geturl()
            links = extract_links(raw.decode('utf-8', errors='replace'), final,
                                  options.path_prefix, options.query)
        print(json.dumps({'index': final, 'links': links}, separators=(',', ':')))
        return 0
    except (ValueError, HTTPError, URLError, OSError) as error:
        print(json.dumps({'links': [], 'error': type(error).__name__}, separators=(',', ':')))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
