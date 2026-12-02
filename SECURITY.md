# Security of Dezk Community Edition

This statement says what Dezk Community Edition protects, what each control is, and what it does not protect.
No external security review of the Community Edition has occurred. This statement is not a security guarantee.

## Report a problem

Do not open a public issue for a security problem.
Send the report to security@equ.digital, with the steps that show the problem.

- We acknowledge the report within 3 business days.
- Within 10 business days we confirm the problem, give its severity, and name a contact for it.
- We aim to release a fix within 30 days for a critical problem, 60 days for a high one, and 90 days for a medium or low one.
- We ask you to wait 90 days from the report before you disclose it, or until the fix is released if that comes first. For a complex fix we can agree a later date with you.
- We do not take action against research that is done in good faith, that does not access or change other people's data, and that does not degrade a service.

This policy covers the code of this repository.
It does not cover hosted services or the infrastructure of the Dezk maintainers.

## What each control is

Each row gives the design and the class of a control.
No external review has tested these controls.

| Control | What it is |
| --- | --- |
| One Firecracker microVM for each member's computer | An operating-system boundary: KVM, the Firecracker jailer, and a cgroup and namespaces for each computer. |
| Network rules of each group (hostname and IPv4) | Enforced on the host by the network gateway and the host firewall rules of each computer, outside the computer. |
| Encryption of conversation content, attached files and computer disks | An application guard with keys on the same host. Each member has a conversation key and each computer disk has a disk key, in key files under `<state root>/local-keys` that only the service user or root can read. It protects a copy of the data without that key folder, such as a database dump or a disk image. It does not protect against root, the service user or a copy of the full state root. It has no KMS. |
| Model provider keys and web search keys | Held on the host in the open secret store, outside the members' computers. The store is a file that the service user can read; it is not encrypted. |
| Tenant rules: a member sees only their own company and the rows that their roles allow | Application checks in the web service and the database queries. |
| Write approvals of connector calls, tool and app policy | Application checks on the host. |
| Sign-in with a password and an authenticator app | Application checks; passwords are stored as Django password hashes. |
| The agent's answers and tool choices | Not a control. A model can be wrong or be misled by the content that it reads. |

## What the Community Edition does not protect

- **No protection at rest from the host.** Conversation content, attached files and computer disks are encrypted, but their keys are in files on the same host. Other database rows, the open secret store and the logs are not encrypted by the application. There is no KMS, key audit, key rotation or key backup. A loss of the key folder makes the content and the disks unreadable. Use an encrypted disk or volume for the host.
- **No audit record.** The Community Edition keeps no audit record of member or operator actions, and it makes no audit claim.
- **Browser sessions.** A member's browser in their computer can hold that member's own sign-ins. Agents that share a member's computer are not isolated from one another.
- **Actions in the browser.** What an agent does in the browser is not reviewed or approved one by one.
- **The office tools that come with Hermes** keep the member's token in that member's computer.
- **The host itself.** A person with root on the host can read all data of the install.
- **Network reach to the web service.** The install serves on the host only; putting it on a public address, with TLS, is your configuration.

## Supported versions

Security fixes go into the newest release.
