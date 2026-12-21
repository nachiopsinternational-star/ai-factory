-- Initial ai-factory schema: task-level audit log for autonomous pipeline runs.
-- Service-role only: RLS is on and no public policies are added.
create table if not exists public.factory_jobs (
  id bigint generated always as identity primary key,
  task_id text not null,
  stage text not null default 'pipeline',
  status text not null default 'recorded',
  detail jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists factory_jobs_task_id_idx on public.factory_jobs (task_id);
create index if not exists factory_jobs_created_at_idx on public.factory_jobs (created_at desc);

alter table public.factory_jobs enable row level security;

comment on table public.factory_jobs is
  'Audit records for ai-factory tasks; service role only (RLS on, no public policies).';
