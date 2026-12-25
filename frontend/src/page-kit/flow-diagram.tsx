/* ADR 0224: declarative layered FlowDiagram component for interactive visual explainers in page-kit. */
import {useId, useMemo, type KeyboardEvent} from 'react';

export type DiagramTone = 'neutral' | 'ink' | 'blue' | 'teal' | 'green' | 'amber' | 'coral' | 'violet';
export type FlowNode = {id: string; label: string; subtitle?: string; tone?: DiagramTone; group?: string; badge?: string};
export type FlowEdge = {from: string; to: string; label?: string; dashed?: boolean};
export type FlowGroup = {id: string; label: string; tone?: DiagramTone};

const NODE_W = 176, NODE_H = 56, NODE_SUB_H = 70;
const RANK_GAP_LR = 72, LANE_GAP_LR = 26, RANK_GAP_TB = 58, LANE_GAP_TB = 32;
const PAD = 28, GROUP_PAD = 14, GROUP_HEAD = 22;

function clip(text: string, limit: number) {
  return text.length > limit ? text.slice(0, limit - 1) + '…' : text;
}

function edgeLabelText(label: string) {
  return clip(label, 22);
}

function edgeLabelWidth(label?: string) {
  return label ? Math.min(156, Math.max(44, edgeLabelText(label).length * 6.4 + 18)) : 0;
}

function uniqueNodes(nodes: readonly FlowNode[]): FlowNode[] {
  const seen = new Set<string>();
  const out: FlowNode[] = [];
  for (const node of nodes) {
    if (seen.has(node.id)) continue;
    seen.add(node.id);
    out.push(node);
  }
  return out;
}

/** Assign non-negative layer ranks to nodes while safely breaking cycles. */
function computeRanks(nodes: readonly FlowNode[], edges: readonly FlowEdge[]) {
  const rank = new Map<string, number>();
  const outgoing = new Map<string, string[]>();
  const indegree = new Map<string, number>();
  for (const node of nodes) {
    rank.set(node.id, 0);
    outgoing.set(node.id, []);
    indegree.set(node.id, 0);
  }
  const validEdges = edges.filter(edge => rank.has(edge.from) && rank.has(edge.to) && edge.from !== edge.to);
  for (const edge of validEdges) {
    outgoing.get(edge.from)!.push(edge.to);
    indegree.set(edge.to, (indegree.get(edge.to) ?? 0) + 1);
  }
  const queue = nodes.filter(node => (indegree.get(node.id) ?? 0) === 0).map(node => node.id);
  const visited = new Set<string>();
  const remaining = nodes.map(n => n.id);
  while (visited.size < nodes.length) {
    while (queue.length) {
      const id = queue.shift()!;
      if (visited.has(id)) continue;
      visited.add(id);
      const nextRank = (rank.get(id) ?? 0) + 1;
      for (const to of outgoing.get(id) ?? []) {
        if (!visited.has(to)) rank.set(to, Math.max(rank.get(to) ?? 0, nextRank));
        const nextIn = (indegree.get(to) ?? 1) - 1;
        indegree.set(to, nextIn);
        if (nextIn <= 0 && !visited.has(to)) queue.push(to);
      }
    }
    const fallback = remaining.find(id => !visited.has(id));
    if (!fallback) break;
    queue.push(fallback);
  }
  return rank;
}

type PlacedNode = FlowNode & {x: number; y: number; w: number; h: number; rank: number};

