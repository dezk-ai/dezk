"""Durable trusted-host selection; an application guard, not activation."""
from dataclasses import dataclass
import os
from pathlib import Path

from .errors import ProviderDenied
from .network_observation_database import _private
from .network_observation_selection import canonical, publish_record, sync_directory

REFUSAL = 'Durable current web-search selection required.'
FIELDS = ('database', 'user', 'host', 'port', 'database_identity', 'store', 'epoch')


def marker_path(quota):
    return Path(quota).with_name('web-search.postgresql-required.json')


def _pin(info):
    _private(info)
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class SearchSelection:
    quota: str
    call_log: str | None
    uid: int
    profile_hash: str
    binding: tuple
    pin: tuple

    def check(self):
        try:
            if os.geteuid() not in (0, self.uid) or _pin(marker_path(self.quota).lstat()) != self.pin:
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise ProviderDenied(REFUSAL) from None

    def require(self, factory, config):
        self.check()
        from .connector_call_database import connector_member
        if (self.quota != config['quota']['database'] or self.call_log != config.get('call_log')
                or config['provider']!='web-search'
                or getattr(factory,'member',None)!=connector_member('web-search')
                or self.uid != factory.expected_uid
                or self.profile_hash != getattr(factory, '_web_search_profile_hash', None)
                or self.binding != tuple(getattr(factory.profile, name) for name in FIELDS)):
            raise ProviderDenied(REFUSAL)


def prepare_search_selection(providers, uid, configuration, *, initialize):
    """Root publishes before admission; ordinary startup never overwrites."""
    try:
        config = providers.get('web-search')
        if config is None:
            if configuration is not None:
                raise ValueError
            return None
        quota = config['quota']['database']
        marker = marker_path(quota)
        if configuration is None:
            if os.path.lexists(marker):
                raise ValueError
            return None
        if os.geteuid() != 0 or initialize is True:
            raise ValueError
        from .connector_call_database import read_connector_call_profile
        from .runtime_postgresql_profile import protect_service_profile
        fd = protect_service_profile(configuration)
        profile = read_connector_call_profile(fd, expected_uid=uid)
        call_log = config.get('call_log')
        for item in (quota, call_log):
            if item is not None and (type(item) is not str or not Path(item).is_absolute()
                    or str(Path(item).resolve()) != item):
                raise ValueError
        binding = tuple(getattr(profile, name) for name in FIELDS)
        expected = canonical(dict(
            schema=1, service='web-search', quota=quota, call_log=call_log,
            service_uid=uid, profile_sha256=configuration['profile_sha256'],
            binding=dict(zip(FIELDS, binding, strict=True))))
        if not os.path.lexists(marker):
            import json
            publish_record(marker, json.loads(expected))
        descriptor = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            before = _pin(os.fstat(descriptor))
            if os.pread(descriptor, 16385, 0) != expected:
                raise ValueError
            os.fsync(descriptor)
            sync_directory(marker.parent)
            if _pin(os.fstat(descriptor)) != before or _pin(marker.lstat()) != before:
                raise ValueError
        finally:
            os.close(descriptor)
        return SearchSelection(quota, call_log, uid, configuration['profile_sha256'], binding, before)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None


