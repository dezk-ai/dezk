"""Test harness, not served: print the headers the app edge sends with an app's page and its API answer.

The headers come from the real `sandboxed_response_headers` of the edge (ADR 0138, ADR 0288).
No database, guest, or credential is used.
Usage: app_policy_headers.py HOST TENANT APP
"""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

from workspaces.app_contract import sandboxed_response_headers  # noqa: E402

host, tenant, app = sys.argv[1:4]
base = f'/{tenant}/{app}'


def headers(null_origin):
    return dict(sandboxed_response_headers([], prefix=base, null_origin=null_origin, host=host, base=base,
                                           here=f'https://{host}{base}/'))


print(json.dumps({'document': headers(False), 'api': headers(True)}))
