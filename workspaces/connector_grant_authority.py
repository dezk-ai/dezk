"""Authority answers for the delegated-token custody instance and the connector service.

ADR 0035 places the connector chain behind three questions that neither custody nor
the connector service may answer for itself: whether a grant may be created or
retired for a subject, whether a dispatch is active for that subject right now, and
which grant a new dispatch should bind. This module answers them from the control
plane that the install holds: the tenancy tables for grants and
memberships, and the workspace admission store for dispatches, since the install admits
a bot run there rather than through a Django `Dispatch` row.

Every core admits one caller identity by kernel peer credentials and returns the
narrowest answer. Nothing here grants provider authority: custody still binds the
token to the subject and version, the connector service still bounds the read
and logs it, and the model still cannot call anything the broker's table omits.
"""
import json
from types import MappingProxyType

from .connector_host import READ_CAPABILITY, WRITE_CAPABILITY
from .service_rpc import rpc
from .key_protocol import TOKEN_PROVIDER, binding_checked
from .firecracker import ProviderDenied
from .identifiers import canonical_uuid, workspace_owner


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid connector authority {what}.')


class AdmissionDispatches:
    """Read-only view of the workspace admission store: is this slot a live bot run?

    The store is the chat host's own record of which run holds the workspace, so a
    dispatch is active exactly while its slot is the admitted bot slot. The view
    reads the selected controller records per question. It never takes the
    host's effect transaction.
    """

    def __init__(self, path, *, controller=None):
        from pathlib import Path
        from .controller_selection import ControllerSource
        self.path, self.controller = str(Path(path)), controller
        if not isinstance(controller, ControllerSource) or Path(self.path) != controller.path:
            raise ProviderDenied('Exact root controller admission source required.')
        controller.check_selection()

    def active(self, dispatch):
        """The admitted row for `dispatch`, or None; the row's owner is the parsed binding."""
        dispatch = _uuid(dispatch, 'dispatch')
        from contextlib import closing
        from .controller_selection import admission_records
        from .controller_records import AdmissionOperation as Op
        with closing(admission_records(self.controller, self.path)) as records:
            with records.transaction(readonly=True):
                row = records.operation(Op.CONNECTOR_DISPATCH_SELECT, (dispatch,)).fetchone()
                found = self._active(row, dispatch)
                return self._with_read_only(records, Op, found)

    def current(self, owner, generation, dispatch=None):
        """The admitted bot dispatch of `owner`'s workspace at exactly `generation`, or None.

        ADR 0230: the route proxy knows its owner and generation from the gateway
        and asks which run, if any, its requests belong to now. The workspace's bot
        channel, a coexisting bot channel beside a desktop and a parallel bot channel
        (ADR 0300) all count. With more than one, only a request that names one of
        them as `dispatch` gets an answer.
        """
        owner = workspace_owner(owner, ProviderDenied, 'Invalid admission owner.')
        if type(generation) is not int or not 1 <= generation < 2**63:
            raise ProviderDenied('Invalid admission generation.')
        from contextlib import closing
        from .controller_selection import admission_records
        from .controller_records import AdmissionOperation as Op
        if dispatch is not None:
            dispatch = _uuid(dispatch, 'dispatch')
        with closing(admission_records(self.controller, self.path)) as records:
            with records.transaction(readonly=True):
                rows = [(records.operation(Op.WORKSPACE_SELECT, (owner['workspace'],)).fetchone(), 'workspace'),
                        (records.operation(Op.CHANNEL_SELECT, (owner['workspace'],)).fetchone(), 'bot'),
                        *((row, 'bot') for row in records.operation(
                            Op.PARALLEL_SELECT, (owner['workspace'],)).fetchall())]
        live = []
        for row, kind in rows:
            if row is None or row['slot'] is None or (kind == 'workspace' and row['kind'] != 'bot'):
                continue
            try:
                found = {'owner': workspace_owner(json.loads(row['owner'])), 'generation': row['generation'],
                         'dispatch': _uuid(row['slot'], 'dispatch')}
            except (ValueError, TypeError, KeyError):
                raise ProviderDenied('Admission store unavailable.') from None
            if found['owner'] == owner and found['generation'] == generation:
                live.append(found)
        # ADR 0300 step 4: with several bot turns in the generation, a request names its turn.
        # The name selects one of this owner's live turns; it is not authority by itself.
        if dispatch is not None:
            live = [found for found in live if found['dispatch'] == dispatch]
        if len(live) != 1:
            return None
        with closing(admission_records(self.controller, self.path)) as records:
            with records.transaction(readonly=True):
                return self._with_read_only(records, Op, live[0])

    @staticmethod
    def _with_read_only(records, Op, found):
        """ADR 0260 section 6: name a read-only dispatch. A dispatch with no stored turn, or
        an unreadable one, counts as read-only, so a write fails closed. Reads go on."""
        if found is None:
            return None
        row = records.operation(Op.ENQUEUE_SELECT, (found['dispatch'],)).fetchone()
        try:
            context = None if row is None else json.loads(row['context'])
            read_only = not isinstance(context, dict) or 'read_only' in context
        except (ValueError, TypeError, KeyError):
            read_only = True
        return {**found, 'read_only': True} if read_only else found

    @staticmethod
    def _active(row, dispatch):
        if row is None or row['kind'] != 'bot':
            return None
        try:
            owner = workspace_owner(json.loads(row['owner']))
            generation = row['generation']
            if (type(generation) is not int or not 0 <= generation < 2**63
                    or _uuid(row['slot'], 'dispatch') != dispatch):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise ProviderDenied('Admission store unavailable.') from None
        return {'owner': owner, 'generation': generation, 'dispatch': row['slot']}


