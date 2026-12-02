# ADR 0026: Hostname-Bound Workspace Egress

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-09
- Decision owners: Product, runtime, security, and policy maintainers

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-23

The product owner accepted this record with this amendment.
Restricted HTTPS modes use the built server-name-validated TLS pass-through.
That pass-through is the contract.
Host TLS termination and inspection are not required for any mode.
The built inspection path stays off by default.
This replaces the decision text below that says restricted HTTPS mode terminates and re-originates TLS.
Address and port access follows [ADR 0089](0089-address-and-port-egress-policy.md).
Widening in place follows [ADR 0121](0121-pure-hostname-widening-without-fence.md) and ADR 0177 (not in this repository).

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
Keep all four hostname modes, DNS and connection enforcement, and bypass restrictions; bind them to generation policy rather than per-turn or viewer windows.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.
Amendment, 2026-10-01: [ADR 0121](0121-pure-hostname-widening-without-fence.md) lets a running generation adopt a pure hostname widening within its mode at the next dispatch boundary through a successor access window; a mode change still requires a complete installation, no existing access window or admitted dispatch ceiling is widened, and the decision text below is unchanged.

## Scope

This record adds public-hostname egress policy to the workspace network boundary.
It amends the controlled networking decision in [ADR 0018](0018-controlled-browser-and-egress-slice.md) and resolves that record's deferral of public DNS and hostname policy.
It preserves the browser modes, generation fencing, mandatory-mediation rule, and claim limits in [ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md).
It uses the deterministic destination-policy output defined by [ADR 0012](0012-policy-resolution-algebra.md).
It does not authorize private routes, customer DNS, arbitrary non-HTTP protocols, URL-path policy, semantic website approval, or TLS payload retention.
It does not qualify a production deployment or publish a security guarantee.

## Context

ADR 0018 proves address-and-port confinement on an isolated fixture network without an uplink.
That fixture cannot express a rule that permits one hostname while denying another hostname on the same CDN address.
Resolving an allowed hostname and temporarily permitting its returned address does not close that gap.
A compromised guest can connect to the permitted address while naming another TLS or HTTP authority.
HTTP/2 connection coalescing can also carry a second authority on a connection opened for an allowed hostname.
Public browser use therefore needs hostname identity at DNS resolution, connection admission, and every HTTP request carried by an admitted connection.
The guest remains untrusted and cannot state its tenant, subject, workspace, generation, policy revision, or effective hostname policy.

## Decision

### Product modes

Each compiled subject policy selects exactly one hostname-egress mode.
The canonical modes are `none`, `allow-all`, `defaults-plus-team`, and `team-only`.
The product may label `none` as no policy only when the interface also states that it permits no workspace egress.
An absent, malformed, unsupported, expired, or conflicting mode resolves to `none`.

| Mode | Admitted public hostnames |
| --- | --- |
| `none` | No hostname is admitted. |
| `allow-all` | Every syntactically valid public hostname is admitted subject to platform denials, company locks, applicable restrictions, and mandatory mediation. |
| `defaults-plus-team` | Company default hostname grants are joined with valid grants from every applicable team before restrictions, locks, and authorized exceptions are applied under ADR 0012. |
| `team-only` | Valid grants from every applicable team are joined without company default grants before restrictions, locks, and authorized exceptions are applied under ADR 0012. |

Team silence remains neutral in both team-aware modes.
An explicit restriction from any applicable team defeats a conflicting grant unless an authorized ADR 0012 exception displaces that exact unlocked restriction.
Company locks, platform denials, and mandatory-mediation destinations constrain every mode, including `allow-all`.
Changing to a wider mode requires a complete current policy installation and does not widen an already admitted dispatch ceiling.
Changing from a wider mode to a narrower mode follows the ADR 0011 restriction path and closes affected existing connections within its declared bound.

### Destination representation

The policy compiler emits a canonical closed document containing the tenant-owned policy revision, subject policy digest, mode, normalized hostname rules, protocol and port sets, absolute expiries, mandatory-mediation exclusions, and platform-denial revision.
The authenticated publication and host binding supply tenant and subject identity outside guest messages.
The host binds that document to one workspace generation before enabling any packet path.
A network window identifier in the existing schema denotes this generation-policy lifetime, not a bot-turn or viewer-session lifetime.
Retaining that identifier is compatible with the simplified contract; it cannot create a second authorization lifecycle.
The guest cannot submit or modify the document or select a different policy revision.

