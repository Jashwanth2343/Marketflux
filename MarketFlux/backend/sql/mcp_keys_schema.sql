-- MarketFlux MCP scoped API keys & audit log (Supabase Postgres, idempotent).
-- Plaintext keys are never stored — only SHA-256 hashes + short display prefixes.

create table if not exists mcp_api_keys (
  id uuid primary key default gen_random_uuid(),
  user_id text not null,
  name text not null,
  key_prefix text not null,
  key_hash text not null unique,
  scopes text[] not null default array['read']::text[],
  max_order_notional numeric(14,2) not null default 5000.00,
  max_total_notional numeric(14,2) not null default 25000.00,
  spent_notional numeric(14,2) not null default 0.00,
  allowed_symbols text[] not null default array[]::text[],
  expires_at timestamptz not null,
  revoked boolean not null default false,
  last_used_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists mcp_api_keys_user on mcp_api_keys (user_id, created_at desc);

create table if not exists mcp_audit_log (
  id bigint generated always as identity primary key,
  key_id uuid references mcp_api_keys (id) on delete set null,
  user_id text not null,
  tool text not null,
  ok boolean not null,
  notional numeric(14,2) not null default 0.00,
  detail jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists mcp_audit_user_ts on mcp_audit_log (user_id, created_at desc);

alter table mcp_api_keys enable row level security;
alter table mcp_audit_log enable row level security;

do $$
begin
  create policy mcp_api_keys_own on mcp_api_keys
    for all using (auth.uid()::text = user_id);
exception when duplicate_object then
  null;
end $$;

do $$
begin
  create policy mcp_audit_log_own on mcp_audit_log
    for select using (auth.uid()::text = user_id);
exception when duplicate_object then
  null;
end $$;
