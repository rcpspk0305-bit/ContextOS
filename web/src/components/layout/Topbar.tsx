import { Agent } from '@/types/agent';
import { Sun, Moon } from 'lucide-react';
import { Button } from '@/components/ui/button';

interface TopbarProps {
  activeProject?: string;
  activeBranch?: string;
  activeAgent?: Agent;
  backendStatus?: 'live' | 'pending';
  theme: 'dark' | 'light';
  onToggleTheme: () => void;
  onOpenCommandBar: () => void;
}

export function Topbar({
  activeProject = 'ContextOS',
  backendStatus = 'pending',
  theme,
  onToggleTheme,
}: TopbarProps) {
  const isLive = backendStatus === 'live';

  return (
    <header className="h-12 border-b border-border bg-background px-4 flex items-center justify-between select-none">
      <span className="text-sm font-medium text-foreground">{activeProject}</span>

      <div className="flex items-center gap-3">
        <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <span
            className={`w-1.5 h-1.5 rounded-full ${
              isLive ? 'bg-emerald-500' : 'bg-amber-400'
            }`}
          />
          {isLive ? 'Connected' : 'Offline'}
        </span>

        <Button
          variant="ghost"
          size="icon"
          onClick={onToggleTheme}
          className="h-8 w-8 text-muted-foreground hover:text-foreground"
          title={`Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`}
        >
          {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
        </Button>
      </div>
    </header>
  );
}
