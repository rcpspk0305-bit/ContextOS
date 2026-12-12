import {
  LayoutDashboard,
  Bot,
  History,
  Database,
  Network,
  Layers,
  Radio,
  BarChart3,
  Settings,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { cn } from '@/lib/utils';

export type NavItem =
  | 'dashboard'
  | 'agents'
  | 'sessions'
  | 'projects'
  | 'memory'
  | 'graph'
  | 'context'
  | 'tools'
  | 'mcp'
  | 'analytics'
  | 'settings';

interface SidebarProps {
  currentTab: NavItem;
  onSelectTab: (tab: NavItem) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  pendingApprovalsCount?: number;
  activeAgentsCount?: number;
}

export function Sidebar({
  currentTab,
  onSelectTab,
  collapsed,
  onToggleCollapse,
  activeAgentsCount = 0,
}: SidebarProps) {
  const navItems: { id: NavItem; label: string; icon: any; count?: number }[] = [
    { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { id: 'agents', label: 'Agents', icon: Bot, count: activeAgentsCount || undefined },
    { id: 'graph', label: 'Knowledge Graph', icon: Network },
    { id: 'sessions', label: 'Sessions', icon: History },
    { id: 'memory', label: 'Memory', icon: Database },
    { id: 'context', label: 'Context', icon: Layers },
    { id: 'mcp', label: 'MCP', icon: Radio },
    { id: 'analytics', label: 'Analytics', icon: BarChart3 },
    { id: 'settings', label: 'Settings', icon: Settings },
  ];

  return (
    <aside
      className={cn(
        'flex flex-col border-r border-border bg-background select-none',
        collapsed ? 'w-14' : 'w-48'
      )}
    >
      <div className="flex items-center justify-between h-12 px-3 border-b border-border">
        {!collapsed && (
          <span className="font-semibold text-sm text-foreground">ContextOS</span>
        )}
        <button
          type="button"
          onClick={onToggleCollapse}
          className="p-1 rounded text-muted-foreground hover:text-foreground cursor-pointer"
          title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
        </button>
      </div>

      <nav className="flex-1 py-2 px-2 space-y-0.5 overflow-y-auto">
        {navItems.map((item) => {
          const Icon = item.icon;
          const isActive = currentTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectTab(item.id)}
              className={cn(
                'w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded text-xs cursor-pointer',
                isActive
                  ? 'bg-secondary text-foreground font-medium'
                  : 'text-muted-foreground hover:text-foreground hover:bg-secondary/50'
              )}
              title={collapsed ? item.label : undefined}
            >
              <Icon className="w-4 h-4 flex-shrink-0" />
              {!collapsed && <span className="flex-1 text-left truncate">{item.label}</span>}
              {!collapsed && item.count !== undefined && (
                <span className="text-[11px] text-muted-foreground tabular-nums">
                  {item.count}
                </span>
              )}
            </button>
          );
        })}
      </nav>
    </aside>
  );
}
