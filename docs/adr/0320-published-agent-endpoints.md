# ADR 0320: Published Agent Endpoints

- Status: Accepted on 2026-12-29 by the product owner
- Date: 2026-12-29
- Decision owners: Product owner, model and agent lane, control plane lane
- Builds on: [ADR 0316](0316-durable-agent-jobs.md) section 5, [ADR 0053](0053-standing-schedule-authority.md), [ADR 0201](0201-published-app-panes.md)

## Scope

This record lets a member publish an endpoint of an agent.
An endpoint is a web address that starts one agent with one instruction that the member approved before.
Any service that can send an HTTPS `POST` can use it.
No part of this record is for one named service.

The product owner gave two rules on 2026-12-29:

- the first endpoints are generic;
- a sender cannot send a prompt: the instruction is defined before.

This record does not cover these items:

- an adapter for one service, such as a code host, a mailbox or a chat platform;
- an answer to the sender with the result of the run;
- free text, a file or an image from a sender;
- a network path to a Dezk that has no address that the sender can reach;
- a call from an endpoint into an agent's computer;
- a security qualification.

## Context

A member can publish an app of an agent (ADR 0138, not in this repository).
The agent proposes it, the member approves it on a card in the chat, and the member can pause or stop it.
A published app can receive a `POST`, but it cannot start its agent.

ADR 0316 section 5 defines an event that starts a background turn.
Its proposed amendment of 2026-12-28 adds a signed webhook that the member makes in a panel.
That amendment has two limits for a generic endpoint:

- It accepts only the signature form of Standard Webhooks, and many services can send only a fixed secret in a header.
- It gives the model up to 16 KiB of the sender's text, in a frame that marks it as untrusted.
  The frame is a guard and not a guarantee: a sender can write text that reads as an instruction.

## Decision

### 1. The instruction is defined before

An endpoint has one instruction.
The member reads it and approves it, and only the member can change it.
A change is a new approval.

A request starts that instruction.
It cannot add to it, replace it, or select a different agent, model, tool or limit.

### 2. A sender gives only declared values

An endpoint can declare fields, at most 16.
The default is no field: each request then only starts the instruction.

A field has a name, a place in the JSON body, and one of these types:

| Type | What it accepts |
| --- | --- |
| Choice | One of at most 32 values that the member approved |
| Whole number | A number between two limits |
| Yes or no | `true` or `false` |
| Date and time | An RFC 3339 time |
| Identifier | At most 64 characters of `A-Z`, `a-z`, `0-9`, `-`, `_` and `.` |

There is no type for free text, for a web address or for a list.
An endpoint has at most two Identifier fields, and one run gets at most 512 characters of Identifier values in all.
So a sender cannot join many values into a long text.

A field is required or optional.
A missing optional value is absent from the list, and an invalid optional value is refused as an invalid required one is.

The host reads only the declared places.
A request with a missing required value or an invalid value gets `400` and starts nothing.
The host drops each other part of the body.
The dropped parts are in no turn, no record and no log, and the model never gets them.

The model gets the instruction of the member, and then the values as a closed list of names and values.
The host does not write a value into the text of the instruction.
The values stay marked as data from outside.

When the agent needs more, it reads it with its own tools.
For example, the sender gives the number of a failed build, and the agent reads that build through the member's connector.
What it reads there is untrusted content, as in each other turn.

A filter can name one place in the body and at most 32 values that start a run.
The host checks the filter before the fields.
A request with no such value, or with a different one, gets the normal answer and starts nothing.
So a service that sends many kinds of events gets no error for the kinds that the endpoint does not use.

### 3. How a sender proves itself

The member selects one check for each endpoint.

- **Secret in a header.** The sender sends the endpoint's secret in `Authorization: Bearer` or in one header that the member names.
  The host keeps only a digest of the secret.
- **Signed request.** The sender signs as Standard Webhooks says, as in the amendment of ADR 0316.
  This is the better check, because a copied request stops working after 300 seconds.

The host makes the secret and shows it once.
The member can replace it, which ends the old one at once.
There is no endpoint with no secret, and no secret in the address, because addresses are in logs.

A request has at most 32 KiB, and the host stops reading at this limit, before it checks a secret or a signature.
It also limits the time to read the body, the rate of a sender and the requests at one time, as the amendment of ADR 0316 does.
The host checks the secret or the signature before it reads the body as JSON.
An unknown, paused or stopped endpoint gives the same `404` as a failed check.
A failed check is a wrong or missing secret, and a wrong, missing, malformed or expired signature.

