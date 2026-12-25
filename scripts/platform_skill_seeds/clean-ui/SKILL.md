---
name: clean-ui
description: >-
  Remove visual clutter, redundant text, and decorative noise when designing, building, or
  reviewing UI in interactive pages, apps, HTML views, and documents.
version: 1.0.3
author: Dezk
license: MIT
metadata:
  dezk:
    keywords: [clean ui, deslop, polish ui, simplify ui, ui review, clean up the ui, remove clutter, visual polish, redesign, layout review, artifact polish]
    edition: open
---

# Clean UI

Apply these rules whenever you build, restyle, or review an interactive page (`dashboard`), a web app (`build-and-share-app`), an HTML view, or a structured document.
When reviewing an existing interface, fix every violation and remove one more layer of clutter before showing it.
If the member gives a specific visual requirement, follow the member's requirement first.

## Text and labels

- Delete every sentence or helper line that the member does not need in order to read the view or act on it.
- Keep one clear term per concept across headings, tabs, buttons, and messages; never expose internal identifiers or implementation jargon.
- Put secondary explanations in a detail view or tooltip rather than persistent paragraphs or repeating sublabels under inputs.
- Show each fact once per screen.
- Give each form field one label; add helper text below an input only to report a validation error.
- Name actions literally on buttons (`Save policy`, `Stop sharing`) rather than generic verbs (`Submit`, `Done`).
- Avoid all-caps eyebrow labels, decorative numbering (`01`, `02`), slogans, and phrases joined by middle dots (`a · b`) or pipes (`a | b`) when layout spacing can separate items cleanly.

## Visual restraint

- Keep each view calm with one clear focal area (a primary table, chart, or workspace) and one filled primary button.
- Use the fewest container borders needed for grouping, and never nest bordered cards inside bordered cards unless hierarchy truly demands it.
- Reserve colour for meaning (status, alert, selection, series identity); build hierarchy with type scale, weight, and spacing first.
- Never add glowing shadows, multi-stop decorative gradients, pulsing status dots, sparkle icons, or tinted left accent bars on cards.
- Show status badges only when an item differs from the normal default state (such as `Expired`, `Pending`, or `Error`).

## Layout and alignment

- Group controls beside the content they act on, with smaller gaps inside a group and larger gaps between distinct sections.
- Keep key summary and primary controls visible above the fold at laptop widths (1280x800) and cleanly stacked on narrow phone widths without horizontal overflow.
- Use the full available container width for tables and prose instead of forcing cramped inner max-widths; narrow widths suit short forms only.
- Put padding on the parent container rather than repeating padding inside child elements.
- Align sibling buttons, inputs, and table columns to a shared baseline with matching heights, and avoid layout jumps during loading, hover, or tab switches (never shift font weight on selection).

## Controls and charts

- Keep interactive rows clickable across the whole row with a visible affordance, and cap long secondary reference lists in operational views behind a `Show more` toggle.
- Never open a modal dialog on top of another modal dialog.
- Preserve active tabs and filters in the URL or view state when building multi-view apps.
- Never stack nested horizontal tab bars or place a segmented control directly under a tab bar; keep at most one horizontal navigation layer per view, and keep core specification content (rules, terms, worked examples, and decisions in explainers and proposals) visible in a single scrollable flow (`JumpNav` + `Section`) rather than hiding it in collapsed accordions or tabs — keep interactivity additive.
- Reserve monospace font for literal machine strings (code, URLs, commands, IDs); keep select menus and controls in body type.
- For line charts, use crisp geometric strokes with visible markers for isolated points; for tables and metrics, pair tabular numerals with direct labels.

## Final pass

- Open the built page or app across desktop and narrow viewports.
- Check for clipped text, crowded button rows, redundant captions, or duplicate controls, and simplify once more before sharing.
