import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Sun, Moon, LogIn, LogOut, Menu, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/contexts/AuthContext';
import { useTheme } from '@/contexts/ThemeContext';
import SearchBar from '@/components/SearchBar';
import BrandMark from '@/components/BrandMark';

const NAV_ITEMS = [
  { path: '/', label: 'Markets' },
  { path: '/intelligence', label: 'Research' },
  { path: '/copilot', label: 'Agent' },
  { path: '/ledger', label: 'Ledger' },
  { path: '/backtest', label: 'Backtest' },
  { path: '/portfolio', label: 'Portfolio' },
];

export default function TopNav() {
  const location = useLocation();
  const { user, logout } = useAuth();
  const { isDark, toggleTheme } = useTheme();
  const [mobileOpen, setMobileOpen] = useState(false);

  const isActive = (path) => {
    if (path === '/') return location.pathname === '/';
    return location.pathname === path || location.pathname.startsWith(`${path}/`);
  };

  return (
    <header
      className="sticky top-0 z-50 w-full border-b border-border bg-background/95 backdrop-blur-sm"
      data-testid="app-header"
    >
      <div className="flex h-14 items-center justify-between gap-4 px-4 md:px-6">
        {/* Left: Brand + flat nav (Liquid-style single row) */}
        <div className="flex items-center gap-7 min-w-0">
          <Link
            to="/"
            className="flex items-center gap-2 text-foreground flex-shrink-0 hover:opacity-80 transition-opacity"
            data-testid="logo-link"
          >
            <BrandMark className="w-5 h-5" />
            <span className="text-[15px] font-semibold tracking-tight hidden sm:inline">
              MarketFlux
            </span>
          </Link>

          <nav className="hidden lg:flex items-center gap-1" aria-label="Primary">
            {NAV_ITEMS.map(({ path, label }) => {
              const active = isActive(path);
              return (
                <Link
                  key={path}
                  to={path}
                  className={`px-3 py-1.5 text-[13px] font-medium rounded-md transition-colors ${
                    active
                      ? 'text-foreground bg-muted'
                      : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
                  }`}
                >
                  {label}
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Right: Search + theme + auth */}
        <div className="flex items-center gap-2.5 flex-shrink-0">
          <div className="hidden md:block w-52 xl:w-64">
            <SearchBar />
          </div>

          <button
            type="button"
            onClick={toggleTheme}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
            aria-label={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
          >
            {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>

          {user ? (
            <div className="hidden sm:flex items-center gap-1.5 pl-1">
              <span className="inline-flex h-8 items-center gap-2 rounded-full border border-border bg-card px-3 text-xs font-medium text-foreground">
                <span className="h-1.5 w-1.5 rounded-full bg-[#1ED49F]" />
                <span className="max-w-[110px] truncate">{user.name || user.email}</span>
              </span>
              <button
                type="button"
                onClick={logout}
                className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                aria-label="Sign out"
                title="Sign out"
              >
                <LogOut className="h-4 w-4" />
              </button>
            </div>
          ) : (
            <Link to="/auth" className="hidden sm:inline-flex">
              <Button size="sm" className="h-8 rounded-full px-4 text-xs font-medium">
                <LogIn className="mr-1.5 h-3.5 w-3.5" />
                Sign in
              </Button>
            </Link>
          )}

          <button
            type="button"
            onClick={() => setMobileOpen((v) => !v)}
            className="inline-flex lg:hidden h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:text-foreground hover:bg-muted/60"
            aria-label="Toggle menu"
          >
            {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>
        </div>
      </div>

      {/* Mobile nav drawer */}
      {mobileOpen && (
        <div className="lg:hidden border-t border-border bg-background px-4 py-3 space-y-2">
          <div className="md:hidden pb-2">
            <SearchBar />
          </div>
          <nav className="grid grid-cols-2 gap-1">
            {NAV_ITEMS.map(({ path, label }) => {
              const active = isActive(path);
              return (
                <Link
                  key={path}
                  to={path}
                  onClick={() => setMobileOpen(false)}
                  className={`px-3 py-2 text-sm font-medium rounded-md ${
                    active ? 'bg-muted text-foreground' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {label}
                </Link>
              );
            })}
          </nav>
          <div className="pt-2 border-t border-border flex items-center justify-between">
            {user ? (
              <>
                <span className="text-xs text-muted-foreground truncate">{user.name || user.email}</span>
                <Button variant="outline" size="sm" onClick={() => { logout(); setMobileOpen(false); }}>
                  Sign out
                </Button>
              </>
            ) : (
              <Link to="/auth" onClick={() => setMobileOpen(false)} className="w-full">
                <Button size="sm" className="w-full rounded-full">Sign in</Button>
              </Link>
            )}
          </div>
        </div>
      )}
    </header>
  );
}
