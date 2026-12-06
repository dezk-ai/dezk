"""The key service core (docs/editions.md).

``KeyServiceCore`` checks each key request: the closed request shape, the key binding, the caller
role on the kernel peer credentials and the authority answer. It calls the audit, the key
transform and the key records that its caller gives it. The open secret store
(``workspaces.secret_store``, decision 4a) gives it an audit stand-in that keeps no record, a
transform that keeps the value as it is and a store of files.

A subclass can fill the hooks of this core (:attr:`EFFECTS`, :attr:`FURTHER_ACTIONS` and the methods
below them). Each hook refuses or adds nothing here.
A key class that an extension adds (``key_protocol.PLUGIN_KEY_CLASSES``) gives its own request fields, byte limits
and key transform. This core refuses a class that it does not know.
A delegated token here is read only for the dispatch of a run.
The request checks are application guards.
This module does not start a service.
"""

import base64
from contextlib import ExitStack
from types import MappingProxyType
import binascii
import os
import time
from uuid import UUID

from .firecracker import ProviderDenied
from .synchronized import LeafLock
from .model_protocol import MAX_ROUNDS
from .service_rpc import canonical
from .key_protocol import (
    ADMIN_KEY_REASON, ADMIN_ROUND_FIELDS, KEY_CLASSES, MODEL_KEY_REASONS, REGISTRY_KEY_REASONS,
    REVIEW_KEY_REASON, REVIEW_ROUND_FIELDS, SEARCH_KEY_REASON, SEARCH_KEY_TEST_REASON,
    PLUGIN_KEY_CLASSES, SEED_REASONS, TOKEN_LIMIT, admin_round_checked, binding_checked,
    review_round_checked, site_login_request)


# A dispatch record renews while a key is released: the next link of the
# same run carries a new sequence, issue and expiry, and the node reader's
# revision marks move with the document. The authority a key release binds
# to is the run and its immutable binding, not the link (two releases on
# iteration 53, 2026-09-19: "Authority changed during unwrap" and "before
# key release" with nothing but a renewal between the two reads).
RENEWAL_FIELDS = frozenset({'sequence', 'issued_at', 'expires_at', 'node_revision',
                            'eligibility_revision', 'manifest_revision', 'restriction_hwm'})


def same_authority(current, previous):
    if current == previous:
        return True
    if not (isinstance(current, dict) and isinstance(previous, dict)):
        return False
    # A signed record carries its fields under 'payload'; the authority of an
    # agent run is the record's fields themselves (owner, run, sequence…).
    now, then = current.get('payload', current), previous.get('payload', previous)
    if not (isinstance(now, dict) and isinstance(then, dict)) or set(now) != set(then):
        return False
    return all(now[key] == then[key] for key in now if key not in RENEWAL_FIELDS)


# The state fields of each key store. The store of a subclass can keep a further state
# (:meth:`KeyServiceCore._store_bound`, :meth:`KeyServiceCore.audit_current`).
STORE_STATE = frozenset({'identity', 'key_class'})


class AuditReservation:
    """The audit event of one key request (docs/editions.md).

    The core reserves it before it checks the request and finishes it with the exact outcome. The core gives the
    evidence of each outcome, which this reservation does not keep; a subclass can keep a further record of the
    request (:meth:`KeyServiceCore._reserve`).
    """

    def __init__(self, service, metadata):
        self.service = service
        self.event = service.audit({"action": "reserve", "metadata": metadata})

    def bound(self, binding):
        """The checked binding of the request. This reservation keeps none."""

    def start(self):
        """The key effect of the request starts. This reservation keeps no further record."""

    def finish(self, outcome, **evidence):
        self.service.audit({"action": "finish", "event": self.event, "outcome": outcome})

    def abandon(self, **evidence):
        """The request stops before its outcome."""
        self.finish("denied", **evidence)