function layoutDiagram(
  rawNodes: readonly FlowNode[],
  edges: readonly FlowEdge[],
  groups: readonly FlowGroup[],
  direction: 'LR' | 'TB',
) {
  const nodes = uniqueNodes(rawNodes);
  const rankMap = computeRanks(nodes, edges);
  const groupOrder = new Map(groups.map((group, idx) => [group.id, idx]));
  const layers = new Map<number, FlowNode[]>();
  for (const node of nodes) {
    const r = rankMap.get(node.id) ?? 0;
    const list = layers.get(r) ?? [];
    list.push(node);
    layers.set(r, list);
  }
  const sortedRanks = [...layers.keys()].sort((a, b) => a - b);
  const placed = new Map<string, PlacedNode>();
  const maxCardH = nodes.some(n => n.subtitle || n.badge) ? NODE_SUB_H : NODE_H;
  const maxLaneCount = Math.max(1, ...sortedRanks.map(r => layers.get(r)!.length));
  const extraTop = groups.length ? GROUP_HEAD : 0;

  const rankIndexById = new Map<string, number>();
  sortedRanks.forEach((r, rankIdx) => {
    for (const node of layers.get(r)!) rankIndexById.set(node.id, rankIdx);
  });
  const gapAfter: number[] = Array.from({length: Math.max(0, sortedRanks.length - 1)}, () => direction === 'LR' ? RANK_GAP_LR : RANK_GAP_TB);
  for (const edge of edges) {
    if (!edge.label) continue;
    const fromIdx = rankIndexById.get(edge.from);
    const toIdx = rankIndexById.get(edge.to);
    if (fromIdx !== undefined && toIdx !== undefined && toIdx === fromIdx + 1) {
      gapAfter[fromIdx] = Math.max(gapAfter[fromIdx], direction === 'LR' ? Math.ceil(edgeLabelWidth(edge.label) + 28) : 68);
    }
  }
  const rankOffsets: number[] = [];
  sortedRanks.forEach((_r, rankIdx) => {
    if (rankIdx === 0) rankOffsets.push(direction === 'LR' ? PAD : PAD + extraTop);
    else rankOffsets.push(rankOffsets[rankIdx - 1] + (direction === 'LR' ? NODE_W : maxCardH) + gapAfter[rankIdx - 1]);
  });

  sortedRanks.forEach((r, rankIdx) => {
    const laneNodes = [...layers.get(r)!].sort((a, b) => {
      const ga = a.group ? (groupOrder.get(a.group) ?? 999) : 1000;
      const gb = b.group ? (groupOrder.get(b.group) ?? 999) : 1000;
      return ga - gb;
    });
    laneNodes.forEach((node, laneIdx) => {
      const h = node.subtitle || node.badge ? NODE_SUB_H : NODE_H;
      const w = NODE_W;
      const laneOffset = (maxLaneCount - laneNodes.length) / 2;
      const x = direction === 'LR'
        ? rankOffsets[rankIdx]
        : PAD + (laneIdx + laneOffset) * (NODE_W + LANE_GAP_TB);
      const y = direction === 'LR'
        ? PAD + extraTop + (laneIdx + laneOffset) * (maxCardH + LANE_GAP_LR) + (maxCardH - h) / 2
        : rankOffsets[rankIdx];
      placed.set(node.id, {...node, x, y, w, h, rank: rankIdx});
    });
  });

  const groupBoxes = groups.map(group => {
    const members = [...placed.values()].filter(node => node.group === group.id);
    if (!members.length) return null;
    const minX = Math.min(...members.map(n => n.x)) - GROUP_PAD;
    const minY = Math.min(...members.map(n => n.y)) - GROUP_PAD - GROUP_HEAD + 4;
    const maxX = Math.max(...members.map(n => n.x + n.w)) + GROUP_PAD;
    const maxY = Math.max(...members.map(n => n.y + n.h)) + GROUP_PAD;
    return {...group, x: minX, y: minY, w: maxX - minX, h: maxY - minY};
  }).filter(Boolean) as (FlowGroup & {x: number; y: number; w: number; h: number})[];

  const allBoxes = [...placed.values(), ...groupBoxes];
  const width = Math.max(320, (allBoxes.length ? Math.max(...allBoxes.map(b => b.x + b.w)) : 320) + PAD);
  const height = Math.max(160, (allBoxes.length ? Math.max(...allBoxes.map(b => b.y + b.h)) : 160) + PAD);
  return {placed, groupBoxes, width, height};
}

