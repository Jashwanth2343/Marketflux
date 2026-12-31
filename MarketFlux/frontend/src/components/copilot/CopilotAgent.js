import { useEffect, useRef, useState, useCallback, useMemo } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowUp,
  ArrowUpRight,
  ArrowDownRight,
  BookMarked,
  Check,
  ChevronDown,
  Clock,
  Loader2,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  X,
  AlertCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import { useAuth } from '@/contexts/AuthContext';
import api, { API_BASE } from '@/lib/api';
import CopilotMemory from '@/components/copilot/CopilotMemory';
import RichMarkdown from '@/components/RichMarkdown';

const STARTERS = [
  'Analyze my current positions and flag concentration risk',
  'Score NVDA on the quant model and suggest position sizing',
  'Compare AAPL vs MSFT risk-adjusted momentum over 90 days',
];

let _mid = 0;
const nextId = () => `m${Date.now()}_${_mid++}`;

function fmtUsd(v) {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  return Number(v).toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 });
}

function fmtSignedUsd(v) {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  const sign = n > 0 ? '+' : n < 0 ? '-' : '';
  return `${sign}${fmtUsd(Math.abs(n))}`;
}

/* ---------------------------------------------------------------------------
   Liquid Co-Invest–style collapsible tool trace
--------------------------------------------------------------------------- */
function ToolTrace({ items, streaming }) {
  const [open, setOpen] = useState(false);
  const toolItems = items.filter((i) => i.kind === 'tool');
  const thinkingItems = items.filter((i) => i.kind === 'thinking');

  if (!toolItems.length && !thinkingItems.length) return null;

  const doneCount = toolItems.filter((t) => t.status === 'done').length;
  const failedCount = toolItems.filter((t) => t.status === 'done' && t.ok === false).length;
  const totalSec = toolItems.reduce((acc, t) => acc + (Number(t.elapsed) || 0), 0);
  const latestThinking = thinkingItems[thinkingItems.length - 1]?.message;
  const activeTool = toolItems.find((t) => t.status == null);

  const summary = streaming
    ? activeTool
      ? `${activeTool.label}…`
      : latestThinking || 'Working…'
    : toolItems.length > 0
      ? `${doneCount} ${doneCount === 1 ? 'check' : 'checks'}${totalSec ? ` · ${totalSec}s` : ''}${failedCount ? ` · ${failedCount} warning${failedCount > 1 ? 's' : ''}` : ''}`
      : 'Completed';

  const hasSteps = toolItems.length > 0;
  return (
    <div className="mb-2.5">
      <button
        type="button"
        onClick={() => hasSteps && setOpen((v) => !v)}
        className={`inline-flex items-center gap-2 rounded-full border border-border bg-card px-2.5 py-1 text-[11px] font-mono text-muted-foreground transition-colors ${hasSteps ? 'hover:text-foreground hover:border-ring/40 cursor-pointer' : 'cursor-default'}`}
      >
        {streaming ? (
          <Loader2 className="h-3 w-3 animate-spin text-foreground" />
        ) : failedCount > 0 ? (
          <AlertCircle className="h-3 w-3 text-slate-400" />
        ) : (
          <Check className="h-3 w-3 text-[#1ED49F]" />
        )}
        <span className="truncate max-w-[280px]">{summary}</span>
        {hasSteps && <ChevronDown className={`h-3 w-3 transition-transform ${open ? 'rotate-180' : ''}`} />}
      </button>

      {open && hasSteps && (
        <div className="mt-2 rounded-lg border border-border bg-card/70 divide-y divide-border/60">
          {toolItems.map((t, idx) => (
            <div key={`${t.name}-${idx}`} className="px-3 py-2 text-[11px] font-mono">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  {t.status == null ? (
                    <Loader2 className="h-3 w-3 animate-spin text-muted-foreground flex-shrink-0" />
                  ) : t.ok === false ? (
                    <AlertCircle className="h-3 w-3 text-slate-400 flex-shrink-0" />
                  ) : (
                    <Check className="h-3 w-3 text-[#1ED49F] flex-shrink-0" />
                  )}
                  <span className="truncate text-foreground/90">{t.label}</span>
                </div>
                {t.elapsed != null && (
                  <span className="text-muted-foreground tabular-nums flex-shrink-0">{t.elapsed}s</span>
                )}
              </div>
              {t.summary && (
                <div className="mt-1 pl-5 text-muted-foreground leading-relaxed">{t.summary}</div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------------------
   Liquid Co-Invest–style Trade Confirmation Card
--------------------------------------------------------------------------- */
function ConfirmationCard({ trade, onAction, compact = false }) {
  const isBuy = trade.side === 'buy';
  const isCancel = trade.action === 'cancel_all';
  const pending = trade.pending && !trade.resolved;
  const rejected = trade.resolved === 'rejected';
  const executed = trade.resolved === 'executed' || (!trade.pending && !rejected);

  const actionLabel = isCancel
    ? 'Cancel open orders'
    : trade.action === 'close'
      ? `Close ${trade.symbol}`
      : `${isBuy ? 'Buy' : 'Sell'} ${trade.symbol}`;

  const estPrice = trade.price || trade.limit_price || null;
  const estNotional = estPrice && trade.qty ? Number(estPrice) * Number(trade.qty) : null;

  const badgeText = rejected
    ? 'Rejected'
    : executed
      ? (trade.status || 'Submitted')
      : 'Awaiting confirm';

  return (
    <div
      className={`rounded-xl border bg-card overflow-hidden ${
        pending
          ? isBuy
            ? 'border-[#1ED49F]/35'
            : isCancel
              ? 'border-border'
              : 'border-[#EF5350]/35'
          : 'border-border'
      }`}
    >
      <div className={`flex items-center justify-between gap-2 border-b border-border/80 ${compact ? 'px-3 py-2' : 'px-4 py-2.5'}`}>
        <div className="flex items-center gap-2 min-w-0">
          {!isCancel && (
            <span
              className={`inline-flex items-center rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider ${
                isBuy
                  ? 'bg-[#1ED49F]/12 text-[#1ED49F]'
                  : 'bg-[#EF5350]/12 text-[#EF5350]'
              }`}
            >
              {isBuy ? 'Long' : 'Short'}
            </span>
          )}
          <span className="font-mono text-xs font-semibold text-foreground truncate">
            {actionLabel}
          </span>
        </div>
        <span
          className={`rounded-full border px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider ${
            rejected
              ? 'border-border text-muted-foreground'
              : executed
                ? 'border-[#1ED49F]/30 bg-[#1ED49F]/10 text-[#1ED49F]'
                : 'border-border bg-muted text-foreground'
          }`}
        >
          {badgeText}
        </span>
      </div>

      <div className={`${compact ? 'px-3 py-2.5' : 'px-4 py-3'} space-y-2.5`}>
        {!isCancel && (
          <div className="grid grid-cols-3 gap-2 text-xs font-mono tabular-nums">
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">Qty</div>
              <div className="mt-0.5 text-foreground font-medium">{trade.qty ?? 'All'}</div>
            </div>
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                {trade.order_type === 'limit' ? 'Limit' : 'Est. price'}
              </div>
              <div className="mt-0.5 text-foreground font-medium">{estPrice ? fmtUsd(estPrice) : 'Market'}</div>
            </div>
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">Notional</div>
              <div className="mt-0.5 text-foreground font-medium">{estNotional ? fmtUsd(estNotional) : '—'}</div>
            </div>
          </div>
        )}

        <div className="flex items-center justify-between text-[11px] font-mono text-muted-foreground">
          <span>Paper account · Alpaca</span>
          <span className="uppercase">{trade.order_type || 'market'}</span>
        </div>

        {pending && (
          <div className="flex items-center gap-2 pt-1">
            <button
              type="button"
              disabled={!!trade.resolving}
              onClick={() => onAction?.(trade.proposal_id, 'approve')}
              className={`flex-1 inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border text-xs font-medium transition-colors disabled:opacity-50 ${
                isBuy
                  ? 'border-[#1ED49F]/40 bg-[#1ED49F]/12 text-[#1ED49F] hover:bg-[#1ED49F]/20'
                  : isCancel
                    ? 'border-border bg-primary text-primary-foreground hover:opacity-90'
                    : 'border-[#EF5350]/40 bg-[#EF5350]/12 text-[#EF5350] hover:bg-[#EF5350]/20'
              }`}
            >
              {trade.resolving === 'approve' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Check className="h-3.5 w-3.5" />
              )}
              Confirm order
            </button>
            <button
              type="button"
              disabled={!!trade.resolving}
              onClick={() => onAction?.(trade.proposal_id, 'reject')}
              className="inline-flex h-8 items-center justify-center rounded-lg border border-border bg-transparent px-3 text-xs font-medium text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors disabled:opacity-50"
            >
              Reject
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------------------
   Compact compliance & insight cards (flat obsidian, zero gold)
--------------------------------------------------------------------------- */
function ComplianceCard({ item }) {
  const blocked = item.decision === 'BLOCK';
  const warn = item.decision === 'WARN';
  return (
    <div className="rounded-lg border border-border bg-card px-3 py-2.5 text-xs">
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 font-mono text-[11px] font-medium text-foreground">
          <ShieldCheck className={`h-3.5 w-3.5 ${blocked ? 'text-[#EF5350]' : warn ? 'text-slate-400' : 'text-[#1ED49F]'}`} />
          Pre-trade check
        </span>
        <span className={`font-mono text-[10px] uppercase tracking-wider ${
          blocked ? 'text-[#EF5350]' : warn ? 'text-slate-400' : 'text-[#1ED49F]'
        }`}>
          {item.decision}
        </span>
      </div>
      {item.summary && <p className="mt-1 text-[11px] text-muted-foreground">{item.summary}</p>}
    </div>
  );
}

function InsightCard({ item }) {
  if (item.kind === 'signals' && item.symbol) {
    const score = Number(item.composite_score || 0);
    const tone = score >= 25 ? 'text-[#1ED49F]' : score <= -25 ? 'text-[#EF5350]' : 'text-slate-400';
    return (
      <div className="rounded-lg border border-border bg-card px-3.5 py-2.5 flex items-center justify-between gap-3">
        <div>
          <div className="font-mono text-[10px] uppercase tracking-wider text-muted-foreground">Quant signal</div>
          <div className="mt-0.5 font-mono text-sm font-semibold text-foreground">{item.symbol}</div>
        </div>
        <div className="text-right font-mono tabular-nums">
          <div className={`text-sm font-semibold ${tone}`}>{score > 0 ? '+' : ''}{score.toFixed(1)}</div>
          <div className="text-[10px] uppercase tracking-wider text-muted-foreground">{item.label || 'Neutral'}</div>
        </div>
      </div>
    );
  }
  if (item.kind === 'portfolio_risk' || item.kind === 'stock_risk') {
    const riskVar = item.var_95 ?? item.var_95_daily_pct;
    return (
      <div className="rounded-lg border border-border bg-card px-3.5 py-2.5">
        <div className="font-mono text-[10px] uppercase tracking-wider text-muted-foreground mb-1.5">
          {item.kind === 'stock_risk' ? `Risk · ${item.symbol || ''}` : 'Portfolio risk'}
        </div>
        <div className="grid grid-cols-3 gap-2 font-mono text-xs tabular-nums">
          <div>
            <div className="text-[10px] text-muted-foreground">Beta</div>
            <div className="text-foreground font-medium">{item.beta ?? item.portfolio_beta ?? '—'}</div>
          </div>
          <div>
            <div className="text-[10px] text-muted-foreground">95% VaR</div>
            <div className="text-[#EF5350] font-medium">{riskVar != null ? `${riskVar}%` : '—'}</div>
          </div>
          <div>
            <div className="text-[10px] text-muted-foreground">Vol</div>
            <div className="text-foreground font-medium">{item.volatility_annual_pct != null ? `${item.volatility_annual_pct}%` : '—'}</div>
          </div>
        </div>
      </div>
    );
  }
  if (item.kind === 'regime' && item.regime) {
    return (
      <div className="rounded-lg border border-border bg-card px-3.5 py-2.5 flex items-center justify-between text-xs font-mono">
        <span className="text-muted-foreground uppercase text-[10px] tracking-wider">Market regime</span>
        <span className="text-foreground capitalize font-medium">{item.regime}</span>
      </div>
    );
  }
  if (item.kind === 'earnings' && item.symbol) {
    return (
      <div className="rounded-lg border border-border bg-card px-3.5 py-2.5 flex items-center justify-between text-xs font-mono">
        <span className="text-foreground font-medium">{item.symbol} earnings</span>
        <span className="text-muted-foreground">{item.next_date || '—'}</span>
      </div>
    );
  }
  return null;
}

/* ---------------------------------------------------------------------------
   One-click Conviction Ledger capture
--------------------------------------------------------------------------- */
function LogThesisButton({ message }) {
  const [state, setState] = useState('idle');
  const [ticker, setTicker] = useState('');
  const [direction, setDirection] = useState('long');
  const signal = (message.activity || []).filter((a) => a.kind === 'insight' && a.symbol).pop();

  const submit = async (sym, dir, score) => {
    setState('saving');
    try {
      await api.post('/ledger/theses', {
        ticker: sym,
        direction: dir,
        rationale: (message.content || '').slice(0, 8000),
        agent_id: 'copilot',
        composite_score: Number.isFinite(score) ? score : undefined,
      });
      setState('done');
      toast.success(`Logged ${dir} ${sym} to Ledger`);
    } catch (err) {
      setState('idle');
      toast.error(err?.response?.data?.detail || 'Could not log thesis');
    }
  };

  if (state === 'done') {
    return (
      <Link to="/ledger" className="mt-2 inline-flex items-center gap-1.5 text-[11px] font-mono text-[#1ED49F] hover:underline">
        <Check className="h-3 w-3" /> Logged in Ledger · view
      </Link>
    );
  }
  if (state === 'form') {
    return (
      <div className="mt-2 flex items-center gap-1.5">
        <input
          value={ticker}
          onChange={(e) => setTicker(e.target.value.toUpperCase())}
          placeholder="TICKER"
          maxLength={10}
          className="w-20 rounded-md border border-border bg-background px-2 py-1 font-mono text-[11px] focus:border-ring focus:outline-none"
        />
        <select
          value={direction}
          onChange={(e) => setDirection(e.target.value)}
          className="rounded-md border border-border bg-background px-1.5 py-1 font-mono text-[11px]"
        >
          <option value="long">long</option>
          <option value="short">short</option>
        </select>
        <button
          type="button"
          onClick={() => ticker && submit(ticker, direction)}
          disabled={!ticker}
          className="rounded-md bg-primary px-2.5 py-1 font-mono text-[11px] font-medium text-primary-foreground disabled:opacity-40"
        >
          Save
        </button>
        <button type="button" onClick={() => setState('idle')} className="p-1 text-muted-foreground hover:text-foreground">
          <X className="h-3 w-3" />
        </button>
      </div>
    );
  }
  return (
    <button
      type="button"
      onClick={() => {
        if (signal?.symbol) {
          const score = Number(signal.composite_score);
          submit(signal.symbol, score < 0 ? 'short' : 'long', score);
        } else {
          setState('form');
        }
      }}
      disabled={state === 'saving'}
      className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-border bg-transparent px-2 py-1 font-mono text-[11px] text-muted-foreground hover:text-foreground hover:border-ring/50 transition-colors disabled:opacity-40"
    >
      {state === 'saving' ? <Loader2 className="h-3 w-3 animate-spin" /> : <BookMarked className="h-3 w-3" />}
      {signal?.symbol ? `Log ${signal.symbol} thesis` : 'Log thesis'}
    </button>
  );
}

/* ---------------------------------------------------------------------------
   Main 3-pane Agent Desk
--------------------------------------------------------------------------- */
export default function CopilotAgent({ onOpenRoutines }) {
  const { session } = useAuth();
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [showMemory, setShowMemory] = useState(false);
  const [memorySignal, setMemorySignal] = useState(0);
  const [showSettings, setShowSettings] = useState(false);

  const [models, setModels] = useState([]);
  const [model, setModel] = useState(() => localStorage.getItem('copilot_model') || 'gpt-4o-mini');
  const [confirm, setConfirm] = useState(() => localStorage.getItem('copilot_confirm') !== 'false');
  const [mode, setMode] = useState(() => (localStorage.getItem('copilot_mode') === 'research' ? 'research' : 'trade'));

  // Live desk state (left + right rails)
  const [account, setAccount] = useState(null);
  const [positions, setPositions] = useState([]);
  const [pendingTrades, setPendingTrades] = useState([]);
  const [recentTrades, setRecentTrades] = useState([]);
  const [routines, setRoutines] = useState([]);
  const [railLoading, setRailLoading] = useState(true);

  const sessionId = useRef(`copilot_${Date.now()}`);
  const scrollRef = useRef(null);
  const abortRef = useRef(null);

  const refreshDesk = useCallback(async () => {
    try {
      const [acctRes, posRes, pendRes, histRes, agentRes] = await Promise.allSettled([
        api.get('/copilot/account'),
        api.get('/copilot/positions'),
        api.get('/copilot/trades/pending'),
        api.get('/copilot/trades?limit=8'),
        api.get('/copilot/agents'),
      ]);
      if (acctRes.status === 'fulfilled') setAccount(acctRes.value.data?.item || null);
      if (posRes.status === 'fulfilled') setPositions(posRes.value.data?.items || []);
      if (pendRes.status === 'fulfilled') setPendingTrades(pendRes.value.data?.items || []);
      if (histRes.status === 'fulfilled') setRecentTrades(histRes.value.data?.items || []);
      if (agentRes.status === 'fulfilled') setRoutines(agentRes.value.data?.items || []);
    } finally {
      setRailLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshDesk();
    const id = setInterval(refreshDesk, 30000);
    return () => clearInterval(id);
  }, [refreshDesk]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' });
  }, [messages]);

  useEffect(() => {
    api.get('/copilot/models').then(({ data }) => {
      const items = data?.items || [];
      setModels(items);
      setModel((cur) => (items.some((m) => m.key === cur) ? cur : (data?.default || 'gpt-4o-mini')));
    }).catch(() => {});
  }, []);

  useEffect(() => {
    const ask = sessionStorage.getItem('copilot_ask');
    if (ask) {
      setInput(ask);
      sessionStorage.removeItem('copilot_ask');
    }
  }, []);

  const onModelChange = useCallback((key) => {
    setModel(key);
    localStorage.setItem('copilot_model', key);
  }, []);

  const setModePersisted = useCallback((nextMode) => {
    setMode(nextMode);
    localStorage.setItem('copilot_mode', nextMode);
  }, []);

  const toggleConfirm = useCallback(() => {
    setConfirm((c) => {
      localStorage.setItem('copilot_confirm', String(!c));
      return !c;
    });
  }, []);

  const newChat = useCallback(() => {
    abortRef.current?.abort();
    setLoading(false);
    setMessages([]);
    sessionId.current = `copilot_${Date.now()}`;
  }, []);

  const patchTradeByProposal = useCallback((pid, updates) => {
    setMessages((prev) => prev.map((m) => {
      if (m.role !== 'assistant' || !m.activity) return m;
      return {
        ...m,
        activity: m.activity.map((it) => (it.kind === 'trade' && it.proposal_id === pid ? { ...it, ...updates } : it)),
      };
    }));
    setPendingTrades((prev) => prev.map((t) => (t.id === pid ? { ...t, resolving: updates.resolving || null } : t)));
  }, []);

  const handleTradeAction = useCallback(async (pid, action) => {
    if (!pid) return;
    patchTradeByProposal(pid, { resolving: action });
    try {
      const { data } = await api.post(`/copilot/trades/${pid}/${action}`);
      if (action === 'approve') {
        const res = data?.item || {};
        if (res.ok) {
          patchTradeByProposal(pid, { resolved: 'executed', status: res.status || 'accepted', price: res.filled_avg_price, resolving: null });
          toast.success('Order submitted', { description: 'Paper account' });
          setTimeout(refreshDesk, 600);
        } else {
          patchTradeByProposal(pid, { resolving: null });
          toast.error('Order rejected by broker', { description: res.error || 'Execution failed' });
        }
      } else {
        patchTradeByProposal(pid, { resolved: 'rejected', resolving: null });
        toast('Order cancelled');
        setTimeout(refreshDesk, 400);
      }
    } catch (err) {
      patchTradeByProposal(pid, { resolving: null });
      toast.error('Action failed', { description: err?.response?.data?.detail || err?.message });
    }
  }, [patchTradeByProposal, refreshDesk]);

  const patchLastAssistant = useCallback((updater) => {
    setMessages((prev) => {
      const n = [...prev];
      for (let i = n.length - 1; i >= 0; i--) {
        if (n[i].role === 'assistant') {
          n[i] = updater({ ...n[i] });
          break;
        }
      }
      return n;
    });
  }, []);

  const send = useCallback(async (text) => {
    const msg = (text ?? input).trim();
    if (!msg || loading) return;

    setMessages((prev) => [
      ...prev,
      { id: nextId(), role: 'user', content: msg },
      { id: nextId(), role: 'assistant', content: '', activity: [], streaming: true },
    ]);
    setInput('');
    setLoading(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const authHeaders = session?.access_token
        ? { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` }
        : { 'Content-Type': 'application/json' };
      const res = await fetch(`${API_BASE}/api/copilot/chat/stream`, {
        method: 'POST',
        headers: authHeaders,
        credentials: 'include',
        body: JSON.stringify({ message: msg, session_id: sessionId.current, model, confirm, mode }),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) throw new Error(`Request failed (${res.status})`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      const handle = (event) => {
        if (event.type === 'thinking') {
          patchLastAssistant((m) => ({ ...m, activity: [...m.activity, { kind: 'thinking', message: event.message }] }));
        } else if (event.type === 'tool_call') {
          patchLastAssistant((m) => ({
            ...m,
            activity: [...m.activity, { kind: 'tool', name: event.name, label: event.label, status: null, startedAt: Date.now() }],
          }));
        } else if (event.type === 'tool_result') {
          patchLastAssistant((m) => {
            const act = [...m.activity];
            for (let i = act.length - 1; i >= 0; i--) {
              if (act[i].kind === 'tool' && act[i].name === event.name && act[i].status == null) {
                const elapsed = act[i].startedAt ? Math.max(1, Math.round((Date.now() - act[i].startedAt) / 1000)) : null;
                act[i] = { ...act[i], status: 'done', ok: event.ok, summary: event.summary, elapsed };
                break;
              }
            }
            return { ...m, activity: act };
          });
        } else if (event.type === 'trade') {
          patchLastAssistant((m) => ({ ...m, activity: [...m.activity, { kind: 'trade', ...event }] }));
          refreshDesk();
        } else if (event.type === 'compliance') {
          patchLastAssistant((m) => ({ ...m, activity: [...m.activity, { kind: 'compliance', ...event }] }));
        } else if (event.type === 'insight') {
          patchLastAssistant((m) => ({ ...m, activity: [...m.activity, { kind: 'insight', ...event }] }));
        } else if (event.type === 'token') {
          patchLastAssistant((m) => ({ ...m, content: m.content + (event.content || '') }));
        } else if (event.type === 'done') {
          patchLastAssistant((m) => ({ ...m, streaming: false }));
          setMemorySignal((s) => s + 1);
          refreshDesk();
          if (event.error) toast.error('Agent error', { description: event.error });
        }
      };

      for (;;) {
        const { value, done } = await reader.read();
        buffer += value ? decoder.decode(value, { stream: !done }) : '';
        const lines = buffer.split('\n');
        buffer = done ? '' : lines.pop() || '';
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith('data:')) continue;
          const raw = trimmed.slice(5).trim();
          if (!raw) continue;
          try {
            handle(JSON.parse(raw));
          } catch {
            /* ignore malformed chunk */
          }
        }
        if (done) break;
      }
      patchLastAssistant((m) => ({ ...m, streaming: false }));
    } catch (err) {
      if (err.name === 'AbortError') {
        patchLastAssistant((m) => ({ ...m, streaming: false }));
      } else {
        patchLastAssistant((m) => ({
          ...m,
          streaming: false,
          content: m.content || `Error: ${err.message || 'Could not reach the agent.'}`,
        }));
      }
    } finally {
      setLoading(false);
      abortRef.current = null;
    }
  }, [input, loading, session, model, confirm, mode, patchLastAssistant, refreshDesk]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  const equity = Number(account?.equity || 0);
  const cash = Number(account?.cash || 0);
  const buyingPower = Number(account?.buying_power || 0);
  const dayPl = account ? equity - Number(account?.last_equity || equity) : 0;
  const activeRoutines = useMemo(() => routines.filter((r) => r.status === 'active').length, [routines]);

  const renderComposer = (autoFocus = false) => (
    <div className="rounded-xl border border-border bg-card focus-within:border-ring/60 transition-colors">
      <textarea
        autoFocus={autoFocus}
        value={input}
        onChange={(e) => setInput(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            send();
          }
        }}
        rows={messages.length === 0 ? 3 : 2}
        placeholder={mode === 'research' ? 'Ask about a ticker, sector, or risk profile…' : 'Ask to analyze or stage a paper trade…'}
        className="w-full resize-none bg-transparent px-4 pt-3.5 pb-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
      />
      <div className="flex items-center justify-between px-3 pb-2.5">
        <span className="font-mono text-[11px] text-muted-foreground">
          {mode === 'trade'
            ? confirm ? 'Manual confirm required' : 'Auto-execute paper orders'
            : 'Read-only research mode'}
        </span>
        {loading ? (
          <button
            type="button"
            onClick={stop}
            className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-border bg-muted text-foreground hover:bg-muted/80"
            aria-label="Stop"
          >
            <Square className="h-3 w-3 fill-current" />
          </button>
        ) : (
          <button
            type="button"
            onClick={() => send()}
            disabled={!input.trim()}
            className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-primary text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-30"
            aria-label="Send"
          >
            <ArrowUp className="h-4 w-4" />
          </button>
        )}
      </div>
    </div>
  );

  return (
    <div className="grid h-full min-h-0 grid-cols-1 lg:grid-cols-[260px_minmax(0,1fr)] xl:grid-cols-[260px_minmax(0,1fr)_300px] overflow-hidden">
      {/* LEFT RAIL — Live account context & routines (Liquid Co-Invest style) */}
      <aside className="hidden lg:flex flex-col border-r border-border bg-background min-h-0 overflow-y-auto">
        <div className="p-4 border-b border-border space-y-3">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted-foreground">Paper account</span>
            <button
              type="button"
              onClick={refreshDesk}
              className="text-muted-foreground hover:text-foreground transition-colors"
              aria-label="Refresh account"
            >
              <RefreshCw className={`h-3 w-3 ${railLoading ? 'animate-spin' : ''}`} />
            </button>
          </div>
          <div>
            <div className="font-mono text-2xl font-semibold tracking-tight text-foreground tabular-nums">
              {account ? fmtUsd(equity) : '—'}
            </div>
            {account && (
              <div className={`mt-0.5 font-mono text-xs tabular-nums ${dayPl >= 0 ? 'text-[#1ED49F]' : 'text-[#EF5350]'}`}>
                {fmtSignedUsd(dayPl)} today
              </div>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2 pt-1 font-mono text-[11px] tabular-nums">
            <div>
              <div className="text-[10px] uppercase text-muted-foreground">Cash</div>
              <div className="text-foreground">{account ? fmtUsd(cash) : '—'}</div>
            </div>
            <div>
              <div className="text-[10px] uppercase text-muted-foreground">Buying pwr</div>
              <div className="text-foreground">{account ? fmtUsd(buyingPower) : '—'}</div>
            </div>
          </div>
        </div>

        {/* Open positions */}
        <div className="p-4 border-b border-border flex-1 min-h-0 overflow-y-auto">
          <div className="flex items-center justify-between mb-2.5">
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted-foreground">
              Positions ({positions.length})
            </span>
            <Link to="/portfolio" className="text-[11px] text-muted-foreground hover:text-foreground">
              Risk →
            </Link>
          </div>
          {positions.length === 0 ? (
            <p className="text-xs text-muted-foreground">No open positions.</p>
          ) : (
            <div className="space-y-1.5">
              {positions.map((p) => {
                const pl = Number(p.unrealized_pl || 0);
                const plPct = p.unrealized_plpc != null ? Number(p.unrealized_plpc) * 100 : null;
                return (
                  <button
                    key={p.symbol}
                    type="button"
                    onClick={() => send(`Analyze my ${p.symbol} position: current thesis, risk, and whether to hold, trim, or add.`)}
                    className="w-full rounded-lg border border-transparent hover:border-border hover:bg-card px-2.5 py-2 text-left transition-colors"
                  >
                    <div className="flex items-center justify-between font-mono text-xs tabular-nums">
                      <span className="font-semibold text-foreground">{p.symbol}</span>
                      <span className={pl >= 0 ? 'text-[#1ED49F]' : 'text-[#EF5350]'}>
                        {pl >= 0 ? '+' : ''}{plPct != null ? `${plPct.toFixed(1)}%` : fmtSignedUsd(pl)}
                      </span>
                    </div>
                    <div className="mt-0.5 flex items-center justify-between font-mono text-[10px] text-muted-foreground tabular-nums">
                      <span>{p.qty} sh</span>
                      <span>{fmtUsd(p.market_value)}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Routines link */}
        <div className="p-3">
          <button
            type="button"
            onClick={onOpenRoutines}
            className="w-full flex items-center justify-between rounded-lg border border-border bg-card px-3 py-2 text-xs text-foreground hover:bg-muted transition-colors"
          >
            <span className="inline-flex items-center gap-2">
              <Clock className="h-3.5 w-3.5 text-muted-foreground" />
              Routines
            </span>
            <span className="font-mono text-[11px] text-muted-foreground">
              {activeRoutines > 0 ? `${activeRoutines} active` : 'Manage'}
            </span>
          </button>
        </div>
      </aside>

      {/* CENTER — Clean Research / Trade Agent workspace */}
      <section className="relative flex flex-col min-h-0 min-w-0 bg-background">
        {/* Top control strip */}
        <div className="flex items-center justify-between gap-2 border-b border-border px-4 h-12 flex-shrink-0">
          <div className="flex items-center gap-2">
            {/* Public-style Research / Trade mode switcher */}
            <div className="inline-flex rounded-lg border border-border bg-muted/50 p-0.5">
              <button
                type="button"
                onClick={() => setModePersisted('research')}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  mode === 'research' ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                Research
              </button>
              <button
                type="button"
                onClick={() => setModePersisted('trade')}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  mode === 'trade' ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                Trade
              </button>
            </div>

            {mode === 'trade' && (
              <button
                type="button"
                onClick={toggleConfirm}
                className={`hidden sm:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  confirm
                    ? 'border-[#1ED49F]/30 bg-[#1ED49F]/10 text-[#1ED49F]'
                    : 'border-border bg-muted text-foreground'
                }`}
              >
                <ShieldCheck className="h-3 w-3" />
                {confirm ? 'Confirm on' : 'Auto execute'}
              </button>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            {messages.length > 0 && (
              <button
                type="button"
                onClick={newChat}
                className="inline-flex h-7 items-center gap-1 rounded-md border border-border px-2.5 text-xs text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
              >
                <Plus className="h-3.5 w-3.5" /> New
              </button>
            )}
            <button
              type="button"
              onClick={() => setShowMemory((v) => !v)}
              className={`inline-flex h-7 items-center gap-1 rounded-md border px-2.5 text-xs transition-colors ${
                showMemory ? 'border-ring bg-muted text-foreground' : 'border-border text-muted-foreground hover:text-foreground'
              }`}
            >
              Memory
            </button>
            <button
              type="button"
              onClick={() => setShowSettings((v) => !v)}
              className={`inline-flex h-7 w-7 items-center justify-center rounded-md border transition-colors ${
                showSettings ? 'border-ring bg-muted text-foreground' : 'border-border text-muted-foreground hover:text-foreground'
              }`}
              aria-label="Model settings"
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {/* Optional compact model popover row */}
        {showSettings && (
          <div className="flex items-center justify-between gap-3 border-b border-border bg-card/60 px-4 py-2 text-xs">
            <span className="text-muted-foreground">Model</span>
            <select
              value={model}
              onChange={(e) => onModelChange(e.target.value)}
              className="rounded-md border border-border bg-background px-2.5 py-1 font-mono text-xs text-foreground focus:outline-none focus:border-ring"
            >
              {(models.length ? models : [{ key: 'gpt-4o-mini', label: 'GPT-4o mini' }]).map((m) => (
                <option key={m.key} value={m.key}>{m.label}</option>
              ))}
            </select>
          </div>
        )}

        {/* Memory drawer */}
        {showMemory && (
          <div className="border-b border-border bg-card/50 px-4 py-3">
            <CopilotMemory refreshSignal={memorySignal} onClose={() => setShowMemory(false)} />
          </div>
        )}

        {/* Messages or calm empty landing state */}
        {messages.length === 0 ? (
          <div
            className="flex-1 flex flex-col items-center justify-center px-5 py-8 overflow-y-auto"
            style={{
              backgroundImage: 'radial-gradient(ellipse 65% 45% at 50% 0%, rgba(100,116,139,0.12), transparent 70%)',
            }}
          >
            <div className="w-full max-w-2xl space-y-6">
              <div>
                <h1 className="text-2xl sm:text-3xl font-semibold tracking-tight leading-tight text-foreground">
                  Ask the market.{' '}
                  <span className="text-muted-foreground">Act with approval.</span>
                </h1>
                <p className="mt-2 text-sm text-muted-foreground">
                  Pull live prices, quant signals, filings, and portfolio risk — every paper order waits for your confirm.
                </p>
              </div>

              {renderComposer(true)}

              <div className="divide-y divide-border rounded-xl border border-border bg-card/50">
                {STARTERS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    onClick={() => send(s)}
                    className="w-full flex items-center justify-between gap-3 px-4 py-3 text-left text-sm text-foreground/90 hover:bg-muted/50 transition-colors"
                  >
                    <span className="truncate">{s}</span>
                    <ArrowUpRight className="h-3.5 w-3.5 text-muted-foreground flex-shrink-0" />
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-6 md:px-6">
              <div className="mx-auto max-w-2xl space-y-6">
                {messages.map((m) => (
                  <div key={m.id}>
                    {m.role === 'user' ? (
                      <div className="flex justify-end">
                        <div className="max-w-[85%] rounded-2xl rounded-tr-sm bg-muted px-4 py-2.5 text-sm text-foreground">
                          {m.content}
                        </div>
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        <ToolTrace items={m.activity || []} streaming={m.streaming} />

                        {/* Structured inline cards */}
                        {(m.activity || []).filter((a) => a.kind === 'insight').map((it, idx) => (
                          <InsightCard key={`ins-${idx}`} item={it} />
                        ))}
                        {(m.activity || []).filter((a) => a.kind === 'compliance').map((it, idx) => (
                          <ComplianceCard key={`cmp-${idx}`} item={it} />
                        ))}
                        {(m.activity || []).filter((a) => a.kind === 'trade').map((t, idx) => (
                          <ConfirmationCard key={`tr-${idx}`} trade={t} onAction={handleTradeAction} />
                        ))}

                        {m.content && (
                          <div className="markdown-content text-sm leading-relaxed text-foreground/95">
                            <RichMarkdown>{m.content}</RichMarkdown>
                          </div>
                        )}

                        {m.streaming && !m.content && (
                          <div className="h-4 w-24 rounded skeleton-shimmer" />
                        )}

                        {!m.streaming && m.content && (
                          <LogThesisButton message={m} />
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            <div className="border-t border-border bg-background px-4 py-3 md:px-6 flex-shrink-0">
              <div className="mx-auto max-w-2xl">
                {renderComposer(false)}
              </div>
            </div>
          </>
        )}
      </section>

      {/* RIGHT RAIL — Pending confirmations & recent fills */}
      <aside className="hidden xl:flex flex-col border-l border-border bg-background min-h-0 overflow-y-auto">
        <div className="p-4 border-b border-border space-y-3">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted-foreground">
              Pending approval
            </span>
            <span className="font-mono text-[10px] text-muted-foreground">{pendingTrades.length}</span>
          </div>
          {pendingTrades.length === 0 ? (
            <p className="text-xs text-muted-foreground">No orders waiting on review.</p>
          ) : (
            <div className="space-y-2.5">
              {pendingTrades.map((t) => (
                <ConfirmationCard
                  key={t.id}
                  compact
                  trade={{ pending: true, proposal_id: t.id, ...(t.preview || {}) }}
                  onAction={handleTradeAction}
                />
              ))}
            </div>
          )}
        </div>

        <div className="p-4 flex-1 min-h-0 overflow-y-auto">
          <div className="flex items-center justify-between mb-2.5">
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted-foreground">
              Recent activity
            </span>
            <Link to="/ledger" className="text-[11px] text-muted-foreground hover:text-foreground">
              Ledger →
            </Link>
          </div>
          {recentTrades.length === 0 ? (
            <p className="text-xs text-muted-foreground">Executed paper trades appear here.</p>
          ) : (
            <div className="space-y-2">
              {recentTrades.map((t, idx) => {
                const isBuy = (t.side || '').toLowerCase() === 'buy';
                return (
                  <div key={t.id || idx} className="flex items-center justify-between rounded-lg border border-border/70 bg-card/50 px-2.5 py-2 text-xs font-mono">
                    <div className="flex items-center gap-1.5 min-w-0">
                      {isBuy ? (
                        <ArrowUpRight className="h-3.5 w-3.5 text-[#1ED49F] flex-shrink-0" />
                      ) : (
                        <ArrowDownRight className="h-3.5 w-3.5 text-[#EF5350] flex-shrink-0" />
                      )}
                      <span className="text-foreground font-medium truncate">
                        {t.qty} {t.symbol}
                      </span>
                    </div>
                    <span className="text-[10px] uppercase text-muted-foreground">
                      {t.status || 'done'}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