class KeyServiceCore:
    # The byte limit of a supplied value, and whether the retirement of a handle that has no record answers as
    # retired. A key class of an extension can give its own (``SECRET_LIMIT``, ``RETIRE_ABSENT``).
    secret_limit = TOKEN_LIMIT
    retire_absent = False
    # The core key classes whose closed request shapes this core checks; the key classes of an extension come beside
    # them. A subclass can serve a further core class with its own shape checks (:meth:`_closed_shape`).
    INSTANCE_CLASSES = ("delegated-token", "model-provider-key", "search-provider-key", "site-login")
    # The length of the key that the service of a class makes, by class. This core makes no key: its classes keep
    # supplied values. A key class of an extension gives its own (``KEY_BYTES``).
    KEY_BYTES = MappingProxyType({})

    def __init__(self, path, audit, authority, kms, allowed_uid=0, initialize=False, *,
                 key_class=None, registrar_uid=None, reviewer_uid=None,
                 admin_uid=None, tester_uid=None, records=None):
        # ``path`` is only the configured locator. Keys live in the selected,
        # explicitly enrolled records; no key service opens or creates a SQLite store.
        if records is None or initialize:
            raise ProviderDenied('Current custody requires an explicitly enrolled store.')
        if key_class not in KEY_CLASSES or key_class not in (*self.INSTANCE_CLASSES, *PLUGIN_KEY_CLASSES):
            raise ProviderDenied("Unsupported custody profile.")
        self.key_class = key_class
        self._profile_checked()
        # ADR 0070: the control plane registers and retires a tenant's model
        # key from the page under its own identity; ADR 0076 lets the same
        # identity read the key for a Test (reason `model.test`) where no
        # separate tester is configured. It never resolves a key for a model round. Other admitted registrar classes
        # allow create and retire only. This is an application guard on the caller's
        # kernel peer credentials, like the resolver identity.
        registrar_classes = ("model-provider-key", "search-provider-key", "delegated-token", "site-login",
                             *(name for name, plugin in PLUGIN_KEY_CLASSES.items() if getattr(plugin, 'REGISTRAR', False)))
        if registrar_uid is not None and (key_class not in registrar_classes or type(registrar_uid) is not int
                                          or registrar_uid < 0 or registrar_uid == allowed_uid):
            raise ProviderDenied("Invalid custody registrar identity.")
        # docs/editions.md: a key class of an extension can give its own key transform and byte limits; the
        # request handler of ``service_rpc`` reads ``request_limit``. The open edition has no such class.
        plugin = PLUGIN_KEY_CLASSES.get(key_class)
        if hasattr(plugin, 'key_transform'):
            kms = plugin.key_transform(kms)
        if hasattr(plugin, 'REQUEST_LIMIT'):
            self.request_limit = plugin.REQUEST_LIMIT
        if hasattr(plugin, 'SECRET_LIMIT'):
            self.secret_limit = plugin.SECRET_LIMIT
        if getattr(plugin, 'RETIRE_ABSENT', False):
            self.retire_absent = True
        self.registrar_uid = registrar_uid
        self._instance_roles_checked(allowed_uid, registrar_uid)
        if tester_uid is not None and (key_class != 'model-provider-key'
                or type(tester_uid) is not int or not 0 < tester_uid < 2**32-1
                or tester_uid in (allowed_uid, registrar_uid, reviewer_uid)):
            # ADR 0068 amendment 2026-11-02: the broker domain runs the admin round and the
            # model-selection registry under one account, so the tester may be the admin identity.
            # Each reason stays bound to its role below.
            raise ProviderDenied('Invalid custody test identity.')
        self.tester_uid = tester_uid
        # ADR 0045 amendment 2026-10-02: the independent reviewer's own
        # identity, which may resolve only for reason `review.respond`.
        if reviewer_uid is not None and (key_class != "model-provider-key" or type(reviewer_uid) is not int
                                         or reviewer_uid < 0
                                         or reviewer_uid in (allowed_uid, registrar_uid)):
            raise ProviderDenied("Invalid custody reviewer identity.")
        self.reviewer_uid = reviewer_uid
        # ADR 0015 administrative round section: the administrative round
        # service's own identity, which may resolve only for `admin.respond`.
        if admin_uid is not None and (key_class != "model-provider-key" or type(admin_uid) is not int
                                      or admin_uid < 0
                                      or admin_uid in (allowed_uid, registrar_uid, reviewer_uid)):
            raise ProviderDenied("Invalid custody administrative identity.")
        self.admin_uid = admin_uid
        # Delegated tokens and model-provider keys are supplied by trusted provisioning flows and
        # variable length; only a key class of an extension with ``KEY_BYTES`` makes its keys here.
        self.key_bytes = self.KEY_BYTES.get(key_class, getattr(plugin, 'KEY_BYTES', None))
        self.db = None
        # ADR 0057: a pooled service's threads share this store; every read or
        # write of it, and the audit-sequence check, runs under this leaf lock.
        # Key transform, authority and audit calls run outside it and overlap.
        self.lock = LeafLock('custody-store')
        self.audit, self.authority, self.kms, self.allowed_uid = audit, authority, kms, allowed_uid
        self.records = records
        with self.lock, self.records.transaction(readonly=True):
            profile = self.records.state()
        if profile['key_class'] != self.key_class:
            raise ProviderDenied('Custody profile mismatch.')
        self._store_bound(profile)
        self.audit_current()

    # The hooks of a subclass. Here each one refuses or adds nothing.
    EFFECTS = ()
    # The key actions of a subclass beyond create, resolve and retire, by name. Each goes through the same checks
    # as them, and its value gives ``admitted(service, req, uid)``, ``request(service, req, binding)`` (the authority
    # request) and ``effect(service, req, binding, handle, old, authority_request, authority)`` (the result and
    # outcome). This core has none, so it refuses each other action as not admitted.
    FURTHER_ACTIONS = MappingProxyType({})

    def _profile_checked(self):
        """The checks of the profile options of a subclass, after the key class check. This core has none."""

    def _instance_roles_checked(self, allowed_uid, registrar_uid):
        """The checks of the further caller roles of a subclass instance, after the registrar check. This core has
        none: each request follows the roles of the instance key class."""

    def _instance_admitted(self, req, uid, action):
        """Whether a further caller role of a subclass admits the request (True or False), or None when the roles
        of the instance key class decide. This core has no further role."""
        return None

    def _class_resolver(self, binding):
        """The resolver identity of the key class of ``binding``: the instance resolver for the instance class.
        This core keeps no binding of another class."""
        return self.allowed_uid if self.key_class == binding["class"] else None

    def _token_intent(self, req, intent):
        """The further authority fields of a delegated-token resolve for ``intent``. This core reads a token only
        for the dispatch of a run."""
        if intent != "dispatch":
            raise ProviderDenied("Unsupported delegated-token intent.")
        return {}

    def _further_action(self, action):
        """The entry of an admitted further action. Only a subclass that admits an action of its table reaches this."""
        further = self.FURTHER_ACTIONS.get(action) if type(action) is str else None
        if further is None:
            raise ProviderDenied("Unsupported key action.")
        return further

    def _store_bound(self, profile):
        """This core keeps no further state of its key store, so a store that holds a further state refuses."""
        if any(value is not None for name, value in profile.items() if name not in STORE_STATE):
            raise ProviderDenied('This key store is not offered in this edition.')

    def _effect_class(self, req, action):
        """The key class of a binding that a subclass effect made, or None."""
        return None

    def _effect_fields(self, req, binding, action):
        """The further request fields and authority fields of a subclass effect key."""
        return (), {}

    def _reserve(self, req, uid, action, metadata):
        """The audit reservation of a request, before any check of it. A subclass can give a reservation that keeps
        a further record of the request: ``bound(binding)``, ``start()``, ``finish(outcome, **evidence)`` and
        ``abandon(**evidence)``, as :class:`AuditReservation` has them."""
        return AuditReservation(self, metadata)

    def _request_extension(self, req, action):
        """The further steps of a create, resolve or retire request of a subclass, or None. This core asks for it
        after the caller role check and before the binding check, and calls the ``shape``, ``authority``,
        ``retires_unknown`` and ``retiring`` steps of its value where :meth:`_answer` names them. This core has none.
        """
        return None

    def _closed_shape(self, req, action, effect_fields, further):
        """The closed request shape of a further core class of a subclass, after the binding check: ``effect_fields``
        are the fields of a subclass effect key, and ``further`` the fields of the request extension (None when the
        extension checks the whole shape itself). This core checks the shape of each of its classes below."""

    def _class_authority(self, req, action, authority_request):
        """The further authority fields of a further core class of a subclass, added to ``authority_request`` after
        the fields of the request extension and of a subclass effect. This core has none."""

    def _binding_class(self, req):
        """The class a request's binding is checked as: the instance class. A subclass may keep the bindings of
        another class."""
        return self.key_class

    def _admitted(self, req, uid, action):
        """The resolver keeps its authority checks; registrars cannot resolve
        except the existing model-key test. A separate tester can only test.
        """
        further = self._instance_admitted(req, uid, action)
        if further is not None:
            return further
        if action not in ("create", "resolve", "retire"):
            further = self.FURTHER_ACTIONS.get(action) if type(action) is str else None
            return further is not None and further.admitted(self, req, uid)
        if req.get("reason") == ADMIN_KEY_REASON:
            # Only the administrative round service presents `admin.respond`, and only to resolve.
            return action == "resolve" and self.admin_uid is not None and uid == self.admin_uid
        if req.get("reason") == REVIEW_KEY_REASON or (self.reviewer_uid is not None and uid == self.reviewer_uid):
            # Only the reviewer presents `review.respond`, and only to resolve.
            return (action == "resolve" and req.get("reason") == REVIEW_KEY_REASON
                    and self.reviewer_uid is not None and uid == self.reviewer_uid)
        if self.tester_uid is not None and uid == self.tester_uid:
            # The tester may also be the admin identity; it then has both reasons, nothing else.
            # ADR 0305: the tester also transcribes a dictation clip (`speech.transcribe`).
            return action == 'resolve' and req.get('reason') in REGISTRY_KEY_REASONS
        if self.admin_uid is not None and uid == self.admin_uid:
            return False
        if uid == self.allowed_uid:
            return True
        if self.registrar_uid is None or uid != self.registrar_uid:
            return False
        if action != "resolve":
            return True
        if self.key_class == "site-login":
            # ADR 0239: the web identity gets only the member's current code, never a secret.
            # ADR 0245: and the time step that a sign-in code matches.
            return req.get("reason") in SEED_REASONS
        # Where a separate tester runs the Test, the web identity reads no key at all.
        return (self.key_class == "model-provider-key" and req.get("reason") in REGISTRY_KEY_REASONS
                and self.tester_uid is None)

    def _supplied_secret(self, req):
        """A variable-length secret arrives from its trusted provisioning flow."""
        raw = _secret_bytes(req.get("secret"))
        if not 1 <= len(raw) <= self.secret_limit:
            raise ProviderDenied("Invalid supplied credential.")
        return req["secret"]

    def _secret_length_valid(self, value):
        length = len(_secret_bytes(value))
        if self.key_bytes is None:
            return 1 <= length <= self.secret_limit
        return length == self.key_bytes

    def _key(self, handle):
        with self.lock, self.records.transaction(readonly=True):
            row = self.records.key(handle)
            return None if row is None else (row['binding'], row['ciphertext'], row['retired'])

    def _store_key(self, handle, binding, ciphertext):
        with self.lock, self.records.transaction():
            self.records.insert_key(dict(handle=handle, binding=canonical(binding), ciphertext=ciphertext, retired=False))

    def _retire_key(self, handle):
        with self.lock, self.records.transaction():
            self.records.retire_key(handle)

    def audit_current(self):
        """The check of the key store before the service starts and around each request: its key class. A subclass
        can add further checks."""
        with self.lock, self.records.transaction(readonly=True):
            meta = self.records.state()
        # Original workspace databases predate class tagging; never reinterpret
        # an untagged database as another key class during restart/recovery.
        if meta['key_class'] != self.key_class:
            raise ProviderDenied("Custody profile mismatch.")

    def close(self):
        """Close the key store that this service owns."""
        with self.lock:
            self.records.close()

    def handle(self, req, uid):
        return self._handle(req, uid)

    def _handle(self, req, uid):
        # A serial server serialises complete requests; a pooled one (ADR 0057)
        # overlaps them, each request's audit chain ordered by its own event.
        self.audit_current()
        return self._answer(req, uid)

    def _answer(self, req, uid):
        if req.get("action") == "ping" and uid == self.allowed_uid:
            return True
        action = req.get("action")
        try:
            audit_handle = str(UUID(req.get("handle", "")))
        except (ValueError, TypeError, AttributeError):
            audit_handle = None
        audit_metadata = {"caller_uid": uid,
                          "action": action if action in ("create", "resolve", "retire", *self.FURTHER_ACTIONS,
                                                         *self.EFFECTS)
                          else "invalid",
                          "handle": audit_handle}
        reservation = self._reserve(req, uid, action, audit_metadata)
        event = reservation.event
        if action in self.EFFECTS and uid == self.allowed_uid:
            # A subclass effect closes its own reservation.
            return getattr(self, "_" + action)(req, reservation)
        finished = False
        guard = ExitStack()
        try:
            if not self._admitted(req, uid, action):
                raise ProviderDenied("Resolver denied.")
            extension = self._request_extension(req, action)
            binding = binding_checked(req["binding"], self._effect_class(req, action) or self._binding_class(req))
            reservation.bound(binding)
            handle = str(UUID(req["handle"]))
            authority_request = {"operation": action, "binding": binding}
            effect_fields, effect_authority = self._effect_fields(req, binding, action)
            further = () if extension is None else extension.shape(action)
            self._closed_shape(req, action, effect_fields, further)
            if extension is not None:
                authority_request.update(extension.authority(binding, handle))
            authority_request.update(effect_authority)
            self._class_authority(req, action, authority_request)
            if action not in ("create", "resolve", "retire"):
                authority_request = self._further_action(action).request(self, req, binding)
            if self.key_class == "delegated-token" and action == "resolve":
                # The authority service checks the active dispatch for this subject; a subclass can read a token
                # for a further intent (:meth:`_token_intent`).
                intent = req.get("intent", "dispatch")
                further = self._token_intent(req, intent)
                authority_request["dispatch"] = req.get("dispatch")
                authority_request["intent"] = intent
                authority_request.update(further)
            if self.key_class == "search-provider-key":
                # ADR 0080: the authority names the exact handle it admits.
                expected = {"action", "handle", "binding"}
                authority_request["handle"] = handle
                if action == "create":
                    expected.add("secret")
                elif action == "resolve":
                    reason = req.get("reason")
                    if uid != self.allowed_uid:
                        raise ProviderDenied("Invalid search key operation.")
                    if reason == SEARCH_KEY_TEST_REASON:
                        # A key test the connector service runs for one administrator request.
                        expected |= {"reason", "request", "member"}
                        try:
                            request_id, member = str(UUID(req["request"])), str(UUID(req["member"]))
                        except (KeyError, ValueError, TypeError, AttributeError):
                            raise ProviderDenied("Invalid search key authority.") from None
                        if request_id != req["request"] or member != req["member"]:
                            raise ProviderDenied("Invalid search key authority.")
                        authority_request.update(reason=reason, request=request_id, member=member)
                    elif reason == SEARCH_KEY_REASON:
                        expected |= {"reason", "dispatch", "subject"}
                        try:
                            dispatch, subject = str(UUID(req["dispatch"])), str(UUID(req["subject"]))
                        except (KeyError, ValueError, TypeError, AttributeError):
                            raise ProviderDenied("Invalid search key authority.") from None
                        if dispatch != req["dispatch"] or subject != req["subject"]:
                            raise ProviderDenied("Invalid search key authority.")
                        authority_request.update(reason=reason, dispatch=dispatch, subject=subject)
                    else:
                        raise ProviderDenied("Invalid search key operation.")
                if set(req) != expected:
                    raise ProviderDenied("Invalid search key operation.")
            if binding["class"] in PLUGIN_KEY_CLASSES:
                # docs/editions.md: the closed request of a key class of an extension; none in the open edition.
                plugin = PLUGIN_KEY_CLASSES[binding["class"]]
                if getattr(plugin, 'AUTHORITY_HANDLE', True):
                    authority_request["handle"] = handle
                authority_request.update(plugin.request_fields(req, action, uid, self._class_resolver(binding)))
            elif self.key_class == "site-login":
                authority_request["handle"] = handle
                authority_request.update(site_login_request(req, binding, action, uid, self.allowed_uid))
            if self.key_class == "model-provider-key":
                expected = {"action", "handle", "binding"}
                if action == "create":
                    expected.add("secret")
                elif action == "resolve" and req.get("reason") in REGISTRY_KEY_REASONS:
                    # ADR 0076: the Models tab's Test reads the key to verify
                    # the model id; no dispatch, no round. ADR 0305: a dictation
                    # clip reads it the same way. The authority still admits only
                    # the tenant's current binding.
                    expected.add("reason")
                    authority_request.update(reason=req["reason"])
                elif action == "resolve" and req.get("reason") == REVIEW_KEY_REASON:
                    # ADR 0045 amendment 2026-10-02: one admitted review.
                    expected |= set(REVIEW_ROUND_FIELDS)
                    if set(req) != expected:
                        raise ProviderDenied("Invalid model-provider key operation.")
                    authority_request.update(review_round_checked(req))
                elif action == "resolve" and req.get("reason") == ADMIN_KEY_REASON:
                    expected |= set(ADMIN_ROUND_FIELDS)
                    if set(req) != expected:
                        raise ProviderDenied("Invalid model-provider key operation.")
                    authority_request.update(admin_round_checked(req))
                elif action == "resolve":
                    expected |= {"dispatch", "generation", "request", "round", "reason"}
                    try:
                        dispatch = str(UUID(req["dispatch"]))
                        request_id = str(UUID(req["request"]))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        raise ProviderDenied("Invalid model-provider key authority.") from None
                    if (dispatch != req["dispatch"] or request_id != req["request"]
                            or type(req["generation"]) is not int or req["generation"] < 1
                            or type(req["round"]) is not int or not 1 <= req["round"] <= MAX_ROUNDS
                            or req["reason"] not in MODEL_KEY_REASONS):
                        raise ProviderDenied("Invalid model-provider key authority.")
                    authority_request.update(
                        dispatch=dispatch,
                        generation=req["generation"],
                        request=request_id,
                        round=req["round"],
                        reason=req["reason"],
                    )
                if set(req) != expected:
                    raise ProviderDenied("Invalid model-provider key operation.")
            authority = self.authority(authority_request)
            annotation = {"binding": binding, "authority": authority}
            if self.key_class == "model-provider-key" and action == "resolve":
                annotation["provider_round"] = {
                    field: authority_request[field]
                    for field in (*REVIEW_ROUND_FIELDS, "task")
                    if field in authority_request
                }
            self.audit({"action": "annotate", "event": event,
                        "metadata": annotation})
            old = self._key(handle)
            if old and old[0] != canonical(binding):
                raise ProviderDenied("Wrong binding.")
            retired = self.audit({"action": "retired", "handle": handle}) or bool(old and old[2])
            if retired and action != "retire":
                raise ProviderDenied("Retired handle.")
            if action == "create":
                if old is None:
                    secret = self._supplied_secret(req) if self.key_bytes is None else \
                        base64.b64encode(os.urandom(self.key_bytes)).decode()
                    try:
                        reservation.start()
                        ciphertext = self.kms.transform("encrypt", binding, handle, secret)
                    finally:
                        del secret
                    if self.authority(authority_request) != authority:
                        raise ProviderDenied("Authority changed.")
                    self._store_key(handle, binding, ciphertext)
                result, outcome = {"handle": handle, "binding": binding}, "created"
            elif old is None and action == 'retire' and self.retire_absent:
                result,outcome={'retired':True},'retired'
            elif old is None and not (action == 'retire' and extension is not None
                                      and extension.retires_unknown(authority_request)):
                raise ProviderDenied("Unknown handle.")
            elif action not in ("resolve", "retire"):
                result, outcome = self._further_action(action).effect(self, req, binding, handle, old,
                                                                      authority_request, authority)
            elif action == "retire":
                after = None if extension is None else extension.retiring(
                    binding, handle, old, retired, authority_request, authority, event, guard)
                # The audit sink receives the tombstone before the local projection.
                reservation.start()
                reservation.finish("retired", action=action, binding=binding, handle=handle)
                finished = True
                self._retire_key(handle)
                if after is not None:
                    after()
                result, outcome = None, "retired"
            else:
                reservation.start()
                result = self.kms.transform("decrypt", binding, handle, old[1])
                if not self._secret_length_valid(result):
                    raise ProviderDenied("Invalid resolved key.")
                if binding["class"] == "site-login" and binding["field"] == "seed":
                    # ADR 0239: a seed never leaves the key service; only its current code does.
                    from .sign_in_seed_contract import SIGN_IN_REASON, matched_step, totp
                    try:
                        seed = base64.b64decode(result, validate=True)
                        if req.get("reason") == SIGN_IN_REASON:
                            answer = {"step": matched_step(seed, req["code"], req["after"], time.time())}
                        else:
                            code, remaining = totp(seed, time.time())
                            answer = {"code": code, "remaining": remaining}
                    except ValueError:
                        raise ProviderDenied("Invalid resolved key.") from None
                    finally:
                        del result
                    result = answer
                if not same_authority(self.authority(authority_request), authority):
                    raise ProviderDenied("Authority changed during unwrap.")
                if self.audit({"action": "retired", "handle": handle}):
                    raise ProviderDenied("Handle retired during unwrap.")
                outcome = "unwrapped"
            if not finished:
                reservation.finish(outcome, action=action, binding=binding, handle=handle)
                finished = True
            self.audit_current()
            if action == "resolve" and not same_authority(self.authority(authority_request), authority):
                raise ProviderDenied("Authority changed before key release.")
            return result
        finally:
            guard.close()
            if not finished:
                reservation.abandon(action=action, handle=audit_handle)


def _secret_bytes(value):
    if not isinstance(value, str):
        raise ProviderDenied("Invalid delegated token.")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProviderDenied("Invalid delegated token.") from exc
