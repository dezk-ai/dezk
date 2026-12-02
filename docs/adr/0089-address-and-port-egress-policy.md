# ADR 0089: Address and Port Egress Policy

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-22
- Decision owners: Product, runtime, security, and network policy maintainers

## Status review — 2026-10-24

The product owner accepted this record because company and group address rules, platform ranges, the address gateway, and the server-name check are built.
The 2026-10-06 private-answer amendment was not built, and the product owner dropped it on 2026-10-24.
The resolver refuses every private address.
Correction: that amendment calls the resolver an operating-system boundary.
The resolver (`workspaces/hostname_dns.py`) is user-space code, so it is an application guard.
The packet check is the operating-system boundary.

## Scope

This record adds firewall-style address, transport, and port rules to the existing generation egress boundary.
It amends ADR 0026's rejection of direct-address access and private routes when an administrator explicitly configures such access.
It preserves hostname policy, generation fencing, mandatory mediation, and platform-denied destinations.
It does not create inbound access, URL-path policy, semantic action approval, or proof of an external outcome.
It does not claim that every host network or private route is deployed or qualified.

## Context

Hostname rules are useful for public web services but cannot express every required network service.
Administrators need bounded outbound access to address ranges and ports for databases, private services, development endpoints, and non-HTTP protocols.
Treating every such service as a hostname gateway exception adds complexity without improving enforcement when the intended authority is already an address and port tuple.
The guest remains untrusted and cannot choose its tenant, subject, group, workspace generation, or effective rules.

## Decision

The saved network document may contain company address rules and group address grants.
Each rule contains an action, one canonical IPv4 or IPv6 CIDR, one transport protocol, and one inclusive port interval.
The saved rule contract supports TCP and UDP.
The first operating-system boundary supports IPv4 TCP.
IPv6 and UDP rules remain denied and hidden in the editor until their packet paths are qualified.
ICMP and raw IP remain unavailable unless a later decision adds an explicit bounded profile.
Company rules may allow or deny.
Group rules may allow only within the company delegation ceiling.
Platform denials, mandatory-mediation exclusions, company locks, and company denials override every allow.
Applicable group allows are combined.
Group silence is neutral.
Rule order never changes the result.
An outbound direct-address flow is admitted only when an applicable allow covers its destination address, protocol, and port and no applicable denial covers the same flow.
An absent or malformed address rule grants nothing.

Hostname and address authorization remain separate.
A hostname request still needs hostname authorization even when its resolved address falls inside an allowed CIDR.
An address allow does not turn a denied hostname into an allowed hostname.
Existing hostname-authorized traffic does not require a redundant address allow.
Address denials still block a hostname-authorized flow whose upstream address falls inside a denied range.
A numeric destination uses only the address rules and gains no authority from hostname mode, DNS state, or a hostname wildcard.
The `allow-all` hostname mode therefore does not allow arbitrary direct-address traffic.

Explicit address rules may name public or private ranges.
The platform always denies loopback, link-local, multicast, unspecified, host-management, metadata, node-control, workspace-peer, and platform-service ranges except for generation-local services installed by the host.
The host always denies its exact assigned interface addresses in addition to configured platform ranges.
The host does not deny an entire connected or routed prefix merely because one host interface belongs to it.
That broader inference would also block an explicitly allowed customer service on the same routed network.
Deployment configuration names host-management, node-control, and platform-service ranges that extend beyond the host's exact addresses.
An administrator cannot override a platform denial.
The compiler rejects a company or group allow wholly contained by a platform-denied range and reports a partial overlap before save.
ADR 0120 amends the previous sentence: a company or group allow that overlaps a platform range in any part is a `platform-adjacent` finding and the save is refused.
The platform ranges are the intrinsic loopback and link-local ranges plus the ranges named by the `NETWORK_PLATFORM_RANGES` deployment setting, and the control plane compiles them into every subject policy as platform address denials.
The host route must also exist for an allowed private destination.
An allow rule never creates a route, VPN, peering connection, or customer DNS configuration.

