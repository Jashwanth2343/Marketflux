import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Tabs, TabsContent } from '@/components/ui/tabs';
import { useDemoMode } from '@/lib/demoMode';

const CopilotAgent = lazy(() => import('@/components/copilot/CopilotAgent'));
const StandingAgents = lazy(() => import('@/components/copilot/StandingAgents'));
const AccountSummary = lazy(() => import('@/components/copilot/AccountSummary'));

function LoadingState() {
  return (
    <div className="flex h-64 items-center justify-center">
      <div className="h-5 w-5 animate-spin rounded-full border-2 border-border border-t-foreground" />
    </div>
  );
}

export default function Copilot() {
  const demoMode = useDemoMode();
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get('tab') || 'copilot';
  // Retire 'studio' and map 'proposals' -> 'routines' cleanly
  const requestedTab = (rawTab === 'proposals' || rawTab === 'routines')
    ? 'routines'
    : rawTab === 'portfolio'
      ? 'portfolio'
      : 'copilot';

  // Standing agents are disabled in the public demo.
  const activeTab = demoMode && requestedTab === 'routines' ? 'copilot' : requestedTab;

  const setTab = (value) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value === 'copilot') next.delete('tab');
        else next.set('tab', value);
        return next;
      },
      { replace: true },
    );
  };

  return (
    <div className="flex flex-1 flex-col min-h-0 bg-background text-foreground" data-testid="copilot-page">
      <Tabs value={activeTab} onValueChange={setTab} className="flex flex-1 flex-col min-h-0">
        <TabsContent value="copilot" className="mt-0 flex-1 min-h-0">
          <Suspense fallback={<LoadingState />}>
            <CopilotAgent onOpenRoutines={() => setTab('routines')} />
          </Suspense>
        </TabsContent>

        <TabsContent value="routines" className="mt-0 flex-1 overflow-y-auto px-4 py-6 md:px-6">
          <div className="mx-auto max-w-4xl">
            <div className="mb-5 flex items-center justify-between border-b border-border pb-4">
              <div>
                <h1 className="text-lg font-semibold tracking-tight text-foreground">Scheduled routines</h1>
                <p className="mt-0.5 text-sm text-muted-foreground">
                  Automated checks that run on a schedule and stage paper trades for your review.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setTab('copilot')}
                className="rounded-full border border-border bg-card px-3.5 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors"
              >
                Back to Agent
              </button>
            </div>
            <Suspense fallback={<LoadingState />}>
              <StandingAgents />
            </Suspense>
          </div>
        </TabsContent>

        <TabsContent value="portfolio" className="mt-0 flex-1 overflow-y-auto px-4 py-6 md:px-6">
          <div className="mx-auto max-w-3xl">
            <div className="mb-5 flex items-center justify-between border-b border-border pb-4">
              <h1 className="text-lg font-semibold tracking-tight text-foreground">Paper account</h1>
              <button
                type="button"
                onClick={() => setTab('copilot')}
                className="rounded-full border border-border bg-card px-3.5 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors"
              >
                Back to Agent
              </button>
            </div>
            <div className="rounded-xl border border-border bg-card p-5">
              <Suspense fallback={<LoadingState />}>
                <AccountSummary source="copilot" />
              </Suspense>
            </div>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
