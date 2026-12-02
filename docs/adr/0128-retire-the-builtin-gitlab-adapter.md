# ADR 0128: Retire the Built-in GitLab Adapter

- Status: Accepted
- Date: 2026-10-04
- Decision owners: Product owner, control plane, and security maintainers

## Scope

This record supersedes ADR 0064 for the product.
It retires the built-in GitLab adapter in favour of a GitLab MCP server registered as a connector.
It does not change the MCP connector path, ADR 0126, or ADR 0127.

## Context

The product decision of 2026-09-18 kept the built-in adapter only until a GitLab MCP registration replaced it.
A company registered a GitLab MCP server on 2026-10-03, and reads through it work for a synthetic member.
Each built-in wording or behaviour fix needed a code change and a deploy.
The MCP server announces its own tools and descriptions.

## Decision

The built-in GitLab adapter is retired.
No turn is offered its tools, whether from the launcher's environment or a tenant registration.
The Connectors page no longer shows it, and a new built-in GitLab registration is refused.
A member's existing built-in GitLab connection is never used again and can still be revoked from Connections.
The adapter's code, tests, and launcher wiring are then deleted.

## Code removal

Code removal: the adapter's transport, manifest, tool descriptions, completion rules, launcher service, settings, views, and Connections UI are deleted.
The pinned-connection helpers the MCP transport shares move to `workspaces/pinned_connection.py` unchanged.
The launcher's connector CA and private-address options are now `CONNECTOR_CA` and `CONNECTOR_ALLOW_PRIVATE`.
The `gitlab` choices of `Connector.Kind` and `ConnectorGrant.Provider` stay, so stored rows still load, and no migration deletes them.
A stored built-in GitLab registration is never answered to a connector service and is not listed.
The label `gitlab` stays reserved for a new registration.
Revocation of a stored built-in GitLab grant takes the same path it took before the removal.

## Consequences

GitLab reads use the MCP server's tools, descriptions, and failure behaviour.
The completion checks that recognise built-in GitLab operations no longer apply to GitLab answers.
An MCP read has no family, so the unread-answer check does not cover GitLab answers.
The read_api-only token check of ADR 0064 no longer applies; the MCP server's own token scopes govern what a token can do.

## Not Covered

This record does not add a completion check for MCP reads.
It does not revoke existing built-in GitLab tokens.
