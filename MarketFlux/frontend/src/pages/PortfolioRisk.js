import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import RiskConsole from '@/pages/RiskConsole';
import Portfolio from '@/pages/Portfolio';

const AccountSummary = lazy(() => import('@/components/copilot/AccountSummary'));

export default function PortfolioRisk() {
  const [searchParams, setSearchParams] = useSearchParams();
  const activeTab = searchParams.get('tab') || 'paper';

  const handleTabChange = (value) => {
    setSearchParams({ tab: value }, { replace: true });
  };

  return (
    <div className="min-h-full bg-background px-4 py-6 md:px-6" data-testid="portfolio-page">
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between border-b border-border pb-4">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-foreground">Portfolio & Risk</h1>
            <p className="mt-0.5 text-sm text-muted-foreground">
              Live Alpaca paper account, positions, and factor risk analytics.
            </p>
          </div>
          <Tabs value={activeTab} onValueChange={handleTabChange}>
            <TabsList className="h-9 bg-muted p-0.5 rounded-lg">
              <TabsTrigger value="paper" className="text-xs px-3 h-8 rounded-md data-[state=active]:bg-background data-[state=active]:text-foreground">
                Paper account
              </TabsTrigger>
              <TabsTrigger value="risk" className="text-xs px-3 h-8 rounded-md data-[state=active]:bg-background data-[state=active]:text-foreground">
                Risk analytics
              </TabsTrigger>
              <TabsTrigger value="manual" className="text-xs px-3 h-8 rounded-md data-[state=active]:bg-background data-[state=active]:text-foreground">
                Watchlist holdings
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        <Tabs value={activeTab} onValueChange={handleTabChange}>
          <TabsContent value="paper" className="mt-0">
            <div className="max-w-3xl rounded-xl border border-border bg-card p-5">
              <Suspense fallback={<div className="h-48 flex items-center justify-center text-xs text-muted-foreground">Loading account…</div>}>
                <AccountSummary source="copilot" />
              </Suspense>
            </div>
          </TabsContent>
          <TabsContent value="risk" className="mt-0">
            <RiskConsole embedded />
          </TabsContent>
          <TabsContent value="manual" className="mt-0">
            <Portfolio embedded />
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
}