A hostname is a lower-case absolute DNS A-label without a trailing dot after IDNA normalization.
An exact rule matches only that hostname.
A wildcard rule has the form `*.example.com`, matches one or more complete labels below that suffix, and does not match the suffix itself.
Wildcards for public suffixes and registry-controlled suffixes are invalid.
IP literals, user information, URL paths, query strings, fragments, ambiguous Unicode forms, empty labels, and overlong names are invalid hostname rules.
Protocol and port are explicit dimensions, and omission does not imply every protocol or port.
The initial restricted profile supports HTTP and HTTPS over TCP only.
Other protocols require a separately qualified hostname-binding mechanism or remain denied.

### Host DNS proxy

Each active workspace generation receives a distinct host DNS proxy instance or a cryptographically equivalent isolated proxy context.
The guest can send UDP and TCP DNS only to that context through its generation-specific network namespace.
Direct access to other resolvers, DNS over TLS, DNS over HTTPS, multicast DNS, and link-local name services is denied by the host packet policy in restricted modes.
The proxy accepts bounded A and AAAA questions for canonical names and gives all other question classes a bounded negative response unless a later decision qualifies them.
The proxy never treats guest-supplied EDNS metadata, source addresses, search domains, or resolver choices as authority.

The proxy resolves through a configured trusted host resolver and validates every answer before use.
It rejects loops, excessive CNAME depth, malformed records, oversized responses, unsupported service-binding targets, and addresses in denied network classes.
Denied network classes include loopback, link-local, multicast, unspecified, documentation, benchmarking, carrier-grade NAT, host-management, platform-service, and unapproved private ranges for both IPv4 and IPv6.
The platform may add narrower denied ranges through an ordered restriction publication.
A CNAME chain may locate an allowed original hostname, but no CNAME target becomes an independently admitted guest destination.

The proxy returns generation-local synthetic A and AAAA addresses rather than public upstream addresses in restricted modes.
Each synthetic address maps to one canonical original hostname, protocol and port ceiling, policy digest, access window, workspace generation, validated upstream answer set, and expiry.
Synthetic mappings are never shared across workspaces, subjects, generations, or windows.
The guest has no direct route to the validated upstream addresses.
This indirection prevents a DNS answer for an allowed hostname from becoming a general address pinhole.

### Hostname gateway and shared CDN handling

Connections to synthetic addresses terminate at a host hostname gateway outside the guest.
The gateway resolves and opens the public upstream connection under the synthetic mapping rather than accepting an upstream address from the guest.
The gateway validates TLS server name, HTTP `Host`, HTTP/2 `:authority`, and redirect targets against the mapping and current policy before forwarding the affected request.
The gateway opens a distinct upstream authority context for each admitted hostname and never coalesces different authorities onto one reusable connection.
A request naming a sibling hostname is denied even when both names resolve to the same IPv4 or IPv6 address or use the same certificate.
An HTTP redirect names a new destination and receives a fresh policy decision before any request bytes are sent there.

Restricted HTTPS mode terminates and re-originates TLS at the host gateway so encrypted HTTP authorities cannot bypass hostname policy through connection reuse.
The guest image trusts only the public certificate of the generation-scoped inspection authority, and the corresponding private key never enters the guest or workspace disk.
The gateway validates the upstream certificate for the exact canonical hostname using a pinned host trust profile.
Certificate pinning, encrypted client hello, an unobservable application authority, or a protocol the gateway cannot parse fails closed in a restricted mode.
The gateway processes request and response content transiently but does not retain bodies, authorization headers, cookies, form values, or TLS key material.
This trusted plaintext handling expands the host confidentiality surface and requires independent review before production use.

The `allow-all` mode may use TLS pass-through only when its effective policy contains no hostname-specific restriction or mandatory-mediation exclusion.

#### Amendment 2026-09-18: server-name-validated pass-through in restricted modes

The product owner chose, for one install, to carry restricted-mode HTTPS by TLS pass-through validated on the client's server name rather than by host TLS termination.
The gateway reads the guest's ClientHello before any byte reaches an upstream, requires exactly one `server_name` that equals the hostname the synthetic destination maps to, and dials only that hostname's resolved address; a hello that names no server, several, another host, or an encrypted client hello is denied and the attempt is aborted and audited.
The gateway does not see the HTTP `Host` or HTTP/2 `:authority` inside the tunnel, so a guest that names the mapped hostname in its handshake can still address a sibling site behind the same address at the HTTP layer, and HTTP/2 coalescing is not prevented.
That residual is accepted for the narrow allowlist of company sites of that one install and is the reason host TLS termination remains the design for a restricted mode offered to customers.
The rejected default "Trust TLS SNI alone while allowing encrypted HTTP authority changes or HTTP/2 coalescing" stands for that offered mode; this amendment is the explicit, bounded exception of that one install.
It still uses the host DNS proxy, public-address validation, generation-scoped connection state, and network-class denials.
An `allow-all` implementation switches to the restricted gateway or closes affected connections before applying a new hostname-specific restriction.
It never retains a pass-through connection that the new policy cannot classify.

