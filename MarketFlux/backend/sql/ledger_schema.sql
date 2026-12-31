-- Conviction Ledger — Supabase Postgres schema (idempotent).
-- Replaces legacy MongoDB collections: ledger_theses, ledger_audit, ledger_daily_closes.
-- Applied automatically once per process when SUPABASE_DB_URL / FUNDOS_DATABASE_URL is set.

create table if not exists ledger_theses (
  id uuid primary key default gen_random_uuid(),
  user_id text not null,
  agent_id text not null default 'human',
  ticker text not null,
  direction text not null check (direction in ('long', 'short')),
  source text not null default 'manual',
  status text not null default 'open' check (status in ('open', 'closed', 'invalidated')),
  entry_date date not null,
  entry_price numeric(14,4) not null,
  composite_score numeric(6,2),
  signal_label text,
  rationale text not null,
  price_target numeric(14,4),
  invalidation_price numeric(14,4),
  invalidation_date date,
  invalidation_score_floor numeric(6,2),
  invalidation_notes text default '',
  current_price numeric(14,4),
  unrealized_return_pct numeric(8,2),
  close_date date,
  close_price numeric(14,4),
  close_reason text,
  return_pct numeric(8,2),
  benchmark_return_pct numeric(8,2),
  alpha_pp numeric(8,2),
  grade text check (grade in ('A','B','C','D','F')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists ledger_theses_user_status on ledger_theses (user_id, status, created_at desc);
create index if not exists ledger_theses_open_lookup on ledger_theses (user_id, agent_id, ticker, status);
create index if not exists ledger_theses_status_open on ledger_theses (status) where status = 'open';

create table if not exists ledger_audit (
  id bigint generated always as identity primary key,
  thesis_id uuid not null references ledger_theses (id) on delete cascade,
  event text not null,
  detail jsonb not null default '{}',
  at timestamptz not null default now()
);

create index if not exists ledger_audit_thesis on ledger_audit (thesis_id, at);

create table if not exists ledger_daily_closes (
  symbol text not null,
  date date not null,
  close numeric(14,4) not null,
  primary key (symbol, date)
);

-- RLS: users see only their own theses; service role bypasses for nightly grading.
alter table ledger_theses enable row level security;
alter table ledger_audit enable row level security;

do $$
begin
  create policy ledger_theses_own on ledger_theses
    for all using (auth.uid()::text = user_id);
exception when duplicate_object then
  null;
end $$;

do $$
begin
  create policy ledger_audit_own on ledger_audit
    for select using (
      exists (select 1 from ledger_theses t
              where t.id = ledger_audit.thesis_id
                and t.user_id = auth.uid()::text)
    );
exception when duplicate_object then
  null;
end $$;
