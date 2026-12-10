import { useState, useEffect, useCallback } from 'react';
import {
  Network,
  RefreshCw,
  Search,
  Clock,
  Crosshair,
  AlertTriangle,
  CheckCircle2,
  GitBranch,
  ArrowRight,
  ArrowLeft,
  X,
} from 'lucide-react';
import { api } from '@/lib/api-client';
import { KGGraphResponse, KGNode, KGNodeKind, ReindexGraphResponse } from '@/types/graph';
import { GraphCanvas, KIND_COLORS } from '@/components/graph/GraphCanvas';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card';

const ALL_KINDS: KGNodeKind[] = ['adr', 'rule', 'file', 'symbol', 'failure', 'task', 'envelope'];

export function GraphPage() {
  const [graph, setGraph] = useState<KGGraphResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [reindexing, setReindexing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reindexSummary, setReindexSummary] = useState<ReindexGraphResponse | null>(null);

  // Query controls
  const [anchorInput, setAnchorInput] = useState('');
  const [activeAnchor, setActiveAnchor] = useState('');
  const [hops, setHops] = useState<number>(2);
  const [activeOnly, setActiveOnly] = useState<boolean>(true);
  const [asOfInput, setAsOfInput] = useState('');
  const [activeAsOf, setActiveAsOf] = useState('');
  const [kindFilter, setKindFilter] = useState<KGNodeKind | 'ALL'>('ALL');

  // Selected node for inspector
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
      const message = err instanceof Error ? err.message : 'Unable to reach ContextOS daemon';
      setError(message);
    } finally {
      setLoading(false);
    }
  }, [activeAnchor, hops, activeOnly, activeAsOf]);

  useEffect(() => {
    loadGraph();
  }, [loadGraph]);

  const handleApplyQuery = () => {
    setActiveAnchor(anchorInput.trim());
    setActiveAsOf(asOfInput.trim());
  };

  const handleClearQuery = () => {
    setAnchorInput('');
    setActiveAnchor('');
    setAsOfInput('');
    setActiveAsOf('');
    setKindFilter('ALL');
  };

  const handleFocusAnchor = (canonicalRef: string) => {
    setAnchorInput(canonicalRef);
    setActiveAnchor(canonicalRef);
    setKindFilter('ALL');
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

  const allNodes = graph?.nodes ?? [];
  const allEdges = graph?.edges ?? [];
  const filteredNodes =
    kindFilter === 'ALL' ? allNodes : allNodes.filter((n) => n.kind === kindFilter);
  const filteredIds = new Set(filteredNodes.map((n) => n.id));
  const filteredEdges = allEdges.filter(
    (e) => filteredIds.has(e.source_id) && filteredIds.has(e.target_id)
  );

  const nodeById = new Map(allNodes.map((n) => [n.id, n]));
  const outgoingEdges = selectedNode
    ? allEdges.filter((e) => e.source_id === selectedNode.id)
    : [];
  const incomingEdges = selectedNode
    ? allEdges.filter((e) => e.target_id === selectedNode.id)
    : [];

  return (
    <div className="flex-1 flex flex-col min-h-0 p-6 space-y-4 overflow-hidden">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border/60">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-foreground flex items-center gap-2">
            <Network className="w-5 h-5 text-primary" />
            <span>Code & Bi-Temporal Knowledge Graph</span>
            {graph && (
              <span className="text-xs font-mono font-medium px-2 py-0.5 rounded bg-primary/10 text-primary border border-primary/20">
                {graph.stats.total_nodes} nodes · {graph.stats.total_edges} edges
              </span>
            )}
          </h1>
          <p className="text-xs text-muted-foreground mt-0.5">
            Deterministic AST symbol topology linked to ADRs, approved rules, and historical failures with bi-temporal time travel.
          </p>
        </div>

        <div className="flex items-center gap-2">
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
            <span>{reindexing ? 'Indexing…' : 'Reindex Workspace'}</span>
          </Button>
        </div>
      </div>

      {/* Feedback banners */}
      {error && (
        <div className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle className="w-4 h-4 flex-shrink-0" />
            <span className="truncate">{error}</span>
          </div>
          <Button size="sm" variant="outline" className="h-7 text-xs" onClick={loadGraph}>
            Retry
          </Button>
        </div>
      )}

      {reindexSummary && (
        <div className="flex items-center justify-between gap-3 px-3.5 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/25 text-xs text-emerald-400 font-mono">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 flex-shrink-0" />
            <span>
              Reindexed {reindexSummary.files_indexed}/{reindexSummary.files_scanned} files (
              {reindexSummary.files_skipped_unchanged} unchanged) · {reindexSummary.symbols_upserted}{' '}
              symbols upserted · {reindexSummary.edges_closed} historical edges closed
            </span>
          </div>
          <button
            onClick={() => setReindexSummary(null)}
            className="text-emerald-400/70 hover:text-emerald-300"
            title="Dismiss"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Query & Bi-Temporal Controls */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative flex-1 min-w-[240px]">
          <Search className="w-3.5 h-3.5 text-muted-foreground absolute left-3 top-2.5" />
          <Input
            placeholder="Anchor ref (e.g. server/contextos/a2a/bridge.py or ADR-001)..."
            value={anchorInput}
            onChange={(e) => setAnchorInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleApplyQuery()}
            className="pl-8 h-8 text-xs font-mono"
          />
        </div>

        {/* Hop depth */}
        <div className="flex items-center gap-1 bg-secondary/50 p-1 rounded-lg border border-border/60">
          <span className="text-[10px] font-mono text-muted-foreground px-1.5">HOPS</span>
          {[1, 2, 3].map((h) => (
            <button
              key={h}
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

        {/* Active-only toggle */}
        <button
          onClick={() => setActiveOnly((v) => !v)}
          className={`h-8 px-3 rounded-lg text-xs font-medium border transition-colors cursor-pointer ${
            activeOnly
              ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
              : 'bg-secondary/50 text-muted-foreground border-border/60 hover:text-foreground'
          }`}
          title="Toggle active-only vs full historical graph"
        >
          {activeOnly ? 'Active Only' : 'Include Historical'}
        </button>

        {/* As-Of time-travel input */}
        <div className="relative w-56">
          <Clock className="w-3.5 h-3.5 text-muted-foreground absolute left-2.5 top-2.5" />
          <Input
            placeholder="as_of ISO (time travel)"
            value={asOfInput}
            onChange={(e) => setAsOfInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleApplyQuery()}
            className="pl-8 h-8 text-[11px] font-mono"
          />
        </div>

        <Button size="sm" variant="secondary" className="h-8 text-xs" onClick={handleApplyQuery}>
          Apply
        </Button>
        {(activeAnchor || activeAsOf || kindFilter !== 'ALL') && (
          <Button size="sm" variant="ghost" className="h-8 text-xs" onClick={handleClearQuery}>
            Reset
          </Button>
        )}
      </div>

      {/* Kind filter pills */}
      <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
        <button
          onClick={() => setKindFilter('ALL')}
          className={`px-2.5 py-1 rounded-md text-[11px] font-mono transition-colors cursor-pointer ${
            kindFilter === 'ALL'
              ? 'bg-primary text-primary-foreground font-semibold'
              : 'bg-secondary/60 text-muted-foreground hover:text-foreground'
          }`}
        >
          All ({allNodes.length})
        </button>
        {ALL_KINDS.map((kind) => {
          const count = graph?.stats.by_kind?.[kind] ?? 0;
          const style = KIND_COLORS[kind];
          return (
            <button
              key={kind}
              onClick={() => setKindFilter(kind)}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-mono border transition-colors cursor-pointer ${
                kindFilter === kind
                  ? style.badge
                  : 'border-transparent bg-secondary/40 text-muted-foreground hover:text-foreground'
              }`}
            >
              <span
                className="w-2 h-2 rounded-full"
                style={{ backgroundColor: style.fill }}
              />
              <span>
                {style.label} ({count})
              </span>
            </button>
          );
        })}
      </div>

      {/* Main split workspace: Canvas + Node Inspector */}
      <div className="flex-1 flex flex-col lg:flex-row gap-4 min-h-0">
        {filteredNodes.length === 0 && !loading ? (
          <div className="flex-1 flex flex-col items-center justify-center rounded-xl border border-dashed border-border/70 bg-secondary/10 p-8 text-center">
            <Network className="w-10 h-10 text-muted-foreground/50 mb-3" />
            <h2 className="text-sm font-semibold text-foreground">No Graph Nodes Indexed Yet</h2>
            <p className="text-xs text-muted-foreground max-w-md mt-1 mb-4">
              {activeAnchor
                ? `No neighborhood found for anchor "${activeAnchor}". Clear the anchor or reindex the workspace.`
                : 'Run the deterministic AST code-graph indexer to populate files, symbols, imports, and call edges in local SQLite.'}
            </p>
            <div className="flex items-center gap-2">
              {activeAnchor && (
                <Button size="sm" variant="outline" onClick={handleClearQuery}>
                  Clear Anchor
                </Button>
              )}
              <Button size="sm" onClick={handleReindex} disabled={reindexing}>
                {reindexing ? 'Indexing…' : 'Index Workspace Now'}
              </Button>
            </div>
          </div>
        ) : (
          <GraphCanvas
            nodes={filteredNodes}
            edges={filteredEdges}
            anchorRef={activeAnchor || undefined}
            selectedNodeId={selectedNode?.id ?? null}
            onSelectNode={setSelectedNode}
            onFocusAnchor={handleFocusAnchor}
          />
        )}

        {/* Right Node Inspector */}
        <Card className="w-full lg:w-96 flex flex-col min-h-0 border-border/70 bg-card/80">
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
                  <span>Anchor</span>
                </Button>
              )}
            </div>
          </CardHeader>

          <CardContent className="p-4 flex-1 overflow-y-auto space-y-4 text-xs">
            {!selectedNode ? (
              <p className="text-muted-foreground text-xs">
                Select any node in the graph to inspect its bi-temporal metadata, AST signature, and governing relationships.
              </p>
            ) : (
              <>
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <Badge
                      variant="outline"
                      className={`text-[10px] font-mono uppercase ${KIND_COLORS[selectedNode.kind].badge}`}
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

                {/* AST signature if present */}
                {typeof selectedNode.metadata.signature === 'string' &&
                  selectedNode.metadata.signature.trim() && (
                    <div className="space-y-1">
                      <div className="text-[10px] font-mono uppercase text-muted-foreground">
                        AST Signature
                      </div>
                      <pre className="p-2.5 rounded-lg bg-secondary/70 border border-border/60 text-[11px] font-mono overflow-x-auto max-h-40 whitespace-pre-wrap">
                        {selectedNode.metadata.signature}
                      </pre>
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
                            onClick={() => target && setSelectedNode(target)}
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
                            onClick={() => source && setSelectedNode(source)}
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

                {/* Metadata */}
                <div className="space-y-1">
                  <div className="text-[10px] font-mono uppercase text-muted-foreground">
                    Bi-Temporal Metadata
                  </div>
                  <div className="text-[10px] font-mono text-muted-foreground space-y-0.5">
                    <div>created_at: {selectedNode.created_at}</div>
                    <div>updated_at: {selectedNode.updated_at}</div>
                  </div>
                  {Object.keys(selectedNode.metadata).filter((k) => k !== 'signature').length >
                    0 && (
                    <pre className="p-2 rounded-lg bg-secondary/50 border border-border/50 text-[10px] font-mono overflow-x-auto">
                      {JSON.stringify(
                        Object.fromEntries(
                          Object.entries(selectedNode.metadata).filter(([k]) => k !== 'signature')
                        ),
                        null,
                        2
                      )}
                    </pre>
                  )}
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