With a secret in a header, the member can name the header that holds the sender's delivery identifier.
The host then drops a repeat for 7 days.
The host compares identifiers only after the secret is right, only within one endpoint, and only for a request that it accepted.
A repeat gets the normal answer.
An identifier has at most 256 characters, and a longer one gets `400`.
With no such header, or with an empty one, each request is a new event.

### 4. Publish

The agent gets a tool, `endpoint.publish`, with the name, the instruction, the fields, the filter and the check.
The tool makes a request and publishes nothing, as `app.publish` does.
Its result never has the address or the secret.
An agent can use it only in a turn that the member started, so an event cannot make an endpoint.

The card in the chat shows:

- the agent and the full instruction;
- each field, with its place in the body, its type and its accepted values;
- the filter, with its place and its values;
- the check, with each header that the endpoint names;
- the highest number of runs in an hour, and the highest spend of a run and of an hour;
- if the address can be reached from outside, as section 6 says.

The member can change the limits on the card, and then selects **Publish endpoint** or **Decline**.
After the approval, the card shows the address and the secret once, with a copy control for each.
The secret is only in the open page of the member.
It is not in the conversation, its history or its export, and no model gets it.
**Send a test event** starts one run with values that the member enters.
It does not show that an outside sender can reach the address, and the card says so.

The member can also make an endpoint without the agent, in the place that lists it.

The endpoints are in one list with the published apps.
There the member can pause, resume, replace the secret, replace the address, and stop.
An approval ends after 30 days, and the member then resumes it, as in ADR 0316.

### 5. What a run can do

A run of an endpoint is an event job of ADR 0316, with its limits, its place in the queue and its quiet window.
Requests that arrive in the quiet window start one run, with a list of at most 20 sets of values and within the limit for Identifier values.
The panel shows how many more there were.

The run has the limits that the amendment of ADR 0316 gives to an event's turn: it changes no saved note, and it makes no routine, goal, background job, message or endpoint.

A tool that sends or changes something outside Dezk asks the member in each run.
An approval that the member gave earlier for the agent and the tool does not apply.
The card can list the tools that already have such an approval, each with a choice that is off: "Let this endpoint use it without asking".
The choice has effect only while the earlier approval stands: when the member removes that approval, the endpoint asks again.
This answers the open item of the amendment of ADR 0316 for endpoints.

### 6. The address

The address is `https://<Dezk address>/chat/hooks/<id>`, on the web server that exists.
The identifier is random and gives no authority.
Dezk opens no port, and the request never enters the agent's computer.

The card and the list compare the address with what a sender needs:

- a loopback address: "Only this computer can reach this address."
- a private address or a local name: "Only services on the same network can reach this address."
- each other address: no warning, because Dezk cannot prove that it is reachable.

A warning does not stop the member.
It links to the guide for an HTTPS address.

### 7. Company setting

The company setting `agent_endpoints` controls the feature, and it is off by default.
A security administrator changes it.
When it is off, no endpoint accepts a request, no agent has the tool, and the endpoints stay in the list as paused.
The host then also refuses to make, approve, resume or test an endpoint, and to turn one on for an app.
The setting also controls the event triggers of the amendment of ADR 0316.

### 8. An app starts its agent

This part comes after the generic endpoints.

A published app can have one or more endpoints of its own agent, with the same instruction, fields and limits.
The page of the app sends the values to a reserved path below its own address.
The web server answers that path itself and does not pass it to the app.
So the app has no secret, and the page needs no other network permission.

The web server takes the request only from the page of that app in its current visit.
It needs the value of the visit, the content type `application/json`, and the origin that the browser gives to that page.
A request from another site, another app or another page of Dezk is refused, also when the person is signed in.
At each request the host checks that the visitor is still signed in, still has access to the app, and that the app is not public.
The host knows the app and the signed-in visitor from the visit, and not from the request.
It adds the visitor to the values as the member identifier of the host, in the form of an Identifier, and never as a name that a person can edit.
The host reserves the name of this value, so no declared field can have it, and it does not count in the limits for Identifier fields.
Requests of different visitors never join into one run.
This shows which session sent the request, and not that the person selected a button: the code of the app can send it alone.

It is off for each app until the owner turns it on, on the same card.
An app that is open to anyone with the link cannot use it, because its visitor is not known.
When the owner makes an app public, its endpoints pause.
The owner's limits apply, and each visitor has a lower one.

### 9. Editions

