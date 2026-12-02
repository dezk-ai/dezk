"""Host-owned package destination inputs for the ADR 0026 policy compiler.

This is an application guard that supplies the fixed Ubuntu repository rules.
It does not create DNS, gateway, conntrack, or packet enforcement state.
"""

from copy import deepcopy

from .hostname_policy import HostnamePolicyError, MODES


UBUNTU_PACKAGE_HOSTS = (
    "archive.ubuntu.com",
    "security.ubuntu.com",
)
UBUNTU_PACKAGE_PROTOCOL = "https"
UBUNTU_PACKAGE_PORT = 443


def ubuntu_package_rules():
    """Return the exact initial Ubuntu repository destination rules."""
    return [
        {
            "hostname": hostname,
            "protocol": UBUNTU_PACKAGE_PROTOCOL,
            "ports": [UBUNTU_PACKAGE_PORT],
            "starts_at": None,
            "expires_at": None,
        }
        for hostname in UBUNTU_PACKAGE_HOSTS
    ]


def apply_ubuntu_package_defaults(source):
    """Add the fixed Ubuntu destinations to the defaults-plus-team layer.

    The caller still compiles the returned source through ``compile_policy``.
    Team-only mode intentionally receives no implicit grants and must name the
    destinations in an applicable team grant.
    """
    if not isinstance(source, dict) or source.get("mode") not in MODES:
        raise HostnamePolicyError("Invalid package policy source.")
    result = deepcopy(source)
    if result["mode"] == "defaults-plus-team":
        existing = result.get("company_defaults")
        if not isinstance(existing, list):
            raise HostnamePolicyError("Invalid package policy defaults.")
        known = {
            (rule.get("hostname"), rule.get("protocol"), tuple(rule.get("ports", [])))
            for rule in existing
            if isinstance(rule, dict)
        }
        for rule in ubuntu_package_rules():
            key = (rule["hostname"], rule["protocol"], tuple(rule["ports"]))
            if key not in known:
                existing.append(rule)
                known.add(key)
    return result
