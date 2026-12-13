"""Observed deny-default packet state for one ADR 0026 generation namespace.

The nftables rules and network namespace are operating-system controls.
This adapter only verifies and drives those controls through trusted host commands.
"""
import json
from pathlib import Path
import subprocess

from . import browser_network
from .errors import ProviderDenied
from .hostname_egress_runtime import checked_context, component_receipt


EXPECTED_SETS = frozenset({
    ("inet", "browser", "sites"),
    ("inet", "browser", "dns"),
    ("inet", "browser", "address_clients"),
    ("ip", "hostname_dns", "clients"),
})
EXPECTED_LINKS = frozenset({"lo", "tap0"})


def namespace_state(context):
    checked_context(context, "Invalid hostname egress namespace context.")
    return {"owner": context["owner"], "generation": context["generation"]}


_state = namespace_state


def _json_command(*arguments):
    try:
        raw = browser_network.command(*arguments)
        value = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        raise ProviderDenied("Hostname egress namespace observation failed.") from exc
    return value


def empty_sets(value):
    if not isinstance(value, dict) or set(value) != {"nftables"}:
        raise ProviderDenied("Hostname egress nftables observation is invalid.")
    observed = set()
    for item in value["nftables"]:
        if not isinstance(item, dict):
            raise ProviderDenied("Hostname egress nftables observation is invalid.")
        record = item.get("set")
        if record is not None:
            if not isinstance(record, dict):
                raise ProviderDenied("Hostname egress nftables observation is invalid.")
            identity = (record.get("family"), record.get("table"), record.get("name"))
            if identity in EXPECTED_SETS:
                if record.get("elem") not in (None, []):
                    raise ProviderDenied("Hostname egress packet authority remains active.")
                observed.add(identity)
        element = item.get("element")
        if isinstance(element, dict):
            identity = (element.get("family"), element.get("table"), element.get("name"))
            if identity in EXPECTED_SETS and element.get("elem") not in (None, []):
                raise ProviderDenied("Hostname egress packet authority remains active.")
    if observed != EXPECTED_SETS:
        raise ProviderDenied("Hostname egress deny-default sets are incomplete.")


_empty_sets = empty_sets


def closed_routes(value):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ProviderDenied("Hostname egress route observation is invalid.")
    for route in value:
        if route.get("dst") == "default" or route.get("dev") not in EXPECTED_LINKS:
            raise ProviderDenied("Hostname egress namespace has an unapproved uplink.")


_closed_routes = closed_routes


def closed_links(value):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ProviderDenied("Hostname egress link observation is invalid.")
    names = {item.get("ifname") for item in value}
    if names != EXPECTED_LINKS or None in names:
        raise ProviderDenied("Hostname egress namespace has an unapproved interface.")


_closed_links = closed_links


def observe_namespace_denial(context):
    """Require empty timed grants and the original no-uplink namespace shape."""
    state = _state(context)
    name = browser_network.namespace(state)
    rules = _json_command(
        "/usr/sbin/ip", "netns", "exec", name,
        "/usr/sbin/nft", "-j", "list", "ruleset",
    )
    routes = _json_command(
        "/usr/sbin/ip", "-j", "-n", name, "route", "show", "table", "all",
    )
    links = _json_command(
        "/usr/sbin/ip", "-j", "-n", name, "link", "show",
    )
    _empty_sets(rules)
    _closed_routes(routes)
    _closed_links(links)
    return True


class NamespacePacketBoundary:
    """Withdraw all timed grants and confirm the namespace has no uplink."""

    def __init__(self, *, withdraw=browser_network.revoke_network_admission,
                 observe=observe_namespace_denial, present=None):
        if present is None:
            present = lambda state: (  # noqa: E731
                Path("/run/netns") / browser_network.namespace(state)).exists()
        if (not callable(withdraw) or not callable(observe)
                or not callable(present)):
            raise ProviderDenied("Hostname egress packet boundary dependency unavailable.")
        self.withdraw_authority = withdraw
        self.observe_denial = observe
        self.namespace_present = present

    def _withdraw(self, context):
        state = _state(context)
        try:
            if not self.namespace_present(state):
                return
            self.withdraw_authority(state)
            if self.observe_denial(context) is not True:
                raise ProviderDenied("Hostname egress namespace denial is unconfirmed.")
        except (OSError, subprocess.SubprocessError, ProviderDenied) as exc:
            raise ProviderDenied("Hostname egress packet withdrawal is unconfirmed.") from exc

    def deny(self, context):
        self._withdraw(context)
        return component_receipt(context, "packets-denied")

    def withdraw(self, context):
        self._withdraw(context)
        return component_receipt(context, "packets-withdrawn")

    def absent(self, context):
        state = _state(context)
        try:
            if not self.namespace_present(state):
                return component_receipt(context, "packets-absent")
            if self.observe_denial(context) is not True:
                raise ProviderDenied("Hostname egress namespace denial is unconfirmed.")
        except (OSError, subprocess.SubprocessError, ProviderDenied) as exc:
            raise ProviderDenied("Hostname egress packet absence is unconfirmed.") from exc
        return component_receipt(context, "packets-absent")
