#!/usr/bin/env python3
"""stock-quotes-news helper: one shared file of the member's latest stock quotes.

    python3 market.py need NVDA,MSFT [--max-age 60]
    python3 market.py put NVDA --price 182.10 --percent -2.04% --as-of 2026-11-12T16:00:00-05:00 --source https://...
    python3 market.py miss NVDA --source https://...
    python3 market.py show [NVDA,MSFT]

The file is /run/workspace/home/market/quotes.json (MARKET_QUOTES overrides it in tests), so the
apps on the member's computer read the same quotes. A quote is recorded
only as the page showed it: a price, a signed percent change, the time the page gave with its
offset, and the https page it came from. `need` names the tickers whose quote is missing or older
than --max-age minutes, so an agent reads only those pages. The standard library only.
"""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

FILE = Path(os.environ.get('MARKET_QUOTES', '/run/workspace/home/market/quotes.json'))
TICKER = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{0,11}(:[A-Z]{2,10})?$')
PERCENT = re.compile(r'^[+-]\d[\d,]*(\.\d+)?%$')
PRICE = re.compile(r'^\d[\d,]*(\.\d+)?$')
ISO_TIME = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$')
KEEP = 200


def fail(message):
    print(f'Not saved: {message}', file=sys.stderr)
    sys.exit(1)


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def tickers(value):
    found = [part.strip().upper() for part in value.split(',') if part.strip()]
    bad = [ticker for ticker in found if not TICKER.match(ticker)]
    if not found or bad:
        fail('give tickers such as NVDA or BE:NYSE, separated by commas' + (f'; not {", ".join(bad)}' if bad else '') + '.')
    # The symbol is the key, as a settings file names it; the exchange is kept beside it.
    return list(dict.fromkeys(found))


def key(ticker):
    return ticker.split(':')[0]


def read():
    try:
        value = json.loads(FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value.get('quotes', {}) if type(value) is dict and type(value.get('quotes')) is dict else {}


def write(change):
    """Change the file under a lock, so two agents on one computer do not lose each other's quotes."""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(FILE.parent / '.quotes.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        quotes = read()
        change(quotes)
        kept = dict(sorted(quotes.items(), key=lambda pair: pair[1].get('read_at', ''))[-KEEP:])
        with tempfile.NamedTemporaryFile('w', dir=FILE.parent, delete=False, encoding='utf-8') as handle:
            json.dump({'schema': 1, 'quotes': kept}, handle, indent=1)
        os.replace(handle.name, FILE)


def age_minutes(entry):
    try:
        read_at = datetime.datetime.fromisoformat(entry['read_at'])
    except (KeyError, TypeError, ValueError):
        return None
    return (now() - read_at).total_seconds() / 60


def main(argv):
    parser = argparse.ArgumentParser(prog='market.py')
    commands = parser.add_subparsers(dest='command', required=True)
    need = commands.add_parser('need')
    need.add_argument('tickers')
    need.add_argument('--max-age', type=int, default=60)
    put = commands.add_parser('put')
    put.add_argument('ticker')
    for name in ('--price', '--percent', '--as-of', '--source'):
        put.add_argument(name, required=True)
    put.add_argument('--name')
    miss = commands.add_parser('miss')
    miss.add_argument('ticker')
    miss.add_argument('--source', required=True)
    show = commands.add_parser('show')
    show.add_argument('tickers', nargs='?')
    arguments = parser.parse_args(argv)

    if arguments.command == 'need':
        quotes = read()
        wanted = tickers(arguments.tickers)
        stale = [ticker for ticker in wanted if key(ticker) not in quotes
                 or (age_minutes(quotes[key(ticker)]) or 1e9) > arguments.max_age]
        print(json.dumps({'file': str(FILE), 'read': stale, 'fresh': [ticker for ticker in wanted if ticker not in stale],
                          'next': 'Read the Google Finance page of each ticker in "read", one per round, then run put '
                                  'or miss for it.' if stale else 'Every quote is fresh; nothing to read.'}, indent=1))
        return
    if arguments.command == 'show':
        quotes = read()
        wanted = tickers(arguments.tickers) if arguments.tickers else sorted(quotes)
        print(json.dumps({key(ticker): quotes.get(key(ticker)) for ticker in wanted}, ensure_ascii=False, indent=1))
        return
    (ticker,) = tickers(arguments.ticker)
    if not arguments.source.startswith('https://') or len(arguments.source) > 500:
        fail('--source needs the https link of the page that you read.')
    entry = {'source': arguments.source, 'read_at': now().isoformat(timespec='seconds')}
    if ':' in ticker:
        entry['exchange'] = ticker.split(':')[1]
    if arguments.command == 'put':
        price, percent = arguments.price.strip(), arguments.percent.strip()
        if not PRICE.match(price):
            fail(f'--price needs the number that the page shows, such as 182.10; not {json.dumps(price)}.')
        if not PERCENT.match(percent):
            fail(f'--percent needs a signed percent, such as +0.4% or -2.04%; not {json.dumps(percent)}.')
        if not ISO_TIME.match(arguments.as_of):
            fail('--as-of needs the time that the page shows, with its offset, such as 2026-11-12T16:00:00-05:00.')
        entry.update(price=price, percent=percent, asOf=arguments.as_of)
        if arguments.name:
            entry['name'] = arguments.name.strip()[:80]
    else:
        entry['missing'] = 'No quote with a time found'
    write(lambda quotes: quotes.__setitem__(key(ticker), entry))
    print(json.dumps({'saved': key(ticker), **entry}, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main(sys.argv[1:])