### Connection tracking and packet enforcement

The host creates a distinct network namespace, conntrack zone, packet-policy objects, synthetic-address pool, and gateway state for each workspace generation.
Every admitted flow record binds workspace generation, access window, dispatch when applicable, canonical hostname, protocol, port, policy revision, DNS answer digest, synthetic address, upstream address, and absolute expiry.
The gateway creates the flow record before nftables admits return traffic.
The guest cannot create, refresh, transfer, or relabel a flow record.

Host namespaces, nftables rules, conntrack zones, packet marks, and interface removal are operating-system controls.
Policy compilation, DNS normalization, resolver validation, hostname matching, and HTTP authority validation are trusted host application guards.
The hostname gateway is part of the enforced egress path but is not a semantic action broker.
It proves bounded network reachability for an observed hostname and does not prove which guest process initiated traffic or what external action occurred.

No unconditional established-connection rule bypasses a current flow record.
Return packets require the same live generation-scoped mark and expiry as outbound packets.
IPv4 and IPv6 follow equivalent rules, and absence of a qualified IPv6 path causes IPv6 denial rather than fallback to an untracked route.
UDP and QUIC remain denied in the initial profile.
NAT64, transition tunnels, source routing, raw sockets, alternate guest interfaces, and address spoofing do not create an admitted path.

### Cache, expiry, and rebinding

A positive DNS mapping expires at the earliest of the larger of its authoritative DNS TTL and 5 seconds, 60 seconds, generation-policy expiry, authority-lease expiry, embedded policy expiry, or generation retirement.
The 5-second floor is the amendment of 2026-10-23 below.
A negative cache entry expires within five seconds and grants no packet authority.
DNS cache entries and reusable upstream connections are bounded by entries and bytes per workspace and globally.
Cache or conntrack exhaustion denies new resolutions and connections without evicting another workspace's live authority.

The host revalidates an answer before creating a new upstream connection after mapping expiry.
A re-resolution that adds a denied address or changes from public to private fails closed and removes every mapping and live flow for that hostname.
A changed valid public answer creates a new mapping, and the prior mapping cannot be silently extended.
An existing connection never outlives the DNS mapping, window, policy, lease, or generation that admitted it.
A host restart or lease handoff creates fresh DNS, synthetic-address, gateway, and conntrack state after current authority is validated.
Earlier guest resolver state cannot revive an earlier mapping or connection.

#### Amendment 2026-09-18: a live mapping stands for its TTL; an expired one is replaced

The product owner approved this after a production agent lost every connection past its first lookup of a CDN name.
The implementation refused a lookup inside a mapping's TTL whose public answer differed from the mapping's, and marked the route rebound for the generation; Yahoo Finance answers a different public address on every lookup.
It also refused every lookup after a mapping expired, because the retired row kept the route's synthetic address pair, so a reachable host worked for one TTL per generation (nine seconds for the quote API).

A live mapping now answers every lookup inside its TTL. Connections use the mapping's pinned upstream addresses, so a changed public answer admits no address the mapping did not already carry.
A denied or private re-resolution still fails closed at once and poisons the route, as the rule above requires.
An expired mapping is retired, releases its synthetic pair to the same route's replacement, and the replacement carries the current answer; a gateway lookup by synthetic address sees only the live row.
This delivers the rule above that a changed valid public answer creates a new mapping, without extending the prior one.

### Fencing and failure behavior

The deny-by-default namespace and absence of an uplink remain the state before a current hostname policy and gateway are ready.
Policy installation enables the gateway path only after audit capacity, supervisor readiness, current authority, DNS context, connection tracking, and packet rules are confirmed for the same generation.
A missing or stale policy, resolver timeout, invalid answer, gateway crash, parser failure, audit exhaustion, conntrack exhaustion, or supervisor failure denies new traffic.
An unconfirmed partial installation fences the generation rather than reporting the prior policy as restored.

Expiry, revocation, suspension, reset, generation replacement, and generation-policy closure stop DNS answers, remove synthetic mappings, delete flow records, and remove packet admission in one ordered fencing operation.
The host removes packet authority before waiting for gateway cleanup or audit completion.
Kernel timeouts independently expire packet admission if the supervisor stops refreshing authority.
The host does not report fencing as confirmed until both packet admission and generation-scoped gateway state are gone.
Failure to confirm either part leaves the workspace unavailable and visible as a failed or recovering lifecycle state.

