"""Launcher seam for host browser tools (ADR 0030); its contract.

The model and agent lane owns the worker entry, the service and the client.
The host and lifecycle lane owns the launcher that starts one service per
generation and binds each run. Both sides build against this Protocol.

Failure semantics:

- ``bind`` returns the worker's ``host_browser_tools`` entry, or ``None``
  when any prerequisite is absent: no service for the generation, no
  automated or held window, no current hostname policy, or no governed
  reviewer for the run. ``None`` means the run declares no browser tool.
  It never widens a turn and never raises for an absent prerequisite.
- ``bind`` raises ``ProviderDenied`` only when the service's state is
  unknown after a bind attempt; the launcher then fails the turn closed.
- ``unbind`` is called once the run's worker has exited. A failure leaves the
  binding in place until its deadline, which is the run deadline.
- The launcher never passes a model- or guest-supplied value into either call.
- The caller gives the launcher a private service root short enough that its
  per-run socket fits the operating system's 107-byte Unix pathname limit.
  A path that cannot fit fails before starting a service.
- The browser tool service requires the current owner-bound ``bot:dispatch``
  grant for declaration and every mediated call. A separate company or group
  ``browser:automate`` operation does not authorize or deny browser use.

Guest relay features (ADR 0030 amendment of 2026-10-23):

- The chat host passes the workspace's authenticated image label as
  ``state['image']``, a trusted host value from the workspace store.
- ``browser_features`` keeps only the closed labels in ``BROWSER_FEATURES``
  that the label names. The launcher writes them to the service configuration
  as ``features`` and to the worker entry as ``features``.
- The worker declares the five original tools for every image, and the tools
  of ``browser-console-v2`` only when that label is present. The service
  refuses a call to a tool its features do not offer.
- ``browser-console-v3`` adds no tool. With it, ``browser.type`` by ref shows
  the value a date, time, colour or range field then holds.
- ``browser-hermes-names-v1`` adds no tool and needs ``browser-console-v2``.
  With it, the tools with a Hermes equivalent have Hermes's names, such as
  ``browser_navigate`` (ADR 0230 slice 10).
- A missing, non-string or unlabelled image gives no features, so an old
  image keeps the five tools. An entry naming an unknown feature fails closed.
"""
from .image_features import image_features
from typing import Protocol

from .browser_console import BROWSER_FEATURES, checked_browser_features


def browser_features(image):
    """The closed browser relay features a trusted image label names, sorted."""
    if type(image) is not str:
        return []
    return sorted(checked_browser_features(BROWSER_FEATURES & image_features(image)))


class BrowserToolLauncher(Protocol):
    def bind(self, *, binding: dict, window: str, dispatch: str, deadline: float,
             reviewer: dict) -> dict | None: ...

    def unbind(self, *, run: str) -> None: ...
