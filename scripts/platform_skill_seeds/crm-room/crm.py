#!/usr/bin/env python3
"""crm-room helper (ADR 0292): the only writer of a room's crm- files.

The room computer runs it in a folder that holds the room's crm- files, with no network.
It keeps crm-index.md, one crm-acct-<slug>.md for each account, the contacts list crm-contacts.md,
one append-only crm-log-<yyyy-mm>.md for each month, and the read-only views: the board crm-board.html,
crm-view-due.html, crm-view-accounts.html, crm-view-owners.html and crm-view-contacts.html.
Every command prints one JSON object. Standard library only.
"""
import argparse
import copy
import html
import json
import re
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path

STAGES = ('lead', 'qualified', 'proposal', 'negotiation', 'won', 'lost')
OPEN = STAGES[:4]
FIELDS = ('Owner', 'Stage', 'Value', 'Next step', 'Due', 'Updated')
INDEX = Path('crm-index.md')
HEAD = '# Accounts\n\n| Account | Owner | Stage | Value | Next step | Due | Updated |\n| --- | --- | --- | --- | --- | --- | --- |\n'
SUFFIXES = {'inc', 'ltd', 'llc', 'corp', 'co', 'corporation', 'company', 'limited', 'gmbh', 'plc'}
QUIET_DAYS = 10
# One record for each contact, with lists of emails, phones and social profiles.
CONTACTS = Path('crm-contacts.md')
CONTACT_FIELDS = ('Account', 'Role', 'Emails', 'Phones', 'Social', 'Updated')
LISTS = {'Emails': ('email', 'emails'), 'Phones': ('phone', 'phones'), 'Social': ('social', 'socials')}
# The room stages no file over 256 KB (ADR 0292), so the list stops short of it.
CONTACTS_BYTES = 240_000
EMAIL = re.compile(r'[^@\s;,<>]+@[^@\s;,<>]+\.[a-z]{2,}', re.I)
PHONE = re.compile(r'\+?[0-9(][0-9 ().-]{4,24}(?:\s*(?:x|ext\.?)\s*[0-9]{1,6})?', re.I)
SOCIAL = re.compile(r'(?:[A-Za-z]{1,20}: )?@?[\w.-]+(?:\.[a-z]{2,})?(?:/[^\s;,<>]*)?', re.I)


class Refused(Exception):
    pass


def clean(text):
    return ' '.join(str(text).replace('|', '/').split())


def slug(name):
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:60] or 'account'


def contact_name(raw):
    return clean(raw or '').lstrip('#').strip()


def key(name):
    normalized = unicodedata.normalize('NFKC', str(name)).casefold()
    words, current = [], []
    for ch in normalized:
        if unicodedata.category(ch)[0] in ('L', 'N', 'M'):
            current.append(ch)
        elif current:
            words.append(''.join(current))
            current = []
    if current:
        words.append(''.join(current))
    while len(words) > 1 and words[-1] in SUFFIXES:
        words.pop()
    joined = ''.join(words)
    return joined if any(unicodedata.category(ch)[0] in ('L', 'N') for ch in joined) else ''


def read_accounts():
    accounts = {}
    for path in sorted(Path('.').glob('crm-acct-*.md')):
        text = path.read_text(encoding='utf-8')
        title = re.search(r'^# (.+)$', text, re.M)
        if not title:
            continue
        fields = dict(re.findall(r'^- (Owner|Stage|Value|Next step|Due|Updated): (.*)$', text, re.M))
        section = lambda heading, text=text: [line[2:] for line in re.search(
            rf'^## {heading}\n\n?((?:- .*\n?)*)', text, re.M).group(1).splitlines()] if re.search(
            rf'^## {heading}', text, re.M) else []
        accounts[title.group(1).strip()] = {'name': title.group(1).strip(), 'path': path,
                                            **{field: fields.get(field, '-').strip() or '-' for field in FIELDS},
                                            'contacts': section('Contacts'), 'notes': section('Notes')}
    return accounts


def write_account(account):
    lines = [f"# {account['name']}", ''] + [f'- {field}: {account[field]}' for field in FIELDS]
    lines += ['', '## Contacts', ''] + [f'- {item}' for item in account['contacts']]
    lines += ['', '## Notes', ''] + [f'- {item}' for item in account['notes']]
    account['path'].write_text('\n'.join(lines) + '\n', encoding='utf-8')


