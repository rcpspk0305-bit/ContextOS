import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Clock,
  Crosshair,
  GitBranch,
  Maximize2,
  Network,
  Pause,
  Play,
  RefreshCw,
  Search,
  ShieldCheck,
  X,
} from 'lucide-react';
import { api } from '@/lib/api-client';
import { realtime } from '@/lib/websocket';
import {
  KGGraphResponse,
  KGNode,
  KGNodeKind,
  ReindexGraphResponse,
} from '@/types/graph';
import {
  KIND_STYLES,
  KnowledgeGraph3D,
  KnowledgeGraph3DHandle,
} from '@/components/graph/KnowledgeGraph3D';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';

const ALL_KINDS: KGNodeKind[] = [
  'adr',
  'rule',
  'file',
  'symbol',
  'failure',
  'task',
  'envelope',
];

export function KnowledgeGraphPage() {
  const graph3DRef = useRef<KnowledgeGraph3DHandle | null>(null);

  const [graph, setGraph] = useState<KGGraphResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [reindexing, setReindexing] = useState(false);
  const [ruleActionPending, setRuleActionPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [bannerMessage, setBannerMessage] = useState<string | null>(null);
  const [reindexSummary, setReindexSummary] = useState<ReindexGraphResponse | null>(null);

  // Query controls
  const [anchorInput, setAnchorInput] = useState('');
  const [activeAnchor, setActiveAnchor] = useState('');
  const [hops, setHops] = useState<number>(2);
  const [activeOnly, setActiveOnly] = useState<boolean>(true);
  const [asOfInput, setAsOfInput] = useState('');
  const [activeAsOf, setActiveAsOf] = useState('');

  // Visual controls
  const [visibleKinds, setVisibleKinds] = useState<Set<KGNodeKind>>(
    () => new Set(ALL_KINDS)
  );
  const [orbitPaused, setOrbitPaused] = useState<boolean>(true);
  const [selectedNode, setSelectedNode] = useState<KGNode | null>(null);

  const loadGraph = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getGraph({
        anchor: activeAnchor || undefined,
        hops,
        activeOnly,
        asOf: activeAsOf || undefined,
      });
      setGraph(data);
      setSelectedNode((prev) => {
        if (!prev) return data.nodes[0] ?? null;
        return data.nodes.find((n) => n.id === prev.id) ?? data.nodes[0] ?? null;
      });
    } catch (err: unknown) {
      const message =
        err instanceof Error ? err.message : 'Unable to reach ContextOS daemon';
      setError(message);
    } finally {
      setLoading(false);
    }
  }, [activeAnchor, hops, activeOnly, activeAsOf]);

  useEffect(() => {
    loadGraph();
  }, [loadGraph]);

  // Subscribe to /ws/events so graph refreshes cleanly on reindex, checkpoints, or rule updates
  useEffect(() => {
    const unsubscribe = realtime.subscribe('*', (event) => {
      const action = String(event.payload?.action ?? '');
      if (
        event.type === 'memory.write' ||
        event.type === 'context.generated' ||
        event.type.startsWith('graph.') ||
        action.startsWith('graph.')
      ) {
        loadGraph();
      }
    });
    return () => unsubscribe();
  }, [loadGraph]);

  const handleApplyQuery = () => {
    setActiveAnchor(anchorInput.trim());
    setActiveAsOf(asOfInput.trim());
  };

  const handleResetFilters = () => {
    setAnchorInput('');
    setActiveAnchor('');
    setAsOfInput('');
    setActiveAsOf('');
    setVisibleKinds(new Set(ALL_KINDS));
  };

  const handleFocusAnchor = (canonicalRef: string) => {
    setAnchorInput(canonicalRef);
    setActiveAnchor(canonicalRef);
    setVisibleKinds(new Set(ALL_KINDS));
  };

  const toggleKind = (kind: KGNodeKind) => {
    setVisibleKinds((prev) => {
      const next = new Set(prev);
      if (next.has(kind)) {
        if (next.size > 1) next.delete(kind);
      } else {
        next.add(kind);
      }
      return next;
    });
  };

  const handleReindex = async () => {
    setReindexing(true);
    setError(null);
    try {
      const res = await api.reindexGraph();
      setReindexSummary(res);
      await loadGraph();
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Workspace reindex failed';
      setError(message);
    } finally {
      setReindexing(false);
    }
  };

  const handleSelectAndFocusNode = (node: KGNode) => {
    setSelectedNode(node);
    graph3DRef.current?.focusNode(node.id);
  };

  const handleApproveRule = async (ruleNode: KGNode) => {
    setRuleActionPending(true);
    setError(null);
    try {
      const updated = await api.approveGraphRule(ruleNode.id, ruleNode.version);
      setBannerMessage(
        `Promoted rule "${updated.canonical_ref}" to active Tier 0 (v${updated.version}).`
      );
      setSelectedNode(updated);
      await loadGraph();
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Rule approval failed';
      setError(message);
    } finally {
      setRuleActionPending(false);
    }
  };

  const handleArchiveRule = async (ruleNode: KGNode) => {
    setRuleActionPending(true);
    setError(null);
    try {
      const updated = await api.archiveGraphRule(ruleNode.id, ruleNode.version);
      setBannerMessage(`Archived rule "${updated.canonical_ref}" (v${updated.version}).`);
      setSelectedNode(updated);
      await loadGraph();
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Rule archive failed';
      setError(message);
    } finally {
      setRuleActionPending(false);
    }
  };

  const allNodes = graph?.nodes ?? [];
  const allEdges = graph?.edges ?? [];

  const { filteredNodes, filteredEdges, nodeById } = useMemo(() => {
    const fNodes = allNodes.filter((n) => visibleKinds.has(n.kind));
    const fIds = new Set(fNodes.map((n) => n.id));
    const fEdges = allEdges.filter(
      (e) => fIds.has(e.source_id) && fIds.has(e.target_id)
    );
    return {
      filteredNodes: fNodes,
      filteredEdges: fEdges,
      nodeById: new Map(allNodes.map((n) => [n.id, n])),
    };
  }, [allNodes, allEdges, visibleKinds]);

  const outgoingEdges = selectedNode
    ? allEdges.filter((e) => e.source_id === selectedNode.id)
    : [];
  const incomingEdges = selectedNode
    ? allEdges.filter((e) => e.target_id === selectedNode.id)
    : [];

  // Linked failed_on evidence & governed targets for proposed rule approval gate
  const linkedFailureEvidence = useMemo(() => {
    if (!selectedNode || selectedNode.kind !== 'rule') return [];
    const governedTargetIds = new Set(
      outgoingEdges.filter((e) => e.relation === 'governs').map((e) => e.target_id)
    );
    const evidenceIds = new Set<string>();
    for (const e of allEdges) {
      if (e.relation === 'failed_on') {
        if (e.target_id === selectedNode.id || governedTargetIds.has(e.target_id)) {
          evidenceIds.add(e.source_id);
        }
        if (e.source_id === selectedNode.id) {
          evidenceIds.add(e.target_id);
        }
      }
    }
    return Array.from(evidenceIds)
      .map((id) => nodeById.get(id))
      .filter((n): n is KGNode => Boolean(n));
  }, [selectedNode, outgoingEdges, allEdges, nodeById]);

  const governedTargets = useMemo(() => {
    if (!selectedNode || selectedNode.kind !== 'rule') return [];
    return outgoingEdges
      .filter((e) => e.relation === 'governs')
      .map((e) => nodeById.get(e.target_id))
      .filter((n): n is KGNode => Boolean(n));
  }, [selectedNode, outgoingEdges, nodeById]);

  return (
    <div className="flex-1 flex flex-col min-h-0 p-6 space-y-3.5 overflow-hidden">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border/60">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-foreground flex items-center gap-2">
            <Network className="w-5 h-5 text-primary" />
            <span>3D Knowledge Graph Explorer</span>
            {graph && (
              <span className="text-xs font-mono font-medium px-2 py-0.5 rounded bg-primary/10 text-primary border border-primary/20">
                {graph.stats.total_nodes} nodes · {graph.stats.total_edges} edges
              </span>
            )}
          </h1>
          <p className="text-xs text-muted-foreground mt-0.5">
            Live WebGL code topology, bi-temporal ADRs, failure links, and Tier 0 procedural rule approvals.
          </p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <Button
            size="sm"
            variant="outline"
            className="text-xs gap-1.5"
            onClick={() => graph3DRef.current?.resetCamera()}
          >
            <Maximize2 className="w-3.5 h-3.5" />
            <span>Reset Camera</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="text-xs gap-1.5"
            onClick={() => setOrbitPaused((p) => !p)}
          >
            {orbitPaused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
            <span>{orbitPaused ? 'Resume Orbit' : 'Pause Orbit'}</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="text-xs gap-1.5"
            onClick={loadGraph}
            disabled={loading}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </Button>
          <Button
            size="sm"
            className="text-xs gap-1.5 bg-primary text-primary-foreground"
            onClick={handleReindex}
            disabled={reindexing}
          >
            <GitBranch className={`w-3.5 h-3.5 ${reindexing ? 'animate-spin' : ''}`} />
            <span>{reindexing ? 'Reindexing…' : 'Reindex Workspace'}</span>
          </Button>
        </div>
      </div>

      {/* Error / Status banners */}
      {error && (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400"
        >
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle className="w-4 h-4 flex-shrink-0" />
            <span className="truncate">{error}</span>
          </div>
          <Button size="sm" variant="outline" className="h-7 text-xs" onClick={loadGraph}>
            Retry
          </Button>
        </div>
      )}

      {(bannerMessage || reindexSummary) && (
        <div className="flex items-center justify-between gap-3 px-3.5 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/25 text-xs text-emerald-400 font-mono">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 flex-shrink-0" />
            <span>
              {bannerMessage ??
                (reindexSummary
                  ? `Reindexed ${reindexSummary.files_indexed}/${reindexSummary.files_scanned} files (${reindexSummary.files_skipped_unchanged} unchanged) · ${reindexSummary.symbols_upserted} symbols · ${reindexSummary.edges_closed} edges closed`
                  : '')}
            </span>
          </div>
          <button
            onClick={() => {
              setBannerMessage(null);
              setReindexSummary(null);
            }}
            className="text-emerald-400/70 hover:text-emerald-300 cursor-pointer"
            title="Dismiss"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Anchor, Hops & Bi-Temporal Controls */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative flex-1 min-w-[240px]">
          <Search className="w-3.5 h-3.5 text-muted-foreground absolute left-3 top-2.5" />
          <Input
            aria-label="Anchor canonical reference"
            placeholder="Anchor canonical_ref (e.g. server/contextos/a2a/bridge.py or ADR-001)..."
            value={anchorInput}
            onChange={(e) => setAnchorInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleApplyQuery()}
            className="pl-8 h-8 text-xs font-mono"
          />
        </div>

        <div className="flex items-center gap-1 bg-secondary/50 p-1 rounded-lg border border-border/60">
          <span className="text-[10px] font-mono text-muted-foreground px-1.5">HOPS</span>
          {[1, 2, 3].map((h) => (
            <button
              key={h}
              type="button"
              onClick={() => setHops(h)}
              className={`px-2 py-0.5 rounded text-xs font-mono transition-colors cursor-pointer ${
                hops === h
                  ? 'bg-primary text-primary-foreground font-semibold'
                  : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {h}
            </button>
          ))}
        </div>

        <button
          type="button"
          onClick={() => setActiveOnly((v) => !v)}
          className={`h-8 px-3 rounded-lg text-xs font-medium border transition-colors cursor-pointer ${
            activeOnly
              ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
              : 'bg-secondary/50 text-muted-foreground border-border/60 hover:text-foreground'
          }`}
        >
          {activeOnly ? 'Active Only' : 'Include Historical'}
        </button>

        <div className="relative w-56">
          <Clock className="w-3.5 h-3.5 text-muted-foreground absolute left-2.5 top-2.5" />
          <Input
            aria-label="As-of timestamp"
            placeholder="as_of ISO timestamp"
            value={asOfInput}
            onChange={(e) => setAsOfInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleApplyQuery()}
            className="pl-8 h-8 text-[11px] font-mono"
          />
        </div>

        <Button size="sm" variant="secondary" className="h-8 text-xs" onClick={handleApplyQuery}>
          Apply
        </Button>
        {(activeAnchor || activeAsOf || visibleKinds.size !== ALL_KINDS.length) && (
          <Button size="sm" variant="ghost" className="h-8 text-xs" onClick={handleResetFilters}>
            Reset
          </Button>
        )}
      </div>

      {/* Kind Filter Chips */}
      <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
        {ALL_KINDS.map((kind) => {
          const count = graph?.stats.by_kind?.[kind] ?? 0;
          const style = KIND_STYLES[kind];
          const enabled = visibleKinds.has(kind);
          return (
            <button
              key={kind}
              type="button"
              onClick={() => toggleKind(kind)}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-mono border transition-colors cursor-pointer ${
                enabled
                  ? style.badge
                  : 'border-border/40 bg-secondary/20 text-muted-foreground/50 line-through'
              }`}
            >
              <span
                className="w-2 h-2 rounded-full"
                style={{ backgroundColor: style.color, opacity: enabled ? 1 : 0.3 }}
              />
              <span>
                {style.label} ({count})
              </span>
            </button>
          );
        })}
      </div>

      {/* Main Split Pane: 3D Canvas + Node Inspector */}
      <div className="flex-1 flex flex-col lg:flex-row gap-4 min-h-0">
        {loading && !graph ? (
          <div className="flex-1 flex flex-col items-center justify-center rounded-xl border border-border/70 bg-secondary/10 p-8">
            <RefreshCw className="w-8 h-8 text-primary animate-spin mb-3" />
            <p className="text-xs font-mono text-muted-foreground">
              Loading live 3D knowledge graph from ContextOS daemon…
            </p>
          </div>
        ) : filteredNodes.length === 0 ? (
          <div className="flex-1 flex flex-col items-center justify-center rounded-xl border border-dashed border-border/70 bg-secondary/10 p-8 text-center">
            <Network className="w-10 h-10 text-muted-foreground/50 mb-3" />
            <h2 className="text-sm font-semibold text-foreground">
              No Knowledge Graph Nodes Found
            </h2>
            <p className="text-xs text-muted-foreground max-w-md mt-1 mb-4">
              {activeAnchor
                ? `No neighborhood matched anchor "${activeAnchor}". Reset filters or reindex the workspace.`
                : 'Run the deterministic AST indexer to populate files, symbols, ADRs, and bi-temporal edges.'}
            </p>
            <div className="flex items-center gap-2">
              {activeAnchor && (
                <Button size="sm" variant="outline" onClick={handleResetFilters}>
                  Reset Filters
                </Button>
              )}
              <Button size="sm" onClick={handleReindex} disabled={reindexing}>
                {reindexing ? 'Reindexing…' : 'Reindex Workspace'}
              </Button>
            </div>
          </div>
        ) : (
          <KnowledgeGraph3D
            ref={graph3DRef}
            nodes={filteredNodes}
            edges={filteredEdges}
            selectedNodeId={selectedNode?.id ?? null}
            orbitPaused={orbitPaused}
            onSelectNode={setSelectedNode}
            onFocusAnchor={handleFocusAnchor}
          />
        )}

        {/* Side Node Inspector & Rule Approval Gate */}
        <Card className="w-full lg:w-96 flex flex-col min-h-0 border-border/70 bg-card/85">
          <CardHeader className="py-3 px-4 border-b border-border/60 flex-shrink-0">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="text-xs font-mono uppercase tracking-wider text-muted-foreground">
                Node Inspector
              </CardTitle>
              {selectedNode && (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-6 px-2 text-[10px] gap-1"
                  onClick={() => handleFocusAnchor(selectedNode.canonical_ref)}
                >
                  <Crosshair className="w-3 h-3" />
                  <span>Set Anchor</span>
                </Button>
              )}
            </div>
          </CardHeader>

          <CardContent className="p-4 flex-1 overflow-y-auto space-y-4 text-xs">
            {!selectedNode ? (
              <p className="text-muted-foreground">
                Click any node in the 3D graph to inspect its metadata, bi-temporal edges, and rule approval controls.
              </p>
            ) : (
              <>
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <Badge
                      variant="outline"
                      className={`text-[10px] font-mono uppercase ${KIND_STYLES[selectedNode.kind].badge}`}
                    >
                      {selectedNode.kind}
                    </Badge>
                    <Badge variant="outline" className="text-[10px] font-mono">
                      {selectedNode.status}
                    </Badge>
                    <Badge variant="outline" className="text-[10px] font-mono text-muted-foreground">
                      v{selectedNode.version}
                    </Badge>
                  </div>
                  <h3 className="text-sm font-semibold text-foreground break-all">
                    {selectedNode.title}
                  </h3>
                  <p className="text-[11px] font-mono text-muted-foreground break-all bg-secondary/50 px-2 py-1 rounded">
                    {selectedNode.canonical_ref}
                  </p>
                </div>

                {/* Proposed Procedural Rule Approval Gate */}
                {selectedNode.kind === 'rule' && selectedNode.status === 'proposed' && (
                  <div
                    data-testid="proposed-rule-gate"
                    className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 space-y-2.5"
                  >
                    <div className="flex items-center gap-1.5 text-amber-400 font-semibold text-xs">
                      <ShieldCheck className="w-4 h-4 flex-shrink-0" />
                      <span>Human Approval Gate — Tier 0 Promotion</span>
                    </div>

                    <div className="text-[11px] text-foreground bg-background/60 p-2 rounded border border-border/50">
                      <div className="text-[10px] font-mono uppercase text-muted-foreground mb-0.5">
                        Rule Specification
                      </div>
                      {String(selectedNode.metadata.rule ?? selectedNode.title)}
                    </div>

                    <div className="text-[11px] space-y-1">
                      <div className="text-[10px] font-mono uppercase text-muted-foreground">
                        Scope & Impact ({governedTargets.length} target
                        {governedTargets.length === 1 ? '' : 's'})
                      </div>
                      {governedTargets.length > 0 ? (
                        <ul className="list-disc list-inside font-mono text-[10px] text-muted-foreground">
                          {governedTargets.map((t) => (
                            <li key={t.id} className="truncate">
                              {t.canonical_ref}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="text-[10px] text-muted-foreground">
                          Will be injected into Tier 0 system invariants for matching neighborhoods.
                        </p>
                      )}
                    </div>

                    {linkedFailureEvidence.length > 0 && (
                      <div className="text-[11px] space-y-1">
                        <div className="text-[10px] font-mono uppercase text-rose-400">
                          Linked Failure Evidence ({linkedFailureEvidence.length})
                        </div>
                        {linkedFailureEvidence.map((f) => (
                          <div
                            key={f.id}
                            className="text-[10px] font-mono bg-rose-500/10 border border-rose-500/20 rounded px-2 py-1 text-rose-300"
                          >
                            {f.canonical_ref}: {f.title}
                          </div>
                        ))}
                      </div>
                    )}

                    <div className="flex items-center gap-2 pt-1">
                      <Button
                        size="sm"
                        className="flex-1 h-8 text-xs gap-1.5 bg-emerald-600 hover:bg-emerald-500 text-white"
                        disabled={ruleActionPending}
                        onClick={() => handleApproveRule(selectedNode)}
                      >
                        <ShieldCheck className="w-3.5 h-3.5" />
                        <span>Approve to Tier 0</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-8 text-xs gap-1 border-red-500/30 text-red-400 hover:bg-red-500/10"
                        disabled={ruleActionPending}
                        onClick={() => handleArchiveRule(selectedNode)}
                      >
                        <Archive className="w-3.5 h-3.5" />
                        <span>Archive</span>
                      </Button>
                    </div>
                  </div>
                )}

                {/* Outgoing edges */}
                <div className="space-y-1.5">
                  <div className="text-[10px] font-mono uppercase text-muted-foreground">
                    Outgoing Edges ({outgoingEdges.length})
                  </div>
                  {outgoingEdges.length === 0 ? (
                    <p className="text-[11px] text-muted-foreground/70">None</p>
                  ) : (
                    <div className="space-y-1">
                      {outgoingEdges.map((edge) => {
                        const target = nodeById.get(edge.target_id);
                        return (
                          <button
                            key={edge.id}
                            type="button"
                            onClick={() => target && handleSelectAndFocusNode(target)}
                            className="w-full text-left flex items-center justify-between gap-2 px-2 py-1.5 rounded-md bg-secondary/40 hover:bg-secondary/80 transition-colors cursor-pointer"
                          >
                            <div className="flex items-center gap-1.5 min-w-0">
                              <ArrowRight className="w-3 h-3 text-primary flex-shrink-0" />
                              <span className="font-mono text-[10px] text-primary">
                                {edge.relation}
                              </span>
                              <span className="truncate text-[11px]">
                                {target?.title ?? edge.target_id}
                              </span>
                            </div>
                            <span
                              className={`text-[9px] font-mono px-1.5 py-0.5 rounded ${
                                edge.valid_to
                                  ? 'bg-muted text-muted-foreground'
                                  : 'bg-emerald-500/15 text-emerald-400'
                              }`}
                            >
                              {edge.valid_to ? 'CLOSED' : 'ACTIVE'}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Incoming edges */}
                <div className="space-y-1.5">
                  <div className="text-[10px] font-mono uppercase text-muted-foreground">
                    Incoming Edges ({incomingEdges.length})
                  </div>
                  {incomingEdges.length === 0 ? (
                    <p className="text-[11px] text-muted-foreground/70">None</p>
                  ) : (
                    <div className="space-y-1">
                      {incomingEdges.map((edge) => {
                        const source = nodeById.get(edge.source_id);
                        return (
                          <button
                            key={edge.id}
                            type="button"
                            onClick={() => source && handleSelectAndFocusNode(source)}
                            className="w-full text-left flex items-center justify-between gap-2 px-2 py-1.5 rounded-md bg-secondary/40 hover:bg-secondary/80 transition-colors cursor-pointer"
                          >
                            <div className="flex items-center gap-1.5 min-w-0">
                              <ArrowLeft className="w-3 h-3 text-amber-400 flex-shrink-0" />
                              <span className="font-mono text-[10px] text-amber-400">
                                {edge.relation}
                              </span>
                              <span className="truncate text-[11px]">
                                {source?.title ?? edge.source_id}
                              </span>
                            </div>
                            <span
                              className={`text-[9px] font-mono px-1.5 py-0.5 rounded ${
                                edge.valid_to
                                  ? 'bg-muted text-muted-foreground'
                                  : 'bg-emerald-500/15 text-emerald-400'
                              }`}
                            >
                              {edge.valid_to ? 'CLOSED' : 'ACTIVE'}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Metadata JSON */}
                <div className="space-y-1">
                  <div className="text-[10px] font-mono uppercase text-muted-foreground">
                    Metadata & Timestamps
                  </div>
                  <div className="text-[10px] font-mono text-muted-foreground space-y-0.5">
                    <div>created_at: {selectedNode.created_at}</div>
                    <div>updated_at: {selectedNode.updated_at}</div>
                  </div>
                  <pre className="p-2.5 rounded-lg bg-secondary/50 border border-border/50 text-[10px] font-mono overflow-x-auto max-h-48">
                    {JSON.stringify(selectedNode.metadata, null, 2)}
                  </pre>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