function edgePath(from: PlacedNode, to: PlacedNode, direction: 'LR' | 'TB', slotIndex: number) {
  if (from.id === to.id) {
    const cx = from.x + from.w / 2, top = from.y;
    const d = `M ${cx - 18} ${top} C ${cx - 28} ${top - 38}, ${cx + 28} ${top - 38}, ${cx + 18} ${top}`;
    return {d, lx: cx, ly: top - 30};
  }
  const back = to.rank <= from.rank;
  if (direction === 'LR') {
    if (!back) {
      const sx = from.x + from.w, sy = from.y + from.h / 2;
      const tx = to.x, ty = to.y + to.h / 2;
      const dx = Math.max(28, (tx - sx) * 0.5);
      return {d: `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`, lx: (sx + tx) / 2, ly: (sy + ty) / 2};
    }
    const sx = from.x + from.w / 2, sy = from.y;
    const tx = to.x + to.w / 2, ty = to.y;
    const lift = 36 + (slotIndex % 3) * 16;
    const peak = Math.min(sy, ty) - lift;
    return {d: `M ${sx} ${sy} C ${sx} ${peak}, ${tx} ${peak}, ${tx} ${ty}`, lx: (sx + tx) / 2, ly: peak + 8};
  }
  if (!back) {
    const sx = from.x + from.w / 2, sy = from.y + from.h;
    const tx = to.x + to.w / 2, ty = to.y;
    const dy = Math.max(24, (ty - sy) * 0.5);
    return {d: `M ${sx} ${sy} C ${sx} ${sy + dy}, ${tx} ${ty - dy}, ${tx} ${ty}`, lx: (sx + tx) / 2, ly: (sy + ty) / 2};
  }
  const sx = from.x + from.w, sy = from.y + from.h / 2;
  const tx = to.x + to.w, ty = to.y + to.h / 2;
  const swing = Math.max(sx, tx) + 38 + (slotIndex % 3) * 16;
  return {d: `M ${sx} ${sy} C ${swing} ${sy}, ${swing} ${ty}, ${tx} ${ty}`, lx: swing - 6, ly: (sy + ty) / 2};
}

