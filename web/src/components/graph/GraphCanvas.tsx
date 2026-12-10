import React, { useMemo, useState, useRef } from 'react';
import { KGEdge, KGNode, KGNodeKind } from '@/types/graph';
import { ZoomIn, ZoomOut, Maximize2 } from 'lucide-react';
import { Button } from '@/components/ui/button';

export const KIND_COLORS: Record<KGNodeKind, { fill: string; stroke: string; badge: string; label: string }> = {
  adr: {
    fill: '#f59e0b',
    stroke: '#fbbf24',
    badge: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
    label: 'ADR',
  },
  rule: {
    fill: '#10b981',
    stroke: '#34d399',
    badge: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
    label: 'Rule',
  },
  file: {
    fill: '#0ea5e9',
    stroke: '#38bdf8',
    badge: 'bg-sky-500/15 text-sky-400 border-sky-500/30',
    label: 'File',
  },
  symbol: {
    fill: '#6366f1',
    stroke: '#818cf8',
    badge: 'bg-indigo-500/15 text-indigo-400 border-indigo-500/30',
    label: 'Symbol',
  },
  failure: {
    fill: '#f43f5e',
    stroke: '#fb7185',
    badge: 'bg-rose-500/15 text-rose-400 border-rose-500/30',
    label: 'Failure',
  },
  task: {
    fill: '#06b6d4',
    stroke: '#22d3ee',
    badge: 'bg-cyan-500/15 text-cyan-400 border-cyan-500/30',
    label: 'Task',
  },
  envelope: {
    fill: '#a855f7',
    stroke: '#c084fc',
    badge: 'bg-purple-500/15 text-purple-400 border-purple-500/30',
    label: 'Envelope',
  },
};

const RELATION_COLORS: Record<string, string> = {
  governs: '#f59e0b',
  supersedes: '#f97316',
  defines: '#38bdf8',
  imports: '#64748b',
  calls: '#818cf8',
  failed_on: '#f43f5e',
  resolved_by: '#10b981',
  touches: '#06b6d4',
};

interface PositionedNode {
  node: KGNode;
  x: number;
  y: number;
  ring: number;
}

interface GraphCanvasProps {
  nodes: KGNode[];
  edges: KGEdge[];
  anchorRef?: string;
  selectedNodeId: string | null;
  onSelectNode: (node: KGNode) => void;
  onFocusAnchor: (canonicalRef: string) => void;
}

const VIEW_WIDTH = 960;
const VIEW_HEIGHT = 600;
const MAX_RENDERED_NODES = 120;

