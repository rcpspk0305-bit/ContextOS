import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
} from 'react';
import ForceGraph3D, { ForceGraph3DInstance } from '3d-force-graph';
import * as THREE from 'three';
import { KGEdge, KGNode, KGNodeKind } from '@/types/graph';

export const KIND_STYLES: Record<
  KGNodeKind,
  { color: string; badge: string; label: string }
> = {
  adr: {
    color: '#f59e0b',
    badge: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
    label: 'ADR',
  },
  rule: {
    color: '#10b981',
    badge: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
    label: 'Rule',
  },
  file: {
    color: '#38bdf8',
    badge: 'bg-sky-500/15 text-sky-400 border-sky-500/30',
    label: 'File',
  },
  symbol: {
    color: '#818cf8',
    badge: 'bg-indigo-500/15 text-indigo-400 border-indigo-500/30',
    label: 'Symbol',
  },
  failure: {
    color: '#f43f5e',
    badge: 'bg-rose-500/15 text-rose-400 border-rose-500/30',
    label: 'Failure',
  },
  task: {
    color: '#06b6d4',
    badge: 'bg-cyan-500/15 text-cyan-400 border-cyan-500/30',
    label: 'Task',
  },
  envelope: {
    color: '#a855f7',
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

interface Graph3DNode extends KGNode {
  degree: number;
  x?: number;
  y?: number;
  z?: number;
}

interface Graph3DLink {
  id: string;
  source: string | Graph3DNode;
  target: string | Graph3DNode;
  relation: KGEdge['relation'];
  valid_from: string;
  valid_to: string | null;
  weight: number;
}

export interface KnowledgeGraph3DHandle {
  focusNode: (nodeId: string) => void;
  resetCamera: () => void;
}

interface KnowledgeGraph3DProps {
  nodes: KGNode[];
  edges: KGEdge[];
  selectedNodeId: string | null;
  orbitPaused: boolean;
  onSelectNode: (node: KGNode) => void;
  onFocusAnchor?: (canonicalRef: string) => void;
}

function escapeHtml(raw: string): string {
  return raw
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function disposeThreeObject(obj: THREE.Object3D): void {
  obj.traverse((child) => {
    const mesh = child as THREE.Mesh;
    if (mesh.geometry) {
      mesh.geometry.dispose();
    }
    if (mesh.material) {
      if (Array.isArray(mesh.material)) {
        mesh.material.forEach((m) => m.dispose());
      } else {
        mesh.material.dispose();
      }
    }
  });
}

export const KnowledgeGraph3D = forwardRef<KnowledgeGraph3DHandle, KnowledgeGraph3DProps>(
  function KnowledgeGraph3D(
    { nodes, edges, selectedNodeId, orbitPaused, onSelectNode, onFocusAnchor },
    ref
  ) {
    const containerRef = useRef<HTMLDivElement | null>(null);
    const graphRef = useRef<ForceGraph3DInstance | null>(null);
    const orbitFrameRef = useRef<number | null>(null);
    const orbitAngleRef = useRef<number>(0);
    const orbitPausedRef = useRef<boolean>(orbitPaused);
    const nodesByIdRef = useRef<Map<string, Graph3DNode>>(new Map());
    const lastClickRef = useRef<{ id: string; time: number }>({ id: '', time: 0 });

    orbitPausedRef.current = orbitPaused;

    // Precompute degree and 1-hop neighborhood around selectedNodeId
    const { graphData, neighborsOfSelected } = useMemo(() => {
      const degreeMap = new Map<string, number>();
      const nodeIdSet = new Set(nodes.map((n) => n.id));
      const validEdges = edges.filter(
        (e) => nodeIdSet.has(e.source_id) && nodeIdSet.has(e.target_id)
      );

      for (const e of validEdges) {
        degreeMap.set(e.source_id, (degreeMap.get(e.source_id) ?? 0) + 1);
        degreeMap.set(e.target_id, (degreeMap.get(e.target_id) ?? 0) + 1);
      }

      const gNodes: Graph3DNode[] = nodes.map((n) => ({
        ...n,
        degree: degreeMap.get(n.id) ?? 0,
      }));
      const gLinks: Graph3DLink[] = validEdges.map((e) => ({
        id: e.id,
        source: e.source_id,
        target: e.target_id,
        relation: e.relation,
        valid_from: e.valid_from,
        valid_to: e.valid_to,
        weight: e.weight,
      }));

      const neighbors = new Set<string>();
      if (selectedNodeId) {
        neighbors.add(selectedNodeId);
        for (const e of validEdges) {
          if (e.source_id === selectedNodeId) neighbors.add(e.target_id);
          if (e.target_id === selectedNodeId) neighbors.add(e.source_id);
        }
      }

      return {
        graphData: { nodes: gNodes, links: gLinks },
        neighborsOfSelected: neighbors,
      };
    }, [nodes, edges, selectedNodeId]);

    const focusNodeById = (nodeId: string) => {
      const fg = graphRef.current;
      const target = nodesByIdRef.current.get(nodeId);
      if (!fg || !target) return;
      const x = target.x ?? 0;
      const y = target.y ?? 0;
      const z = target.z ?? 0;
      const distance = 95;
      const distRatio = 1 + distance / Math.hypot(x || 1, y || 1, z || 1);
      fg.cameraPosition(
        { x: x * distRatio, y: y * distRatio, z: z * distRatio },
        { x, y, z },
        700
      );
    };

    useImperativeHandle(ref, () => ({
      focusNode: (nodeId: string) => {
        focusNodeById(nodeId);
      },
      resetCamera: () => {
        graphRef.current?.zoomToFit(600, 48);
      },
    }));

    // Mount ForceGraph3D imperatively once + observe container resize + dispose on unmount
    useEffect(() => {
      const container = containerRef.current;
      if (!container) return;

      const fg = new ForceGraph3D(container, { controlType: 'orbit' })
        .backgroundColor('#090d16')
        .showNavInfo(false)
        .nodeId('id')
        .nodeLabel((rawNode) => {
          const n = rawNode as Graph3DNode;
          return `<div style="background:rgba(15,23,42,0.94);border:1px solid rgba(148,163,184,0.3);padding:6px 9px;border-radius:6px;font-family:monospace;font-size:11px;color:#e2e8f0;">
            <div style="font-weight:700;color:${KIND_STYLES[n.kind]?.color ?? '#38bdf8'};">[${escapeHtml(n.kind.toUpperCase())}] ${escapeHtml(n.status)} · v${n.version}</div>
            <div style="margin-top:2px;">${escapeHtml(n.canonical_ref)}</div>
          </div>`;
        })
        .linkDirectionalArrowLength(3.5)
        .linkDirectionalArrowRelPos(1)
        .linkCurvature(0.12)
        .onNodeClick((rawNode) => {
          const n = rawNode as Graph3DNode;
          const now = Date.now();
          if (lastClickRef.current.id === n.id && now - lastClickRef.current.time < 350) {
            onFocusAnchor?.(n.canonical_ref);
          } else {
            onSelectNode(n);
            focusNodeById(n.id);
          }
          lastClickRef.current = { id: n.id, time: now };
        });

      graphRef.current = fg;

      const resize = () => {
        if (!container || !graphRef.current) return;
        const rect = container.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          graphRef.current.width(Math.floor(rect.width)).height(Math.floor(rect.height));
        }
      };

      resize();
      const observer = new ResizeObserver(resize);
      observer.observe(container);

      // Gentle auto-orbit loop when not paused
      const tickOrbit = () => {
        if (!orbitPausedRef.current && graphRef.current) {
          orbitAngleRef.current += 0.002;
          const cam = graphRef.current.camera();
          const dist = Math.max(180, Math.hypot(cam.position.x, cam.position.z));
          graphRef.current.cameraPosition({
            x: dist * Math.sin(orbitAngleRef.current),
            y: cam.position.y,
            z: dist * Math.cos(orbitAngleRef.current),
          });
        }
        orbitFrameRef.current = requestAnimationFrame(tickOrbit);
      };
      orbitFrameRef.current = requestAnimationFrame(tickOrbit);

      return () => {
        if (orbitFrameRef.current !== null) {
          cancelAnimationFrame(orbitFrameRef.current);
          orbitFrameRef.current = null;
        }
        observer.disconnect();
        try {
          const scene = fg.scene();
          if (scene) {
            disposeThreeObject(scene);
          }
          const renderer = fg.renderer();
          if (renderer) {
            renderer.dispose();
          }
          fg._destructor();
        } catch {
          // Ignore teardown errors if WebGL context was already lost
        }
        graphRef.current = null;
      };
      // Callbacks intentionally bound at mount; data/selection updates handled below
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // Update graph data & visual encoding when nodes/edges/selection change
    useEffect(() => {
      const fg = graphRef.current;
      if (!fg) return;

      const byId = new Map<string, Graph3DNode>();
      graphData.nodes.forEach((n) => byId.set(n.id, n));
      nodesByIdRef.current = byId;

      fg.graphData(graphData)
        .nodeThreeObject((rawNode) => {
          const n = rawNode as Graph3DNode;
          const isDimmed = selectedNodeId !== null && !neighborsOfSelected.has(n.id);
          const isSelected = n.id === selectedNodeId;
          const isProposed = n.status === 'proposed';
          const isHistorical = n.status === 'superseded' || n.status === 'archived';
          const radius = Math.min(11, 3.8 + Math.sqrt(n.degree) * 1.6);
          const baseColor = KIND_STYLES[n.kind]?.color ?? '#38bdf8';

          const group = new THREE.Group();
          const sphereGeo = new THREE.SphereGeometry(radius, 18, 18);
          const sphereMat = new THREE.MeshLambertMaterial({
            color: baseColor,
            transparent: true,
            opacity: isDimmed ? 0.16 : isHistorical ? 0.42 : isProposed ? 0.55 : 0.94,
            wireframe: isProposed,
          });
          group.add(new THREE.Mesh(sphereGeo, sphereMat));

          if (isSelected || isProposed || isHistorical) {
            const ringGeo = new THREE.RingGeometry(radius + 1.1, radius + 1.9, 24);
            const ringMat = new THREE.MeshBasicMaterial({
              color: isSelected ? '#ffffff' : isProposed ? '#fbbf24' : '#64748b',
              side: THREE.DoubleSide,
              transparent: true,
              opacity: isDimmed ? 0.15 : 0.85,
            });
            group.add(new THREE.Mesh(ringGeo, ringMat));
          }

          return group;
        })
        .linkColor((rawLink) => {
          const l = rawLink as Graph3DLink;
          const srcId = typeof l.source === 'string' ? l.source : l.source.id;
          const tgtId = typeof l.target === 'string' ? l.target : l.target.id;
          const isDimmed =
            selectedNodeId !== null &&
            srcId !== selectedNodeId &&
            tgtId !== selectedNodeId;
          if (isDimmed) return 'rgba(100,116,139,0.12)';
          if (l.valid_to !== null) return 'rgba(148,163,184,0.35)';
          return RELATION_COLORS[l.relation] ?? '#94a3b8';
        })
        .linkWidth((rawLink) => {
          const l = rawLink as Graph3DLink;
          const srcId = typeof l.source === 'string' ? l.source : l.source.id;
          const tgtId = typeof l.target === 'string' ? l.target : l.target.id;
          if (selectedNodeId && (srcId === selectedNodeId || tgtId === selectedNodeId)) {
            return 2.0;
          }
          return l.valid_to !== null ? 0.6 : 1.1;
        })
        .linkDirectionalParticles((rawLink) => {
          const l = rawLink as Graph3DLink;
          if (l.valid_to !== null) return 0;
          const srcId = typeof l.source === 'string' ? l.source : l.source.id;
          const tgtId = typeof l.target === 'string' ? l.target : l.target.id;
          if (selectedNodeId && (srcId === selectedNodeId || tgtId === selectedNodeId)) {
            return 4;
          }
          return selectedNodeId ? 0 : 2;
        })
        .linkDirectionalParticleSpeed(0.005)
        .linkDirectionalParticleWidth(2.0);
    }, [graphData, selectedNodeId, neighborsOfSelected]);

    return (
      <div
        ref={containerRef}
        data-testid="knowledge-graph-3d-canvas"
        className="relative flex-1 h-full min-h-[440px] rounded-xl border border-border/70 bg-[#090d16] overflow-hidden"
      />
    );
  }
);