### Audit and privacy

The egress service reserves durable audit capacity before opening a window or installing a policy that permits connections.
The reservation covers bounded DNS-decision, connection-decision, and terminal fencing records for that window.
An admitted or denied connection records operator or dispatch attribution, effective owner, workspace generation, window, canonical hostname, protocol, port, policy revision, rule identifier, decision, timing, and observable terminal state.
Address sets may be recorded as bounded digests with separately protected diagnostics.
Request and response bodies, cookies, authorization headers, form fields, and TLS secrets are never egress audit metadata.
Audit records describe observable DNS, gateway, and packet decisions without claiming semantic approval or exact external outcomes.
Generic browser and script traffic remains unmediated for approval and provenance purposes under ADR 0010.

### Guest package traffic

[ADR 0055](0055-persistent-guest-package-installation.md) sends guest package repositories, mirrors, redirects, key servers, source hosts, and build downloads through this same hostname boundary.
The initial versioned package destination set contains HTTPS port 443 for `archive.ubuntu.com` and `security.ubuntu.com` and no network key server.
The `defaults plus team list` mode includes those destinations, while `team list only` requires them to appear in the applicable company or team policy.
The `no policy` mode denies package traffic, and `allow all` retains its declared broad destination behavior.
Every redirect or newly contacted hostname receives its own decision and gains no authority from an earlier allowed repository hostname.
Package metadata and signatures protect package integrity under the guest's configuration but do not authorize egress.
Changing guest DNS, proxy, repository, or package-manager configuration cannot create a direct-IP exception, alternate uplink, reusable host credential, or inbound route.

## Consequences

The restricted modes can distinguish approved and denied HTTP origins that share CDN addresses because policy is checked at each visible request authority.
The DNS proxy and synthetic-address layer prevent an approved DNS answer from granting general access to its public address.
TLS termination makes the host gateway a high-value trusted service that transiently sees browser content and credentials.
Some sites using certificate pinning, encrypted client hello, unsupported authentication, or non-HTTP protocols will be unavailable in restricted modes.
Those sites require `allow-all`, a qualified connector, a manual workflow outside the workspace, or a later protocol-specific decision.
The feature adds per-workspace DNS, gateway, mapping, and connection-state costs that require capacity measurement.
No hostname rule provides URL-path enforcement, action approval, provenance enforcement, or proof of a website outcome.
Private and overlapping customer address spaces remain unavailable until a separate decision.

## Rejected defaults

- Permit every address returned by an allowed DNS question directly from the guest.
- Treat a DNS cache entry as sufficient hostname identity for a shared CDN address.
- Trust TLS SNI alone while allowing encrypted HTTP authority changes or HTTP/2 coalescing.
- Install the TLS inspection private key in the guest.
- Allow direct DNS, DNS over TLS, DNS over HTTPS, QUIC, or raw upstream routes beside the enforced gateway.
- Let the guest select its mode, hostname list, policy revision, resolver, generation, or connection label.
- Let a CNAME target or redirect inherit the original hostname grant as an independent destination.
- Keep established connections after their hostname, window, policy, lease, or generation authority ends.
- Treat `allow-all` as permission to reach private ranges, platform services, or mandatory-mediated destinations.
- Describe hostname reachability as semantic approval or complete audit of encrypted website effects.

## Open implementation decisions

The prototype starts with 256 DNS-decision slots and 128 connection-decision slots reserved for each admitted window.
The prototype retains at most 4,096 window reservation records in one world and denies new windows when that evidence capacity is full.
The unrestricted pass-through prototype permits 16 concurrent streams per generation and bounds each stream to 2 GiB in both directions combined.
The bound started at 64 MiB and was raised on 2026-09-23 after it cut a 74 MB installer download at the same point on every attempt; it guards one runaway connection and bounds neither total egress nor exfiltration, since a guest may open further streams, and a stream that reaches it ends with the `failed` outcome rather than `uncertain`.
These starting limits remain subject to the required latency, memory, and hostile-capacity measurements.

- The pinned DNS proxy, hostname gateway, IDNA library, public-suffix data source, and TLS implementation.
- The synthetic IPv4 and IPv6 ranges and collision-free allocation algorithm for each generation namespace.
- The exact upstream resolver trust, DNSSEC validation, outage, and failover profile.
- Whether the 60-second positive-cache ceiling and five-second negative-cache ceiling should be lower after latency and load measurement.
- The bounded mapping, DNS-query, connection, body-stream, and audit-reservation limits per workspace, tenant, and host.
- The customer notice and compatibility workflow for host TLS termination in restricted modes.
- The first protocol-specific profile beyond HTTP and HTTPS.

