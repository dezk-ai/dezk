"""The public suffix list a wildcard hostname rule is validated against (ADR 0026).

`*.example.com` is a rule below a registrable name; `*.com` or `*.co.uk` would
grant a whole registry and is refused. The list is the vendored Mozilla Public
Suffix List (MPL 2.0), ICANN and private sections, read once per process. A
`*.` entry in the list (every name under it is a suffix) contributes its base;
`!` exceptions are ignored, which only makes the check stricter.
"""
from functools import lru_cache
from pathlib import Path

from .hostname_policy import HostnamePolicyError, _alabel

LIST_PATH = Path(__file__).with_name("public_suffix_list.dat")


@lru_cache(maxsize=1)
def public_suffixes(path=LIST_PATH):
    """Return the exact suffixes as a sorted tuple of A-labels."""
    suffixes = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if not entry or entry.startswith("//") or entry.startswith("!"):
            continue
        if entry.startswith("*."):
            entry = entry[2:]
        try:
            suffixes.add(_alabel(entry, require_dotted=False))
        except HostnamePolicyError:
            continue  # An entry this normalizer cannot express is left out; nothing is granted by its absence.
    if len(suffixes) < 1000:
        raise HostnamePolicyError("Public suffix list is missing or truncated.")
    return tuple(sorted(suffixes))
