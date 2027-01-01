# Building, changing and keeping a page

Reference for the dashboard skill's build step and for later changes.

## Data files

For a snapshot, the folder has `page.tsx` (from the starter `page.tsx`) and `data.json`:
one object with a `title`, an `asOf` ISO time with its offset, such as `2026-11-06T09:00:00-05:00`, and the values that the page shows.
The starter reads `purpose`, `unit` and `items`, a list of `{id, name, group, value, note}`; give these, or change `page.tsx` to read only the fields that you write.
The page must state clearly when it is a snapshot and show its date with `Freshness`.

For a page that stays current, the folder has `page.tsx` (from `dashboard.tsx`) and `dashboard.json`, with these fields:

- `title`, `purpose`, and `updated` (an ISO time).
- `columns`: a list of `{key, label, source}`; the key `id` is reserved.
- `rows`: a list of objects with a string `id` and one value for each column key.
- `freshness`: for each column key, `{asOf, stale, error}`.
- `attention`: a list of `{row, reason}`.
- `changes`: a list of `{at, row, field, from, to}`, newest first.
- `sources`: for each source name, how you read it. The page never gets this object.

Write the data file from the CSV files in `data/` with `execute_code`; never type its values.
Keep data out of `page.tsx`.
Put only what the page shows in the data file; never credentials, tokens, or full connector results.

## page.tsx

It imports only `react` and `page-kit`, and it reads its data with `usePageData()`.
`page-kit` provides:
- Frame and layout: `Page`, `Section` (`id`, `title`, `description`), `JumpNav`, `Row`, `Grid`, `Card`, `Callout`, `Badge`, `Stat`, `Freshness`, `Link`, `formatNumber`.
- Controls and feedback: `Table` (sort, search, paging, `wrap`, `rowTone`), `Select`, `Toggle`, `SearchBox`, `Tabs`, `Progress`, `Slider`, `SegmentedControl`, `Button`.
- Charts: `BarChart`, `LineChart`, `AreaChart` (`stacked` option), `DonutChart` (`items`, `centerLabel`, `centerValue`), `Sparkline` (`values`, `tone`, `label`).
- Declarative interactive diagrams: `FlowDiagram` (`nodes`, `edges`, `groups`, `direction: 'LR' | 'TB'`, `selectedId`, `onSelectNode`).

These props are not the props of other chart or UI libraries:

- `BarChart`, `LineChart`, and `AreaChart`: `labels`, one string for each bar or point, and `series`, a list of `{label, values}`. They do not take `data` or `datasets`.
- `DonutChart`: `items`, a list of `{label, value}`, plus optional `centerLabel` and `centerValue`.
- `FlowDiagram`: `nodes` (`{id, label, subtitle?, tone?, group?, badge?}` where `tone` is `'neutral' | 'ink' | 'blue' | 'teal' | 'green' | 'amber' | 'coral' | 'violet'`), `edges` (`{from, to, label?, dashed?}`), `groups` (`{id, label, tone?}`), `direction` (`'LR' | 'TB'`), `selectedId`, and `onSelectNode`.
- `JumpNav`: `items`, a list of `{id, label}` matching `<Section id="...">` targets for sticky smooth-scroll section navigation.
- `Tabs`: `value`, `onChange` and `tabs`, a list of `{value, label}`.
- `Select` and `SegmentedControl`: `label`, `value`, `onChange` and `options`, a list of strings or `{value, label}`.
- `Slider`: `label`, `value`, `min`, `max`, `step`, `onChange`.
- `Table`: `rows`, `columns` (`{key, label, align, sortable, href, format}`; `align` is `'start'` or `'end'`, never `'left'` or `'right'`), plus optional `wrap` (wraps prose cells neatly while keeping numeric columns `'end'`/`nowrap`) and `rowTone` (`row => 'total' | 'good' | 'warning' | 'bad' | undefined` to style summary and total rows).
- `Link`: `<Link href={url}>Label</Link>` (optional `copy={false}`). Opens validated `https://` URLs in a new tab after click or keyboard activation with a separate Copy button, honoring company link policy. When a link is blocked, Dezk explains why and offers Copy only when policy allows.
- Clickable table cells: set `href: 'url'` (or `href: row => row.url`) on a `Table` column so the cell text renders as a `<Link>` with a Copy button:
  `{key: 'title', label: 'Merge request', href: 'web_url'}`

Use React state for what the member changes on the page, such as a tab, a filter, a slider, or clicking a `FlowDiagram` node to drive a detail `Card`.
Add a chart only when the data has a time or a category to compare.

## Visual craft and restraint

