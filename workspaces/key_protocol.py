"""The key protocol of each key service and of the open secret store (docs/editions.md).

The key classes and their binding profiles, the reasons of each key use, and the request checks of the
model, review, admin and site login key requests. The open secret store (``workspaces.secret_store``,
decision 4a) and a key service of an extension check their requests with these. These are application guards:
they check the shape of a request, and the service that holds the key is the boundary.

``EXTENSION`` is the value of the secret store extension point, read when this module loads, so a key service
has it before it drops privileges. Its members ``key_classes()`` and ``key_calls()`` give the key classes that an
extension adds (``PLUGIN_KEY_CLASSES``) and the further calls and request fields of a key client
(``FURTHER_CALL_BASES``); the registry refuses a value without them.
The open edition has no value, so it has no such class, call or field: a binding of a class that is not in
``KEY_BINDING_PROFILES`` refuses, and each further call or request field of a key source refuses (``ProviderDenied``).
This module checks the key classes of an extension when it loads (:func:`extension_key_classes`), before a
service drops privileges: a class that is not well formed refuses the start (``EditionRefused``).
"""
import re
from uuid import UUID

from .edition import EditionRefused
from .extensions import NOT_OFFERED, provider
from .errors import ProviderDenied
# A keyless provider (SearXNG) has no stored key.
from .web_search_contract import KEYED_PROVIDERS as SEARCH_PROVIDERS
from .model_protocol import MAX_ROUNDS
from .sign_in_seed_contract import CODE_DIGITS, SECRET_FIELDS, SIGN_IN_REASON

# The value of the secret store extension point, or None in the open edition. The registry checks that it has
# each member that its entry names, so a value of a different interface refuses here (``EditionRefused``).
EXTENSION = provider('secret_store')


def extension_member(name, default):
    """What the member ``name`` of the extension point value gives, or ``default`` in the open edition, which has
    no value. This module calls ``key_classes`` and ``key_calls`` when it loads. The entry of the extension point
    names them, so the registry refuses a value that lacks one; a value whose entry does not name them and that
    lacks one refuses here in the same way, so the process does not start."""
    if EXTENSION is None:
        return default
    member = getattr(EXTENSION, name, None)
    if not callable(member):
        raise EditionRefused('The secret_store provider lacks a member of its extension point.')
    return member()


TOKEN_PROVIDER = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
TOKEN_LIMIT = 4096
# `openai` is the OpenAI-compatible bearer (vLLM and compatible servers);
# `openai-api` is the OpenAI API key (ADR 0076 amendment 2026-09-26).
MODEL_PROVIDERS = ("anthropic", "openai", "openai-api", "aws-bedrock")
# A model round's resolve (the model service, under an admitted dispatch) and
# the Models tab's Test (the registrar identity: the key is read inside the
# registry process to verify the model id and never leaves it, ADR 0076).
MODEL_KEY_REASONS = ("model.respond", "model.test")
# ADR 0305: one dictation clip of a member, transcribed by the registry process with the company's chosen key.
# Like `model.test` it has no dispatch and no round: the key store admits it to the tester identity (or the
# registrar where no tester runs), and the authority admits only the tenant's current binding.
SPEECH_KEY_REASON = "speech.transcribe"
# ADR 0305 slice 2: one part of a reply's speech text, spoken by the registry process with the company's chosen key.
# It has the same admission as `speech.transcribe`.
SPEECH_OUTPUT_KEY_REASON = "speech.speak"
# The reasons of a key read with no dispatch for the registry process.
REGISTRY_KEY_REASONS = ("model.test", SPEECH_KEY_REASON, SPEECH_OUTPUT_KEY_REASON)
# ADR 0045 amendment 2026-10-02: the independent reviewer resolves the
# tenant's current key for one admitted review of that tenant's run. Only the
# reviewer identity may present this reason, and it may present no other.
REVIEW_KEY_REASON = "review.respond"
REVIEW_ROUND_FIELDS = ("dispatch", "generation", "request", "round", "tool_call", "review", "reason")
# ADR 0015 administrative round section, 2026-10-12: the administrative round
# service resolves the tenant's current key for one control-plane-issued round
# with no dispatch. Only its identity may present this reason, and it may
# present no other.
ADMIN_KEY_REASON = "admin.respond"
ADMIN_ROUND_FIELDS = ("task", "round", "reason")
ADMIN_TASK = re.compile(r"[A-Za-z0-9_-]{20,64}\Z")


