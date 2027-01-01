"""Content-free throttle identity of a client, never a tenant principal.

These are application guards: they choose the address that the recovery and
sign-in limits count. A forged address can move a caller into the count of a
different address; it never authenticates anyone.
"""
from ipaddress import IPv6Address, ip_address
import socket

# The one header that the shell edge sets for every forwarded request.
CLIENT_ADDRESS_HEADER = 'X-Dezk-Client-Address'
# The closed per-install setting: unset, or the one front header that the install trusts.
CLIENT_ADDRESS_SETTING = 'DEZK_TRUSTED_CLIENT_ADDRESS_HEADER'
TRUSTED_CLIENT_ADDRESS_HEADERS = frozenset(('CF-Connecting-IP', 'X-Dezk-Real-IP'))
# The longest text form of an IPv6 address with an IPv4 tail is 45 characters.
ADDRESS_LENGTH = 45


def recovery_address(peer, forwarded='', *, trusted_edge=False):
    """Use one socket peer, or one replaced address from the trusted local edge."""
    def parse(value):
        if not isinstance(value, str) or '%' in value or len(value) > ADDRESS_LENGTH:
            raise ValueError('A recovery address must be one IP address.')
        address = ip_address(value)
        if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
            return address.ipv4_mapped
        return address

    try:
        address = parse(peer)
        if address.is_loopback and trusted_edge:
            address = parse(forwarded)
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            return ''
        return str(address)
    except ValueError:
        return ''


def trusted_client_address_header(value):
    """The trusted front header of the install, or None when the install trusts none.
    Any other value is refused, so a mistyped setting stops the edge."""
    if not value:
        return None
    if value not in TRUSTED_CLIENT_ADDRESS_HEADERS:
        raise ValueError(f'{CLIENT_ADDRESS_SETTING} must be unset or one of '
                         f'{sorted(TRUSTED_CLIENT_ADDRESS_HEADERS)}.')
    return value


def request_peer_address(request):
    """Return the socket peer IP, or ``'127.0.0.1'`` for a local AF_UNIX front-proxy socket.

    On a Unix domain socket, aiohttp leaves ``request.remote`` empty. Treat only a
    real ``AF_UNIX`` transport socket as loopback so ``edge_client_address`` consults
    the install's trusted front header; any other missing peer fails closed to ``''``.
    """
    remote = getattr(request, 'remote', None) or ''
    if remote:
        return remote
    transport = getattr(request, 'transport', None)
    sock = transport.get_extra_info('socket') if transport is not None else None
    if getattr(sock, 'family', None) == socket.AF_UNIX:
        return '127.0.0.1'
    return ''


def edge_client_address(peer, headers, trusted_header):
    """The client address that the edge gives the web: a non-loopback socket peer,
    or, from a loopback peer (the local front), the trusted header of the install.
    A loopback peer with no trusted header, or an invalid value, gives ''."""
    forwarded = headers.get(trusted_header, '') if trusted_header else ''
    return recovery_address(peer, forwarded, trusted_edge=trusted_header is not None)