class AdmissionQuery:
    """Serves `AdmissionDispatches.active` to one caller; the store stays with root."""

    def __init__(self, dispatches, allowed_uid):
        self.dispatches, self.allowed_uid = dispatches, allowed_uid

    def handle(self, request, uid):
        if uid != self.allowed_uid or not isinstance(request, dict):
            raise ProviderDenied('Admission query caller denied.')
        if request.get('action') == 'current' and set(request) - {'dispatch'} == {'action', 'owner', 'generation'}:
            return self.dispatches.current(request['owner'], request['generation'], request.get('dispatch'))
        if set(request) != {'action', 'dispatch'} or request['action'] != 'dispatch':
            raise ProviderDenied('Invalid admission query.')
        return self.dispatches.active(request['dispatch'])


def _admission_row(row):
    """The closed shape of a dispatch answer; ``read_only`` appears only as True."""
    return (isinstance(row, dict) and set(row) - {'read_only'} == {'owner', 'generation', 'dispatch'}
            and row.get('read_only', True) is True)


class RemoteDispatches:
    """The same question asked of an `AdmissionQuery` socket in the process that holds the store."""

    def __init__(self, socket_path):
        self.socket_path = socket_path

    def active(self, dispatch):
        row = rpc(self.socket_path, {'action': 'dispatch', 'dispatch': _uuid(dispatch, 'dispatch')})
        if row is None:
            return None
        if not _admission_row(row) or row['dispatch'] != dispatch:
            raise ProviderDenied('Invalid admission answer.')
        return row

    def current(self, owner, generation, dispatch=None):
        owner = workspace_owner(owner, ProviderDenied, 'Invalid admission owner.')
        named = {} if dispatch is None else {'dispatch': _uuid(dispatch, 'dispatch')}
        row = rpc(self.socket_path, {'action': 'current', 'owner': owner, 'generation': generation, **named})
        if row is None:
            return None
        if (not _admission_row(row) or row['owner'] != owner or row['generation'] != generation
                or dispatch is not None and row['dispatch'] != named['dispatch']):
            raise ProviderDenied('Invalid admission answer.')
        _uuid(row['dispatch'], 'dispatch')
        return row


def _writes_permitted(owner):
    """Whether the owner's company admits a connector write now: operator
    lockdown and a company profile with connector writes off deny it
    (ADR 0157). An unknown company or profile value denies."""
    from tenancy.models import Organization
    from tenancy.policy import WorkspaceOperation
    from tenancy.company_control_guards import denies
    organization = Organization.objects.filter(pk=owner['tenant']).first()
    if organization is None:
        return False
    try:
        return not denies(organization, WorkspaceOperation.CONNECTOR_WRITE)
    except ValueError:
        return False