def write_index(accounts):
    rows = [f"| {a['name']} | {a['Owner']} | {a['Stage']} | {a['Value']} | {a['Next step']} | {a['Due']} | {a['Updated']} |"
            for a in sorted(accounts.values(), key=lambda item: item['name'].lower())]
    INDEX.write_text(HEAD + '\n'.join(rows) + ('\n' if rows else ''), encoding='utf-8')


def read_contacts():
    contacts, current = [], None
    text = CONTACTS.read_text(encoding='utf-8') if CONTACTS.exists() else ''
    for line in text.splitlines():
        if line.startswith('## '):
            current = {'name': line[3:].strip(), 'Account': '-', 'Role': '-', 'Emails': [], 'Phones': [], 'Social': [],
                       'Updated': '-', 'notes': []}
            contacts.append(current)
            continue
        match = current and re.match(r'^- (Account|Role|Emails|Phones|Social|Updated|Note): (.*)$', line)
        if not match:
            continue
        field, value = match.group(1), match.group(2).strip()
        if field in LISTS:
            current[field] = [item.strip() for item in value.split(';') if item.strip() not in ('', '-')]
        elif field == 'Note':
            current['notes'].append(value)
        else:
            current[field] = value or '-'
    return contacts


def contacts_text(contacts):
    lines = ['# Contacts', '']
    for c in sorted(contacts, key=lambda item: (item['name'].lower(), item['Account'].lower())):
        lines += [f"## {c['name']}"] + [
            f"- {field}: {'; '.join(c[field]) or '-' if field in LISTS else c[field]}" for field in CONTACT_FIELDS]
        lines += [f'- Note: {note}' for note in c['notes']] + ['']
    return '\n'.join(lines)


def checked_items(field, value):
    """Emails, phones or profiles from a string or a list; each one checked."""
    if value is None:
        return []
    items = value if isinstance(value, list) else re.split(r'[;,]', str(value))
    out = []
    for item in (clean(item) for item in items):
        if not item:
            continue
        if field == 'Emails':
            item = item.removeprefix('mailto:')
            if len(item) > 120 or not EMAIL.fullmatch(item):
                raise Refused(f'"{item[:60]}" is not an email address, such as pat@example.com.')
        elif field == 'Phones':
            item = item.removeprefix('tel:')
            if not PHONE.fullmatch(item) or sum(ch.isdigit() for ch in item) < 7:
                raise Refused(f'"{item[:60]}" is not a phone number, such as +1 555 010 0100.')
        else:
            # The views hold no link, so a profile keeps no scheme: linkedin.com/in/pat-kim.
            item = re.sub(r'^(?:https?://)?(?:www\.)?', '', item, flags=re.I).rstrip('/')
            if len(item) > 120 or not SOCIAL.fullmatch(item):
                raise Refused(f'"{item[:60]}" is not a profile, such as linkedin.com/in/pat-kim or X: @patkim.')
        if item.lower() not in (known.lower() for known in out):
            out.append(item)
    return out


def contact_from_text(text):
    """The older "Name, role, email" text of an account change, as the fields of a contact change."""
    parts = [clean(part) for part in str(text).split(',') if clean(part)]
    found = {'emails': [part for part in parts if '@' in part and ' ' not in part],
             'phones': [part for part in parts if '@' not in part and PHONE.fullmatch(part.removeprefix('tel:'))
                        and sum(ch.isdigit() for ch in part) >= 7]}
    rest = [part for part in parts if part not in found['emails'] + found['phones']]
    if not rest:
        return None
    return {'name': rest[0], **({'role': ', '.join(rest[1:])} if rest[1:] else {}), **found}