export function FlowDiagram({
  nodes, edges, groups = [], direction = 'LR', title, selectedId = null, onSelectNode,
}: {
  nodes: readonly FlowNode[]; edges: readonly FlowEdge[]; groups?: readonly FlowGroup[];
  direction?: 'LR' | 'TB'; title?: string; selectedId?: string | null; onSelectNode?: (id: string) => void;
}) {
  const markerId = useId().replace(/:/g, '');
  const layout = useMemo(() => layoutDiagram(nodes, edges, groups, direction), [nodes, edges, groups, direction]);
  const summary = `${title ? title + ': ' : ''}flow diagram with ${layout.placed.size} nodes and ${edges.length} connections`;
  const interactive = typeof onSelectNode === 'function';

  const onKey = (event: KeyboardEvent<SVGGElement>, id: string) => {
    if (!onSelectNode) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onSelectNode(id);
    }
  };

  if (!nodes.length) {
    return <figure className="pk-chart pk-flow">{title && <figcaption>{title}</figcaption>}<p className="pk-muted pk-small">No nodes to display.</p></figure>;
  }

  const edgeItems = edges.map((edge, idx) => {
    const from = layout.placed.get(edge.from), to = layout.placed.get(edge.to);
    if (!from || !to) return null;
    const active = !!selectedId && (edge.from === selectedId || edge.to === selectedId);
    const geom = edgePath(from, to, direction, idx);
    const labelW = edgeLabelWidth(edge.label);
    return {edge, idx, active, geom, labelW};
  }).filter(Boolean) as {edge: FlowEdge; idx: number; active: boolean; geom: ReturnType<typeof edgePath>; labelW: number}[];

  return <figure className="pk-chart pk-flow">
    {title && <figcaption>{title}</figcaption>}
    <div className="pk-flow-scroll">
      <svg width={layout.width} height={layout.height} viewBox={`0 0 ${layout.width} ${layout.height}`}
        style={layout.width > 1100 ? {minWidth: `${Math.round(layout.width * 0.72)}px`} : undefined} role="img" aria-label={summary}>
        <defs>
          <marker id={`flow-arrow-${markerId}`} viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
            <path d="M 1 1.5 L 9 5 L 1 8.5 z" className="pk-flow-arrowhead"/>
          </marker>
        </defs>
        {layout.groupBoxes.map(group => <g key={group.id} className={`pk-flow-group pk-flow-tone-${group.tone ?? 'neutral'}`}>
          <rect x={group.x} y={group.y} width={group.w} height={group.h} rx="12" className="pk-flow-group-box"/>
          <text x={group.x + 12} y={group.y + 15} className="pk-flow-group-label">{clip(group.label, 28)}</text>
        </g>)}
        {edgeItems.map(({edge, idx, active, geom}) => <g key={`${edge.from}-${edge.to}-${idx}`} className={`pk-flow-edge${active ? ' pk-flow-edge-active' : ''}`}>
          <path d={geom.d} fill="none" strokeDasharray={edge.dashed ? '5 4' : undefined}
            markerEnd={`url(#flow-arrow-${markerId})`} className="pk-flow-edge-path"/>
        </g>)}
        {[...layout.placed.values()].map(node => {
          const selected = selectedId === node.id;
          const tone = node.tone ?? 'neutral';
          const titleY = node.subtitle || node.badge ? node.y + 22 : node.y + node.h / 2 + 4;
          return <g key={node.id}
            className={`pk-flow-node pk-flow-tone-${tone}${selected ? ' pk-selected' : ''}${interactive ? ' pk-clickable' : ''}`}
            role={interactive ? 'button' : undefined}
            tabIndex={interactive ? 0 : undefined}
            aria-pressed={interactive ? selected : undefined}
            aria-label={interactive ? `${node.label}${node.subtitle ? ', ' + node.subtitle : ''}` : undefined}
            onClick={interactive ? () => onSelectNode(node.id) : undefined}
            onKeyDown={interactive ? event => onKey(event, node.id) : undefined}>
            <rect x={node.x} y={node.y} width={node.w} height={node.h} rx="10" className="pk-flow-card"/>
            <text x={node.x + 12} y={titleY} className="pk-flow-title">{clip(node.label, 21)}</text>
            {node.subtitle && <text x={node.x + 12} y={node.y + 40} className="pk-flow-subtitle">{clip(node.subtitle, 25)}</text>}
            {node.badge && <g transform={`translate(${node.x + 12}, ${node.y + node.h - 14})`}>
              <text x="0" y="0" className="pk-flow-badge">{clip(node.badge, 18)}</text>
            </g>}
            <title>{`${node.label}${node.subtitle ? ' — ' + node.subtitle : ''}${node.badge ? ' [' + node.badge + ']' : ''}`}</title>
          </g>;
        })}
        {edgeItems.map(({edge, idx, active, geom, labelW}) => edge.label && <g key={`label-${edge.from}-${edge.to}-${idx}`}
          transform={`translate(${geom.lx}, ${geom.ly})`}
          className={`pk-flow-edge-pill-group${active ? ' pk-flow-edge-active' : ''}`}>
          <rect x={-labelW / 2} y={-10} width={labelW} height={20} rx="999" className="pk-flow-edge-pill"/>
          <text x="0" y="0" dy="0.32em" textAnchor="middle" className="pk-flow-edge-label">{edgeLabelText(edge.label)}</text>
        </g>)}
      </svg>
    </div>
  </figure>;
}
