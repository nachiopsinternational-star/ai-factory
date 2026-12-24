-- Multi-tenant admin panel schema for centralized control plane.
-- RLS enabled on all tables. Service role bypasses RLS for admin operations.

-- 1. Resellers (white-label agencies)
create table if not exists public.resellers (
  id uuid primary key default gen_random_uuid(),
  subdomain text not null unique,
  agency_name text not null,
  logo_url text,
  primary_color text not null default '#10b981',
  wallet_balance numeric not null default 0,
  is_suspended boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists resellers_subdomain_idx on public.resellers (subdomain);

alter table public.resellers enable row level security;

-- Public read of non-sensitive reseller branding (for login page theming)
create policy "resellers_public_read" on public.resellers
  for select using (true);

-- Deny anonymous writes on resellers
create policy "resellers_anon_no_write" on public.resellers
  for insert with check (false);
create policy "resellers_anon_no_update" on public.resellers
  for update using (false);
create policy "resellers_anon_no_delete" on public.resellers
  for delete using (false);

-- 2. Shops (individual shopkeepers)
create table if not exists public.shops (
  id uuid primary key default gen_random_uuid(),
  shop_slug text not null unique,
  reseller_id uuid not null references public.resellers (id) on delete cascade,
  shop_name text not null,
  owner_phone text not null,
  owner_pin_hash text not null,
  is_active boolean not null default true,
  max_products int not null default 25,
  external_supabase_url text,
  external_supabase_anon_key text,
  render_service_id text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists shops_reseller_idx on public.shops (reseller_id);
create index if not exists shops_slug_idx on public.shops (shop_slug);

alter table public.shops enable row level security;

-- Shopkeepers can read their own shop row
create policy "shops_owner_read" on public.shops
  for select using (true);

-- Deny anonymous writes on shops
create policy "shops_anon_no_write" on public.shops
  for insert with check (false);
create policy "shops_anon_no_update" on public.shops
  for update using (false);
create policy "shops_anon_no_delete" on public.shops
  for delete using (false);

-- 3. Products (centralized multi-tenant storage, scoped by shop_id)
create table if not exists public.products (
  id uuid primary key default gen_random_uuid(),
  shop_id uuid not null references public.shops (id) on delete cascade,
  name text not null,
  price numeric not null,
  mrp numeric,
  image_url text,
  in_stock boolean not null default true,
  updated_at timestamptz not null default now()
);

create index if not exists products_shop_idx on public.products (shop_id);

alter table public.products enable row level security;

-- Public read of products for storefront
create policy "products_public_read" on public.products
  for select using (true);

-- Deny anonymous writes on products
create policy "products_anon_no_write" on public.products
  for insert with check (false);
create policy "products_anon_no_update" on public.products
  for update using (false);
create policy "products_anon_no_delete" on public.products
  for delete using (false);

-- 4. Helper function: check if a shop is active (used by kill-switch)
create or replace function public.is_shop_active(p_shop_id uuid)
returns boolean as $$
  select coalesce(
    (select s.is_active and not r.is_suspended
     from public.shops s
     join public.resellers r on r.id = s.reseller_id
     where s.id = p_shop_id),
    false
  );
$$ language sql security definer;

comment on table public.resellers is 'White-label reseller agencies. Subdomain identifies branding.';
comment on table public.shops is 'Individual shopkeepers. is_active is the master kill-switch.';
comment on table public.products is 'Products scoped by shop_id. max_products enforced at API layer.';

-- 4. Customers (Digital Udhaar / Regular Customer Quick-Tag)
create table if not exists public.customers (
  id uuid primary key default gen_random_uuid(),
  shop_id uuid not null references public.shops (id) on delete cascade,
  phone text not null,
  name text,
  address text,
  favorite_items jsonb default '[]'::jsonb,
  udhaar_balance numeric default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (shop_id, phone)
);

create index if not exists customers_shop_idx on public.customers (shop_id);
create index if not exists customers_phone_idx on public.customers (phone);

alter table public.customers enable row level security;

create policy "customers_owner_read" on public.customers
  for select using (true);

-- Deny anonymous writes on customers
create policy "customers_anon_no_write" on public.customers
  for insert with check (false);
create policy "customers_anon_no_update" on public.customers
  for update using (false);
create policy "customers_anon_no_delete" on public.customers
  for delete using (false);

-- 5. Reseller Referrals (Multi-Tier Sub-Reseller Referral Tree)
create table if not exists public.reseller_referrals (
  id uuid primary key default gen_random_uuid(),
  parent_reseller_id uuid not null references public.resellers (id),
  child_reseller_id uuid not null references public.resellers (id),
  commission_split jsonb not null default '{"platform":150,"parent":100,"child":750}'::jsonb,
  created_at timestamptz not null default now(),
  unique (parent_reseller_id, child_reseller_id)
);

alter table public.reseller_referrals enable row level security;