def contact_change(contacts, accounts, op, today):
    name, by = contact_name(op.get('name') or op.get('contact')), clean(op.get('by', ''))
    if not name or not by:
        raise Refused('Each contact change names name and by (the member who posted it).')
    wanted = key(name)
    if not wanted:
        raise Refused('Contact name needs at least one letter or digit.')
    account_name = None
    if clean(op.get('account', '')):
        account, close = find(accounts, op['account'])
        if account is None:
            return {'contact': name, 'refused': 'no single account matches; ask which one', 'matches': close}
        account_name = account['name']
    lists = {field: checked_items(field, op.get(one, op.get(many))) for field, (one, many) in LISTS.items()}
    removed = [clean(item).lower() for item in (op.get('remove') or [])] if isinstance(op.get('remove', []), list) else []
    same = [c for c in contacts if key(c['name']) == wanted]
    if account_name and len(same) > 1:
        same = [c for c in same if c['Account'] == account_name] or same
    if len(same) > 1 and not op.get('new'):
        return {'contact': name, 'refused': 'several contacts have this name; name the account, or send new: true',
                'matches': [f"{c['name']} ({c['Account']})" for c in same]}
    kept = copy.deepcopy(contacts)
    if same and not op.get('new'):
        contact, before = same[0], copy.deepcopy(same[0])
    else:
        contact = {'name': name, 'Account': '-', 'Role': '-', 'Emails': [], 'Phones': [], 'Social': [], 'Updated': today,
                   'notes': []}
        contacts.append(contact)
        before = None
    if account_name:
        contact['Account'] = account_name
    if 'role' in op:
        contact['Role'] = clean(op['role']) or '-'
    for field, items in lists.items():
        if op.get('replace') and (LISTS[field][0] in op or LISTS[field][1] in op):
            contact[field] = items
        else:
            contact[field] += [item for item in items if item.lower() not in (known.lower() for known in contact[field])]
        contact[field] = [item for item in contact[field] if item.lower() not in removed]
    note = clean(op.get('note', ''))
    if note:
        contact['notes'].append(f'{today} {by}: {note}')
    contact['Updated'] = today
    if len(contacts_text(contacts).encode()) > CONTACTS_BYTES:
        contacts[:] = kept
        return {'contact': name, 'refused': 'the contacts list is full; remove contacts that are no longer needed'}
    old = before or {'Account': '-', 'Role': '-', 'Emails': [], 'Phones': [], 'Social': []}
    changed = [f"{field} {old[field]} -> {contact[field]}" for field in ('Account', 'Role') if old[field] != contact[field]]
    for field in LISTS:
        added = [item for item in contact[field] if item not in old[field]]
        gone = [item for item in old[field] if item not in contact[field]]
        changed += [f'{field} + {item}' for item in added] + [f'{field} - {item}' for item in gone]
    log(today, contact['Account'], by, ('new contact ' if before is None else 'contact ') + contact['name'] + ': '
        + ('; '.join(changed) or 'note only'), note)
    return {'contact': contact['name'], 'account': contact['Account'], 'op': 'add' if before is None else 'update',
            'changed': changed, 'file': CONTACTS.name}


def contact_row(contact):
    return {'name': contact['name'], 'account': contact['Account'], 'role': contact['Role'],
            'emails': contact['Emails'], 'phones': contact['Phones'], 'social': contact['Social'],
            'updated': contact['Updated'], 'notes': contact['notes'][-3:]}


STYLE = ('body{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#222}h1{font-size:18px;margin:0 0 4px}'
         'p.made{color:#777;margin:0 0 12px}main{display:flex;gap:12px;overflow-x:auto}'
         'section{min-width:180px;flex:1;background:#f4f4f6;border-radius:6px;padding:8px;margin:0 0 12px}'
         'h2{font-size:13px;text-transform:uppercase;margin:0 0 8px}h2 span{color:#777;font-weight:400}'
         'ul{list-style:none;margin:0;padding:0}.card{background:#fff;border-radius:4px;padding:6px;margin:0 0 6px;'
         'display:grid;gap:2px}.card span{color:#555}.card small{color:#777}.late{border-left:3px solid #c33}'
         'table{border-collapse:collapse;width:100%;background:#fff}th,td{text-align:left;padding:4px 8px;'
         'border-bottom:1px solid #e4e4e8;vertical-align:top}th{font-size:12px;color:#555;text-transform:uppercase}'
         'td.num{text-align:right}tr.late td:first-child{border-left:3px solid #c33}')
DUE_DAYS = 7


def e(value):
    return html.escape(str(value))


def write_page(name, title, today, body):
    """One static view (ADR 0292): no script, no form, no link and no outside resource."""
    Path(name).write_text(
        f'<!doctype html><html><head><meta charset="utf-8"><title>{e(title)}</title><style>{STYLE}</style></head>'
        f"<body><h1>{e(title)}</h1><p class=\"made\">Made {e(today)} from the room's records.</p>"
        + body + '</body></html>\n', encoding='utf-8')


def table(heads, rows, numeric=(), late=None):
    head = ''.join(f'<th>{e(item)}</th>' for item in heads)
    body = ''.join(
        f"<tr{' class=\"late\"' if late and late(row) else ''}>"
        + ''.join(f"<td{' class=\"num\"' if index in numeric else ''}>{e(cell)}</td>" for index, cell in enumerate(row))
        + '</tr>' for row in rows)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>' if rows else '<p>None.</p>'