The trusted node authority publishes one complete effective network policy for each subject.
The node agent installs that policy once per workspace generation and retains it across turns while authority remains current.
The node reader recognizes the exact pre-address compiled document after verifying its original digest.
It translates that document to the current shape with empty address allows and denial lists and a digest over the translated document.
The translation preserves hostname behavior and grants no direct-address access.
Unknown fields, missing legacy fields, and altered legacy digests remain invalid.
This compatibility rule is limited to the original schema-one field set because the original compiler changed its field set without changing its schema value.
Later compiled-document shape changes require an explicit schema version.
The host enforces supported direct-address rules at the generation network namespace and packet-filter boundary.
The first boundary redirects authorized-generation IPv4 TCP attempts to a generation-local listener.
The listener retains its socket across the namespace switch and dials from the host namespace only after a current policy and binding check.
Namespace, route, nftables, connection-tracking, and interface controls are operating-system boundaries.
No external review has tested them.
Parsing, normalization, group resolution, overlap diagnostics, and policy compilation are application guards.
The control plane is not queried in the data path.

A restriction closes affected existing flows before the new policy is acknowledged.
A wider rule applies only after a complete current generation policy is installed.
Missing, expired, stale, conflicting, or partially installed policy denies new direct-address flows.
A new generation starts with fresh packet and connection-tracking state.

Network records contain owner, generation, policy revision, matching rule, destination range class, protocol, port, decision, and observable connection outcome.
Records do not retain payloads or credentials.
Records do not claim which guest process initiated the flow or what the remote service did.

## Private answers for hostnames within an allowed range — 2026-10-06

Note — 2026-10-24, an internal change: this amendment was not built, and the product owner dropped it.
The resolver refuses every private answer.
The resolver is an application guard, not an operating-system boundary; the packet check is the operating-system boundary.
The text below is kept as history.

The product owner asked that a hostname resolving to a private address work when an administrator has allowed that address range.
On 2026-10-06 `ssh` to an internal host in a workspace failed with "Temporary failure in name resolution".
The name resolves to 192.0.2.6, and the host resolver refuses every private and special answer.
An address allow for that range therefore never applied to a hostname.

The host resolver may now return a private answer for a hostname when all of these hold.
The hostname is authorized for the generation under the hostname policy, as this record already requires.
Every returned address falls inside an address allow of that generation's effective policy that covers the requested protocol and port class.
No returned address falls inside a platform-denied range or the host's own interface addresses.
Only a company security administrator, or a group grant under ADR 0083 that the security administrator permits, can create the allow.
A private answer that fails any of these is refused with a definite answer, not a temporary failure.
The refusal carries a closed reason the shell and the model can read, and the refused name appears in the member's network activity.
Public answers are unchanged.

The packet boundary still checks every connection against the address rules at connect time.
A name that later resolves to a different private address gains nothing from an earlier answer.
Rebinding protection is unchanged for every range without an allow.
Mixed answers that contain both allowed and unallowed private addresses are reduced to the allowed addresses, or refused if none remain.
This amendment does not create a route, peering connection, or VPN; the host route must still exist, as above.
The resolver and the packet check are operating-system boundaries on the host; the settings page is an application convenience.
No external review has tested these boundaries.

Required behavioral tests for this amendment.

1. With an address allow for 172.31.0.0/16 on TCP 22, an authorized hostname that resolves to 192.0.2.6 resolves in the workspace and an SSH connection reaches it.
2. Without that allow, the same hostname gets a definite refusal naming a private address, not a temporary failure.
3. A hostname resolving into a platform-denied range or a host interface address is refused even when an administrator allow overlaps it, and the save of such an allow is refused as before.
4. A hostname that the hostname policy denies is refused even when its address is inside an allowed range.
5. A mixed answer returns only its allowed private addresses.
6. A member or a group administrator without the security administrator's permission cannot create the allow.

## Server name at a direct address amendment — 2026-10-02

A guest could skip DNS, connect to an allowed address on a shared front, and name a denied host in its TLS handshake.
The address gateway decided on the address alone, so the denied host was reached.
That contradicted the rule above that an address allow does not turn a denied hostname into an allowed one.
The gateway now waits for the first bytes of a direct-address connection before it forwards any guest byte.
When the guest opens with a TLS ClientHello that names one server, that name must pass the hostname policy as an `https` route on the connection's port.
A ClientHello that names no server keeps the address decision.
A ClientHello that hides its name in an encrypted client hello, names several servers, or cannot be read is refused.
Chromium sends an encrypted client hello extension on every connection, a decoy where the site publishes no key.
Since 2026-10-08 the guest image turns it off with the managed browser policy `EncryptedClientHelloEnabled: false`, so the guest browser's connections stay observable.
A guest client that still sends the extension is refused as before.
Traffic that is not TLS, and traffic where the upstream speaks first, keeps the address decision.
The gateway keeps an egress record with the outcome `denied` for a refused connection, and relays no bytes.
This is an application guard on the gateway, not a security boundary.
It does not see a request that names an allowed server in the handshake and a different site inside the encrypted session.
It also does not apply to a TLS session started after plaintext, such as STARTTLS.
Allowing an address range should still be limited to servers the company trusts entirely.