def admin_round_checked(request):
    """The closed administrative binding: the task and its round."""
    task, round_number = request.get("task"), request.get("round")
    if (type(task) is not str or not ADMIN_TASK.match(task)
            or type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS
            or request.get("reason") != ADMIN_KEY_REASON):
        raise ProviderDenied("Invalid administrative key authority.")
    return {"task": task, "round": round_number, "reason": ADMIN_KEY_REASON}


def review_round_checked(request):
    """The closed review binding: tenant run, dispatch, request, round, tool
    call and review request digest. A round and a tool call are null for a
    reviewed action that no model round proposed (browser, connector)."""
    try:
        dispatch = str(UUID(request["dispatch"]))
        request_id = str(UUID(request["request"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ProviderDenied("Invalid review key authority.") from None
    round_number, call, review = request["round"], request["tool_call"], request["review"]
    if (dispatch != request["dispatch"] or request_id != request["request"]
            or type(request["generation"]) is not int or request["generation"] < 1
            or not (round_number is None
                    or (type(round_number) is int and 1 <= round_number <= MAX_ROUNDS))
            or not (call is None or (type(call) is str and call
                                     and len(call.encode("utf-8", "surrogatepass")) <= 256))
            or type(review) is not str or len(review) != 64
            or any(c not in "0123456789abcdef" for c in review)
            or request["reason"] != REVIEW_KEY_REASON):
        raise ProviderDenied("Invalid review key authority.")
    return {field: request[field] for field in REVIEW_ROUND_FIELDS}
# docs/editions.md: the key classes that an extension adds, by name. Each gives ``PROFILE``,
# ``binding_checked(binding)`` (the checks of a binding beyond its profile) and ``request_fields(req, action, uid,
# resolver_uid)`` (the closed request; it returns the authority fields). The open edition has none, so its key
# protocol refuses such a binding as an unsupported class.
# A class may also give these members, and a class without one gets the default:
# - ``INSTANCE = False``: no key service has this class; the service of another class keeps its bindings.
# - ``AUTHORITY_HANDLE = False``: the authority request does not name the handle.
# - ``SECRET_LIMIT`` and ``REQUEST_LIMIT``: the byte limits of a supplied value and of a request line, each an
#   integer from 1 to its ceiling.
# - ``RETIRE_ABSENT = True``: the retirement of a handle that has no record answers as retired.
# - ``key_transform(transform)``: the key transform that the service of this class uses in place of ``transform``.
# - ``KEY_BYTES``: the length of the key that the service of this class makes, an integer from 1 to
#   ``KEY_BYTES_CEILING``; without it, the service keeps only supplied values.
# - ``REGISTRAR = True``: a registrar identity may create and retire this class. A class without it admits no
#   registrar (fail closed).
# An extension checks the further members of its own classes when it gives them: each source of its key classes
# must go through its own check, or such a member goes unchecked.
CORE_KEY_CLASSES = ("workspace-key", "conversation-key", "delegated-token",
                    "model-provider-key", "search-provider-key", "site-login")
# The ceilings of ``SECRET_LIMIT`` and ``REQUEST_LIMIT``: the largest value that a key service has had.
SECRET_LIMIT_CEILING = 65536
REQUEST_LIMIT_CEILING = 131072
# The floor and the ceiling of ``KEY_BYTES``: the shortest and the longest key that a key service makes.
KEY_BYTES_FLOOR = 16
KEY_BYTES_CEILING = 64


def extension_key_classes(classes):
    """The key classes of an extension, checked. A class with the name of a core class, without a required
    member, or with a member of the wrong type or outside its limits refuses (``EditionRefused``): this module
    then does not load, so no key service starts with such a class. It never changes or drops a value.
    This is an application guard on installed host code, not a security boundary."""
    def refuse(name, reason):
        raise EditionRefused(f'The key class {name!r} of an extension is not valid: {reason}.')
    if type(classes) is not dict:
        raise EditionRefused('The key classes of an extension are not a table by name.')
    for name, key_class in classes.items():
        if type(name) is not str or not name:
            refuse(name, 'its name is not text')
        if getattr(key_class, 'NAME', None) != name:
            refuse(name, 'its NAME is not its name in the table')
        if name in CORE_KEY_CLASSES:
            refuse(name, 'a core key class has this name')
        profile = getattr(key_class, 'PROFILE', None)
        if (type(profile) is not tuple or len(profile) != 3 or type(profile[0]) is not set or not profile[0]
                or any(type(owner) is not str for owner in profile[0]) or type(profile[1]) is not str
                or type(profile[2]) is not tuple or any(type(extra) is not str for extra in profile[2])):
            refuse(name, 'PROFILE is not (owner names, version name, further names)')
        for member in ('binding_checked', 'request_fields'):
            if not callable(getattr(key_class, member, None)):
                refuse(name, f'{member} is not a call')
        for member in ('INSTANCE', 'AUTHORITY_HANDLE', 'RETIRE_ABSENT', 'REGISTRAR'):
            if hasattr(key_class, member) and type(getattr(key_class, member)) is not bool:
                refuse(name, f'{member} is not true or false')
        for member, floor, ceiling in (('SECRET_LIMIT', 1, SECRET_LIMIT_CEILING),
                                       ('REQUEST_LIMIT', 1, REQUEST_LIMIT_CEILING),
                                       ('KEY_BYTES', KEY_BYTES_FLOOR, KEY_BYTES_CEILING)):
            if hasattr(key_class, member):
                value = getattr(key_class, member)
                if type(value) is not int or not floor <= value <= ceiling:
                    refuse(name, f'{member} is not an integer from {floor} to {ceiling}')
        if hasattr(key_class, 'key_transform') and not callable(key_class.key_transform):
            refuse(name, 'key_transform is not a call')
    return classes


PLUGIN_KEY_CLASSES = extension_key_classes(extension_member('key_classes', {}))
# The further item fields of the `site-login` class that an extension gives (``item_fields()``): ``FIELDS``, the
# further secret fields, ``SEED_REASONS``, the further reasons of a seed read, ``request_names(reason, field, uid,
# resolver_uid)``, the authority fields of a resolve for another reason or None, and the ``authority_names(reason)``
# and ``authority_resolve(...)`` of the key authority (``workspaces.sign_in_seed_authority``). The open edition has
# none, so a binding of another field and a resolve for another reason refuse.
ITEM_FIELD_CALLS = ('request_names', 'authority_names', 'authority_resolve')


def item_fields(value):
    """The ``item_fields`` value, or None in the open edition. A value without a tuple of names in ``FIELDS`` and
    ``SEED_REASONS`` or without one of the calls refuses (``EditionRefused``), so the process does not start."""
    if value is None:
        return None
    if (any(type(names) is not tuple or not all(type(name) is str for name in names)
            for names in (getattr(value, 'FIELDS', None), getattr(value, 'SEED_REASONS', None)))
            or not all(callable(getattr(value, name, None)) for name in ITEM_FIELD_CALLS)):
        raise EditionRefused('The item_fields member of the secret_store provider is not valid.')
    return value


ITEM_FIELDS = item_fields(extension_member('item_fields', None))
# The reasons for which the registrar identity reads a seed of the `site-login` class for the item owner's own
# request: the sign-in code check of ADR 0245, with the reasons of an extension (``ITEM_FIELDS.SEED_REASONS``).
SEED_REASONS = (SIGN_IN_REASON, *(() if ITEM_FIELDS is None else ITEM_FIELDS.SEED_REASONS))
KEY_CLASSES = (*CORE_KEY_CLASSES,
               *(name for name, key_class in PLUGIN_KEY_CLASSES.items() if getattr(key_class, 'INSTANCE', True)))
KEY_BINDING_PROFILES = {
    "workspace-key": ({"tenant", "subject", "workspace"}, "disk_generation", ()),
    "conversation-key": ({"tenant", "subject"}, "key_version", ()),
    "delegated-token": ({"tenant", "subject"}, "grant_version", ("provider",)),
    "model-provider-key": ({"tenant"}, "key_version",
                           ("provider", "provider_workspace", "key_id")),
    "search-provider-key": ({"tenant"}, "key_version", ("provider", "key_id")),
    # ADR 0239: one secret of one member's site-login item (``ITEM_FIELDS``); the open field is `seed`.
    "site-login": ({"tenant", "subject"}, "key_version", ("item", "field")),
    **{name: key_class.PROFILE for name, key_class in PLUGIN_KEY_CLASSES.items()},
}


# ADR 0015 amendment 2026-10-24 (ADR 0080): a company's web search key. The
# connector service alone resolves it, for one call (`web.search`) or for a
# key test it runs itself (`web.search.test`). The control plane's registrar
# identity only creates and retires it, and never reads a search key.
SEARCH_KEY_REASON = "web.search"
SEARCH_KEY_TEST_REASON = "web.search.test"


def site_login_request(req, binding, action, uid, resolver_uid):
    """ADR 0239: the closed site-login request; returns the authority fields.

    The registrar (web) identity creates and retires, and reads only the code
    of a seed for the item owner's own request. A resolve for another reason
    is of an extension (``ITEM_FIELDS``); the open edition refuses it.
    """
    expected = {"action", "handle", "binding"}
    fields = {}
    if action == "create":
        expected.add("secret")
    elif action == "resolve":
        reason = req.get("reason")
        names = (("request",) if reason in SEED_REASONS and uid != resolver_uid
                 and binding["field"] == "seed" else None if ITEM_FIELDS is None
                 else ITEM_FIELDS.request_names(reason, binding["field"], uid, resolver_uid))
        if names is None:
            raise ProviderDenied("Invalid site login operation.")
        expected |= {"reason", *names}
        if reason == SIGN_IN_REASON:
            # ADR 0245: the code and the step stay here; the authority and audit never see them.
            code, after = req.get("code"), req.get("after")
            if (type(code) is not str or len(code) != CODE_DIGITS or not code.isascii() or not code.isdigit()
                    or type(after) is not int or after < -1):
                raise ProviderDenied("Invalid site login authority.")
            expected |= {"code", "after"}
        fields["reason"] = reason
        for name in names:
            try:
                value = str(UUID(req[name]))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise ProviderDenied("Invalid site login authority.") from None
            if value != req[name]:
                raise ProviderDenied("Invalid site login authority.")
            fields[name] = value
    if set(req) != expected:
        raise ProviderDenied("Invalid site login operation.")
    return fields


def binding_checked(binding, key_class="workspace-key"):
    if key_class not in KEY_BINDING_PROFILES:
        raise ProviderDenied("Unsupported key class.")
    owners, version, extra = KEY_BINDING_PROFILES[key_class]
    if (not isinstance(binding, dict) or set(binding) != {"class", "owner", version, *extra}
            or binding["class"] != key_class):
        raise ProviderDenied("Unsupported key class.")
    if key_class == "delegated-token" and (not isinstance(binding["provider"], str)
                                           or TOKEN_PROVIDER.fullmatch(binding["provider"]) is None):
        raise ProviderDenied("Unsupported token provider.")
    if key_class == "model-provider-key":
        if binding["provider"] not in MODEL_PROVIDERS:
            raise ProviderDenied("Unsupported model provider.")
        for field in ("provider_workspace", "key_id"):
            if (not isinstance(binding[field], str) or not binding[field]
                    or len(binding[field].encode("utf-8")) > 256):
                raise ProviderDenied("Invalid model-provider key binding.")
    if key_class == "search-provider-key":
        if binding["provider"] not in SEARCH_PROVIDERS:
            raise ProviderDenied("Unsupported search provider.")
        try:
            if not isinstance(binding["key_id"], str) or str(UUID(binding["key_id"])) != binding["key_id"]:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid search key binding.") from None
    if key_class in PLUGIN_KEY_CLASSES:
        PLUGIN_KEY_CLASSES[key_class].binding_checked(binding)
    if key_class == "site-login":
        try:
            if not isinstance(binding["item"], str) or str(UUID(binding["item"])) != binding["item"]:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid site login binding.") from None
        if binding["field"] not in SECRET_FIELDS and (ITEM_FIELDS is None
                                                     or binding["field"] not in ITEM_FIELDS.FIELDS):
            raise ProviderDenied("Invalid site login binding.")
    if not isinstance(binding["owner"], dict) or set(binding["owner"]) != owners:
        raise ProviderDenied("Invalid owner.")
    for value in binding["owner"].values():
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid owner.") from None
    if type(binding[version]) is not int or binding[version] < 1:
        raise ProviderDenied("Invalid key generation.")
    return binding


class FurtherKeyCalls:
    """The calls and request fields of a key client that only an extension gives. Each call refuses here, before a
    socket, so a caller that handles ``ProviderDenied`` handles it. A base class of an extension (its
    ``key_calls()``) comes first and replaces them. The open key source of the disks and conversations
    (``workspaces.local_keys``) has the same refusals.
    The refused calls are the public calls of the extension's base classes (:func:`refused_further_calls`). Without
    such bases, each public name that the client does not have refuses when it is called.
    This is an application guard, not a security boundary."""

    def _not_offered(self, *args, **kwargs):
        raise ProviderDenied(NOT_OFFERED)

    def __getattr__(self, name):
        # Python calls this only for a name that the class and its bases do not have. A client with the call bases
        # of an extension raises the usual AttributeError, as before.
        if name.startswith('_') or FURTHER_CALL_BASES:
            return object.__getattribute__(self, name)  # the usual AttributeError
        return self._not_offered

    def _further_fields(self, action, further):
        """The request fields that the keyword options ``further`` of ``create``, ``resolve`` or ``retire`` give.
        This edition has none: each such option refuses before a socket, whatever its value."""
        if further:
            raise ProviderDenied(NOT_OFFERED)
        return {}


def extension_key_calls(bases):
    """The base classes that an extension gives its key client, checked like its key classes."""
    if type(bases) is not tuple or any(not isinstance(base, type) for base in bases):
        raise EditionRefused('The key client calls of an extension are not a tuple of classes.')
    return bases


def refused_further_calls(bases):
    """Give ``FurtherKeyCalls`` a refusing call for each public call of the extension's base classes, so a key source
    without the extension (``workspaces.local_keys``) refuses it."""
    for base in bases:
        for name, value in vars(base).items():
            if not name.startswith('_') and callable(value) and name not in vars(FurtherKeyCalls):
                setattr(FurtherKeyCalls, name, FurtherKeyCalls._not_offered)
    return bases


# The key client bases of an extension (``key_calls()``), or none in the open edition. The open key source of the
# disks (``workspaces.local_keys``) refuses each of their public calls (:func:`refused_further_calls`).
FURTHER_CALL_BASES = refused_further_calls(extension_key_calls(extension_member('key_calls', ())))
