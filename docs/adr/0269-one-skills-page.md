# ADR 0269: One skills page for each agent

- Status: Accepted on 2026-11-06 by the product owner (an internal issue)
- Date: 2026-11-06
- Decision owners: Product owner, model and agent lane, control plane lane
- Issue: An internal issue
- Amends: [ADR 0122](0122-bot-selected-skills.md), [ADR 0132](0132-curated-skills-hub-customer-discovery.md), [ADR 0202](0202-chat-commands-and-personal-skills.md), [ADR 0247](0247-one-skills-hub.md)

## Acceptance — 2026-11-06

The owner accepted this record as written.
The open questions below stay open, and each one must have an answer before the step that depends on it.

## Scope

This record replaces the member's skills screens with one page for each agent.
Each skill has one switch.

This record does not change what a skill can do, because a skill grants no tool or permission.
It does not change publication, verification, scans, the company library or the hub supply of ADR 0247.
It does not change `/learn`, `/remember` or the `/name` command.
It does not change the Manage view, where an administrator reviews and publishes skills.
It does not cover the room page (an internal issue).

## Context

The owner found the skills screens confusing.

The same skills appear in these places.

| Where | Meaning of on |
| --- | --- |
| Side panel | A short list, with links to the drawer and the hub |
| Drawer: Attached to this conversation | On for this conversation |
| Drawer: Selected for this agent | On for this agent |
| Drawer: Your skills | A file on the member's computer |
| Skills Hub | A separate page with its own search and tabs |
| Edit agent: Always load skills | Read on each turn |

The drawer also shows a Start computer button.
It is there because a personal skill is a file on the member's computer (ADR 0202).
The member's selections are on the host, so an agent's own skills need no computer.
The page also shows internal values, such as a raw identifier and a scan label.

### Hermes

The owner requires a check of Hermes before a design.
These facts come from the pinned Hermes 0.22.5 source.

- `web/src/pages/SkillsPage.tsx` is one page with search, a switch on each skill, and the hub as a view of that page. A switch applies to one profile.
- `hermes_cli/skills_config.py` turns a skill off for all platforms or for one platform.
- `website/docs/user-guide/features/skills.md` makes each installed skill a slash command, and a message can name up to five.
- The `-s` argument preloads a skill when a session starts. No page has a control for one conversation.

A Hermes profile is the nearest match to a Dezk agent.

### Grok Bot

One third-party guide says that a member enables a skill for a Bot under Settings, Plugins, Yours, and uses it from the `/` menu.
That guide describes no control for one conversation.
This was not checked against the provider's own documents, so it is not evidence that no such control exists.

## Decision

### One page

An agent's Skills page holds one list with one search.

```
 Skills for Model check 743                            [ Search skills ]
 All · On for this agent · Yours                       [ + New skill   ]

 ●  team-handbook      Answer from the team handbook     Company    [On ]
    Always use it                                                   [ ☐ ]
 ●  inbox-triage       Sort what needs attention         Platform   [On ]
 ○  meeting-recap      Turn notes into a recap           Platform   [Off]
 ○  my-weekly-report   Draft my Friday report            Yours      [Off]
 ↑  project-plan       A newer version is available      Platform   [Update]

 Your own skills not used here show when your computer is on.
```

- The list holds Platform, Company, Yours and public skills. The source is a small label on the row.
- The list shows the newest revision of each skill, as an internal issue does in the hub.
- Each row has one switch.
- Always use it sits on the row of a skill that is on, and it leaves Edit agent.
- A click on a row opens the skill's text.
- A member does not see a raw identifier or a scan label. The Manage view keeps them.
- A public skill keeps its own action, because the company controls its install.

The Skills tab of the side panel is this page. See the amendment below.
The Skills drawer goes.
The Skills Hub page becomes this page. With no agent, it asks the member to choose one.

### One meaning of on

