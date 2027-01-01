"""The session engine: Django's database sessions plus a membership index.

A member suspension ends every session signed in to one membership. Sessions
hold that membership only inside their signed, serialized data, so finding
them meant decoding every live session in the deployment. Nine sign-in paths
write ``company_membership``, and Django rotates session keys outside
``login()``, so an index written at sign-in would miss sessions.

This store is the one owner instead: every save and delete of any session,
from any path, keeps ``SessionMembership`` in step in the same transaction.
The index is an application lookup aid. The membership sweep still decodes
each indexed session and checks its membership and user before ending it.
The row also copies the session's ``auth_seen`` stamp for the presence read
(``tenancy.presence``); that copy adds no write beyond the session's own save.
"""
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.db import transaction

MEMBERSHIP_KEY = 'company_membership'
# tenancy.sign_in.AUTH_SEEN; named here so the engine imports no views.
SEEN_KEY = 'auth_seen'
# The decoded values that publication.desktop.source_is_current reads for a login
# (tenancy.sign_in.AUTH_AT and AUTH_METHOD). The activity stamp is not one of them:
# while a login is current it only moves later, and the publisher reads it as a
# time limit (ADR 0162 amendment, 2026-10-22). A stamp that moves earlier is a change.
PUBLICATION_KEYS = (SESSION_KEY, HASH_SESSION_KEY, MEMBERSHIP_KEY, 'desktop_epoch', 'auth_at', 'auth_method')
ROTATED_METADATA_FIELDS = (
    'sign_in_ip',
    'last_ip',
    'sign_in_country',
    'last_country',
    'ip_changed_at',
    'client_label',
    'auth_method',
    'created_at',
)


def publication_fields(data):
    """The values of one decoded session that decide whether its login is published."""
    data = data if isinstance(data, dict) else {}
    return {key: data.get(key) for key in PUBLICATION_KEYS}


def _stamp(value):
    """The activity stamp as a float, or None when it is missing or malformed."""
    return float(value) if type(value) in (int, float) else None


class SessionStore(DatabaseSessionStore):
    def save(self, must_create=False):
        with transaction.atomic(using=self._db_alias()):
            tenants, before = ((), None) if must_create else self._published_login()
            super().save(must_create=must_create)
            self._index()
            if tenants and self._publication_changed(before):
                # ADR 0162 amendment, 2026-10-22: the django_session trigger records
                # deletes only. A change that the publisher reads is recorded here, in
                # the same transaction, so the publisher does not wait for its sweep.
                from publication.authority_changes import record_changes
                record_changes(tenants, 'session')

    def delete(self, session_key=None):
        key = session_key if session_key is not None else self.session_key
        with transaction.atomic(using=self._db_alias()):
            super().delete(session_key)
            if key is not None:
                self._index_model().objects.filter(session_key=key).delete()

    @classmethod
    def clear_expired(cls):
        super().clear_expired()
        from django.contrib.sessions.models import Session
        cls._index_model().objects.exclude(
            session_key__in=Session.objects.values('session_key')).delete()

    def _published_login(self):
        """The companies of the live eligibilities of this login, and its stored row.

        Most saves are of sessions with no eligibility; they read one row only."""
        from django.apps import apps
        key, alias = self.session_key, self._db_alias()
        if not key:
            return (), None
        eligibility = apps.get_model('publication', 'DesktopEligibility')
        tenants = set(eligibility.objects.using(alias).filter(
            session_key=key, revoked_at__isnull=True).values_list('membership__organization_id', flat=True))
        if not tenants:
            return (), None
        # The update locks this row next; reading it under that lock first keeps
        # the comparison exact against a concurrent save of the same session.
        return tenants, self.model.objects.using(alias).select_for_update().filter(
            session_key=key).values_list('session_data', 'expire_date').first()

    def _publication_changed(self, before):
        if before is None:
            return True
        data, expire_date = before
        old, new = self.decode(data), self._session
        if publication_fields(old) != publication_fields(new) or expire_date != self.get_expiry_date():
            return True
        seen, now_seen = _stamp(old.get(SEEN_KEY)), _stamp(new.get(SEEN_KEY))
        return seen != now_seen and (seen is None or now_seen is None or now_seen < seen)

    def flush(self):
        self._rotated_metadata = None
        super().flush()

    def cycle_key(self):
        self._rotated_metadata = None
        old_key = self.session_key
        if old_key:
            snapshot = (
                self._index_model().objects.using(self._db_alias())
                .filter(session_key=old_key)
                .values(*ROTATED_METADATA_FIELDS)
                .first()
            )
            if snapshot is not None:
                self._rotated_metadata = snapshot
        super().cycle_key()

    def _index(self):
        model = self._index_model()
        # A session that selected no company is indexed under the membership
        # its limits were bound to, so a limit change and a suspension reach it too.
        from .session_limits import membership_of
        membership = membership_of(self._session) if isinstance(self._session, dict) else None
        if isinstance(membership, str) and membership:
            defaults = {
                'membership': membership,
                'user': str(self._session.get('_auth_user_id') or ''),
                'last_seen': _stamp(self._session.get(SEEN_KEY)),
                'expires_at': self.get_expiry_date(),
            }
            auth_method = str(self._session.get('auth_method') or '')[:32]
            if auth_method:
                defaults['auth_method'] = auth_method
            rotated = getattr(self, '_rotated_metadata', None)
            kwargs = {'defaults': defaults}
            if isinstance(rotated, dict):
                kwargs['create_defaults'] = {**rotated, **defaults}
            model.objects.update_or_create(session_key=self.session_key, **kwargs)
            if isinstance(rotated, dict):
                self._rotated_metadata = None
        else:
            model.objects.filter(session_key=self.session_key).delete()

    @staticmethod
    def _index_model():
        from .models import SessionMembership
        return SessionMembership

    @staticmethod
    def _db_alias():
        from django.db import router
        from django.contrib.sessions.models import Session
        return router.db_for_write(Session)
