export type KGNodeKind =
  | 'file'
  | 'symbol'
  | 'adr'
  | 'task'
  | 'failure'
  | 'envelope'
  | 'rule';

export type KGNodeStatus = 'active' | 'proposed' | 'superseded' | 'archived';

export type KGRelation =
  | 'defines'
  | 'imports'
  | 'calls'
  | 'governs'
  | 'supersedes'
  | 'failed_on'
  | 'resolved_by'
  | 'touches';

export interface KGNode {
  id: string;
  kind: KGNodeKind;
  canonical_ref: string;
  title: string;
  metadata: Record<string, unknown>;
  status: KGNodeStatus;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface KGEdge {
  id: string;
  source_id: string;
  target_id: string;
  relation: KGRelation;
  valid_from: string;
  valid_to: string | null;
  commit_sha: string | null;
  weight: number;
  version: number;
}

export interface KGGraphStats {
  total_nodes: number;
  total_edges: number;
  max_hops: number;
  active_only: boolean;
  as_of: string | null;
  by_kind: Record<string, number>;
}

export interface KGGraphResponse {
  nodes: KGNode[];
  edges: KGEdge[];
  stats: KGGraphStats;
}

export interface ReindexGraphResponse {
  workspace_root: string;
  files_scanned: number;
  files_indexed: number;
  files_skipped_unchanged: number;
  symbols_upserted: number;
  edges_closed: number;
}