def by_name(accounts):
    return sorted(accounts.values(), key=lambda item: (item['name'].lower(), item['name']))


def write_views(accounts, today):
    """The board and the fixed views that the room panel lists under Views."""
    columns = []
    for stage in STAGES:
        cards = [a for a in by_name(accounts) if a['Stage'] == stage]
        total = sum(int(a['Value']) for a in cards if a['Value'].isdigit())
        items = ''.join(
            f"<li class=\"card{' late' if a['Due'] != '-' and a['Due'] <= today and stage in OPEN else ''}\">"
            # Live check 2026-11-17: an empty value or next step printed "-" lines on most cards.
            f"<b>{e(a['name'])}</b>" + (f"<span>{e(a['Value'])}</span>" if a['Value'] != '-' else '')
            + (f"<small>{e(a['Next step'])} {e(a['Due'] if a['Due'] != '-' else '')}</small>" if a['Next step'] != '-' else '')
            + f"<small>{e(a['Owner'])}</small></li>" for a in cards)
        columns.append(f'<section><h2>{stage} <span>{len(cards)} · {total}</span></h2><ul>{items}</ul></section>')
    write_page('crm-board.html', 'Pipeline', today,
               '<p>Late next steps have a red edge.</p><main>' + ''.join(columns) + '</main>')
    horizon = (date.fromisoformat(today) + timedelta(days=DUE_DAYS)).isoformat()
    due = sorted((a for a in accounts.values() if a['Stage'] in OPEN and a['Due'] != '-' and a['Due'] <= horizon),
                 key=lambda a: (a['Due'], a['name'].lower(), a['name']))
    late = lambda row: row[5] != '-'
    write_page('crm-view-due.html', 'Due and late', today,
               f'<p>Open next steps that are late or due by {e(horizon)}, late first.</p>' + table(
                   ('Account', 'Owner', 'Stage', 'Next step', 'Due', 'Days late'),
                   [(a['name'], a['Owner'], a['Stage'], a['Next step'], a['Due'],
                     (date.fromisoformat(today) - date.fromisoformat(a['Due'])).days if a['Due'] < today else '-')
                    for a in due], numeric=(5,), late=late))
    write_page('crm-view-accounts.html', 'All accounts', today,
               f'<p>{len(accounts)} accounts.</p>' + table(
                   ('Account', 'Stage', 'Owner', 'Value', 'Next step', 'Due', 'Changed'),
                   [(a['name'], a['Stage'], a['Owner'], a['Value'], a['Next step'], a['Due'], a['Updated'])
                    for a in by_name(accounts)], numeric=(3,)))
    owners = {}
    for a in by_name(accounts):
        if a['Stage'] in OPEN:
            owners.setdefault(a['Owner'], []).append(a)
    sections = []
    for owner in sorted(owners, key=lambda item: (item.lower(), item)):
        mine = owners[owner]
        total = sum(int(a['Value']) for a in mine if a['Value'].isdigit())
        sections.append(f'<section><h2>{e(owner)} <span>{len(mine)} open · {total}</span></h2>' + table(
            ('Account', 'Stage', 'Value', 'Next step', 'Due'),
            [(a['name'], a['Stage'], a['Value'], a['Next step'], a['Due']) for a in mine], numeric=(2,)) + '</section>')
    write_page('crm-view-owners.html', 'By owner', today,
               '<p>Open accounts of each owner, with the total value.</p>' + (''.join(sections) or '<p>None.</p>'))
    contacts = sorted(read_contacts(), key=lambda c: (c['name'].lower(), c['Account'].lower()))
    write_page('crm-view-contacts.html', 'Contacts', today, f'<p>{len(contacts)} contacts.</p>' + table(
        ('Name', 'Account', 'Role', 'Emails', 'Phones', 'Social', 'Changed'),
        [(c['name'], c['Account'], c['Role'], ', '.join(c['Emails']) or '-', ', '.join(c['Phones']) or '-',
          ', '.join(c['Social']) or '-', c['Updated']) for c in contacts]))


def log(today, account, by, change, note):
    path = Path(f'crm-log-{today[:7]}.md')
    line = f'- {today} | {account} | {clean(by)} | {clean(change)} | {clean(note) or "-"}\n'
    with path.open('a', encoding='utf-8') as handle:
        handle.write(line)