def _further_state_paths(provider):
    """docs/editions.md: the call that gives the further state paths of a connector table entry of ``provider``, from
    a providers part (a mapping by provider), or None. The open tree has no such part; a
    commercial tree decides by its tree, not by the environment."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided
    if open_tree():
        return None
    part = provided('connector_state_paths', {'DEZK_EDITION': COMMERCIAL})
    return None if part is None else part.get(provider)


def provider_state_paths(config):
    """Only local bookkeeping locators; no provider token or transport config."""
    provider = config['provider']
    result = dict(quota=config['quota']['database'], call_log=config.get('call_log'))
    if provider == 'mcp' and config.get('approvals') is not None:
        result['operations'] = str(Path(config['approvals']['root']) / 'mcp-writes.db')
    further = _further_state_paths(provider)
    if further is not None:
        added = further(config)
        if type(added) is not dict or set(added) & set(result):
            raise ProviderDenied(REFUSAL)
        result.update(added)
    for path in result.values():
        if path is not None and (type(path) is not str or not 1 <= len(path) <= 4096
                or not Path(path).is_absolute() or str(Path(path).resolve()) != path):
            raise ProviderDenied(REFUSAL)
    return result


def provider_marker(config):
    if config['provider'] == 'web-search':
        return marker_path(config['quota']['database'])
    return Path(config['quota']['database']).with_name('.' + config['provider'] + '.postgresql-required')


@dataclass(frozen=True)
class ProviderSelection:
    provider: str
    paths: tuple
    uid: int
    profile_hash: str
    binding: tuple
    marker: str
    pin: tuple

    def check(self):
        try:
            if os.geteuid() not in (0, self.uid) or _pin(Path(self.marker).lstat()) != self.pin:
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise ProviderDenied(REFUSAL) from None

    def require(self, factory, config):
        self.check()
        try:
            from .connector_call_database import connector_member
            if (self.provider != config['provider']
                    or getattr(factory,'member',None)!=connector_member(self.provider)
                    or self.paths != tuple(sorted(provider_state_paths(config).items()))
                    or self.uid != factory.expected_uid
                    or self.profile_hash != getattr(factory, '_connector_profile_hash', None)
                    or self.binding != tuple(getattr(factory.profile, name) for name in FIELDS)):
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise ProviderDenied(REFUSAL) from None


def selection_record(selection):
    """A JSON record of a checked selection, for a domain process that cannot check as root."""
    from dataclasses import asdict
    if type(selection) not in (ProviderSelection, SearchSelection):
        raise ProviderDenied(REFUSAL)
    return {'kind': 'provider' if type(selection) is ProviderSelection else 'search', **asdict(selection)}


def selection_from_record(record):
    """The selection of ``selection_record``; its own ``check`` still reads the marker pin."""
    try:
        record = dict(record)
        kind = record.pop('kind')
        if kind == 'provider':
            record['paths'] = tuple(tuple(pair) for pair in record['paths'])
            cls = ProviderSelection
        elif kind == 'search':
            cls = SearchSelection
        else:
            raise ValueError
        record['binding'], record['pin'] = tuple(record['binding']), tuple(record['pin'])
        return cls(**record)
    except (KeyError, TypeError, ValueError):
        raise ProviderDenied(REFUSAL) from None


def prepare_connector_selections(providers, uid, configurations, *, initialize):
    """Validate the whole map before pinning any new connector selection."""
    from .connector_call_database import (read_connector_call_profile,connector_member,
        require_distinct_connector_profiles)
    from .runtime_postgresql_profile import protect_service_profile
    try:
        if configurations is None:
            for config in providers.values():
                if os.path.lexists(provider_marker(config)):
                    raise ValueError
            return {}
        if (os.geteuid() != 0 or initialize is True or type(configurations) is not dict
                or set(configurations) != set(providers)):
            raise ValueError
        prepared = {}
        profiles = []
        for provider, config in providers.items():
            value = configurations[provider]
            fd = protect_service_profile(value)
            profile = read_connector_call_profile(fd, expected_uid=uid)
            paths = provider_state_paths(config)
            binding = tuple(getattr(profile, name) for name in FIELDS)
            profiles.append((connector_member(provider),profile))
            require_distinct_connector_profiles(profiles)
            marker = provider_marker(config)
            if not os.path.lexists(marker) and any(path is not None and os.path.lexists(path) for path in paths.values()):
                raise ProviderDenied('Historical connector bookkeeping requires retained stopped disposition.')
            prepared[provider] = (paths, binding, marker, value)
        result = {}
        for provider, (paths, binding, marker, value) in prepared.items():
            config = providers[provider]
            if provider == 'web-search':
                result[provider] = prepare_search_selection(providers, uid, value, initialize=initialize)
                continue
            expected = canonical(dict(
                schema=1, service='connector-bookkeeping', provider=provider,
                paths=paths, service_uid=uid, profile_sha256=value['profile_sha256'],
                binding=dict(zip(FIELDS, binding, strict=True))))
            if not os.path.lexists(marker):
                import json
                publish_record(marker, json.loads(expected))
            descriptor = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            try:
                before = _pin(os.fstat(descriptor))
                if os.pread(descriptor, 16385, 0) != expected:
                    raise ValueError
                os.fsync(descriptor)
                sync_directory(marker.parent)
                if _pin(os.fstat(descriptor)) != before or _pin(marker.lstat()) != before:
                    raise ValueError
            finally:
                os.close(descriptor)
            result[provider] = ProviderSelection(provider, tuple(sorted(paths.items())), uid,
                value['profile_sha256'], binding, str(marker), before)
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None


def require_provider_selection(config, factory, *, initialize):
    """Direct builders obey the same selection gate as process startup.

    ADR 0198: a builder without its PostgreSQL bookkeeping refuses; it never opens SQLite files.
    """
    if factory is None:
        raise ProviderDenied(REFUSAL)
    from .connector_call_database import ConnectorCallConnectionFactory
    if type(factory) is not ConnectorCallConnectionFactory or factory.expected_uid != os.geteuid() or initialize:
        raise ProviderDenied(REFUSAL)
    selection = getattr(factory, '_connector_selection', None)
    if type(selection) is not ProviderSelection:
        raise ProviderDenied(REFUSAL)
    selection.require(factory, config)