export function GraphCanvas({
  nodes,
  edges,
  anchorRef,
  selectedNodeId,
  onSelectNode,
  onFocusAnchor,
}: GraphCanvasProps) {
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const dragRef = useRef<{ dragging: boolean; startX: number; startY: number; origX: number; origY: number }>({
    dragging: false,
    startX: 0,
    startY: 0,
    origX: 0,
    origY: 0,
  });

  const visibleNodes = useMemo(() => nodes.slice(0, MAX_RENDERED_NODES), [nodes]);
  const visibleIds = useMemo(() => new Set(visibleNodes.map((n) => n.id)), [visibleNodes]);
  const visibleEdges = useMemo(
    () => edges.filter((e) => visibleIds.has(e.source_id) && visibleIds.has(e.target_id)),
    [edges, visibleIds]
  );

  // Deterministic layout: radial hop rings when anchored, kind-grouped columns otherwise
  const positioned = useMemo<Map<string, PositionedNode>>(() => {
    const map = new Map<string, PositionedNode>();
    if (visibleNodes.length === 0) return map;

    const cx = VIEW_WIDTH / 2;
    const cy = VIEW_HEIGHT / 2;

    const anchorNode = anchorRef
      ? visibleNodes.find((n) => n.canonical_ref === anchorRef || n.id === anchorRef)
      : undefined;

    if (anchorNode) {
      // BFS rings from anchor
      const dist = new Map<string, number>([[anchorNode.id, 0]]);
      const adj = new Map<string, string[]>();
      for (const e of visibleEdges) {
        adj.set(e.source_id, [...(adj.get(e.source_id) ?? []), e.target_id]);
        adj.set(e.target_id, [...(adj.get(e.target_id) ?? []), e.source_id]);
      }
      const queue = [anchorNode.id];
      while (queue.length > 0) {
        const cur = queue.shift()!;
        const d = dist.get(cur) ?? 0;
        for (const nxt of adj.get(cur) ?? []) {
          if (!dist.has(nxt)) {
            dist.set(nxt, d + 1);
            queue.push(nxt);
          }
        }
      }

      const byRing = new Map<number, KGNode[]>();
      for (const n of visibleNodes) {
        const r = Math.min(dist.get(n.id) ?? 3, 3);
        const list = byRing.get(r) ?? [];
        list.push(n);
        byRing.set(r, list);
      }

      map.set(anchorNode.id, { node: anchorNode, x: cx, y: cy, ring: 0 });
      const ringRadii = [0, 155, 255, 340];

      for (const [ring, group] of byRing.entries()) {
        if (ring === 0) continue;
        const sorted = [...group].sort((a, b) =>
          `${a.kind}:${a.canonical_ref}`.localeCompare(`${b.kind}:${b.canonical_ref}`)
        );
        const radius = ringRadii[ring] ?? 340;
        const step = (Math.PI * 2) / Math.max(sorted.length, 1);
        sorted.forEach((node, idx) => {
          const angle = -Math.PI / 2 + idx * step;
          map.set(node.id, {
            node,
            x: cx + Math.cos(angle) * radius * 1.25,
            y: cy + Math.sin(angle) * radius * 0.82,
            ring,
          });
        });
      }
      return map;
    }

    // Full-graph deterministic kind-column layout
    const columnOrder: KGNodeKind[] = ['adr', 'rule', 'file', 'symbol', 'failure', 'task', 'envelope'];
    const presentKinds = columnOrder.filter((k) => visibleNodes.some((n) => n.kind === k));
    const colCount = Math.max(presentKinds.length, 1);
    const padX = 95;
    const usableW = VIEW_WIDTH - padX * 2;

    presentKinds.forEach((kind, colIdx) => {
      const colNodes = visibleNodes
        .filter((n) => n.kind === kind)
        .sort((a, b) => a.canonical_ref.localeCompare(b.canonical_ref));
      const x = colCount === 1 ? cx : padX + (colIdx / (colCount - 1)) * usableW;
      const padY = 64;
      const usableH = VIEW_HEIGHT - padY * 2;
      colNodes.forEach((node, rowIdx) => {
        const y =
          colNodes.length === 1
            ? cy
            : padY + (rowIdx / Math.max(colNodes.length - 1, 1)) * usableH;
        map.set(node.id, { node, x, y, ring: colIdx });
      });
    });

    return map;
  }, [visibleNodes, visibleEdges, anchorRef]);

  const activeFocusId = hoveredId ?? selectedNodeId;
  const connectedIds = useMemo(() => {
    if (!activeFocusId) return null;
    const set = new Set<string>([activeFocusId]);
    for (const e of visibleEdges) {
      if (e.source_id === activeFocusId) set.add(e.target_id);
      if (e.target_id === activeFocusId) set.add(e.source_id);
    }
    return set;
  }, [activeFocusId, visibleEdges]);

  const handleMouseDown = (e: React.MouseEvent<SVGSVGElement>) => {
    if ((e.target as HTMLElement).closest('[data-kg-node="true"]')) return;
    dragRef.current = {
      dragging: true,
      startX: e.clientX,
      startY: e.clientY,
      origX: pan.x,
      origY: pan.y,
    };
  };

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!dragRef.current.dragging) return;
    const dx = (e.clientX - dragRef.current.startX) / zoom;
    const dy = (e.clientY - dragRef.current.startY) / zoom;
    setPan({ x: dragRef.current.origX + dx, y: dragRef.current.origY + dy });
  };

  const handleMouseUp = () => {
    dragRef.current.dragging = false;
  };

  const handleWheel = (e: React.WheelEvent<SVGSVGElement>) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.1 : 0.9;
    setZoom((z) => Math.max(0.45, Math.min(2.6, Number((z * factor).toFixed(2)))));
  };

  const resetView = () => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  };

  return (
    <div className="relative flex-1 h-full min-h-[420px] rounded-xl border border-border/70 bg-secondary/20 overflow-hidden select-none">
      {/* Zoom controls */}
      <div className="absolute top-3 right-3 z-10 flex items-center gap-1 bg-card/90 backdrop-blur border border-border/70 rounded-lg p-1 shadow-sm">
        <Button
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          onClick={() => setZoom((z) => Math.min(2.6, Number((z * 1.2).toFixed(2))))}
          title="Zoom in"
        >
          <ZoomIn className="w-3.5 h-3.5" />
        </Button>
        <span className="text-[10px] font-mono text-muted-foreground px-1 min-w-[38px] text-center">
          {Math.round(zoom * 100)}%
        </span>
        <Button
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          onClick={() => setZoom((z) => Math.max(0.45, Number((z / 1.2).toFixed(2))))}
          title="Zoom out"
        >
          <ZoomOut className="w-3.5 h-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          onClick={resetView}
          title="Reset view"
        >
          <Maximize2 className="w-3.5 h-3.5" />
        </Button>
      </div>

      {/* Hint / truncation notice */}
      <div className="absolute bottom-3 left-3 z-10 flex items-center gap-2 text-[10px] font-mono text-muted-foreground bg-card/85 backdrop-blur px-2.5 py-1 rounded-md border border-border/60">
        <span>Click node to inspect</span>
        <span>·</span>
        <span>Double-click to anchor</span>
        <span>·</span>
        <span>Drag to pan / Scroll to zoom</span>
        {nodes.length > MAX_RENDERED_NODES && (
          <>
            <span>·</span>
            <span className="text-amber-400">
              Showing {MAX_RENDERED_NODES}/{nodes.length} nodes (filter by anchor to narrow)
            </span>
          </>
        )}
      </div>

      <svg
        className="w-full h-full cursor-grab active:cursor-grabbing"
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={handleMouseUp}
        onWheel={handleWheel}
      >
        <defs>
          <pattern id="kg-grid" width="32" height="32" patternUnits="userSpaceOnUse">
            <path
              d="M 32 0 L 0 0 0 32"
              fill="none"
              stroke="currentColor"
              strokeOpacity="0.06"
              strokeWidth="1"
            />
          </pattern>
          <marker
            id="kg-arrow"
            viewBox="0 0 10 10"
            refX="20"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="currentColor" fillOpacity="0.55" />
          </marker>
        </defs>

        <rect width={VIEW_WIDTH} height={VIEW_HEIGHT} fill="url(#kg-grid)" />

        <g
          transform={`translate(${VIEW_WIDTH / 2}, ${VIEW_HEIGHT / 2}) scale(${zoom}) translate(${
            -VIEW_WIDTH / 2 + pan.x
          }, ${-VIEW_HEIGHT / 2 + pan.y})`}
        >
          {/* Edges */}
          {visibleEdges.map((edge) => {
            const src = positioned.get(edge.source_id);
            const tgt = positioned.get(edge.target_id);
            if (!src || !tgt) return null;

            const isHighlighted =
              !activeFocusId ||
              edge.source_id === activeFocusId ||
              edge.target_id === activeFocusId;
            const isClosed = edge.valid_to !== null;
            const strokeColor = RELATION_COLORS[edge.relation] ?? '#94a3b8';
            const midX = (src.x + tgt.x) / 2;
            const midY = (src.y + tgt.y) / 2;

            return (
              <g key={edge.id} opacity={isHighlighted ? (isClosed ? 0.45 : 0.85) : 0.14}>
                <line
                  x1={src.x}
                  y1={src.y}
                  x2={tgt.x}
                  y2={tgt.y}
                  stroke={strokeColor}
                  strokeWidth={isHighlighted && activeFocusId ? 2 : 1.3}
                  strokeDasharray={isClosed ? '4 4' : undefined}
                  markerEnd="url(#kg-arrow)"
                />
                {isHighlighted && activeFocusId && (
                  <text
                    x={midX}
                    y={midY - 4}
                    textAnchor="middle"
                    fontSize="9"
                    fontFamily="monospace"
                    fill={strokeColor}
                    className="pointer-events-none"
                  >
                    {edge.relation}
                    {isClosed ? ' (closed)' : ''}
                  </text>
                )}
              </g>
            );
          })}

          {/* Nodes */}
          {Array.from(positioned.values()).map(({ node, x, y, ring }) => {
            const palette = KIND_COLORS[node.kind] ?? KIND_COLORS.file;
            const isSelected = node.id === selectedNodeId;
            const isAnchor = anchorRef === node.canonical_ref || anchorRef === node.id;
            const isDimmed = connectedIds !== null && !connectedIds.has(node.id);
            const isInactive = node.status === 'superseded' || node.status === 'archived';
            const isProposed = node.status === 'proposed';
            const radius = isAnchor ? 17 : ring === 0 ? 15 : 12;

            const shortLabel =
              node.title.length > 22 ? `${node.title.slice(0, 20)}…` : node.title;

            return (
              <g
                key={node.id}
                data-kg-node="true"
                transform={`translate(${x}, ${y})`}
                className="cursor-pointer"
                opacity={isDimmed ? 0.2 : isInactive ? 0.55 : 1}
                onMouseEnter={() => setHoveredId(node.id)}
                onMouseLeave={() => setHoveredId(null)}
                onClick={() => onSelectNode(node)}
                onDoubleClick={() => onFocusAnchor(node.canonical_ref)}
              >
                {(isSelected || isAnchor) && (
                  <circle
                    r={radius + 6}
                    fill="none"
                    stroke={palette.stroke}
                    strokeWidth="2"
                    strokeOpacity="0.65"
                    strokeDasharray={isAnchor ? undefined : '3 2'}
                  />
                )}
                <circle
                  r={radius}
                  fill={palette.fill}
                  fillOpacity={isProposed ? 0.35 : 0.9}
                  stroke={palette.stroke}
                  strokeWidth={isSelected ? 2.5 : 1.5}
                  strokeDasharray={isProposed || isInactive ? '3 2' : undefined}
                />
                <text
                  y={radius + 13}
                  textAnchor="middle"
                  fontSize="10"
                  fontWeight={isSelected || isAnchor ? '700' : '500'}
                  fill="currentColor"
                  className="pointer-events-none"
                >
                  {shortLabel}
                </text>
              </g>
            );
          })}
        </g>
      </svg>
    </div>
  );
}
