/* ADR 0224: the typed interface of the page runtime, version 1. A bot's page
 * module compiles against this file on the host, and the runtime implements it.
 * A changed or removed name or prop is a new runtime version; an added name keeps
 * version 1, because every version-1 page still compiles and runs. */
declare module 'page-kit' {
  import type {ReactNode} from 'react';

  export type Tone = 'neutral' | 'good' | 'warning' | 'bad';

  /** The page's `data` object, as the bot wrote it. */
  export function usePageData<T = Record<string, unknown>>(): T;

  /** The page frame: a title, an optional description, and the content. */
  export function Page(props: {title?: string; description?: string; children?: ReactNode}): ReactNode;
  /** A titled block of content, optionally targeted by JumpNav via `id`. */
  export function Section(props: {id?: string; title?: string; description?: string; children?: ReactNode}): ReactNode;
  /** Smooth-scroll section navigation bar for long editorial documents. */
  export function JumpNav(props: {items: readonly {id: string; label: string}[]}): ReactNode;
  /** Items side by side that wrap on a narrow screen. */
  export function Row(props: {children?: ReactNode}): ReactNode;

  /** One figure with a label; `change` is a signed fraction, for example 0.12 for +12%. */
  export function Stat(props: {label: string; value: ReactNode; change?: number; note?: string; tone?: Tone}): ReactNode;
  export function Badge(props: {tone?: Tone; children?: ReactNode}): ReactNode;
  /** Opens an https address in a new tab after click/keyboard activation, honoring company link policy. */
  export function Link(props: {href: string; children?: ReactNode; copy?: boolean}): ReactNode;
  /** When the data was read; `stale` marks a value kept from an earlier read. */
  export function Freshness(props: {asOf: string; stale?: boolean; source?: string}): ReactNode;

  export type Column<R> = {
    key: keyof R & string;
    label?: string;
    align?: 'start' | 'end';
    sortable?: boolean;
    href?: (keyof R & string) | ((row: R) => string | null | undefined);
    format?: (value: R[keyof R], row: R) => ReactNode;
  };
  /** A table that sorts by a column, searches its text, wraps prose cells when `wrap` is set, and shows `pageSize` rows at a time. */
  export function Table<R extends Record<string, unknown>>(props: {
    rows: readonly R[]; columns: readonly Column<R>[]; search?: boolean; pageSize?: number; empty?: string;
    wrap?: boolean; rowTone?: (row: R) => 'total' | 'good' | 'warning' | 'bad' | undefined;
  }): ReactNode;

  export type Option<V extends string> = V | {value: V; label: string};
  export function Select<V extends string>(props: {
    label: string; value: V; options: readonly Option<V>[]; onChange: (value: V) => void;
  }): ReactNode;
  export function Toggle(props: {label: string; checked: boolean; onChange: (checked: boolean) => void}): ReactNode;
  export function SearchBox(props: {label?: string; value: string; onChange: (value: string) => void}): ReactNode;
  export function Tabs<V extends string>(props: {
    value: V; tabs: readonly {value: V; label: string}[]; onChange: (value: V) => void;
  }): ReactNode;

  export type Series = {label: string; values: readonly number[]};
  export function BarChart(props: {
    labels: readonly string[]; series: readonly Series[]; title?: string; stacked?: boolean;
    format?: (value: number) => string;
  }): ReactNode;
  export function LineChart(props: {
    labels: readonly string[]; series: readonly Series[]; title?: string; format?: (value: number) => string;
  }): ReactNode;

