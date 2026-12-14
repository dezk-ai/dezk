"""Bounded CSV starter: scatter, 3D scatter, a complete surface, or correlation.

Run with .science-env/bin/python. Output must be a new directory.
Edit a copy for a different analysis; keep input checks and record the changes.
"""
import argparse
import csv
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import shutil


def read_csv(path):
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError('CSV exceeds the 32 MiB starter limit.')
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, None)
        if not header or any(not name for name in header) or len(set(header)) != len(header):
            raise ValueError('Headers must be nonempty and unique.')
        if len(header) > 50:
            raise ValueError('CSV exceeds the 50-column starter limit.')
        data = []
        for number, row in enumerate(rows, 2):
            if len(row) != len(header):
                raise ValueError(f'Malformed CSV row {number}.')
            if len(data) >= 100_000:
                raise ValueError('CSV exceeds the 100,000-row starter limit.')
            data.append(row)
    if not data:
        raise ValueError('CSV has no observations.')
    return header, data


def main(args):
    import numpy as np
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import plotly.graph_objects as go

    source = args.input.resolve(strict=True)
    header, rows = read_csv(source)
    columns = args.columns if args.mode == 'heatmap' else [args.x, args.y] + ([args.z] if args.mode in ('scatter3d', 'surface') else [])
    if not columns or any(not name or name not in header for name in columns) or len(set(columns)) != len(columns):
        raise ValueError('Name distinct existing numeric columns for this chart.')
    if args.mode == 'heatmap' and len(columns) < 2:
        raise ValueError('Correlation needs at least two numeric columns.')
    numeric = {}
    for name in columns:
        values = []
        for number, row in enumerate(rows, 2):
            cell = row[header.index(name)].strip()
            try:
                value = float(cell) if cell else math.nan
            except ValueError:
                raise ValueError(f'{name}, row {number} is not numeric.') from None
            if cell and not math.isfinite(value):
                raise ValueError(f'{name}, row {number} is not finite.')
            values.append(value)
        numeric[name] = np.array(values)
    missing = {name: int(np.isnan(values).sum()) for name, values in numeric.items()}
    if args.mode != 'heatmap' and any(missing.values()):
        raise ValueError('Selected coordinates contain missing values; choose an explicit rule before plotting.')
    if args.mode != 'heatmap' and len(rows) > 20_000:
        raise ValueError('Chart exceeds the 20,000-point limit; aggregate or sample explicitly.')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    figure = plt.figure(figsize=(8, 6), layout='constrained')
    checks = {}
    if args.mode == 'heatmap':
        # Pairwise complete observations are explicit; undefined is never a measured zero.
        matrix = np.full((len(columns), len(columns)), np.nan)
        counts = np.zeros(matrix.shape, dtype=int)
        for i, left in enumerate(columns):
            for j, right in enumerate(columns):
                valid = np.isfinite(numeric[left]) & np.isfinite(numeric[right])
                counts[i, j] = valid.sum()
                x, y = numeric[left][valid], numeric[right][valid]
                if len(x) >= 2 and np.ptp(x) > 0 and np.ptp(y) > 0:
                    matrix[i, j] = np.corrcoef(x, y)[0, 1]
        cmap = plt.get_cmap('RdBu_r').copy()
        cmap.set_bad('#bdbdbd')
        axes = figure.add_subplot()
        image = axes.imshow(np.ma.masked_invalid(matrix), cmap=cmap, vmin=-1, vmax=1)
        axes.set_xticks(range(len(columns)), columns, rotation=45, ha='right')
        axes.set_yticks(range(len(columns)), columns)
        figure.colorbar(image, ax=axes, label='Pearson r; grey = undefined')
        if len(columns) <= 10:
            for (i, j), value in np.ndenumerate(matrix):
                axes.text(j, i, f'{value:.2f}' if np.isfinite(value) else 'missing', ha='center', va='center', fontsize=8)
        cells = [[float(value) if np.isfinite(value) else None for value in row] for row in matrix]
        chart = go.Figure(go.Heatmap(z=cells, x=columns, y=columns, zmin=-1, zmax=1,
                                    colorscale='RdBu_r', hoverongaps=False, customdata=counts,
                                    hovertemplate='%{y} / %{x}<br>r=%{z}<br>n=%{customdata}<extra></extra>',
                                    texttemplate='%{z:.2f}' if len(columns) <= 10 else None,
                                    colorbar={'title': 'Pearson r'}))
        chart.update_layout(plot_bgcolor='#bdbdbd', annotations=[{'text': 'Grey = undefined; pairwise complete observations',
                            'xref': 'paper', 'yref': 'paper', 'x': 0, 'y': 1.12, 'showarrow': False}])
        checks = {'correlation': cells, 'pair_counts': counts.tolist(), 'missing_rule': 'pairwise complete; undefined is grey'}
    else:
        x, y = numeric[args.x], numeric[args.y]
        if args.mode == 'scatter':
            axes = figure.add_subplot()
            axes.scatter(x, y)
            chart = go.Figure(go.Scatter(x=x.tolist(), y=y.tolist(), mode='markers'))
        else:
            z = numeric[args.z]
            axes = figure.add_subplot(projection='3d')
            if args.mode == 'scatter3d':
                axes.scatter(x, y, z)
                chart = go.Figure(go.Scatter3d(x=x.tolist(), y=y.tolist(), z=z.tolist(), mode='markers'))
            else:
                xs, ys = sorted(set(x)), sorted(set(y))
                pairs = {(left, right): value for left, right, value in zip(x, y, z, strict=True)}
                if len(pairs) != len(rows) or len(xs) * len(ys) != len(rows):
                    raise ValueError('Surface needs a complete grid with unique coordinate pairs; no interpolation is implicit.')
                grid = np.array([[pairs[left, right] for left in xs] for right in ys])
                gx, gy = np.meshgrid(xs, ys)
                surface = axes.plot_surface(gx, gy, grid, cmap='viridis', vmin=float(z.min()), vmax=float(z.max()))
                figure.colorbar(surface, ax=axes, label=args.z, shrink=0.6, pad=0.15)
                chart = go.Figure(go.Surface(x=xs, y=ys, z=grid.tolist(), colorscale='Viridis', colorbar={'title': args.z}))
                checks['grid_shape'] = list(grid.shape)
            axes.set_zlabel(args.z)
            axes.set_box_aspect((float(np.ptp(x)) or 1, float(np.ptp(y)) or 1, float(np.ptp(z)) or 1))
            axes.view_init(elev=25, azim=-60)
            chart.update_layout(scene={'xaxis_title': args.x, 'yaxis_title': args.y, 'zaxis_title': args.z, 'aspectmode': 'data'})
        axes.set_xlabel(args.x)
        axes.set_ylabel(args.y)
        chart.update_layout(xaxis_title=args.x, yaxis_title=args.y)
    axes.set_title(args.title)
    chart.update_layout(title=args.title)
    figure.savefig(output / 'chart.png', dpi=150, bbox_inches='tight', pad_inches=0.3)
    plt.close(figure)
    chart.write_html(output / 'chart.html', include_plotlyjs=True, full_html=True)
    # Retain the validated trace data for an independent numeric check.
    (output / 'chart.json').write_text(chart.to_json() + '\n')
    shutil.copyfile(__file__, output / 'analysis.py')
    lock = Path(__file__).with_name('core.lock')
    if lock.is_file():
        shutil.copyfile(lock, output / 'core.lock')
    checks['columns'] = {}
    for name, values in numeric.items():
        valid = values[np.isfinite(values)]
        q1, q3 = np.percentile(valid, [25, 75]) if len(valid) else (0, 0)
        checks['columns'][name] = {'missing': missing[name], 'outliers_iqr': int(((valid < q1 - 1.5 * (q3 - q1)) | (valid > q3 + 1.5 * (q3 - q1))).sum()),
                                   'min': float(valid.min()) if len(valid) else None, 'max': float(valid.max()) if len(valid) else None}
    manifest = {'input': {'path': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                         'bytes': source.stat().st_size, 'rows': len(rows), 'columns': header},
                'parameters': {**vars(args), 'input': str(source), 'output': str(output)},
                'checks': checks, 'excluded_rows': 0, 'units': 'Use column labels with units; this starter does not infer units.',
                'packages': {name: importlib.metadata.version(name) for name in ('numpy', 'pandas', 'scipy', 'statsmodels', 'scikit-learn', 'plotly', 'matplotlib')},
                'outputs': {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(output.iterdir())}}
    (output / 'report.json').write_text(json.dumps(manifest, indent=2, allow_nan=False) + '\n')
    print(json.dumps({'output': str(output), 'rows': len(rows), 'missing': missing}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mode', choices=('scatter', 'scatter3d', 'surface', 'heatmap'), required=True)
    parser.add_argument('--x')
    parser.add_argument('--y')
    parser.add_argument('--z')
    parser.add_argument('--columns', nargs='+')
    parser.add_argument('--title', required=True)
    try:
        main(parser.parse_args())
    except (ValueError, OSError, csv.Error) as error:
        parser.exit(1, str(error) + '\n')
