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
- Frame and layout: `Page`, `Section`, `Row`, `Grid`, `Card`, `Callout`, `Badge`, `Stat`, `Freshness`, `Link`, `formatNumber`.
- Controls and feedback: `Table` (sort, search, paging), `Select`, `Toggle`, `SearchBox`, `Tabs`, `Progress`, `Slider`, `SegmentedControl`, `Button`.
- Charts: `BarChart`, `LineChart`, `AreaChart` (`stacked` option), `DonutChart` (`items`, `centerLabel`, `centerValue`), `Sparkline` (`values`, `tone`, `label`).
- Declarative interactive diagrams: `FlowDiagram` (`nodes`, `edges`, `groups`, `direction: 'LR' | 'TB'`, `selectedId`, `onSelectNode`).

These props are not the props of other chart or UI libraries:

- `BarChart`, `LineChart`, and `AreaChart`: `labels`, one string for each bar or point, and `series`, a list of `{label, values}`. They do not take `data` or `datasets`.
- `DonutChart`: `items`, a list of `{label, value}`, plus optional `centerLabel` and `centerValue`.
- `FlowDiagram`: `nodes` (`{id, label, subtitle?, tone?, group?, badge?}` where `tone` is `'neutral' | 'blue' | 'teal' | 'green' | 'amber' | 'coral' | 'violet'`), `edges` (`{from, to, label?, dashed?}`), `groups` (`{id, label, tone?}`), `direction` (`'LR' | 'TB'`), `selectedId`, and `onSelectNode`.
- `Tabs`: `value`, `onChange` and `tabs`, a list of `{value, label}`.
- `Select` and `SegmentedControl`: `label`, `value`, `onChange` and `options`, a list of strings or `{value, label}`.
- `Slider`: `label`, `value`, `min`, `max`, `step`, `onChange`.
- `Table`: `rows` and `columns`, a list of `{key, label, align, sortable, format}`; `align` is `start` or `end`, never `left` or `right`.

Use React state for what the member changes on the page, such as a tab, a filter, a slider, or clicking a `FlowDiagram` node to drive a detail `Card`.
Add a chart only when the data has a time or a category to compare.

## Visual craft and restraint

- Keep cards and sections flat with clean spacing rather than nesting bordered containers inside cards or adding decorative drop shadows.
- Omit generic `Snapshot` or `Active` status badges and zero-count/total vanity `Stat` tiles unless the member asked for counts or an item differs from normal (`Warning`, `Stale`, `Error`).
- Align numeric table columns to `'end'`, keep one concept per cell or metric, and separate metadata items with spacing rather than `' · '` string concatenation.
- Reserve semantic colour tones (`good`, `warning`, `bad`) for genuine thresholds and exceptions, and verify the page reads cleanly in both light/dark themes and print view.
- Never nest horizontal tab bars or place a `SegmentedControl` or secondary horizontal filter strip directly inside a `Tabs` panel; use at most one horizontal navigation bar per page.
- For long-form specifications, proposals, explainers, and reports, prefer a single scrollable editorial page with clearly headed `Section` blocks (using a left side list or compact `SearchBox`/`Select` only when switching many peer worked examples or filtering rows) instead of hiding document sections behind top-level tabs. Reserve `Tabs` for genuinely distinct peer views (such as live summary vs. change log).

## Interactive visual explainers and custom diagrams

When the member asks for an interactive visual explainer, clickable system walk-through or animated concept diagram beside the chat, prefer `FlowDiagram` (with `selectedId` + `onSelectNode` driving a detail `Card` or `Callout` and `SegmentedControl`/`Slider`/`Tabs`) before hand-coding SVG geometry.
When writing custom inline React SVG inside `Page`/`Section`, always style fills, strokes and text using the host `page-kit` CSS variables so light and dark themes stay harmonious and high contrast:
- Backgrounds and borders: `var(--pk-bg)`, `var(--pk-panel)`, `var(--pk-surface)`, `var(--pk-line)`, `var(--pk-line-soft)`
- Text and hierarchy: `var(--pk-text)`, `var(--pk-muted)`, `var(--pk-accent)`, `var(--pk-accent-bg)`
- Semantic series fill + border + accent triples: `var(--pk-s0)`..`var(--pk-s6)` with translucent backgrounds `var(--pk-s0-bg)`..`var(--pk-s6-bg)`
Never hardcode `#FFFFFF`, `#000000` or raw hex palettes inside inline SVGs, and pair `stroke` with `var(--pk-s*)` and `fill` with `var(--pk-s*-bg)` when grouping related components.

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
