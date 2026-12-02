"""A registered model endpoint for a synthetic fixture company (ADR 0200 amendment 2026-10-21).

ADR 0200 removed the launch default, so a qualification world's synthetic
company has no model until one is registered. With ``--fixture-model-*`` the
launcher registers one endpoint for the first synthetic company after its
web shell starts, and selects it as the company model. It uses the
registration path of ``scripts/company_model_setup.py``: a subprocess with
the web shell's identity and environment, so a key goes only to the model
key store.

The actor is a fixture administrator without a workspace
(``synthetic-model-admin``); the synthetic members keep their roles.
A key is named by an environment variable of the launcher
(``--fixture-model-key-env``). It is passed to the subprocess by that name
and is never printed or written to a file. This module reads no key file.

A world that a launch service serves never takes a fixture model. This is
an application guard of the fixture, not a boundary.
"""
import os
import subprocess
import sys

KINDS = ('ollama', 'llama-server', 'openai', 'anthropic')
LABEL = 'fixture-model'
ACTOR = 'synthetic-model-admin'
# The loopback Ollama endpoint with the former local resident's model and
# bounds: the model the qualification fixtures used before ADR 0200.
LOOPBACK_OLLAMA = ('ollama', 'http://127.0.0.1:11434', 'qwen3.8:27b-mtp-q4_K_M')


def add_arguments(parser):
    group = parser.add_argument_group('fixture model (ADR 0200)')
    group.add_argument('--fixture-model-kind', choices=KINDS,
        help='Register a model endpoint of this kind for the synthetic company and select it.')
    group.add_argument('--fixture-model-base-url', help='The fixture endpoint base URL.')
    group.add_argument('--fixture-model', dest='fixture_model_name', help='The fixture endpoint model id.')
    group.add_argument('--fixture-model-context', type=int, default=65536, help='Context window (tokens).')
    group.add_argument('--fixture-model-max-output', type=int, default=1024, help='Maximum response (tokens).')
    group.add_argument('--fixture-model-key-env', metavar='NAME',
        help='Environment variable that holds the endpoint key; the key goes only to the model key store.')
    group.add_argument('--fixture-model-loopback-ollama', action='store_true',
        help='Shorthand for the loopback Ollama endpoint with ' + LOOPBACK_OLLAMA[2] + '.')


def checked(args, parser, *, fixture_world):
    """Validate the fixture model flags; set `args.fixture_model` to the closed spec or None. ``fixture_world`` is
    False for a start that a launch service launches (a mode or the options of a launch service)."""
    if args.fixture_model_loopback_ollama:
        if args.fixture_model_kind or args.fixture_model_base_url or args.fixture_model_name:
            parser.error('Use either --fixture-model-loopback-ollama or the explicit fixture model flags.')
        args.fixture_model_kind, args.fixture_model_base_url, args.fixture_model_name = LOOPBACK_OLLAMA
    named = (args.fixture_model_kind, args.fixture_model_base_url, args.fixture_model_name)
    if not any(named):
        if args.fixture_model_key_env:
            parser.error('--fixture-model-key-env requires a fixture model.')
        args.fixture_model = None
        return None
    if not all(named):
        parser.error('A fixture model needs --fixture-model-kind, --fixture-model-base-url and --fixture-model.')
    if not fixture_world:
        parser.error('A fixture model is for synthetic fixture worlds only.')
    if not (args.model and args.web):
        parser.error('A fixture model needs the model workers and the web shell.')
    keyed = args.fixture_model_kind in ('anthropic', 'openai')
    if args.fixture_model_key_env is not None:
        if not keyed:
            parser.error('Only an Anthropic or OpenAI-compatible fixture model sends a key.')
        if not os.environ.get(args.fixture_model_key_env):
            parser.error(f'{args.fixture_model_key_env} is not set in the launcher environment.')
    elif args.fixture_model_kind == 'anthropic':
        parser.error('An Anthropic fixture model needs --fixture-model-key-env.')
    from workspaces.model_endpoint import (CONTEXT_TOKENS, OUTPUT_TOKENS, EndpointInvalid, checked_tokens,
                                           normalized_base_url, normalized_model)
    try:
        spec = {'kind': args.fixture_model_kind,
                'base_url': normalized_base_url(args.fixture_model_base_url.rstrip('/').removesuffix('/v1')
                                                if args.fixture_model_kind == 'openai'
                                                else args.fixture_model_base_url),
                'model': normalized_model(args.fixture_model_kind, args.fixture_model_name),
                'context_tokens': checked_tokens(args.fixture_model_context, CONTEXT_TOKENS, 'Context'),
                'max_output_tokens': checked_tokens(args.fixture_model_max_output, OUTPUT_TOKENS, 'Output')}
    except EndpointInvalid as exc:
        parser.error(f'Invalid fixture model: {exc}')
    if spec['max_output_tokens'] >= spec['context_tokens']:
        parser.error('The fixture model maximum response must be smaller than its context.')
    spec['key_env'] = args.fixture_model_key_env
    args.fixture_model = spec
    return spec


