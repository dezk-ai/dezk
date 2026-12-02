"""The host-selected public DNS resolver endpoint rule (ADR 0026).

This leaf module imports only ``ipaddress``. The resolver in
``hostname_dns``, the launcher composition (ADR 0211) and the launcher
``--hostname-egress-resolver`` argument parser share it.
It is an application guard, not a network boundary.
"""
import ipaddress


class PublicDNSResolverError(ValueError):
    """The trusted resolver configuration or response is invalid."""


def checked_resolver_endpoint(value):
    """Return one ``(address, port)`` resolver endpoint in canonical form: a
    numeric IP that is not unspecified or multicast, and a port from 1 to
    65535. Raise :class:`PublicDNSResolverError` for any other value."""
    try:
        if (not isinstance(value, (tuple, list)) or len(value) != 2
                or type(value[1]) is not int or not 1 <= value[1] <= 65535):
            raise ValueError
        address = ipaddress.ip_address(value[0])
        if address.is_unspecified or address.is_multicast:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise PublicDNSResolverError("Invalid trusted DNS resolver endpoint.") from exc
    return str(address), value[1]


def parse_resolver_endpoint(value):
    """Parse one host CLI resolver as numeric IP with an optional port."""
    if not isinstance(value, str) or not value:
        raise PublicDNSResolverError("Invalid trusted DNS resolver endpoint.")
    address = value
    port = 53
    try:
        if value.startswith("["):
            close = value.find("]")
            if close < 2 or value[close + 1:close + 2] != ":":
                raise ValueError
            address = value[1:close]
            port = int(value[close + 2:])
        else:
            try:
                ipaddress.ip_address(value)
            except ValueError:
                address, encoded_port = value.rsplit(":", 1)
                port = int(encoded_port)
        return list(checked_resolver_endpoint((address, port)))
    except (TypeError, ValueError) as exc:
        raise PublicDNSResolverError(
            "Invalid trusted DNS resolver endpoint.") from exc