def _member_key_server(owner, label, operation):
    """The label is the company's MCP server that takes a member's own token, for a create or a read.
    A retirement needs only an MCP server of that label, current or removed."""
    from tenancy.models import Connector
    rows = Connector.objects.filter(organization_id=owner['tenant'], label=label, kind='mcp')
    if operation == 'retire':
        return rows.exists()
    current = Connector.objects.filter(organization_id=owner['tenant'], label=label).order_by('-revision').first()
    return (current is not None and current.kind == 'mcp' and not current.removed
            and current.credential_mode == Connector.CredentialMode.PER_USER)


def _open_member_key_server(owner, label, operation):
    """R3-W4: with no grant class of an extension, a grant class is the company's MCP server that takes a member
    key (``_member_key_server``), and never a built-in provider whose grants are OAuth or retired
    (``REFUSED_TOKEN_PROVIDERS``). A stored grant of such a provider, from an upgraded install, stays out of reach
    even when a company MCP server has its label. Application guard; the open secret store refuses the same
    providers again."""
    from .secret_store import REFUSED_TOKEN_PROVIDERS
    return label not in REFUSED_TOKEN_PROVIDERS and _member_key_server(owner, label, operation)


def _membership_exists(owner):
    from tenancy.models import Membership
    return Membership.objects.filter(pk=owner['subject'], organization_id=owner['tenant'],
                                     status=Membership.Status.ACTIVE).exists()


def _active_grants(owner, provider):
    """Every active grant of the subject for the provider, oldest first (ADR
    0082: one member may hold several connections to one provider)."""
    from tenancy.models import ConnectorGrant
    return list(ConnectorGrant.objects.filter(subject_id=owner['subject'], organization_id=owner['tenant'],
                                              provider=provider, status=ConnectorGrant.Status.ACTIVE, offered=True)
                .order_by('grant_version'))


def _active_grant(owner, provider, grant_version=None):
    """The one active grant of that exact version, or, without a version, the
    newest active grant; None when there is none."""
    grants = _active_grants(owner, provider)
    if grant_version is not None:
        grants = [grant for grant in grants if grant.grant_version == grant_version]
    return grants[-1] if grants else None


# The stored source family values of the operations of the connector kinds that have their own service.
STORED_FAMILIES = frozenset({'gmail', 'drive', 'calendar', 'chat'})


def _grant_classes():
    """docs/editions.md (R3-W4): the grant classes of an extension's own connections (the providers part
    ``grant_classes``), or None. The open edition has none, so a grant class is an MCP server label only, and no
    request field, intent or revocation beyond those of a member's own key is answered."""
    from .extensions import provided
    return provided('grant_classes')


class GrantCustodyAuthority:
    """The delegated-token custody instance's authority; called only by the custody uid.

    Creation and retirement need a subject that exists in the tenant. Resolution
    under a dispatch needs that dispatch to be the admitted bot run for the same
    subject and the bound grant version to be the active one. docs/editions.md: a subclass may fill the hooks
    below; here each one refuses or adds nothing.
    """

    def __init__(self, dispatches, custody_uid, mcp_keys_only=False):
        classes = _grant_classes()
        # R3-W4: with grant classes of an extension, only the custody authority of those classes is built, so
        # their release checks and refusals always apply.
        if classes is not None and not isinstance(self, classes.CustodyAuthority):
            raise ProviderDenied('The custody authority of the installed grant classes is required.')
        self.dispatches, self.custody_uid = dispatches, custody_uid
        # The open edition's store keeps only members' pasted MCP keys (docs/editions.md decision 2b). R3-W4:
        # with no grant class of an extension, the core admits only those keys, whatever the configuration says,
        # and never a built-in provider's grant.
        self.mcp_keys_only = mcp_keys_only is True or classes is None
        self._key_server = _open_member_key_server if classes is None else _member_key_server

    def _further_fields(self, intent):
        """The request fields of a resolution under ``intent`` beyond the core fields: none."""
        return set()

    # The further intents of a subclass: the name of its method ``(request, binding, owner, answer)`` by intent. The
    # core resolves a token only for the dispatch of a run and refuses every other intent.
    FURTHER_INTENTS = MappingProxyType({})

    def _retires_unheld(self, binding, owner):
        """Whether a token whose subject is no longer an active member may still be retired: never."""
        return False

    def _dispatch_checked(self, binding):
        """Refuse a binding that never serves a run: the core refuses none."""

    def _release_admitted(self, owner, binding, active):
        """Whether the active grant may be released to the run now: always."""
        return True

    def handle(self, request, uid):
        if uid != self.custody_uid or not isinstance(request, dict):
            raise ProviderDenied('Grant custody authority caller denied.')
        operation = request.get('operation')
        expected = {'operation', 'binding'} | ({'dispatch', 'intent'} if operation == 'resolve' else set())
        if operation == 'resolve':
            expected |= self._further_fields(request.get('intent'))
        if set(request) != expected or operation not in ('create', 'retire', 'resolve'):
            raise ProviderDenied('Invalid grant custody authority request.')
        binding = binding_checked(request['binding'], 'delegated-token')
        owner = binding['owner']
        if self.mcp_keys_only and not self._key_server(owner, binding['provider'], operation):
            raise ProviderDenied('Grant provider is not a server that takes a member key.')
        if not _membership_exists(owner) and not (operation == 'retire' and self._retires_unheld(binding, owner)):
            raise ProviderDenied('Grant subject unknown.')
        answer = {'operation': operation, 'subject': owner['subject'], 'grant_version': binding['grant_version']}
        if operation != 'resolve':
            return answer
        if request['intent'] != 'dispatch':
            intent = request['intent']
            method = self.FURTHER_INTENTS.get(intent) if isinstance(intent, str) else None
            if method is None:
                raise ProviderDenied('Unsupported grant custody intent.')
            return getattr(self, method)(request, binding, owner, answer)
        self._dispatch_checked(binding)
        row = self.dispatches.active(request['dispatch'])
        if row is None or {key: row['owner'][key] for key in ('tenant', 'subject')} != owner:
            raise ProviderDenied('No active dispatch for this subject.')
        active = _active_grant(owner, binding['provider'], binding['grant_version'])
        if active is None or not self._release_admitted(owner, binding, active):
            raise ProviderDenied('Grant version is not active.')
        return {**answer, 'dispatch': row['dispatch'], 'generation': row['generation']}