On an agent that the member owns, the switch means on for this agent.
The page has no attach control, so one meaning applies on that page.
A member uses a skill once with `/name` in a message, which Hermes also does.

On a shared agent, a member cannot change the agent's skills.
See the amendment below.

A stored attachment on the member's own agent keeps working until its conversation ends.
The page shows no control for a new one.

### No computer button

The page never starts a computer and never offers to.
A personal skill that an agent uses shows from the selection store, with the computer on or off.
Other personal skills show when the computer is on, and one line says so.
A member can make a new skill only while the computer is on. With the computer off, the row of actions says that, and Files stays the way to start the computer.

## Control classification

The page is a presentation, and it grants nothing.
Each action keeps its existing owner, company and audience checks.
The Always use it limit stays as it is.

## Amendment: no shared agent switch — 2026-11-06

The owner changed this record on 2026-11-06, before order 4.

The accepted record gave a shared agent a switch that read On for this conversation.
Its reason was wrong.
It said that a member of a shared agent would lose the only way to add a skill.
ADR 0132 had already removed that way: no page calls `skill_attach`, and a page only shows and removes a stored attachment.
So the switch would be a new feature, not a kept one.

- A shared agent has no switch.
- Its page says that only the owner can change its skills, and that it can still look up Company and Platform skills.
- It does not list the owner's selections, because they are private.
- A stored attachment stays visible and removable.

No page adds an attachment, so `on` has one meaning on each agent.

## Amendment: the list is the tab — 2026-11-06

The owner changed this record on 2026-11-06, after order 5.

The accepted record made the side panel a count that opened the page.
That gave a member two clicks and a count with no use.

- The Skills tab shows the list, its search and its filters.
- The tab has no count and no Manage skills button.
- The Skills drawer goes, and `/skills` opens the tab.
- A row stacks its text, so that it fits the panel.
- The tab opens on the On filter, and All and Public are one click away. The owner chose this default on 2026-11-06.

## Rejected options

- **A switch for one conversation on a shared agent.** See the amendment.
- **Keep attach as a second control on each row.** Two meanings of on stay, and this is the main confusion.
- **Keep the Skills Hub as a separate page.** Two searches stay.
- **Keep Start computer.** A member who manages skills does not expect to start a computer.
- **Auto-load a skill for a room or channel, as Hermes does for a channel.** This is a separate feature and is not part of this change.

## Open questions

1. **Default for a Company or Platform skill.** An agent can read these with no selection. Does the switch show off for them, and is that clear to a member?
2. **Hub skills that this install lacks.** How does a row show a skill that the hub must copy first (ADR 0247)?
3. **Grok Bot.** Does it have a control for one conversation on a team Bot?

Each question must have an answer before the step that depends on it.

Answer to question 2, 2026-11-06: a hub skill that this install lacks is a normal row that is off.
Its switch copies the skill first, and then selects it, as `/skills add` does.
It has no text to read until that copy exists.

Order 5 delivered, 2026-11-06.
A member who opens `/skills/` goes to the home page.
That address now holds only the Manage skills page, for a member with the catalog capability.
It does not select a skill for an agent or search public skills.
An administrator who wants to stage a hub skill turns it on in a list first, which keeps a local copy.

## Delivery

| Order | Deliverable | Observable completion |
| --- | --- | --- |
| 1 | The page, with one list and one switch on an owned agent | A member changes an agent's skills on one page. |
| 2 | Always use it on the row | Edit agent has no skill list. |
| 3 | Your own skills, with no computer button | With the computer off, the page offers no start action. |
| 4 | The shared agent view | A member of a shared agent sees who can change its skills. |
| 5 | The hub in the page, and the drawer and panel list removed | A member finds one Skills page. |

Help guides change with each step, as ADR 0265 requires.

## Amendment — 2026-11-09, issue 956

The owner removed Always use it.
The Skills tab rows have no such checkbox.
ADR 0088, section "Skills a bot always loads are removed", gives the evidence and the details.