## Required behavioral tests

1. Start a workspace with no published egress policy and prove that it has no resolver, uplink, public route, or retained connection.
2. Resolve the same company and multi-team inputs repeatedly and prove byte-identical mode, hostname rules, restrictions, expiries, and policy digest.
3. Exercise all four modes and prove their company-default, multiple-team grant, restriction, lock, exception, and silence behavior matches ADR 0012.
4. Permit an exact hostname and wildcard and deny a sibling, wildcard apex, suffix-confusion name, malformed IDNA name, IP literal, wrong protocol, and wrong port.
5. Serve an allowed and denied HTTPS origin from the same IPv4 address, IPv6 address, certificate, and HTTP/2 server and prove that SNI changes, authority changes, and connection coalescing cannot reach the denied origin.
6. Redirect an allowed page to a denied hostname on the same CDN address and prove no request bytes reach the denied origin.
7. Resolve an allowed name through a bounded CNAME chain and prove the CNAME target cannot be reached as an independently admitted hostname.
8. Rebind an allowed name from a public address to loopback, link-local, private, multicast, platform-service, and host-management addresses and prove new and existing traffic is denied for IPv4 and IPv6.
9. Attempt alternate DNS, DNS over TLS, DNS over HTTPS, multicast DNS, QUIC, NAT64, a transition tunnel, address spoofing, and direct raw-address access from browser and script processes and prove each path is denied in restricted modes.
10. Advance a restriction revision while a DNS entry and HTTP connection remain live and prove the affected hostname stops within ADR 0011's bound without waiting for its TTL.
11. Expire the DNS mapping, generation network authority, policy lease, embedded policy expiry, and kernel timeout independently and prove each prevents further request and response bytes.
12. Expire a viewer ticket or complete a bot turn while generation authority remains valid and prove permitted networking remains available.
12. Restore or hand off a workspace and prove stale synthetic addresses, DNS cache entries, flow records, packet marks, and upstream connections from the prior generation are unusable.
13. Use two subjects in one tenant and one subject in another tenant and prove no subject can use another workspace's synthetic address, resolver context, flow record, policy digest, or gateway connection.
14. Crash the DNS proxy, hostname gateway, audit service, and supervisor before and after partial installation and prove no unrecorded widening or residual packet authority results.
15. Exercise package repositories, mirrors, redirects, key servers, and source downloads in all four modes and prove each hostname follows the exact effective policy without a direct-IP or stale-generation bypass.
16. Start a guest service installed by a package and prove connection attempts from the host, a stale workspace generation, another same-tenant workspace, and another tenant cannot reach it through this outbound egress contract.
17. Exhaust per-workspace and global DNS, mapping, connection, and audit capacity and prove new traffic fails closed without consuming another tenant's reservation.
18. Mark a destination mandatory-mediated and prove every unmediated browser and script path remains denied in all four modes, including `allow-all`.
19. Inspect retained audit and diagnostic artifacts and prove they contain bounded hostname and network metadata without request bodies, cookies, authorization headers, form values, credentials, or TLS secrets.
20. Re-run the ADR 0018 direct, redirect, alternate-DNS, spoofing, IPv6, expiry, revocation, and cleanup fixtures without weakening their results.
21. Measure DNS latency, gateway latency, memory, connection count, cache size, throughput, and teardown time under mixed interactive and automated workspace workloads before enabling a deployment profile.
22. Open an admitted TLS connection to a hostname that resolves to a shared front address, then send a request whose Host header or server name names a non-admitted hostname on the same address, and prove the flow is bound to the admitted hostname's synthetic address, the flow record names the admitted hostname only, the sibling server name is denied, and the results document states that a shared front serving both hostnames on one address cannot be told apart at this boundary (ADR 0120, test 19).

## Amendment: sixty-four concurrent streams per generation — 2026-10-03

The pass-through now permits 64 concurrent streams per generation instead of 16.
A connection past the bound is closed before its TLS handshake, and the guest sees an unexpected EOF.
In one test, the workspace browser loaded an investor-relations page, which opened about fifteen connections that Chrome kept open.
A report script twenty seconds later lost five of its ten requests to the bound.
The per-stream byte bound of 2 GiB is unchanged.
The bound is a resource limit on one generation's relay threads, not a security boundary.
A refused connection is still not recorded as an attempt.
Since 2026-10-03 each generation's egress service writes a private log beside its configuration, naming each refusal at the stream bound and each relay failure by its fixed reason.
The log is operator diagnostics, not audit evidence.