def authority_additions(dispatches):
    """The further actions and ``proxy`` request fields of the connector authority that an extension's grant classes
    give, as the keywords of ``workspaces.connector_host.ConnectorAuthority``. The open edition has no such grant
    class, so it gives none, and the authority refuses any other action or request field (docs/editions.md)."""
    classes = _grant_classes()
    return {} if classes is None else classes.authority_additions(dispatches)


def proxy_callback(dispatches):
    """The route proxy's authority question of ADR 0230 over the admission store.

    Given the owner and generation the gateway bound, answer the current admitted
    bot dispatch and the subject's active grant for the grant class, or None.
    The answer's grant names its handle and version. An extension's grant classes answer the grant of their own
    requests from the subject's active grants, the scope and the further fields of the request (``proxy_grant``),
    and add the further fields of the answer's grant (``grant_answer``, docs/editions.md); the open edition has
    none, so it answers the newest grant and no request with a further field. A null grant class, for an MCP server
    that needs no credential, answers the dispatch alone.
    Application guard.
    """
    classes = _grant_classes()

    def proxy_authority(owner, generation, grant_class, scope, dispatch=None, turn=None, **fields):
        # ADR 0263: a host call has no computer, so it names an active dispatch of this owner.
        # ADR 0300: a guest request names its turn when several turns run in its generation.
        row = dispatches.current(owner, generation, turn) if dispatch is None else dispatches.active(dispatch)
        if row is None or dispatch is not None and row['owner'] != owner:
            return None
        # ADR 0260 section 6: the proxy refuses a write of a read-only dispatch.
        read_only = {'read_only': True} if row.get('read_only') is True else {}
        if grant_class is None:
            return {'dispatch': row['dispatch'], 'grant': None, **read_only}
        if classes is None and not _open_member_key_server(owner, grant_class, 'resolve'):
            # With no grant class of an extension, a grant class is the company's MCP server that takes a
            # member key, as the open custody authority checks too. Every other grant class, and each built-in
            # provider (R3-W4), answers no grant.
            return None
        grants = _active_grants(owner, grant_class)
        if classes is not None:
            grant = classes.proxy_grant(owner, grant_class, scope, grants, **fields)
        elif fields:
            return None
        else:
            grant = grants[-1] if grants else None
        if grant is None:
            return None
        return {'dispatch': row['dispatch'], **read_only,
                'grant': {'handle': str(grant.handle), 'grant_version': grant.grant_version,
                          **({} if classes is None else classes.grant_answer(grant))}}
    return proxy_authority


