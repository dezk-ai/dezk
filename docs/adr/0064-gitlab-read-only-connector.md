# ADR 0064: GitLab Read-Only Connector Profile

- Status: Superseded by [ADR 0128](0128-retire-the-builtin-gitlab-adapter.md)
- Date: 2026-09-16
- Decision owners: Product, integrations, runtime, and security maintainers

## Scope

This record is a pointer.
[ADR 0128](0128-retire-the-builtin-gitlab-adapter.md) retires the built-in GitLab adapter that this record defined.
GitLab reads now use a GitLab MCP server registered as a connector.
ADR 0128 states what stays of this record: the stored `gitlab` connector kinds, the reserved `gitlab` label, and the revocation path of a stored grant.
The earlier private-address rule uses `GITLAB_CONNECTOR_ADDRESSES` to pin every resolved address on every call.
ADR 0126 (not in this repository) uses that rule for private MCP servers.
This pointer retains that rule as a reference; it does not restore the retired adapter.

## History

The full earlier text (not in this repository) keeps the read-only connector profile, its operations, and its required tests.
Note — 2026-10-25, an internal change: the full text moved to `docs/history/` (not in this repository) with a history notice and corrected relative links, and this pointer replaced it.