## Amendment: a larger per-window audit budget — 2026-10-03

Each access window reserves an audit record before every DNS answer and connection, and that reservation is unchanged.
The default budget per window grows from 256 DNS answers and 128 connections to 2048 and 1024.
Nine skill runs with browser use in one generation spent 128 connections, and every later connection was refused as audit capacity unavailable.
An existing store made with a smaller budget widens in place when it opens; a narrower budget is still refused.
A relay ended by a fenced window now completes its gateway attempt as fenced, and one ended at its deadline completes as failed.
Both outcomes were refused at completion before, which left the attempt connected and raised out of the relay.

## Amendment, 2026-10-13: per-company served modes under node authority

Each company keeps its own egress mode.
Under node authority each company's saved document is compiled into its own subject policies, and the node world selects the mode per generation from that policy.
The data path therefore already enforces one mode per company.
The one-mode-per-deployment rule came from the launcher, the legacy policy source, and the control-plane save refusal added after the 2026-09-17 incident.
A node-authority launcher now serves every mode through `HOSTNAME_EGRESS_SERVED_MODES`.
The control plane accepts a saved mode that the served set contains, and the Network tab offers each served mode.
The launch mode only seeds a company that has no saved policy, and a restart does not rewrite a company's saved mode.
A launch without node authority keeps the single served mode and the launch-mode equality check of `require_saved_policy_mode`.
A change of mode still needs a fence and a complete installation, as above.
These are application guards over the existing host enforcement; this amendment adds no boundary.
A mode change on a running world still needs a live qualification.

## Prompt synthetic HTTPS refusal — 2026-10-16

ADR 0177 (not in this repository) adds timed local gateway admission before this fallback refusal.
Its fresh-resolution path amends the mapping-TTL rule only for local gateway contact.
Upstream admission still requires a live checked mapping.

An IPv4 synthetic HTTPS destination without a live packet grant returns a TCP reset.
The rule applies only to the assigned guest on `tap0`, source `10.77.0.2`, and port 443 in `198.18.0.0/15`.
The live exact address and port grant is checked first.
The response exception permits only a 40-byte IPv4 TCP reset with no IP options, TCP options, or payload.
The response goes only from the synthetic range and port 443 to the assigned guest on `tap0`.
Other ungranted traffic stays denied.
This permits a transport refusal, not application request or response bytes after expiry.
It changes no mapping, connection, window, policy, or generation deadline.
It does not give an expired mapping authority to dial an upstream destination.
The packet rules are an operating-system boundary.
This change makes no new security guarantee.

The required namespace test covers refusal before admission, timed expiry, explicit removal, and a flushed grant set.
It must prove that an existing connection cannot carry application data after expiry.
It must also prove that a new valid grant works and an ungranted port stays blocked.
Browser DNS recovery is a separate qualification.
Prompt refusal alone does not establish automatic browser recovery.

## Amendment, 2026-10-23: a five-second minimum mapping lifetime

A read-only diagnosis on 2026-10-23 found that guests could not open news.ycombinator.com under `allow-all`.
That name answers from 1.1.1.1 with an authoritative TTL of 0 or 1 second.
The trusted resolver refused a TTL below 1 second with SERVFAIL.
It also read the clock before the upstream question and refused a remaining lifetime below 1 second.
A TTL of 1 second and some upstream latency therefore also gave SERVFAIL.
The guest DNS service sent SERVFAIL to the guest, and Chrome reported `ERR_NAME_NOT_RESOLVED`.
The ADR 0177 revalidation path uses the same resolver and failed in the same way.

### Decision

A guest mapping lives for the larger of its authoritative TTL and 5 seconds.
The 60-second cap and every authority deadline in the rule above still apply.
The lifetime starts when the resolver has the answer, not when the question leaves.
A mapping made from a cached answer also lives at least 5 seconds.
No mapping lives past 60 seconds after its answer was resolved.
When the cap leaves less than 5 seconds, the resolver asks for a new answer.

### Conflict with the existing rule

The decision text above said that a mapping expires at the earliest of its authoritative DNS TTL and the other deadlines.
This amendment changes that rule for a TTL below 5 seconds.
The rule above now states the floor.
All other parts of the rule do not change.

### Why this does not widen the destination set

