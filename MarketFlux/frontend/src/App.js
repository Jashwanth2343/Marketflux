import React from "react";
import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom";
import { AuthProvider } from "@/contexts/AuthContext";
import { ThemeProvider } from "@/contexts/ThemeContext";
import TopNav from "@/components/TopNav";
import AuthCallback from "@/components/AuthCallback";
import Dashboard from "@/pages/Dashboard";
import Intelligence from "@/pages/Intelligence";
import Copilot from "@/pages/Copilot";
import PortfolioRisk from "@/pages/PortfolioRisk";
import Backtest from "@/pages/Backtest";
import StockDetail from "@/pages/StockDetail";
import Auth from "@/pages/Auth";
import Ledger from "@/pages/Ledger";
import { Toaster } from "@/components/ui/sonner";

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
  }
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  componentDidCatch(error, info) {
    console.error("App error:", error, info);
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-background flex items-center justify-center p-6">
          <div className="max-w-sm w-full rounded-xl border border-border bg-card p-6 text-center">
            <h1 className="text-lg font-semibold text-foreground mb-2">Something went wrong</h1>
            <p className="text-sm text-muted-foreground mb-5">
              The application encountered an unexpected error.
            </p>
            <button
              onClick={() => {
                this.setState({ hasError: false });
                window.location.href = "/";
              }}
              className="px-5 py-2 rounded-full bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 transition-opacity"
            >
              Back to Markets
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

function AppRouter() {
  const location = useLocation();

  if (location.hash?.includes("session_id=")) {
    return <AuthCallback />;
  }

  return (
    <ErrorBoundary>
      <div className="flex flex-col h-screen bg-background text-foreground overflow-hidden">
        <TopNav />
        <main className="flex-1 overflow-y-auto flex flex-col relative w-full">
          <Routes>
            {/* Core platform surfaces */}
            <Route path="/" element={<Dashboard />} />
            <Route path="/intelligence" element={<Intelligence />} />
            <Route path="/copilot" element={<Copilot />} />
            <Route path="/ledger" element={<Ledger />} />
            <Route path="/backtest" element={<Backtest />} />
            <Route path="/portfolio" element={<PortfolioRisk />} />
            <Route path="/stock/:ticker" element={<StockDetail />} />
            <Route path="/auth" element={<Auth />} />

            {/* Consolidated redirects for retired/duplicate routes */}
            <Route path="/news" element={<Navigate to="/intelligence?tab=news" replace />} />
            <Route path="/screener" element={<Navigate to="/intelligence?tab=screener" replace />} />
            <Route path="/research" element={<Navigate to="/intelligence?tab=research" replace />} />
            <Route path="/macro" element={<Navigate to="/intelligence?tab=macro" replace />} />
            <Route path="/theses" element={<Navigate to="/ledger" replace />} />
            <Route path="/theses/*" element={<Navigate to="/ledger" replace />} />
            <Route path="/intelligence/thesis/*" element={<Navigate to="/ledger" replace />} />
            <Route path="/risk" element={<Navigate to="/portfolio?tab=risk" replace />} />
            <Route path="/fund-os" element={<Navigate to="/copilot" replace />} />
            <Route path="/fund-os/*" element={<Navigate to="/copilot" replace />} />
            <Route path="/pilot" element={<Navigate to="/copilot" replace />} />
            <Route path="/pilot/*" element={<Navigate to="/copilot" replace />} />
            <Route path="/leaderboard" element={<Navigate to="/ledger" replace />} />
            <Route path="/leaderboard/*" element={<Navigate to="/ledger" replace />} />
            <Route path="/autoresearch" element={<Navigate to="/intelligence?tab=research" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
        <Toaster position="top-right" />
      </div>
    </ErrorBoundary>
  );
}

function App() {
  return (
    <BrowserRouter>
      <ThemeProvider>
        <AuthProvider>
          <AppRouter />
        </AuthProvider>
      </ThemeProvider>
    </BrowserRouter>
  );
}

export default App;
