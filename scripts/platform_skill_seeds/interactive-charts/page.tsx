// Starter page for interactive-charts: the charts that charts.py wrote to data.json, one tab each.
// Copy it into pages/<slug>/page.tsx; keep the parts the member asked for and adapt the text.
import {useState} from 'react';
import {Heatmap, Page, Scatter3D, ScatterChart, Section, Surface3D, Tabs, usePageData,
  type PointSeries, type PointSeries3D} from 'page-kit';

type Data = {
  title: string; purpose?: string; source: string; rows: number; notes: string[];
  scatter?: {series: PointSeries[]; xLabel: string; yLabel: string};
  heatmap?: {rows: string[]; columns: string[]; values: (number | null)[][]; counts: number[][]; method: string; missing: string};
  points3d?: {series: PointSeries3D[]; xLabel: string; yLabel: string; zLabel: string};
  surface?: {x: number[]; y: number[]; z: (number | null)[][]; labels: string[]};
};
type View = 'scatter' | 'heatmap' | 'points3d' | 'surface';
const NAMES: Record<View, string> = {scatter: '2D points', heatmap: 'Correlation', points3d: '3D points', surface: 'Surface'};

export default function Charts() {
  const data = usePageData<Data>();
  const views = (Object.keys(NAMES) as View[]).filter(view => data[view]);
  const [view, setView] = useState<View>(views[0]);
  const smallest = data.heatmap ? Math.min(...data.heatmap.counts.flat()) : 0;
  return <Page title={data.title} description={data.purpose}>
    {views.length > 1 && <Tabs value={view} onChange={setView} tabs={views.map(value => ({value, label: NAMES[value]}))}/>}
    {view === 'scatter' && data.scatter && <Section title={`${data.scatter.yLabel} by ${data.scatter.xLabel}`}>
      <ScatterChart series={data.scatter.series} xLabel={data.scatter.xLabel} yLabel={data.scatter.yLabel}/>
    </Section>}
    {view === 'heatmap' && data.heatmap && <Section title="Correlation" description={`${data.heatmap.method}; at least ${smallest} rows a pair. ${data.heatmap.missing}.`}>
      <Heatmap rows={data.heatmap.rows} columns={data.heatmap.columns} values={data.heatmap.values}
        scale="diverging" min={-1} max={1} missingLabel="Undefined"/>
    </Section>}
    {view === 'points3d' && data.points3d && <Section title={`${data.points3d.zLabel} over ${data.points3d.xLabel} and ${data.points3d.yLabel}`}>
      <Scatter3D series={data.points3d.series} xLabel={data.points3d.xLabel} yLabel={data.points3d.yLabel} zLabel={data.points3d.zLabel}/>
    </Section>}
    {view === 'surface' && data.surface && <Section title={`${data.surface.labels[2]} over ${data.surface.labels[0]} and ${data.surface.labels[1]}`}>
      <Surface3D x={data.surface.x} y={data.surface.y} z={data.surface.z}
        xLabel={data.surface.labels[0]} yLabel={data.surface.labels[1]} zLabel={data.surface.labels[2]}/>
    </Section>}
    <p className="pk-muted pk-small">From {data.source}, {data.rows} rows.{data.notes.length ? ' ' + data.notes.join(' ') : ''}</p>
  </Page>;
}