def passthrough(args):
    """The fixture model flags a qualification runner gave, for the world it starts.

    The runner does not check them; the world's launcher does (`checked`).
    A key stays in the environment the runner gives the world (for example a
    systemd `EnvironmentFile`); only its variable name is forwarded."""
    flags = []
    if getattr(args, 'fixture_model_loopback_ollama', False):
        flags.append('--fixture-model-loopback-ollama')
    for name, flag in (('fixture_model_kind', '--fixture-model-kind'),
                       ('fixture_model_base_url', '--fixture-model-base-url'),
                       ('fixture_model_name', '--fixture-model'),
                       ('fixture_model_key_env', '--fixture-model-key-env')):
        value = getattr(args, name, None)
        if value:
            flags += [flag, value]
    if flags:
        flags += ['--fixture-model-context', str(getattr(args, 'fixture_model_context', 65536)),
                  '--fixture-model-max-output', str(getattr(args, 'fixture_model_max_output', 1024))]
    return flags


def provision_actor(organization, *, user_model, membership_model):
    """The fixture administrator who registers the model: the company
    administrator role only (company models among its permissions), no workspace."""
    from workspaces.firecracker import ProviderDenied
    user = user_model.objects.filter(username=ACTOR).first()
    if user is None:
        user = user_model.objects.create_user(username=ACTOR, password=None)
    if membership_model.objects.filter(user=user).exclude(organization=organization).exists():
        raise ProviderDenied('The fixture model administrator has another membership.')
    member = membership_model.objects.filter(user=user, organization=organization).first()
    if member is None:
        member = membership_model.objects.create(
            user=user, organization=organization, roles=[membership_model.Role.COMPANY_ADMIN], role_revision=1)
    return member


def command(python, spec, company, actor=ACTOR):
    """The registration command; the key travels by variable name only."""
    arguments = [python, 'scripts/company_model_setup.py', '--configured-database', '--company', company,
                 '--actor', actor, '--label', LABEL, '--display-name', spec['model'],
                 '--kind', spec['kind'], '--base-url', spec['base_url'],
                 '--model', spec['model'], '--context-tokens', str(spec['context_tokens']),
                 '--max-output-tokens', str(spec['max_output_tokens'])]
    if spec['key_env']:
        arguments += ['--key-env', spec['key_env']]
    return arguments


def register(spec, *, company, python, runtime, environment, uid, groups, pass_fds, log_path,
             run=subprocess.run, launcher_environment=None, actor=ACTOR):
    """Run the registration as the web shell's identity; a refusal stops the start."""
    from workspaces.firecracker import ProviderDenied
    launcher_environment = os.environ if launcher_environment is None else launcher_environment
    child = dict(environment)
    if spec['key_env']:
        child[spec['key_env']] = launcher_environment.get(spec['key_env'], '')
    with open(log_path, 'ab') as log:
        result = run(command(python, spec, company, actor), env=child, user=uid, group=uid, extra_groups=groups,
                     cwd=runtime, stdout=log, stderr=log, stdin=subprocess.DEVNULL, pass_fds=pass_fds,
                     timeout=120)
    del child
    if result.returncode != 0:
        raise ProviderDenied(f'The fixture model was not registered; see {log_path}.')
    print(f'Fixture model {spec["kind"]} {spec["model"]} registered and selected.', file=sys.stderr, flush=True)