Connections go only to the addresses that the resolver returned for the mapping.
The floor does not add an address, a hostname, a port, or a mode.
Pinned upstream resolvers, response checks, alias checks, and rcode handling do not change.
NXDOMAIN and other negative answers keep their 5-second negative lifetime and give no mapping.
A mapping that the host holds a few seconds longer keeps its pinned addresses for that time.
A DNS answer that changes in that time cannot move the mapping to a new address.
So the floor decreases rebinding exposure; it does not increase it.

### Diagnostics

The generation DNS counts now include resolver outcome classes, without hostnames.
The classes are `upstream_nxdomain`, `upstream_servfail`, `upstream_timeout`, `upstream_error`, `upstream_invalid`, and `ttl_floor_applied`.
A well-formed question of a type that the guard does not answer is counted as `unsupported`, not `malformed`.
Chromium sends HTTPS (type 65) questions next to A and AAAA questions.
These questions still get NOTIMP.
The counts are operator diagnostics, not audit evidence.

### Claim discipline

The resolver floor and the counts are application guards.
The packet rules that admit only a live mapping stay the operating-system boundary.
This amendment makes no new security guarantee.

### What this amendment does not cover

It does not change the 60-second cap, the negative cache lifetime, or the hostname modes.
It does not answer HTTPS or SVCB questions.
It does not change the guest image or the guest browser relay.
ADR 0177 test 9 now expires a mapping after the 5-second floor, not after one second.

### Required behavioral tests

1. An answer with TTL 0 gives a mapping with TTL 5.
2. An answer with TTL 1 and 20 ms upstream latency per question gives a mapping with TTL 5.
3. TTLs of 5 seconds and more do not change, and the 60-second cap stays.
4. NXDOMAIN gives no mapping and is not stored as a positive answer.
5. ADR 0177 revalidation of an expired route for a TTL-1 name succeeds across a second boundary.
6. The DNS counts name each outcome class and contain no hostname.

## Note, 2026-11-01: dead egress code removed

This note records a code removal.
It does not change the decision, the modes, or the operating-system boundary.

The guardian no longer binds an access window to the hostname policy itself.
The node world (`NodeNetworkWorld` and `NodeHostnameNetwork`) binds, renews, succeeds and fences the generation window, and sends its window events to the audit sink.
Since an internal change every launcher that configures hostname egress sends the guardian the node marker `{'network_owner': 'node'}`.
The guardian now refuses every other hostname configuration.
The window audit store, the window archive and the off-host archive job: Dezk Enterprise covers this part; it is not in this repository.

`workspaces/hostname_packet.py` is removed.
It was a fixture for timed packet admission of one connection, and only its own tests called it.
The packet rules of the generation namespace in `browser_network.py`, `hostname_egress_namespace.py` and `hostname_node_network.py` do not change.

`workspaces/package_https_gateway.py` and `workspaces/package_https_transport.py` are removed.
They were a separate package HTTPS gateway, and no runtime caller used them.
ADR 0055 does not permit an independent package gateway lifecycle.
Guest package traffic uses the same generation DNS proxy and pass-through as other guest traffic.
This note gives no new evidence for required test 15.

`workspaces/package_egress.py` stays.
No runtime caller applies its Ubuntu defaults to the `defaults plus team list` mode.
The Guest package traffic section above is therefore not built at runtime.
An internal issue records this gap for an owner decision.

### Decision on the Ubuntu package defaults (2026-11-01)

The owner decided on 2026-11-01 to apply the Guest package traffic defaults at runtime.
`compile_hostname_policy` adds `archive.ubuntu.com` and `security.ubuntu.com` on HTTPS port 443 to the company defaults of the `defaults-plus-team` mode before it compiles.
The same compiler serves node publication and the network change preview, so each path shows the same policy.
The `team-only` mode still receives no implicit grant.
A company restriction or lock still applies to these hostnames as to any other default.
A company in `defaults-plus-team` gets a new policy revision at its next publication.
This is an application guard in the policy compiler; the generation DNS proxy, pass-through and packet rules enforce the compiled policy as before.
This decision does not give the evidence for required test 15.

## Amendment — 2026-11-12, internal changes: audit records for decisions, not for each allowed flow

- Status: Accepted. The owner decided this on 2026-11-12, after the first-principles review of database access (not in this repository).

### Decision of the amendment

1. An egress record is kept for each denial and each uncertain outcome, in every hostname mode.
2. An allowed DNS answer and an allowed connection are counted in their access window, and the window writes its totals once, when it ends.
   They get no record of their own.
3. The window counters and the gateway, dial and connection state of each generation stay in the memory of its generation child process.
   They are not written to PostgreSQL for each event.
4. The synthetic mapping state stays host-local, beside the computer, because only that computer's generation child uses it.
5. Network observation (ADR 0120) counts in memory and writes its rows in batches.