def checked_value(field, value):
    value = clean(value) or '-'
    if field == 'Stage' and value not in STAGES:
        raise Refused(f'Stage is one of: {", ".join(STAGES)}.')
    if field == 'Value' and value != '-' and not re.fullmatch(r'\d{1,12}', value.replace(',', '')):
        raise Refused('Value is a whole number with no sign, such as 40000.')
    if field == 'Value':
        value = value.replace(',', '')
    if field == 'Due' and value != '-':
        try:
            date.fromisoformat(value)
        except ValueError:
            raise Refused('Due is a date as yyyy-mm-dd, such as 2026-11-20.') from None
    return value


def find(accounts, name):
    wanted = key(name)
    if not wanted:
        return None, []
    exact = [a for a in accounts.values() if key(a['name']) == wanted]
    if len(exact) == 1:
        return exact[0], []
    close = [a['name'] for a in accounts.values()
             if (candidate := key(a['name'])) and (wanted in candidate or candidate in wanted)]
    return None, sorted(set(close + [a['name'] for a in exact]))


def change(accounts, op, today, contacts):
    if op.get('op') == 'contact':
        return contact_change(contacts, accounts, op, today)
    name, by = clean(op.get('account', '')), clean(op.get('by', ''))
    if not name or not by:
        raise Refused('Each change names account and by (the member who posted it).')
    fields = {field: checked_value(field, op[label]) for field, label in
              (('Owner', 'owner'), ('Stage', 'stage'), ('Value', 'value'), ('Next step', 'next'), ('Due', 'due'))
              if label in op}
    if op.get('done'):
        fields.update({'Next step': '-', 'Due': '-'})
    # The "Name, role, email" text also makes or updates the contact's record, checked before any write.
    person = contact_from_text(op['contact']) if op.get('contact') else None
    if person:
        if not key(contact_name(person.get('name'))):
            raise Refused('Contact name needs at least one letter or digit.')
        for field, (_one, many) in LISTS.items():
            checked_items(field, person.get(many))
    account, close = find(accounts, name)
    kind = op.get('op', 'update')
    if kind == 'add':
        if not key(name):
            raise Refused('Account name needs at least one letter or digit.')
        if account is not None or (close and not op.get('new')):
            return {'account': name, 'refused': 'similar accounts exist; ask which one, or send new: true',
                    'matches': close or [account['name']]}
        base = slug(name)
        path = Path(f'crm-acct-{base}.md')
        suffix = 2
        while path.exists():
            path = Path(f'crm-acct-{base}-{suffix}.md')
            suffix += 1
        account = {'name': name, 'path': path, 'Owner': by, 'Stage': 'lead', 'Value': '-', 'Next step': '-',
                   'Due': '-', 'Updated': today, 'contacts': [], 'notes': []}
        accounts[name] = account
        before = {}
    elif account is None:
        return {'account': name, 'refused': 'no single account matches; ask which one', 'matches': close}
    else:
        before = {field: account[field] for field in FIELDS}
    for field, value in fields.items():
        account[field] = value
    # A contact with a record lives in crm-contacts.md; only text without a name stays on the account.
    if op.get('contact') and not person:
        contact = clean(op['contact'])
        if contact not in account['contacts']:
            account['contacts'].append(contact)
    note = clean(op.get('note', ''))
    if note:
        account['notes'].append(f'{today} {by}: {note}')
    changed = [f"{field} {before.get(field, '-')} -> {account[field]}" for field in FIELDS[:5]
               if before.get(field, '-') != account[field]]
    account['Updated'] = today
    write_account(account)
    prefix = 'fix: ' if kind == 'fix' else 'new account; ' if kind == 'add' else ''
    log(today, account['name'], by, prefix + ('; '.join(changed) or 'note only'), note)
    result = {'account': account['name'], 'op': kind, 'changed': changed, 'file': account['path'].name}
    if person:
        result['contact'] = contact_change(contacts, accounts, {**person, 'op': 'contact', 'account': account['name'],
                                                                 'by': by}, today)
    return result