- Keep cards and sections flat with clean spacing rather than nesting bordered containers inside cards or adding decorative drop shadows.
- Omit generic `Snapshot` or `Active` status badges and zero-count/total vanity `Stat` tiles unless the member asked for counts or an item differs from normal (`Warning`, `Stale`, `Error`).
- Align numeric table columns to `'end'`, always pass `wrap` on `Table` when cells hold sentences or descriptions, mark summary/total rows with `rowTone`, keep one concept per cell or metric, and separate metadata items with spacing rather than `' · '` string concatenation.
- Reserve semantic colour tones (`good`, `warning`, `bad`) for genuine thresholds, exceptions, and legends, and verify the page reads cleanly in both light/dark themes and print view.
- Never nest horizontal tab bars or place a `SegmentedControl` or secondary horizontal filter strip directly inside a `Tabs` panel; use at most one horizontal navigation bar per page.
- Show, don't hide: for specifications, proposals, explainers, and reports, build a single scrollable editorial page using `Section id="..."` blocks and a top `JumpNav` so every term, rule, worked example, and decision is immediately readable and prints completely. NEVER hide core rules or definitions inside collapsed `+` accordions or split document sections across `<Tabs>`. Layer interactivity cleanly on top (for example live table search, a worked-example/calculator widget beside or within the examples section, or clickable diagram node focus) without hiding the written content. Reserve `Tabs` for compact peer views on operational dashboards (such as live status vs. change log).

## Editorial document & visual explainer craft

When building a visual explainer, architecture proposal, or system walk-through:
- **Opening rhythm:** Start with a concise scope/date line, clear display heading, executive summary paragraph, and—when summarizing structure—a compact 2–4 item structure key beside it rather than floating KPI boxes.
- **Hero architecture visual:** Prefer one unified visual explaining all actors, flows, and semantic outcomes together (using either `FlowDiagram` with `tone: 'ink'` for the focal centerpiece node, or a structured CSS grid / inline SVG styled purely with `--pk-*` tokens) rather than hiding diagram states behind mode-toggle buttons. Pair a high-contrast central hub (`background: var(--pk-text); color: var(--pk-bg)` or `tone: 'ink'`) with at most two restrained semantic hues (`var(--pk-good)` and `var(--pk-bad)`) and a clear inline legend.
- **Inline React SVG styling:** Always style fills, strokes, and text using the host `page-kit` CSS variables so light and dark themes stay harmonious and high contrast:
  - Backgrounds and borders: `var(--pk-bg)`, `var(--pk-panel)`, `var(--pk-surface)`, `var(--pk-line)`, `var(--pk-line-soft)`
  - Text and hierarchy: `var(--pk-text)`, `var(--pk-muted)`, `var(--pk-accent)`, `var(--pk-accent-bg)`
  - Semantic series fill + border + accent triples: `var(--pk-s0)`..`var(--pk-s6)` with translucent backgrounds `var(--pk-s0-bg)`..`var(--pk-s6-bg)`
  Never hardcode `#FFFFFF`, `#000000`, or raw hex palettes inside inline SVGs or custom CSS.

## Build results

`python3 pages/page.py build <Pages folder>/<slug>` checks the folder and writes `<Pages folder>/<slug>/<slug>.page.json`.
When the result lists type errors with `page.tsx(line,column)`, fix `page.tsx` and build again.
When the result says that pages cannot be checked, give the content as a Markdown or CSV file instead and say so.
If the member's company turned interactive pages off, the member sees the page source; tell them that an administrator controls this in Security.

## Change the page

For a change of content, update the CSV files and write the data file again; for a change of layout or controls, edit `page.tsx`.
Build again in the same folder and show the same path again.
The member sees the new version and can go back to an earlier one.

## Share the page

Do this when the member asks to share, publish, or get a link for a page.
The page needs no server: do not write one, do not make an HTML copy, and do not call app.publish.
Call page.publish with the path of the `.page.json` that you showed.
It shares nothing; the chat shows the Share confirmation for that page, and only the member confirms.
Then tell the member that the confirmation is under your reply and that they choose who can open the page.
Company members open it inside Dezk; anyone with the link can open it only if the member chooses that.
The link shows a copy of the page as it is now: a later change does not change it, and they can share again.
They stop the link or replace it on the Shared page.
If page.publish is not offered, tell them to use Share under the shown page; with no Share either, their company turned sharing off.
Put no private data in a page that the member wants to share.

## Keep the page current

Do this only for a page that stays current, and only after the page shows.
Call cronjob_manage with action `create` and the agreed cadence as `schedule`, for example `every 1h` or `weekdays at 9am`.
Give a prompt that names the folder: "Use the dashboard skill to refresh <Pages folder>/<slug>/."
Give `preload_tools` with `terminal`, `file.show`, and the tools that read the sources.
The member sees and can cancel the routine.
Nothing is scheduled until the result returns a `job_id`.
If no `job_id` returns, build a snapshot instead and say so.

## Refresh on each run

A folder can be in `pages/` or `dashboards/`, and it keeps working in either place.
Plan the refresh as a run (the skill's step 1), with one unit for each source.
For each source, read it again and update its rows in the CSV files of `data/`.
When a read fails, keep the last good value in the CSV file, set `stale` to true and `error` to a short reason, and keep its `asOf`.
Never replace a good value with an error or empty read.
Compare the new values with the old ones.
Add each material change to `changes`, and compute `attention` again.
Set `updated`, build the package again, and show it again only when something changed or a row needs attention.
Otherwise, answer in one line that nothing changed.