  /** Points on two number axes; each series is a pair of equal-length lists. Up to 5000 points a series. */
  export type PointSeries = {label: string; x: readonly number[]; y: readonly number[]};
  export function ScatterChart(props: {
    series: readonly PointSeries[]; title?: string; xLabel?: string; yLabel?: string; format?: (value: number) => string;
  }): ReactNode;
  /** A grid of values: `values[row][column]`; null is a missing cell, drawn apart from zero. Up to 120 by 120. */
  export function Heatmap(props: {
    rows: readonly string[]; columns: readonly string[]; values: readonly (readonly (number | null)[])[]; title?: string;
    scale?: 'sequential' | 'diverging'; min?: number; max?: number; format?: (value: number) => string;
    missingLabel?: string; annotate?: boolean;
  }): ReactNode;
  /** Points in three dimensions that the member turns by dragging or with the arrow keys. */
  export type PointSeries3D = {label: string; x: readonly number[]; y: readonly number[]; z: readonly number[]};
  export function Scatter3D(props: {
    series: readonly PointSeries3D[]; title?: string; xLabel?: string; yLabel?: string; zLabel?: string;
    aspect?: 'cube' | 'data'; format?: (value: number) => string;
  }): ReactNode;
  /** A surface over a grid: `z[row][column]` is the height at `y[row]`, `x[column]`; null leaves a gap. Up to 120 by 120. */
  export function Surface3D(props: {
    x: readonly number[]; y: readonly number[]; z: readonly (readonly (number | null)[])[]; title?: string;
    xLabel?: string; yLabel?: string; zLabel?: string; aspect?: 'cube' | 'data'; format?: (value: number) => string;
  }): ReactNode;

  /** A number in the member's locale. */
  export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string;

  /** Layout and feedback primitives (additive runtime v1). */
  export function Card(props: {title?: string; subtitle?: string; tone?: Tone; action?: ReactNode; children?: ReactNode}): ReactNode;
  export function Callout(props: {title?: string; tone?: Tone; children?: ReactNode}): ReactNode;
  export function Grid(props: {columns?: number; minWidth?: number; gap?: number; children?: ReactNode}): ReactNode;
  export function Progress(props: {value: number; max?: number; label?: string; showValue?: boolean; tone?: Tone}): ReactNode;
  export function Slider(props: {
    label: string; value: number; min: number; max: number; step?: number;
    format?: (value: number) => string; onChange: (value: number) => void;
  }): ReactNode;
  export function SegmentedControl<V extends string>(props: {
    label?: string; value: V; options: readonly Option<V>[]; onChange: (value: V) => void;
  }): ReactNode;
  export function Button(props: {
    variant?: 'primary' | 'secondary' | 'ghost'; size?: 'sm' | 'md'; disabled?: boolean;
    onClick: () => void; children?: ReactNode;
  }): ReactNode;

  /** Additional 2D and compact charts (additive runtime v1). */
  export function AreaChart(props: {
    labels: readonly string[]; series: readonly Series[]; title?: string; stacked?: boolean;
    format?: (value: number) => string;
  }): ReactNode;
  export function DonutChart(props: {
    items: readonly {label: string; value: number}[]; title?: string; centerLabel?: string;
    centerValue?: ReactNode; format?: (value: number) => string;
  }): ReactNode;
  export function Sparkline(props: {
    values: readonly number[]; tone?: Tone; label?: string; height?: number;
    format?: (value: number) => string;
  }): ReactNode;

  /** Declarative interactive node-and-edge flow diagram (additive runtime v1). */
  export type DiagramTone = 'neutral' | 'ink' | 'blue' | 'teal' | 'green' | 'amber' | 'coral' | 'violet';
  export type FlowNode = {id: string; label: string; subtitle?: string; tone?: DiagramTone; group?: string; badge?: string};
  export type FlowEdge = {from: string; to: string; label?: string; dashed?: boolean};
  export type FlowGroup = {id: string; label: string; tone?: DiagramTone};
  export function FlowDiagram(props: {
    nodes: readonly FlowNode[]; edges: readonly FlowEdge[]; groups?: readonly FlowGroup[];
    direction?: 'LR' | 'TB'; title?: string; selectedId?: string | null; onSelectNode?: (id: string) => void;
  }): ReactNode;
}