def rows(accounts, args):
    found = [a for a in accounts.values()
             if (not args.stage or a['Stage'] == args.stage) and (not args.owner or args.owner.lower() in a['Owner'].lower())
             and (not args.due_before or (a['Due'] != '-' and a['Due'] < args.due_before and a['Stage'] in OPEN))]
    return [{field.lower().replace(' ', '_'): a[field] for field in FIELDS} | {'account': a['name']}
            for a in sorted(found, key=lambda item: item['name'].lower())]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('apply', 'show', 'list', 'contacts', 'stats', 'digest', 'rebuild'))
    parser.add_argument('--date', required=True, help="today's date in the room, yyyy-mm-dd")
    parser.add_argument('--account')
    parser.add_argument('--contact')
    parser.add_argument('--search')
    parser.add_argument('--stage', choices=STAGES)
    parser.add_argument('--owner')
    parser.add_argument('--due-before')
    args = parser.parse_args(argv)
    try:
        today = date.fromisoformat(args.date).isoformat()
        accounts = read_accounts()
        contacts = read_contacts()
        if args.command == 'apply':
            ops = json.loads(sys.stdin.read() or '[]')
            if isinstance(ops, dict):
                ops = [ops]
            if not isinstance(ops, list) or not ops or len(ops) > 50 or not all(isinstance(op, dict) for op in ops):
                raise Refused('Send stdin as a JSON list of 1 to 50 changes.')
            results = []
            for op in ops:
                try:
                    results.append(change(accounts, op, today, contacts))
                except Refused as error:
                    label = 'contact' if op.get('op') == 'contact' else 'account'
                    results.append({label: str(op.get('name' if label == 'contact' else 'account', ''))[:120],
                                    'refused': str(error)})
            result = {'results': results}
        elif args.command == 'show' and args.contact:
            wanted_contact = key(args.contact)
            wanted_account = key(args.account) if args.account else ''
            same = [c for c in contacts
                    if wanted_contact and key(c['name']) == wanted_contact
                    and (not args.account or (wanted_account and key(c['Account']) == wanted_account))]
            if len(same) != 1:
                raise Refused('No single contact matches. Matches: '
                              + (', '.join(f"{c['name']} ({c['Account']})" for c in same) or 'none') + '.')
            result = {'file': CONTACTS.name, 'contact': contact_row(same[0]) | {'notes': same[0]['notes']}}
        elif args.command == 'show':
            account, close = find(accounts, args.account or '')
            if account is None:
                raise Refused(f'No single account matches. Matches: {", ".join(close) or "none"}.')
            result = {'file': account['path'].name, 'text': account['path'].read_text(encoding='utf-8'),
                      'contacts': [contact_row(c) for c in contacts if c['Account'] == account['name']]}
        elif args.command == 'list':
            result = {'rows': rows(accounts, args)}
        elif args.command == 'contacts':
            wanted = args.search.lower() if args.search else ''
            if args.account:
                account, close = find(accounts, args.account)
                if account is None:
                    raise Refused(f'No single account matches. Matches: {", ".join(close) or "none"}.')
            found = [c for c in sorted(contacts, key=lambda item: (item['name'].lower(), item['Account'].lower()))
                     if (not args.account or c['Account'] == account['name'])
                     and (not wanted or wanted in ' '.join([c['name'], c['Account'], c['Role'], *c['Emails'], *c['Phones'],
                                                            *c['Social']]).lower())]
            result = {'rows': [contact_row(c) for c in found]}
        elif args.command == 'stats':
            stages = {stage: sum(1 for a in accounts.values() if a['Stage'] == stage) for stage in STAGES}
            value = lambda stages: sum(int(a['Value']) for a in accounts.values() if a['Stage'] in stages and a['Value'].isdigit())
            result = {'accounts': len(accounts), 'contacts': len(contacts), 'by_stage': stages, 'open_value': value(OPEN), 'won_value': value(('won',))}
        elif args.command == 'digest':
            quiet = (date.fromisoformat(today) - timedelta(days=QUIET_DAYS)).isoformat()
            yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
            log_text = ''.join(path.read_text(encoding='utf-8') for path in Path('.').glob('crm-log-*.md'))
            changed = sorted({line.split(' | ')[1] for line in log_text.splitlines() if line.startswith(f'- {yesterday} |')} - {'-'})
            open_accounts = [a for a in accounts.values() if a['Stage'] in OPEN]
            result = {'date': today,
                      'due_or_late': sorted(f"{a['name']}: {a['Next step']} ({a['Due']})" for a in open_accounts
                                            if a['Due'] != '-' and a['Due'] <= today),
                      'quiet': sorted(a['name'] for a in open_accounts if a['Updated'] <= quiet),
                      'changed_yesterday': changed}
            print(json.dumps(result, ensure_ascii=False))
            return 0
        else:
            result = {'rebuilt': len(accounts)}
        if args.command in ('apply', 'rebuild'):
            if contacts or CONTACTS.exists():
                CONTACTS.write_text(contacts_text(contacts), encoding='utf-8')
            write_index(accounts)
            write_views(accounts, today)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (Refused, ValueError) as error:
        print(json.dumps({'refused': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    sys.exit(main())
