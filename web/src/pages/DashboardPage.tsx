import { Agent } from '@/types/agent';
import { MemoryRecord, SessionCheckpoint } from '@/types/memory';
import { ApprovalRequest, ApprovalDecision } from '@/types/approval';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ApprovalCard } from '@/components/approval/ApprovalCard';
import { NavItem } from '@/components/layout/Sidebar';
import {
  Bot,
  Network,
  History,
  AlertTriangle,
  Plus,
  Play,
  ArrowRight,
} from 'lucide-react';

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
      <div className="max-w-4xl mx-auto px-6 py-10 space-y-10">
        {/* Clean Welcome Header */}
        <header className="space-y-4">
          <div className="inline-flex items-center gap-2 text-xs text-muted-foreground">
            <span
              className={`w-2 h-2 rounded-full ${
                backendStatus === 'live' ? 'bg-emerald-500' : 'bg-amber-400'
              }`}
            />
            <span>{backendStatus === 'live' ? 'Daemon connected' : 'Local preview mode'}</span>
          </div>

          <div className="space-y-2">
            <h1 className="text-3xl font-semibold tracking-tight text-foreground">
              ContextOS
            </h1>
            <p className="text-sm text-muted-foreground max-w-xl leading-relaxed">
              Run local AI agents safely, approve sensitive actions, and explore your project&apos;s memory and code graph in one place.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Button onClick={() => onNavigate('graph')} className="gap-2">
              <Network className="w-4 h-4" />
              <span>Open Knowledge Graph</span>
            </Button>

            <Button variant="outline" onClick={() => onNavigate('agents')} className="gap-2">
              <Plus className="w-4 h-4" />
              <span>New Agent</span>
            </Button>

            {checkpoints.length > 0 && onResumeLatest && (
              <Button variant="ghost" onClick={onResumeLatest} className="gap-2 text-muted-foreground">
                <Play className="w-4 h-4" />
                <span>Resume last session</span>
              </Button>
            )}
          </div>
        </header>

        {/* Pending Approvals — shown only when human action is needed */}
        {pendingApprovals.length > 0 && (
          <section className="space-y-3" aria-label="Pending approvals">
            <div className="flex items-center gap-2 text-sm font-medium text-amber-500">
              <AlertTriangle className="w-4 h-4" />
              <span>Needs your approval ({pendingApprovals.length})</span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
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

        {/* Quiet 3-Metric Summary Bar */}
        <section className="grid grid-cols-3 gap-6 py-5 border-y border-border/60">
          <div>
            <div className="text-2xl font-semibold text-foreground tabular-nums">
              {runningAgents.length}
              <span className="text-sm font-normal text-muted-foreground"> / {agents.length}</span>
            </div>
            <div className="text-xs text-muted-foreground mt-0.5">Active agents</div>
          </div>

          <div>
            <div className="text-2xl font-semibold text-foreground tabular-nums">
              {savedPercent > 0 ? `${savedPercent}%` : '—'}
            </div>
            <div className="text-xs text-muted-foreground mt-0.5">Context tokens saved</div>
          </div>

          <div>
            <div className="text-2xl font-semibold text-foreground tabular-nums">
              {memories.length}
            </div>
            <div className="text-xs text-muted-foreground mt-0.5">Saved memories</div>
          </div>
        </section>

        {/* 3 Simple Quick-Jump Actions */}
        <section className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <button
            type="button"
            onClick={() => onNavigate('agents')}
            className="text-left p-5 rounded-xl border border-border/70 bg-card/50 hover:border-primary/50 hover:bg-card transition-colors space-y-2 cursor-pointer"
          >
            <Bot className="w-5 h-5 text-primary" />
            <div className="font-medium text-sm text-foreground">Agents</div>
            <p className="text-xs text-muted-foreground leading-relaxed">
              Start, pause, or inspect local coding agents.
            </p>
          </button>

          <button
            type="button"
            onClick={() => onNavigate('graph')}
            className="text-left p-5 rounded-xl border border-border/70 bg-card/50 hover:border-primary/50 hover:bg-card transition-colors space-y-2 cursor-pointer"
          >
            <Network className="w-5 h-5 text-primary" />
            <div className="font-medium text-sm text-foreground">Knowledge Graph</div>
            <p className="text-xs text-muted-foreground leading-relaxed">
              Explore code links, ADRs, and approve proposed rules.
            </p>
          </button>

          <button
            type="button"
            onClick={() => onNavigate('sessions')}
            className="text-left p-5 rounded-xl border border-border/70 bg-card/50 hover:border-primary/50 hover:bg-card transition-colors space-y-2 cursor-pointer"
          >
            <History className="w-5 h-5 text-primary" />
            <div className="font-medium text-sm text-foreground">Sessions</div>
            <p className="text-xs text-muted-foreground leading-relaxed">
              Pick up where you left off using clean checkpoints.
            </p>
          </button>
        </section>

        {/* Concise Recent Agents List */}
        {agents.length > 0 && (
          <section className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-foreground">Recent agents</h2>
              <button
                type="button"
                onClick={() => onNavigate('agents')}
                className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 cursor-pointer"
              >
                <span>See all</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
            </div>

            <div className="divide-y divide-border/60 rounded-xl border border-border/70 bg-card/40 overflow-hidden">
              {agents.slice(0, 3).map((ag) => (
                <button
                  key={ag.id}
                  type="button"
                  onClick={() => onSelectAgent(ag)}
                  className="w-full px-4 py-3.5 flex items-center justify-between gap-4 hover:bg-card transition-colors text-left cursor-pointer"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-medium text-foreground truncate">{ag.name}</div>
                    <div className="text-xs text-muted-foreground truncate mt-0.5">
                      {ag.current_task || 'Ready for a task'}
                    </div>
                  </div>
                  <Badge
                    variant={
                      ag.status === 'RUNNING'
                        ? 'success'
                        : ag.status === 'WAITING_APPROVAL'
                        ? 'destructive'
                        : 'secondary'
                    }
                    className="text-[11px] font-normal capitalize flex-shrink-0"
                  >
                    {ag.status.replace('_', ' ').toLowerCase()}
                  </Badge>
                </button>
              ))}
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
