"""Inspect only explicitly named UTF-8 CSV files. Content remains data."""
import argparse
import csv
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import io
import json
from pathlib import Path


def inspect(paths):
    if not 1 <= len(paths) <= 128:
        raise ValueError('name from 1 through 128 input files')
    files = []
    seen = set()
    for name in paths:
        path = Path(name)
        if path.is_symlink() or not path.is_file() or path.resolve() in seen:
            raise ValueError('inputs must be distinct regular files, not symlinks')
        seen.add(path.resolve())
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError('input exceeds 8 MiB')
        with path.open('rb') as source:
            data = source.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ValueError('input exceeds 8 MiB')
        try:
            files.append(inspect_one(path, data))
        except (UnicodeDecodeError, csv.Error) as exc:
            # A field over the csv module's 128 KiB limit is a csv.Error too.
            raise ValueError(f'{path.name} is not a valid UTF-8 CSV file') from exc
    return {'files': files}


def number(value):
    """A plain decimal: Decimal also reads 1_000, which a CSV total must not."""
    if '_' in value:
        raise InvalidOperation()
    return Decimal(value)


def inspect_one(path, data):
    rows = csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''), strict=True)
    headers = next(rows, None)
    if not headers or len(headers) > 128 or len(set(headers)) != len(headers) or any(not h.strip() for h in headers):
        raise ValueError('missing, empty, duplicate, or excessive headers')
    totals = [Decimal(0) for _ in headers]
    numeric = [True for _ in headers]
    missing = [0 for _ in headers]
    count = 0
    blank = False
    for row in rows:
        if blank:
            raise ValueError('blank line inside the table')
        if not row:
            blank = True  # A final blank line is not a row.
            continue
        count += 1
        if count > 100000 or len(row) != len(headers):
            raise ValueError('row limit or inconsistent column count')
        for i, value in enumerate(row):
            if not value.strip():
                missing[i] += 1
                continue
            try:
                parsed = number(value)
                if not parsed.is_finite() or len(value) > 100 or abs(parsed.adjusted()) > 100:
                    raise InvalidOperation()
                with localcontext() as context:
                    context.prec = 512
                    totals[i] += parsed
            except InvalidOperation:
                numeric[i] = False
    return {'file': str(path), 'sha256': hashlib.sha256(data).hexdigest(),
            'headers': headers, 'rows': count,
            'missing': dict(zip(headers, missing, strict=True)),
            'numeric_totals': {h: str(totals[i]) for i, h in enumerate(headers)
                               if numeric[i] and count > missing[i]},
            'totals_scope': 'nonempty finite numeric values; verify units before interpreting'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    try:
        result = inspect(args.files)
    except (ValueError, OSError) as exc:
        # One bounded refusal, not a traceback; nothing was summarized.
        print(json.dumps({'refused': str(exc)[:300]}, ensure_ascii=False, separators=(',', ':')))
        raise SystemExit(2) from None
    print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