## Consequences

Administrators can express ordinary outbound firewall access without creating hostname gateway machinery for address-based services.
Explicit private-range access increases the reachable infrastructure surface and therefore requires narrow rules and host-route review.
Hostname rules continue to protect named web destinations and shared-address hosting.
Address rules remain understandable because they have no priority numbers, ordering, or longest-prefix authorization semantics.
Any matching denial wins and any otherwise matching allow grants the flow.

## Rejected defaults

- Treat a CIDR allow as permission for every hostname resolving into that range.
- Let group rules override company or platform denials.
- Let rule order, creation time, or longest prefix decide conflicts.
- Permit all ports when a port is omitted.
- Permit direct addresses through hostname `allow-all`.
- Permit host management, metadata, node control, or another workspace network through an administrator rule.
- Create routes or VPNs as a side effect of saving a rule.
- Describe network reachability as action approval or complete audit.

## Open implementation decisions

The canonical wire shape uses `cidr`, `protocol`, `port_start`, and `port_end` fields.
The initial editor accepts one CIDR and one port or port interval per rule.
Service-name aliases are display conveniences and are stored as numeric ports.
The compiler may merge adjacent equivalent intervals in its host representation without changing saved rules or audit identity.
Capacity limits and the exact nftables representation are chosen from host measurements.
Customer VPN, peering, and private DNS setup remain separate deployment work.

## Required behavioral tests

1. Save canonical IPv4 and IPv6 TCP and UDP rules and reject invalid CIDRs, inverted ports, omitted dimensions, and unknown protocols.
   Prove that the first boundary admits IPv4 TCP only and denies the other saved rule shapes.
2. Resolve company and multiple-group inputs repeatedly and produce byte-identical effective rules independent of group ordering.
3. Combine group allows and prove that company denials, company locks, mandatory mediation, and platform denials always win.
4. Admit the first and last address and port in a rule and deny adjacent addresses, ports, and the wrong protocol.
5. Deny direct numeric access without an address allow in every hostname mode, including `allow-all`.
6. Permit a hostname-authorized flow without a redundant address allow and deny it when an address denial covers its upstream address.
7. Prove that a CIDR allow does not authorize a denied hostname that resolves inside the CIDR.
8. Permit an explicitly configured routed private service and deny loopback, link-local, metadata, host-management, node-control, workspace-peer, and platform-service destinations.
9. Change or remove an allow while connections are live and prove affected flows close within the restriction bound.
10. Replace, expire, or fence a generation and prove its prior address flows and connection state are unusable.
11. Use two groups and two tenants and prove that no subject can use another subject's or tenant's address grants.
12. Exhaust rule, connection, and audit capacity and prove new traffic fails closed without evicting another workspace's authority.
13. Inspect retained records and prove they contain bounded network metadata without payloads, credentials, or semantic action claims.
14. Connect to an allowed address with a ClientHello that names a denied or ungranted host and prove nothing reaches the upstream; prove that an allowed name, no name, plain text, and an upstream that speaks first keep the address decision, and that an encrypted or malformed ClientHello is refused.

## Amendment: address denials on the inspection path — 2026-10-08

The open question was whether the HTTPS inspection path applies address denials as pass-through does.
It did not: the inspection gateway checked the hostname decision and dialed the upstream the coordinator chose, with no address check.
Pass-through refuses an upstream that an address denial covers, or that is one of the host's own addresses.

- The inspection gateway now applies the same two checks to the chosen upstream after the attempt is prepared and before any dial.
- A denied upstream aborts the prepared attempt, so the attempt ends in a terminal state and nothing is dialed.
- A missing address allow still does not deny a hostname-authorized flow, as on pass-through.

The inspection path is a default-off prototype, so no running deployment was exposed.
This is an application guard in the gateway, not a packet rule.
