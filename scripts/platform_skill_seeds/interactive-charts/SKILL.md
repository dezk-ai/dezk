---
name: interactive-charts
description: "Use it when the member asks for a chart they can explore in the chat. Show the member's numbers as interactive 2D and 3D charts in the chat - scatter plots, correlation heatmaps, 3D points and surfaces that they hover over and turn."
version: 1.1.8
author: Agent Platform
license: MIT
metadata:
  dezk:
    keywords: [scatter plot, scatterplot, 3d chart, 3d surface, surface chart, surface plot, interactive chart, interactive charts]
    edition: open
---

# Interactive Charts

Use this skill when the member wants a chart to explore in the chat: points they hover over, a heatmap, or a 3D view that they turn.
A chart that the member sees in the chat comes only from this skill.
A Plotly HTML file runs in the chat only where the company lets pages run, and it is about 5 MB, so never offer one as the chat view.
For a file to download, a report, or a figure for a paper, use the data-analysis skills, which write Plotly HTML and a PNG.
For a page with tables, filters and text, use dashboard; its charts are bar and line charts.
This skill draws no bar, line or pie chart. For one of those, use the dashboard skill, even when the member names this skill, and say why in one line.
This skill grants no permission, network access or file access beyond what you already have.

The chart is a page that the member sees in the chat.
It has no network access and cannot save what the member changes.
It draws at most 5000 points a series and a grid of at most 120 by 120.

## 1. Agree what to show

Confirm which columns go on which axis, their units, and what one row is.
Choose the chart that fits: a scatter for two numbers, a heatmap for how columns relate, 3D points or a surface when a third number depends on two others.
Use a 2D chart when it shows the result as clearly; do not use 3D only for decoration.
Use the data that the member gives; use synthetic data only when they ask for an example.

## 2. Make the chart data

For a CSV, always make `data.json` with `charts.py`.
Do not write a shorter script in its place, even when the data looks simple.
`charts.py` applies the rules for missing values, undefined correlations, duplicate grid points and limits, and a chart does not show when another script breaks them.

This bundle carries `charts.py` and `page.tsx`.
Do not shorten, rewrite or summarize `charts.py`.
Your instructions list your Pages folder, such as `/run/workspace/home/pages/contract-desk`.
Keep `charts.py` in `pages/`, and make the folder `<Pages folder>/<slug>/`.
Copy the helper files with `execute_code`. Never retype them, and never save a file from a read result by hand.
First set `names = ["charts.py"]`, `target = "/run/workspace/home/pages"` and `save_as = {}`.
For section 3, set `names = ["page.tsx"]` and `target = "<Pages folder>/<slug>"`, and run the cell again.
Set them first, then run the code below unchanged in that cell, with `execute_code`.
It copies a file only when its copy is missing or differs, and it copies all of them or none. When it cannot, it prints a line that starts with `Stop:`; then do not run it again.
When you read this skill with `attached_skills.view`, set `tool = "attached_skills.view"` first in that cell.

```python
from hermes_tools import copy_skill_files, host_read
skill, tool = "interactive-charts", globals().get("tool") or "catalog_skills.view"
try:
    hashes = {name: host_read(tool, {"name": skill, "file_path": name})["sha256"] for name in names}
    result = copy_skill_files(skill, str(target), hashes, save_as, tool)
except Exception as error:
    result = {"error": f"{type(error).__name__}: {error}"}
print(f"Stop: {result['error']}" if result.get("error") else result)
```

If this fails, say that the helper could not be copied, and do not write a substitute.

Run `python3 pages/charts.py data <file.csv> <Pages folder>/<slug> --title "<title>"` with one or more of:
- `--scatter X,Y` or `--scatter X,Y,GROUP` for 2D points, one series for each value of GROUP (at most 6).
- `--heatmap A,B,C` for the Pearson correlation of those columns, pairwise complete, with the row count of each pair.
- `--points3d X,Y,Z` or `--points3d X,Y,Z,GROUP` for 3D points.
- `--surface X,Y,Z` for a surface: one row for each X and Y pair on a grid.

It writes `<Pages folder>/<slug>/data.json` and prints what it left out.
It refuses duplicate grid points, too many groups and too large a grid; aggregate, bin or sample first, and tell the member what you did.
A blank or non-numeric cell is missing: it is left out of points, and it stays empty in a heatmap or a surface; it is never zero.
A correlation with fewer than 3 pairs, or with a column that has one value, is undefined and stays empty.
For data that is not a CSV, write `data.json` yourself in the same shape and apply the same rules.
When `charts.py` cannot make a chart that the member needs, say why, and say that you made that chart another way.

## 3. Build and show the page

Copy `page.tsx` into `<Pages folder>/<slug>/page.tsx` with the cell in section 2.
It shows one tab for each chart in `data.json`; keep it as it is, or remove the parts the member did not ask for.
It imports only `react` and `page-kit`.
The page-kit charts take these props, which are not the props of other chart libraries:
- ScatterChart: `series`, a list of `{label, x, y}` with equal-length number lists, and `xLabel`, `yLabel`.
- Heatmap: `rows`, `columns`, and `values[row][column]`, with null for a missing cell; `scale` is `sequential` or `diverging`, with `min` and `max`.
- Scatter3D: `series`, a list of `{label, x, y, z}`, and `xLabel`, `yLabel`, `zLabel`.
- Surface3D: `x`, `y`, and `z[row][column]`, the height at `y[row]` and `x[column]`, with null for a gap.
- The 3D charts take `aspect`: `cube` scales each axis to fill the box, `data` gives all axes one scale; use `data` only when the axes share a unit.

Run `python3 pages/charts.py build <Pages folder>/<slug>`, then call file.show with `<Pages folder>/<slug>/<slug>.page.json`.
When the result lists type errors with `page.tsx(line,column)`, fix `page.tsx`, build again, and show it again.
When pages cannot be checked or the company turned them off, say so and offer the data-analysis files instead.

## 4. Check before you answer

Check two or three values in `data.json` against the CSV with a separate calculation, for example a point, a correlation and its row count.
Tell the member what each chart shows, what was left out and why, and that they can hover over a value and drag or use the arrow keys to turn a 3D chart.
Do not describe a correlation as a cause.

## Pitfalls

- Writing your own script instead of running `charts.py` on a CSV.
- Writing a static HTML file or a PNG instead of the page when the member wants to explore the chart in the chat.
- Filling a missing value or an undefined correlation with zero.
- Putting the data into `page.tsx` instead of `data.json`.
- Using the props of Plotly or another chart library.
- Promising that the page saves changes, fetches new data or exports the chart: it cannot.
