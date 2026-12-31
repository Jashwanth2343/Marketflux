import { useEffect, useState, useCallback } from 'react';
import {
  Plus, Play, Pause, Trash2, Loader2, Clock, ShieldCheck, X,
  ArrowUpRight, ArrowDownRight,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { toast } from 'sonner';
import api from '@/lib/api';

const INTERVALS = [
  { label: 'Every 15 min', value: 15 },
  { label: 'Every 30 min', value: 30 },
  { label: 'Hourly', value: 60 },
  { label: 'Every 4 hours', value: 240 },
  { label: 'Daily', value: 1440 },
];

const EXAMPLES = [
  'Trim any position up more than 12% by selling a third of it.',
  'If any watchlist name has RSI under 30, stage a $2,000 buy on the strongest setup.',
  'If tech exposure exceeds 40% of equity, flag the weakest position to trim.',
];

function fmtTime(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

function intervalLabel(min) {
  const f = INTERVALS.find((i) => i.value === min);
  return f ? f.label : `Every ${min} min`;
}

function TradeChip({ t }) {
  const buy = t.side === 'buy';
  const Icon = t.action === 'order' ? (buy ? ArrowUpRight : ArrowDownRight) : null;
  const label = t.action === 'cancel_all' ? 'cancelled orders'
    : t.action === 'close' ? `closed ${t.symbol}`
      : `${buy ? 'buy' : 'sell'} ${t.qty} ${t.symbol}`;
  return (
    <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[10px] ${
      buy
        ? 'border-[#1ED49F]/30 bg-[#1ED49F]/10 text-[#1ED49F]'
        : 'border-[#EF5350]/30 bg-[#EF5350]/10 text-[#EF5350]'
    }`}>
      {Icon && <Icon className="w-3 h-3" />}
      {label}{t.pending ? ' · pending' : ''}
    </span>
  );
}

export default function StandingAgents() {
  const [agents, setAgents] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(null);
  const [form, setForm] = useState({ name: '', instruction: '', interval_minutes: 60 });

  const load = useCallback(async () => {
    try {
      const { data } = await api.get('/copilot/agents');
      setAgents(data?.items || []);
    } catch {
      setAgents([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const create = async () => {
    if (!form.name.trim() || form.instruction.trim().length < 5) {
      toast.error('Add a name and an instruction');
      return;
    }
    setCreating(true);
    try {
      await api.post('/copilot/agents', form);
      toast.success('Routine created');
      setForm({ name: '', instruction: '', interval_minutes: 60 });
      setShowForm(false);
      load();
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not create routine');
    } finally {
      setCreating(false);
    }
  };

  const runNow = async (id) => {
    setBusy(id);
    try {
      const { data } = await api.post(`/copilot/agents/${id}/run`);
      toast.success('Routine ran', { description: (data?.run?.summary || '').slice(0, 90) });
      load();
    } catch {
      toast.error('Run failed');
    } finally {
      setBusy(null);
    }
  };

  const toggle = async (a) => {
    try {
      await api.put(`/copilot/agents/${a.id}`, { status: a.status === 'active' ? 'paused' : 'active' });
      load();
    } catch {
      toast.error('Could not update routine');
    }
  };

  const remove = async (id) => {
    setAgents((prev) => prev.filter((a) => a.id !== id));
    try {
      await api.delete(`/copilot/agents/${id}`);
    } catch {
      load();
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex items-center gap-2 rounded-full border border-border bg-card px-3 py-1 text-xs text-muted-foreground">
          <ShieldCheck className="w-3.5 h-3.5 text-[#1ED49F]" />
          Every order staged by a routine waits for your manual confirmation.
        </div>
        <Button size="sm" onClick={() => setShowForm((v) => !v)} className="h-8 rounded-full px-4 text-xs gap-1.5">
          {showForm ? <X className="w-3.5 h-3.5" /> : <Plus className="w-3.5 h-3.5" />}
          {showForm ? 'Close' : 'New routine'}
        </Button>
      </div>

      {showForm && (
        <div className="rounded-xl border border-border bg-card p-5 space-y-4">
          <div className="grid sm:grid-cols-[1fr_180px] gap-3">
            <div>
              <label className="text-[11px] font-mono uppercase tracking-wider text-muted-foreground">Name</label>
              <input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="Morning portfolio review"
                className="mt-1.5 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-ring"
              />
            </div>
            <div>
              <label className="text-[11px] font-mono uppercase tracking-wider text-muted-foreground">Schedule</label>
              <select
                value={form.interval_minutes}
                onChange={(e) => setForm({ ...form, interval_minutes: Number(e.target.value) })}
                className="mt-1.5 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-ring"
              >
                {INTERVALS.map((i) => <option key={i.value} value={i.value}>{i.label}</option>)}
              </select>
            </div>
          </div>

          <div>
            <label className="text-[11px] font-mono uppercase tracking-wider text-muted-foreground">Instruction</label>
            <textarea
              value={form.instruction}
              onChange={(e) => setForm({ ...form, instruction: e.target.value })}
              rows={3}
              placeholder="Check my positions, flag concentration over 35%, and propose a trim if needed."
              className="mt-1.5 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-ring resize-none"
            />
            <div className="mt-2 flex flex-wrap gap-1.5">
              {EXAMPLES.map((ex, i) => (
                <button
                  key={i}
                  type="button"
                  onClick={() => setForm({ ...form, instruction: ex })}
                  className="rounded-md border border-border bg-background px-2.5 py-1 text-left text-[11px] text-muted-foreground hover:text-foreground hover:border-ring transition-colors"
                >
                  {ex.slice(0, 48)}…
                </button>
              ))}
            </div>
          </div>

          <div className="flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => setShowForm(false)}>Cancel</Button>
            <Button size="sm" onClick={create} disabled={creating} className="rounded-full px-5 gap-1.5">
              {creating && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              Create routine
            </Button>
          </div>
        </div>
      )}

      {loading ? (
        <div className="flex justify-center py-12">
          <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />
        </div>
      ) : agents.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border bg-card/50 p-10 text-center">
          <p className="text-sm font-medium text-foreground">No scheduled routines yet</p>
          <p className="mt-1 text-xs text-muted-foreground">
            Create a plain-English check to run periodically on your paper portfolio.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {agents.map((a) => (
            <div key={a.id} className="rounded-xl border border-border bg-card p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className={`h-2 w-2 rounded-full ${a.status === 'active' ? 'bg-[#1ED49F]' : 'bg-muted-foreground/40'}`} />
                    <span className="text-sm font-semibold text-foreground">{a.name}</span>
                    <span className={`text-[11px] font-mono ${a.status === 'active' ? 'text-[#1ED49F]' : 'text-muted-foreground'}`}>
                      {a.status}
                    </span>
                    <span className="inline-flex items-center gap-1 text-[11px] font-mono text-muted-foreground">
                      <Clock className="w-3 h-3" /> {intervalLabel(a.interval_minutes)}
                    </span>
                  </div>
                  <p className="mt-1.5 text-sm text-muted-foreground leading-relaxed">{a.instruction}</p>
                  <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] font-mono text-muted-foreground/80">
                    <span>Runs: {a.run_count || 0}</span>
                    <span>Next: {a.status === 'active' ? fmtTime(a.next_run_at) : 'paused'}</span>
                  </div>
                </div>
                <div className="flex items-center gap-1 flex-shrink-0">
                  <Button size="sm" variant="outline" onClick={() => runNow(a.id)} disabled={busy === a.id} className="h-8 gap-1 text-xs rounded-full px-3">
                    {busy === a.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Play className="w-3 h-3" />} Run
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => toggle(a)} className="h-8 w-8 p-0" title={a.status === 'active' ? 'Pause' : 'Resume'}>
                    {a.status === 'active' ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => remove(a.id)} className="h-8 w-8 p-0 text-muted-foreground hover:text-[#EF5350]" title="Delete">
                    <Trash2 className="w-3.5 h-3.5" />
                  </Button>
                </div>
              </div>

              {a.last_run && (
                <div className="mt-3 pt-3 border-t border-border">
                  <div className="text-[11px] font-mono text-muted-foreground mb-1">
                    Last run · {fmtTime(a.last_run.at)}
                  </div>
                  <p className="text-xs text-foreground/85 leading-relaxed">{a.last_run.summary}</p>
                  {a.last_run.trades?.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {a.last_run.trades.map((t, i) => <TradeChip key={i} t={t} />)}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
