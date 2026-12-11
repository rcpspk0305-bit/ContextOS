import '@testing-library/jest-dom/vitest';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { DashboardPage } from '@/pages/DashboardPage';
import { Agent } from '@/types/agent';

const SAMPLE_AGENT: Agent = {
  id: 'ag-1',
  name: 'Coder Agent',
  type: 'CODER',
  provider: 'OpenAI',
  model: 'gpt-4o',
  status: 'RUNNING',
  current_task: 'Refactor auth middleware',
  tokens: {
    candidate_tokens: 10000,
    selected_tokens: 1200,
    excluded_tokens: 8800,
    estimated_tokens_avoided: 8800,
    cache_hits: 1,
    total_input_tokens: 1200,
    total_output_tokens: 400,
  },
  context_size: 8000,
  runtime_seconds: 42,
  project_id: 'contextos',
  session_id: 'sess-1',
  created_at: '2026-01-01T10:00:00Z',
  last_activity_at: '2026-01-01T10:05:00Z',
  permissions: {
    can_execute_shell: true,
    can_edit_files: true,
    can_git_commit: false,
    can_network: false,
  },
};

describe('DashboardPage', () => {
  afterEach(() => cleanup());

  it('renders a simple dashboard and navigates cleanly on action clicks', () => {
    const onNavigate = vi.fn();
    const onSelectAgent = vi.fn();

    render(
      <DashboardPage
        agents={[SAMPLE_AGENT]}
        memories={[]}
        checkpoints={[]}
        approvals={[]}
        backendStatus="live"
        onSelectAgent={onSelectAgent}
        onNavigate={onNavigate}
        onResolveApproval={vi.fn()}
      />
    );

    expect(screen.getByRole('heading', { name: 'ContextOS' })).toBeInTheDocument();
    expect(screen.getByText('Daemon connected')).toBeInTheDocument();
    expect(screen.getByText('88%')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Open Knowledge Graph/i }));
    expect(onNavigate).toHaveBeenCalledWith('graph');

    fireEvent.click(screen.getByRole('button', { name: /Coder Agent/i }));
    expect(onSelectAgent).toHaveBeenCalledWith(SAMPLE_AGENT);
  });
});
