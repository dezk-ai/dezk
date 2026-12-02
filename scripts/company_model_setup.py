#!/usr/bin/env python3
"""Register a model endpoint for one company and select it (ADR 0200).

The launcher sets up no built-in model, so a company without a registered
model cannot run a turn. This operator step registers one endpoint (kind,
base URL, model, bounds and display name) for a company and selects it as the
company model. A company administrator is the recorded actor, as on the page.

In an edition with an audit service it runs only with the audit environment
of the running world, so every saved row reserves its audit record (ADR 0103).
The open edition has no audit service (docs/editions.md decision 5): its sink keeps no
record, so the step needs no audit environment there.

    sudo .venv/bin/python scripts/company_model_setup.py --state-root /var/lib/agent-platform/state/example \\
        --company example-co --actor owner@example.com \\
        --label models --kind openai --base-url https://models.example.test --model example-model

With ``--state-root`` it starts as root, opens the state root's selected
PostgreSQL profile, and drops to the owner of the state root's source
directory with the ``--group`` supplementary groups before Django starts.

``--check`` prints what it would do and saves nothing. An endpoint that
sends a key needs a key of the same type in the company; when the company has
none, ``--key-env NAME`` names an environment variable that holds the key
text. The key goes only to the model-provider key store; it is never printed or
written elsewhere.

ADR 0200 amendment 2026-10-21: ``--kind``, ``--base-url``, ``--model``,
``--context-tokens``, ``--max-output-tokens`` and ``--label`` name the
endpoint to register. A qualification fixture uses this step for its synthetic company
(``scripts/fixture_model.py``), with ``--configured-database`` to use the
database of the web shell environment it runs in. An ``ollama`` endpoint is
selectable only after a reachable Test, so the step runs the Test through
the model-selection registry (``MODEL_SELECTION_REGISTRY_SOCKET``) first.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class SetupRefused(Exception):
    """A plain reason the step saved nothing more."""


def register_company_model(*, company, actor, label, kind, base_url, model, context_tokens, max_output_tokens,
                           display_name='', uses_key=None, key_secret=None, check=False):
    """Register this endpoint for `company` as `actor` (or keep an equal one),
    Test it when it is an Ollama endpoint, and select it as the company model.

    `uses_key` None means: a key for a kind that sends one when a key is
    available or given. Returns plain report lines; raises SetupRefused
    before a save when an input is missing."""
    from django.core.exceptions import ValidationError
    from tenancy.capability_contract import Capability
    from tenancy.model_endpoints import current_model_endpoints, recorded_digest, register_model_endpoint
    from tenancy.model_provider_keys import current_key, register_key
    from tenancy.model_selection import current_model_selection, select_model
    from tenancy.models import Membership, Organization
    from workspaces.model_endpoint import KINDS_WITH_KEY, endpoint_key_provider

    target = Organization.objects.filter(slug=company).first()
    if target is None:
        raise SetupRefused('No company with that slug.')
    member = Membership.objects.filter(organization=target, user__username=actor,
                                       status=Membership.Status.ACTIVE).first()
    if member is None or not member.has_capability(Capability.MODELS):
        raise SetupRefused(f'{actor!r} is not an active administrator of {target.slug} who can manage models.')
    wanted = {'kind': kind, 'base_url': base_url, 'model': model, 'context_tokens': context_tokens,
              'max_output_tokens': max_output_tokens}
    if uses_key is None:
        uses_key = kind in KINDS_WITH_KEY and (kind == 'anthropic' or key_secret is not None)
    report = []
    selection = current_model_selection(target)
    report.append(f'target {target.slug}: selection '
                  + ('none' if selection is None else f'r{selection.revision} {selection.transport}'))
    provider = endpoint_key_provider(kind, base_url) if uses_key else None
    key = current_key(target, provider) if provider else None
    if provider and key is None and key_secret is None:
        raise SetupRefused(f'{target.slug} has no active {provider} key; register one under Admin, Models '
                           'or name it with --key-env. Nothing was saved.')
    existing = next((record for record in current_model_endpoints(target) if record.label == label), None)
    reuse = (existing is not None and existing.enabled and not existing.removed
             and all(getattr(existing, name) == value for name, value in wanted.items())
             and (existing.key_id is not None) == (provider is not None))
    if check:
        report.append('would ' + ('keep' if reuse else 'register') + f' {label} and select it'
                      + (f'; would register a {provider} key' if provider and key is None else ''))
        return report
    try:
        if provider and key is None:
            key = register_key(member, key_secret, provider=provider, provider_workspace=label,
                               key_id=f'{label} for {target.slug}')
            report.append(f'registered {provider} key version {key.key_version}')
        if reuse:
            record = existing
            report.append(f'kept {record.label} r{record.revision}')
        else:
            record = register_model_endpoint(member, label=label, display_name=display_name,
                                             use_key=provider is not None, **wanted)
            report.append(f'registered {record.label} r{record.revision}')
        if kind == 'ollama' and not recorded_digest(record):
            # An Ollama endpoint is selectable after its first reachable Test,
            # which records the model digest its transport then requires.
            from tenancy.model_endpoints import test_model_endpoint
            test = test_model_endpoint(member, record=record)
            report.append(f'tested {record.label}: {test.outcome}')
            if test.outcome != 'reachable' or not test.model_digest:
                raise SetupRefused(f'The test of {record.label} answered {test.outcome}; it was not selected.')
        if selection is None or selection.transport != 'endpoint' or selection.endpoint_id != record.pk:
            selection = select_model(member, transport='endpoint', endpoint=record.pk)
            report.append(f'selected {record.label} as company model r{selection.revision}')
        else:
            report.append(f'{record.label} is already the company model')
    except ValidationError as exc:
        raise SetupRefused(' '.join(exc.messages)) from None
    return report


def common_parser(description):
    """The options of every form of the step: the database, the company and actor, the key and the check."""
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    database_choice = parser.add_mutually_exclusive_group(required=True)
    database_choice.add_argument('--state-root', type=Path)
    database_choice.add_argument('--configured-database', action='store_true',
                                 help='use the control plane database this environment names (a fixture)')
    parser.add_argument('--company', required=True, help='slug of the company that gets the model')
    parser.add_argument('--actor', required=True, help='username of an administrator of that company')
    parser.add_argument('--key-env', help='environment variable with the key text, when the company has no key')
    parser.add_argument('--check', action='store_true', help='print what would change; save nothing')
    parser.add_argument('--group', dest='groups', type=int, action='append', default=[],
                        help='with --state-root: a supplementary group ID kept after the drop to the source owner')
    return parser


def main(argv=None):
    parser = common_parser(__doc__)
    parser.add_argument('--label', help='label of the endpoint to register, with --kind, --base-url and --model')
    parser.add_argument('--display-name', default='')
    parser.add_argument('--kind')
    parser.add_argument('--base-url')
    parser.add_argument('--model')
    parser.add_argument('--context-tokens', type=int, default=65536)
    parser.add_argument('--max-output-tokens', type=int, default=1024)
    args = parser.parse_args(argv)
    if not all((args.label, args.kind, args.base_url, args.model)):
        parser.error('Name --label, --kind, --base-url and --model.')
    return run(args, lambda key_secret: register_company_model(
        company=args.company, actor=args.actor, label=args.label, display_name=args.display_name,
        kind=args.kind, base_url=args.base_url, model=args.model, context_tokens=args.context_tokens,
        max_output_tokens=args.max_output_tokens, key_secret=key_secret, check=args.check))


def run(args, step):
    """Check the environment of the step, open its database, start Django and print the report lines of
    ``step(key_secret)``; the exit status."""
    # The audit sink of this tree (tenancy.audit_sink.enabled, read here before Django starts): the audit service of
    # the running world, or the sink of an open tree, which keeps no record and needs no socket (docs/editions.md decision 5).
    from workspaces.edition import open_tree
    if not args.check and not os.environ.get('SECURITY_AUDIT_SOCKET') and not open_tree():
        print('SECURITY_AUDIT_SOCKET is not set: this step needs the audit sink of the running world. '
              'Nothing was saved.', file=sys.stderr)
        return 2
    key_secret = None
    if args.key_env:
        key_secret = os.environ.pop(args.key_env, '')
        if not key_secret:
            print(f'{args.key_env} is not set. Nothing was saved.', file=sys.stderr)
            return 2
        if not os.environ.get('MODEL_PROVIDER_CUSTODY_SOCKET'):
            print('MODEL_PROVIDER_CUSTODY_SOCKET is not set: this step needs the key store of the running world. Nothing was saved.',
                  file=sys.stderr)
            return 2
    if args.state_root is not None:
        from control_plane.database_launch import configure_operator_database
        from workspaces.firecracker import ProviderDenied
        try:
            configure_operator_database(args.state_root, groups=tuple(args.groups))
        except ProviderDenied as refused:
            print(f'{refused} Run as root with a state root that selects PostgreSQL. Nothing was saved.',
                  file=sys.stderr)
            return 2
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    os.environ.setdefault('DJANGO_SECRET_KEY', 'operator-model-' + os.urandom(8).hex())
    os.environ.setdefault('DJANGO_ALLOWED_HOSTS', 'localhost')
    import django
    django.setup()
    try:
        lines = step(key_secret)
        for line in lines:
            print(line)
    except SetupRefused as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        del key_secret
    return 0


if __name__ == '__main__':
    sys.exit(main())
