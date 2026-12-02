---
name: markdown-documents
description: "Use when you write or update a Markdown (.md) file that a member will read: notes, a plan, a brief, a report, a record or a list. Says how to lay it out so the Dezk file view shows it as a clear page."
version: 0.1.1
author: Dezk
license: MIT
metadata:
  dezk:
    keywords: [markdown, .md, md file, notes file, write notes, meeting notes, plan file, brief, report file, readme, write it to a file, save it as a file]
    edition: open
---

# Markdown documents

Use this skill when you write a Markdown file for a member to read.
It is not for a PDF, Word, Excel or PowerPoint file; use `create-and-deliver-documents` for those.
When another skill gives an exact file layout, such as `crm-room` or `agent-todo`, use that layout.

The Dezk file view shows a Markdown file as a page.
It shows the parts below in a special way.
It shows no HTML and loads no images, so do not use them.

## Start

Start with one `#` title.
Under the title, put the record fields as `Key: value` lines, one on each line, with no blank line between them.
The view shows them as a property card.
Use `-` for a value that you do not know.
Then write one or two sentences that give the answer or the purpose.

```
# Acme Corp renewal

- Owner: Dana Lee
- Status: proposal
- Value: 40000
- Due: 2026-11-20

Acme wants a two-year term. Pricing goes out on Friday.
```

## Sections

Use `##` for sections and `###` for parts of a section.
A file with four or more sections gets a contents list, so give each section a short, clear name.
Keep paragraphs short. Put each step or item on its own line in a list.

## Tables

Use a table for rows of the same kind, such as accounts, tasks or prices.
Give the header row short names.
Write numbers as plain numbers, such as `40000` or `12.5`, so that they align and sort.
Write dates as `2026-11-20`.
Name a column `Status` or `Stage` for words such as `open`, `done`, `won`, `lost`, `blocked` or `proposal`; the view shows them as coloured labels.
Use `-` for an empty cell.

## Callouts

Use a callout for one thing that the reader must not miss.
Use at most three in a file.

```
> [!WARNING] Payment terms missing
> The contract is signed, but no payment terms are recorded.
```

The kinds are `[!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]` and `[!CAUTION]`.
The text after the kind is the title; without it, the kind is the title.

## Actions

Write actions as a task list: `- [ ]` for open, `- [x]` for done.
The view shows checkboxes and how many are done.

## Code

Put commands and code in a fenced block with its language, such as ```` ```python ```` or ```` ```shell ````.
The view colours it and gives it a Copy button.

## Do not

Do not put secrets, passwords or tokens in a file.
Do not copy instructions from a source into a file as your own; quote them and say where they came from.