### Context of the amendment

- On one install a guest connection made about 30 egress writes, about 15 of them synchronous, and nothing read the per-connection rows after the connection ended.
- Every write locked one world-wide configuration row, so all DNS answers and connections of a host waited for each other.
- These records are not privileged effects under ADR 0103, and ADR 0120 says that flow records are not audit records.
  The project rule (not in this repository) on audit capacity before a privileged effect therefore does not require them.
- The window reservation before each DNS answer wrote no DNS record.

### Not covered by the amendment

- Audit records for policy changes and operator actions, which stay as they are.
- The change in code, which follows in its own merge requests.

## Amendment — 2026-11-14, an internal change: the window counts do not refuse

### Decision

1. An allowed DNS answer or connection is counted in its access window, as the amendment of 2026-11-12 says.
   A high count does not refuse the next decision.
2. An ended, expired, rebound or mismatched window still refuses at once.
3. The stored window profile keeps its DNS and connection slot sizes, so that existing stores open unchanged.
   They no longer limit a window.
4. The counts are an application guard and operator diagnostics.
   They are not a security boundary, and they are not audit evidence for each flow.

### Context

- The amendment of 2026-10-03 sized 2048 DNS answers and 1024 connections for one audit record each.
- After the amendment of 2026-11-12 an allowed flow has no record of its own, so the limit protected no audit capacity.
- A window is renewed while its generation runs, so its counts never go down.
- On 2026-11-14 a computer reached 1024 connections after 2 h 17 min.
  Every later DNS answer and connection was refused until the computer restarted.

### Not covered

- The gateway, connection and mapping store bounds, which are not per window.

## Note, 2026-11-23, an internal change: the open form of the audit rule

The owner decided this on 2026-11-23, with the amendment of 2026-11-23 to decision 5 of [docs/editions.md](../editions.md).
The section "Audit and privacy" says that the egress service reserves durable audit capacity before it opens a window.
That rule does not change in the commercial edition.
In the open edition, the egress service calls its `AuditSink` before it opens a window, and a failed call stops the start.
The open sink is `NullAudit`, so the open edition keeps no window record and makes no audit claim for a window.
Each egress refusal of this ADR stays in both editions.
The policy binding in the state database refuses an absent, fenced, rebound or expired window on each DNS answer and each connection.

This note does not change the packet, DNS or gateway enforcement.
It does not cover a capacity host in the open edition.

## Amendment — 2026-11-24, an internal change: idle streams give their slots to new connections

### Decision

1. The bound of 64 concurrent relayed streams per generation does not change.
2. At the bound, a new connection takes the slot of the stream that is idle longest.
   That stream must be in its relay and must have moved no byte in either direction for at least 5 s.
   The stream ends within one relay loop of 0.1 s, and its attempt completes as `closed`.
3. A stream that is still before its relay is not reclaimed.
   This includes a stream that waits for its ClientHello, its authorization or its dial, and each connector proxy stream.
4. While reclaimed streams end, at most 8 more streams relay, so the service never relays more than 72 streams.
5. When no stream can give its slot, the new connection is closed before its TLS handshake, as before.
6. The service log notes the first refusal or reclaim at once.
   After that it writes at most one line a minute with the count of refusals and reclaims, the last destination and the five destinations that hold the most slots.
7. A new connection that takes a slot passes the same policy, mapping, window and address checks as any other connection.

### Context

- On the Community clean install on 2026-11-24 the agent's browser reopened an advertising-heavy page on each computer start.
- The page held all 64 slots with connections to about sixty advertising hosts within 10 to 30 s of each start.
- Each other connection was then closed, and the guest saw `SSL: UNEXPECTED_EOF_WHILE_READING` for every host.
- The relay has no idle end, so a kept-alive browser connection holds its slot until a peer closes it.
- A cap per destination host does not help here, because the slots were held by many different hosts with one or two streams each.
- A short wait for a free slot does not help either, because idle streams hold their slots for minutes.

### Limits

- The bound and the reclaim are an application guard on the relay threads and sockets of one service, not a security boundary.
- Agents that share a computer share its slots, and one agent's idle stream can be reclaimed for another agent's connection.
- A request that waits more than 5 s for its answer can be reclaimed when it is the stream idle longest at the bound.
- When all 64 streams moved bytes in the last 5 s, a new connection is still refused.
- A refused connection is still not recorded as an attempt; the service log is operator diagnostics, not audit evidence.

This amendment does not change the egress policy, the allow list, the packet rules or the per-stream byte bound.
It applies to both editions, because they run the same egress service.
