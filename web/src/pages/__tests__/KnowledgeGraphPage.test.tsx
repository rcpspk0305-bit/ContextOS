import '@testing-library/jest-dom/vitest';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { forwardRef, useImperativeHandle } from 'react';
import { KGGraphResponse, KGNode } from '@/types/graph';

const mockFocusNode = vi.fn();
const mockResetCamera = vi.fn();

// Mock WebGL 3D canvas inside jsdom tests while exposing imperative handle & selection callback
vi.mock('@/components/graph/KnowledgeGraph3D', async () => {
  const actual = await vi.importActual<typeof import('@/components/graph/KnowledgeGraph3D')>(
    '@/components/graph/KnowledgeGraph3D'
  );
  return {
    KIND_STYLES: actual.KIND_STYLES,
    KnowledgeGraph3D: forwardRef(function MockKnowledgeGraph3D(
      props: {
        nodes: KGNode[];
        onSelectNode: (node: KGNode) => void;
      },
      ref
    ) {
      useImperativeHandle(ref, () => ({
        focusNode: mockFocusNode,
        resetCamera: mockResetCamera,
      }));
      return (
        <div data-testid="knowledge-graph-3d-canvas">
          {props.nodes.map((n) => (
            <button key={n.id} type="button" onClick={() => props.onSelectNode(n)}>
              {n.canonical_ref}
            </button>
          ))}
        </div>
      );
    }),
  };
});

// Mock WebSocket singleton so tests do not open real network sockets
vi.mock('@/lib/websocket', () => ({
  realtime: {
    subscribe: vi.fn(() => () => {}),
    getIsConnected: vi.fn(() => true),
  },
}));

import { KnowledgeGraphPage } from '@/pages/KnowledgeGraphPage';

const SAMPLE_GRAPH: KGGraphResponse = {
  nodes: [
    {
      id: 'kgn_rule_1',
      kind: 'rule',
      canonical_ref: 'RULE-WAL-01',
      title: 'Always enable WAL mode',
      metadata: { rule: 'SQLite connections must enable WAL mode before writes.' },
      status: 'proposed',
      version: 1,
      created_at: '2026-01-01T10:00:00Z',
      updated_at: '2026-01-01T10:00:00Z',
    },
    {
      id: 'kgn_sym_1',
      kind: 'symbol',
      canonical_ref: 'server/contextos/storage/db.py::get_connection',
      title: 'get_connection',
      metadata: { signature: 'def get_connection(self): ...' },
      status: 'active',
      version: 2,
      created_at: '2026-01-01T09:00:00Z',
      updated_at: '2026-01-01T09:00:00Z',
    },
    {
      id: 'kgn_fail_1',
      kind: 'failure',
      canonical_ref: 'FAIL-LOCK-01',
      title: 'SQLite database is locked',
      metadata: { details: 'Concurrent writes failed without WAL' },
      status: 'active',
      version: 1,
      created_at: '2026-01-01T09:30:00Z',
      updated_at: '2026-01-01T09:30:00Z',
    },
  ],
  edges: [
    {
      id: 'kge_1',
      source_id: 'kgn_rule_1',
      target_id: 'kgn_sym_1',
      relation: 'governs',
      valid_from: '2026-01-01T10:00:00Z',
      valid_to: null,
      commit_sha: null,
      weight: 1.0,
      version: 1,
    },
    {
      id: 'kge_2',
      source_id: 'kgn_fail_1',
      target_id: 'kgn_sym_1',
      relation: 'failed_on',
      valid_from: '2026-01-01T09:30:00Z',
      valid_to: null,
      commit_sha: null,
      weight: 1.0,
      version: 1,
    },
  ],
  stats: {
    total_nodes: 3,
    total_edges: 2,
    max_hops: 2,
    active_only: true,
    as_of: null,
    by_kind: { rule: 1, symbol: 1, failure: 1 },
  },
};

describe('KnowledgeGraphPage', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('serializes anchor, hops, active_only, and as_of query params against GET /api/graph', async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => SAMPLE_GRAPH,
    });

    render(<KnowledgeGraphPage />);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/api/graph?hops=2&active_only=true')
      );
    });

    fireEvent.change(screen.getByLabelText('Anchor canonical reference'), {
      target: { value: 'server/contextos/storage/db.py::get_connection' },
    });
    fireEvent.click(screen.getByRole('button', { name: '3' }));
    fireEvent.click(screen.getByRole('button', { name: 'Active Only' }));
    fireEvent.change(screen.getByLabelText('As-of timestamp'), {
      target: { value: '2026-01-01T11:00:00Z' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));

    await waitFor(() => {
      const urls = fetchMock.mock.calls.map((c) => String(c[0]));
      expect(
        urls.some(
          (u) =>
            u.includes('anchor=server%2Fcontextos%2Fstorage%2Fdb.py%3A%3Aget_connection') &&
            u.includes('hops=3') &&
            u.includes('active_only=false') &&
            u.includes('as_of=2026-01-01T11%3A00%3A00Z')
        )
      ).toBe(true);
    });
  });

  it('renders Node Inspector and focuses 3D camera when clicking a neighbor edge', async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      json: async () => SAMPLE_GRAPH,
    });

    render(<KnowledgeGraphPage />);

    await waitFor(() => {
      expect(screen.getByText('Always enable WAL mode')).toBeInTheDocument();
    });

    // Click outgoing neighbor "get_connection" in the inspector
    const neighborBtn = screen.getByRole('button', { name: /governs.*get_connection/i });
    fireEvent.click(neighborBtn);

    expect(mockFocusNode).toHaveBeenCalledWith('kgn_sym_1');
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'get_connection' })).toBeInTheDocument();
    });
  });

  it('shows proposed rule approval gate with failure evidence and calls approve endpoint', async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/graph/rules/kgn_rule_1/approve')) {
        return {
          ok: true,
          json: async () => ({
            ...SAMPLE_GRAPH.nodes[0],
            status: 'active',
            version: 2,
          }),
        };
      }
      return {
        ok: true,
        json: async () => SAMPLE_GRAPH,
      };
    });

    render(<KnowledgeGraphPage />);

    await waitFor(() => {
      expect(screen.getByTestId('proposed-rule-gate')).toBeInTheDocument();
    });

    // Verifies rule text and linked failed_on evidence are rendered before approval
    expect(
      screen.getByText('SQLite connections must enable WAL mode before writes.')
    ).toBeInTheDocument();
    expect(screen.getByText(/FAIL-LOCK-01: SQLite database is locked/)).toBeInTheDocument();

    const approveBtn = screen.getByRole('button', { name: /Approve to Tier 0/i });
    expect(approveBtn).toBeEnabled();
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/api/graph/rules/kgn_rule_1/approve'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ expected_version: 1 }),
        })
      );
    });
  });

  it('shows actionable retry banner when daemon is unreachable (no mock data)', async () => {
    fetchMock.mockRejectedValueOnce(new Error('Failed to fetch'));

    render(<KnowledgeGraphPage />);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Failed to fetch');
    });
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
