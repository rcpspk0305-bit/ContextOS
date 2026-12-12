import { Agent } from '@/types/agent';
import { MemoryRecord, SessionCheckpoint } from '@/types/memory';
import { ApprovalRequest, ApprovalDecision } from '@/types/approval';
import { Button } from '@/components/ui/button';
import { ApprovalCard } from '@/components/approval/ApprovalCard';
import { NavItem } from '@/components/layout/Sidebar';

interface DashboardPageProps {
  agents: Agent[];
  memories: MemoryRecord[];
  checkpoints: SessionCheckpoint[];
  approvals: ApprovalRequest[];
  backendStatus: 'live' | 'pending';
  onSelectAgent: (agent: Agent) => void;
  onNavigate: (tab: NavItem) => void;
  onResolveApproval: (id: string, decision: ApprovalDecision) => void;
  onResumeLatest?: () => void;
}

export function DashboardPage({
  agents,
  memories,
  checkpoints,
  approvals,
  backendStatus,
  onSelectAgent,
  onNavigate,
  onResolveApproval,
  onResumeLatest,
}: DashboardPageProps) {
  const runningAgents = agents.filter((a) => a.status === 'RUNNING');
  const pendingApprovals = approvals.filter((a) => a.status === 'PENDING');

  const totalCandidate = agents.reduce((sum, a) => sum + (a.tokens?.candidate_tokens || 0), 0);
  const totalAvoided = agents.reduce((sum, a) => sum + (a.tokens?.estimated_tokens_avoided || 0), 0);
  const savedPercent =
    totalCandidate > 0 ? Math.round((totalAvoided / totalCandidate) * 100) : 0;

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="max-w-3xl mx-auto px-6 py-8 space-y-8">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold text-foreground">ContextOS</h1>
            <p className="text-xs text-muted-foreground mt-1 flex items-center gap-1.5">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  backendStatus === 'live' ? 'bg-emerald-500' : 'bg-amber-400'
                }`}
              />
              <span>{backendStatus === 'live' ? 'Daemon connected' : 'Offline'}</span>
            </p>
          </div>

          <div className="flex items-center gap-2">
            <Button size="sm" onClick={() => onNavigate('graph')}>
              Open Knowledge Graph
            </Button>
            <Button size="sm" variant="outline" onClick={() => onNavigate('agents')}>
              New Agent
            </Button>
            {checkpoints.length > 0 && onResumeLatest && (
              <Button size="sm" variant="ghost" onClick={onResumeLatest}>
                Resume
              </Button>
            )}
          </div>
        </header>

        {pendingApprovals.length > 0 && (
          <section className="space-y-2" aria-label="Pending approvals">
            <h2 className="text-xs font-medium text-amber-500">
              Pending approvals ({pendingApprovals.length})
            </h2>
            <div className="space-y-2">
              {pendingApprovals.map((req) => (
                <ApprovalCard
                  key={req.id}
                  request={req}
                  onResolve={onResolveApproval}
                />
              ))}
            </div>
          </section>
        )}

        <section className="grid grid-cols-3 gap-4 py-4 border-y border-border text-sm">
          <div>
            <div className="text-lg font-medium tabular-nums">
              {runningAgents.length} / {agents.length}
            </div>
            <div className="text-xs text-muted-foreground">Active agents</div>
          </div>
          <div>
            <div className="text-lg font-medium tabular-nums">
              {savedPercent > 0 ? `${savedPercent}%` : '—'}
            </div>
            <div className="text-xs text-muted-foreground">Tokens saved</div>
          </div>
          <div>
            <div className="text-lg font-medium tabular-nums">{memories.length}</div>
            <div className="text-xs text-muted-foreground">Memories</div>
          </div>
        </section>

        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
              Agents
            </h2>
            <button
              type="button"
              onClick={() => onNavigate('agents')}
              className="text-xs text-muted-foreground hover:text-foreground cursor-pointer"
            >
              View all
            </button>
          </div>

          {agents.length === 0 ? (
            <p className="text-sm text-muted-foreground py-4">No agents running.</p>
          ) : (
            <div className="divide-y divide-border border border-border rounded-md">
              {agents.slice(0, 5).map((ag) => (
                <button
                  key={ag.id}
                  type="button"
                  onClick={() => onSelectAgent(ag)}
                  className="w-full px-3.5 py-2.5 flex items-center justify-between gap-4 hover:bg-secondary/50 text-left cursor-pointer"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-medium text-foreground truncate">
                      {ag.name}
                    </div>
                    <div className="text-xs text-muted-foreground truncate">
                      {ag.current_task || 'Idle'}
                    </div>
                  </div>
                  <span className="text-xs text-muted-foreground capitalize flex-shrink-0">
                    {ag.status.replace('_', ' ').toLowerCase()}
                  </span>
                </button>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