def dispatch_callbacks(dispatches):
    """The connector service's two authority questions over the admission store.

    A read is authorized when the dispatch is the admitted bot run for exactly this
    owner and the subject holds an active grant. Revocation through the connector
    service is authorized only for a grant whose revocation the control plane recorded first, which an extension's
    grant classes answer (ADR 0035 amendment 2026-10-21); the open edition authorizes none. This is an application
    guard; the service's peer-credential check stays the boundary.
    """
    classes = _grant_classes()

    def dispatch_active(owner, dispatch, capability):
        write = capability.startswith(WRITE_CAPABILITY)
        if not capability.startswith(READ_CAPABILITY) and not write:
            return False
        row = dispatches.active(dispatch)
        if row is None or row['owner'] != owner or write and row.get('read_only') is True:
            return False
        # A remote MCP connector (ADR 0077) resolves its credential, when its registration needs one, through
        # custody's own authority.
        operation = capability[len(WRITE_CAPABILITY if write else READ_CAPABILITY):]
        # docs/editions.md: the reads of the connector kinds that have a service of their own, from their
        # manifests. A fail-closed refusal of the stored source family values: no write of these families runs here,
        # and a read of one runs only when a kind with its own service reads it.
        from .connector_manifest import manifests
        reads = {name for manifest in manifests().values() for name in manifest['operations']}
        if operation.split('.', 1)[0] in STORED_FAMILIES and (write or not reads):
            return False
        if not write and operation in reads:
            # Note: only an extension's grant classes answer such a read (its grant and scope rule); without
            # them it is refused.
            return classes is not None and classes.read_allowed(owner, operation) is True
        if write:
            # The amendment of ADR 0127: an approved MCP tool write is a
            # connector write, which operator lockdown and a company profile
            # with connector writes off deny, as they deny every connector write.
            return _writes_permitted(owner)
        return True

    def revocation_allowed(owner, request, grant):
        # The service's provider is not in the question; the recorded row names it.
        return classes is not None and classes.revocation_allowed(owner, request, grant)
    return dispatch_active, revocation_allowed


def lookup_question(request):
    """The checked owner, provider and grant classes of a lookup question about one owner's grants of one provider:
    the open ``grant`` question, or an extension's further action of the same shape (``lookup_actions``)."""
    if set(request) - {'provider'} != {'action', 'owner'}:
        raise ProviderDenied('Invalid grant lookup request.')
    owner = request['owner']
    if not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}:
        raise ProviderDenied('Invalid grant lookup owner.')
    owner = {key: _uuid(owner[key], 'owner') for key in owner}
    # A request that names no provider asks for the default grant class of an extension; the open edition has
    # none and refuses it.
    classes = _grant_classes()
    provider = request.get('provider', None if classes is None else classes.LOOKUP_PROVIDER)
    if not isinstance(provider, str) or TOKEN_PROVIDER.fullmatch(provider) is None:
        raise ProviderDenied('Invalid grant lookup provider.')
    return owner, provider, classes


class GrantLookup:
    """Which grant a new dispatch binds: ``grant`` answers the subject's newest active grant for the provider (or
    none). An extension's authority services add further actions."""

    def __init__(self, allowed_uid=0, actions=None):
        self.allowed_uid = allowed_uid
        # The further actions of the extension's authority services, by action (``lookup_actions``); the open
        # authority has none.
        self.actions = dict(actions or {})

    def handle(self, request, uid):
        if uid != self.allowed_uid or not isinstance(request, dict):
            raise ProviderDenied('Grant lookup caller denied.')
        if request.get('action') == 'ping' and set(request) == {'action'}:
            return True
        if request.get('action') in self.actions:
            return self.actions[request['action']](request)
        if request.get('action') != 'grant':
            raise ProviderDenied('Invalid grant lookup request.')
        owner, provider, classes = lookup_question(request)
        if classes is None:
            from .secret_store import REFUSED_TOKEN_PROVIDERS
            if provider in REFUSED_TOKEN_PROVIDERS:
                # R3-W4: with no grant class of an extension, a built-in provider's stored grant appears not to
                # exist, so a company MCP server with its label offers no tool and the other connections still do.
                return None
        grant = _active_grant(owner, provider)
        if grant is None:
            return None
        return {'handle': str(grant.handle), 'grant_version': grant.grant_version}