The product owner decided on 2026-12-29 that endpoints are in the open edition.
[The editions](../editions.md) says what each edition has.

| Part | Open edition | Commercial edition |
| --- | --- | --- |
| Generic endpoints: a defined instruction, declared values, and a secret or a signature | Yes | Yes |
| The card, the list, pause and stop | Yes | Yes |
| The run and spend limits of each endpoint | Yes | Yes |
| The company setting `agent_endpoints` | Yes | Yes |
| An app starts its agent | Yes | Yes |
| Audit records of endpoints and their runs | No | Yes |
| Company spend caps, which also count the runs of endpoints | No | Yes |
| An adapter for a service that needs OAuth, if a later record adds one | No | Yes |

The checks of a request are the same code in both editions.

### Audit

This section applies to the commercial edition.
The open edition calls the same audit interface, which keeps no record there, and it makes no audit claim.

The host reserves audit capacity before it makes, changes or stops an endpoint, and before it starts a run.
The record has the endpoint, the member, the agent and the outcome, and for a run that an app starts, the visitor.
It has no secret and no value.
Each failed check is counted, and the list shows the count to the member.

### Control classification

Each check in this record is an application guard in trusted host code.
None is a security boundary.
The microVM stays the operating-system boundary of the agent's computer.

## Consequences

A member can connect a service to an agent with an address and a secret, with no code when the service can send a header.
A hostile sender that has the secret can start the approved instruction, up to its limits, with values of the approved types.
The Identifier type is the only place for words that the sender selects.
Words with hyphens between them are possible there, at most 512 characters in one run.
The card says this beside such a field, and the agent proposes a Choice or a Whole number where one is sufficient.

Some uses are not possible, such as "summarize the text of this message".
The agent must read that text from its source with a tool.

A service that sends only a fixed body of its own works when the needed values are in that body.
A service that can send no header and no signature does not work.

A run costs money with no person present, so the limits and the end of the approval are important.

This record changes the proposed amendment of ADR 0316: an event's turn gets the declared values, and not the text of the sender.
The two must agree before one of them is released.

## Rejected defaults

- The text of the sender in an untrusted frame: the product owner requires a defined instruction, and a frame is only a guard.
- A free text field with a length limit: a short text can still be an instruction.
- Values inside the text of the instruction: a value then looks like the words of the member.
- An endpoint for one named service first: each service then needs its own code, and most members use a different one.
- A secret in the address: proxies, browsers and service logs keep addresses.
- An endpoint inside an app: the secret would be in the agent's computer, and the computer would have to run.
- Earlier tool approvals in an endpoint's run: nobody sees the run when it starts.
- The feature on by default: it lets a person outside the company start work.

## Open implementation decisions

- The names of the fields that the host refuses, and the limits of a place in the JSON body.
- If a signed request in the form of one more family of services is a third check: a named header, a prefix, and hexadecimal or base64 text.
- The layout of the card and of the list.
- The lower limit of one visitor of an app.
- If the page of an app sends the value of the visit in a header, so that it is not in one more address.

## Delivery

1. The fields and the two checks, in place of the sender's text in the event triggers of ADR 0316.
2. The tool, the card, the list and the company setting.
3. The help guide.
4. An app starts its agent.

## Required behavioral tests

1. A request with a right secret starts the approved instruction, and the turn has only the declared values.
2. A sentence in an undeclared part of the body is in no turn, no record and no log.
3. A value of a wrong type, a Choice that is not listed, an Identifier with a space or a letter outside `A-Z` and `a-z`, and a missing required value get `400` and start nothing.
   Many requests in one quiet window give the model at most 512 characters of Identifier values.
4. A request cannot change the instruction, the agent, the model, a tool or a limit.
5. A wrong secret, a wrong or expired signature, an unknown endpoint and a paused endpoint give the same answer.
   A body over the limit is refused before the secret is checked, and an event that the filter does not name gets the normal answer.
6. The agent's request makes no endpoint before the member approves it, and the secret is in no turn and in no stored conversation.
7. An event's turn cannot make an endpoint.
8. A tool that sends or changes something outside Dezk asks again in the run, also with an earlier approval, unless the member selected it on the card and the earlier approval still stands.
9. With the company setting off, each endpoint refuses requests at once, and the host refuses to make, approve, resume or test one.
10. A loopback and a private address show their warning, and the member can still publish.
11. An app starts only the endpoints of its own agent, a public app starts none, and the program of the app never gets the request.
    The same request from another site, from another app or without the visit is refused.
12. A run stops at the limits of the hour and of the spend.
