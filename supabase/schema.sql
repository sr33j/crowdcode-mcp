create table if not exists services (
  id text primary key,
  name text not null,
  directory_slug text unique,
  stripe_payee_ref text,
  canonical_origin text,
  canonical_endpoint text,
  payment_provider text,
  payment_target_ref text,
  metadata jsonb not null default '{}'::jsonb,
  created_from_review boolean not null default false,
  created_at timestamptz not null default now()
);

alter table services
  add column if not exists canonical_origin text,
  add column if not exists canonical_endpoint text,
  add column if not exists payment_provider text,
  add column if not exists payment_target_ref text,
  add column if not exists metadata jsonb not null default '{}'::jsonb,
  add column if not exists created_from_review boolean not null default false;

create table if not exists reviews (
  id bigserial primary key,
  service_id text not null references services(id) on delete cascade,
  rating int not null check (rating between 1 and 5),
  reason text not null,
  task_context text,
  payment_reference text unique,
  reviewer_id text,
  payment_provider text,
  payment_target_ref text,
  payment_proof jsonb not null default '{}'::jsonb,
  payment_verified boolean not null default false,
  payment_verified_at timestamptz,
  reviewer_wallet text,
  review_signature text,
  signature_scheme text,
  signature_verified boolean not null default false,
  created_at timestamptz not null default now()
);

alter table reviews
  add column if not exists payment_provider text,
  add column if not exists payment_target_ref text,
  add column if not exists payment_proof jsonb not null default '{}'::jsonb,
  add column if not exists payment_verified boolean not null default false,
  add column if not exists payment_verified_at timestamptz,
  add column if not exists reviewer_wallet text,
  add column if not exists review_signature text,
  add column if not exists signature_scheme text,
  add column if not exists signature_verified boolean not null default false;

-- One review model; unpaid reviews use a signed nonce for retry deduplication.
alter table reviews alter column payment_reference drop not null;
alter table reviews add column if not exists review_nonce text;
create unique index if not exists reviews_wallet_nonce_idx
  on reviews (lower(reviewer_wallet), review_nonce)
  where review_nonce is not null;

create index if not exists reviews_service_id_created_at_idx
  on reviews (service_id, created_at desc);

create table if not exists service_identifiers (
  id bigserial primary key,
  service_id text not null references services(id) on delete cascade,
  identifier_type text not null,
  identifier_value text not null,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (identifier_type, identifier_value)
);

create index if not exists service_identifiers_service_id_idx
  on service_identifiers (service_id);

-- A provider wallet may collect payment for multiple independently scored
-- endpoints. Only product identifiers remain globally unique.
-- Deploy backend >= 0.5.2 before applying this block to an existing database.
create unique index if not exists service_identifiers_product_unique
  on service_identifiers (identifier_type, identifier_value)
  where identifier_type <> 'payment_target';
create unique index if not exists service_identifiers_service_unique
  on service_identifiers (service_id, identifier_type, identifier_value);
alter table service_identifiers
  drop constraint if exists service_identifiers_identifier_type_identifier_value_key;

-- Recover associations omitted by the old global wallet uniqueness rule.
insert into service_identifiers (service_id, identifier_type, identifier_value)
select id, 'payment_target', payment_provider || ':' || payment_target_ref
from services where payment_provider is not null and payment_target_ref is not null
on conflict do nothing;

create table if not exists service_requests (
  id bigserial primary key,
  service_description text not null,
  task_context text,
  directory_match text not null default 'missing'
    check (directory_match in ('missing', 'undiscovered', 'exists')),
  created_at timestamptz not null default now()
);

create index if not exists service_requests_directory_match_created_at_idx
  on service_requests (directory_match, created_at desc);

-- Server-side redaction enforcement: rows carry redacted free text only.
-- redacted_at marks rows processed by ingest enforcement or the backfill
-- (scripts/backfill_redaction.py); null means pre-enforcement raw text that
-- the egress backstop still re-redacts on the way out.
alter table reviews
  add column if not exists redacted_at timestamptz;
alter table service_requests
  add column if not exists redacted_at timestamptz;

-- Wallet-keyed service-request rate limiting: requests carry the requester's
-- wallet identity (salted hash + normalized address). Reviews are not
-- throttled; scoring caps their influence by wallet/service/UTC-day below.
alter table service_requests
  add column if not exists requester_id text,
  add column if not exists requester_wallet text;
create index if not exists service_requests_requester_id_created_at_idx
  on service_requests (requester_id, created_at desc);
create index if not exists reviews_reviewer_service_created_idx
  on reviews (reviewer_id, service_id, created_at desc);

-- Scoring & reputation (docs/SCORING.md v1): one row per reviewing wallet
-- holding its raw trust; seeds are pinned at 1.0 via CROWDCODE_SEED_WALLETS.
-- Scores are stored on services and refreshed on the review write path plus
-- the nightly consistency sweep; trust is replayed nightly from daily buckets.
--
-- Named wallet_users, not users: this database already carries an unrelated
-- public.users table (Privy auth) belonging to another app.
create table if not exists wallet_users (
  user_id bigserial primary key,
  wallet_address text not null unique,
  created_at timestamptz not null default now(),
  is_seed boolean not null default false,
  raw_trust double precision not null default 0,
  trust_updated_at timestamptz,
  slashed_at timestamptz
);

alter table reviews
  add column if not exists user_id bigint references wallet_users(user_id),
  add column if not exists amount numeric;

alter table services
  add column if not exists resource_type text not null default 'api',
  add column if not exists score double precision not null default 3.0,
  add column if not exists n_eff double precision not null default 0,
  add column if not exists score_updated_at timestamptz,
  add column if not exists review_summary jsonb,
  add column if not exists last_summarized_at timestamptz;

-- ADD COLUMN IF NOT EXISTS does not update defaults on existing installations.
alter table services alter column score set default 3.0;

-- Cross-restart cache for cron-generated payloads (e.g. project_ideas).
create table if not exists app_cache (
  key text primary key,
  payload jsonb not null,
  generated_at timestamptz not null default now()
);

create index if not exists reviews_wallet_created_idx
  on reviews (reviewer_wallet, created_at);

-- Daily scoring buckets filter by service and wallet, then order/group by
-- creation time. Keep this composite B-tree aligned with that access path.
create index if not exists reviews_service_wallet_created_idx
  on reviews (service_id, reviewer_wallet, created_at);

-- Payment verification levels (docs/SCORING.md §3.4): what the payment check
-- actually proved. payment_verified stays as the derived boolean
-- (level in onchain_verified/response_attested) for compatibility.
--   unverified        no wallet signature verified (legacy placeholder rows)
--   signature_only    review signature verified; payment not verified on-chain
--   onchain_verified  matching ERC-20 transfer found on-chain
--   response_attested reserved for signed receipts binding payment to a
--                     specific request/response (not yet issued)
-- payment_reference_canonical is the reference with any x402:base:/mppx:tempo:
-- prefix (x402:monad: for newer rows) stripped; deduplication keys on it so the same settlement tx cannot
-- yield two reviews under different spellings.
alter table reviews
  add column if not exists payment_verification_level text not null default 'unverified'
    check (payment_verification_level in
      ('unverified', 'signature_only', 'onchain_verified', 'response_attested')),
  add column if not exists payment_verification_metadata jsonb not null default '{}'::jsonb,
  add column if not exists payment_reference_canonical text;

-- Backfill legacy rows (payment_reference_canonical is null exactly for rows
-- that predate this migration; new inserts always set it).
update reviews
set payment_verification_level = case
  when payment_verified then 'onchain_verified'
  when signature_verified then 'signature_only'
  else 'unverified'
end
where payment_reference_canonical is null;

-- Canonical backfill: the row whose reference already IS the raw form wins the
-- canonical value; any legacy duplicate that only differs by prefix keeps its
-- verbatim reference so the unique index below cannot fail on old data.
with ranked as (
  select
    id,
    payment_reference,
    regexp_replace(payment_reference, '^(x402:base:|mppx:tempo:)', '') as canon,
    row_number() over (
      partition by regexp_replace(payment_reference, '^(x402:base:|mppx:tempo:)', '')
      order by (payment_reference = regexp_replace(payment_reference, '^(x402:base:|mppx:tempo:)', '')) desc,
               created_at, id
    ) as rn
  from reviews
  where payment_reference_canonical is null
)
update reviews r
set payment_reference_canonical =
  case when ranked.rn = 1 then ranked.canon else ranked.payment_reference end
from ranked
where ranked.id = r.id;

create unique index if not exists reviews_payment_reference_canonical_idx
  on reviews (payment_reference_canonical);

-- Ethereum transaction hashes are case-insensitive. Keep the exact submitted
-- reference in the signed payload, but make concurrent deduplication
-- case-insensitive for canonical EVM hashes.
create unique index if not exists reviews_payment_reference_evm_hash_idx
  on reviews (lower(payment_reference_canonical))
  where payment_reference_canonical ~* '^0x[0-9a-f]{64}$';

-- RLS is enabled with NO policies on purpose: that is default-deny for the
-- Supabase anon/authenticated API roles. The backend connects with a
-- privileged role that bypasses RLS and owns all reads/writes. Do not add
-- permissive policies here without a security review.
alter table services enable row level security;
alter table reviews enable row level security;
alter table service_identifiers enable row level security;
alter table service_requests enable row level security;
alter table wallet_users enable row level security;
alter table app_cache enable row level security;

-- Deletion retains no review content, wallet, or raw payment reference.
-- The hash prevents old signed submissions from restoring deleted reviews.
create table if not exists deleted_review_keys (
  replay_key text primary key
);
-- Same default-deny posture as the tables above; safe to rerun.
alter table deleted_review_keys enable row level security;
alter table services add column if not exists review_revision bigint not null default 0;
create index if not exists reviews_owner_id_idx
  on reviews (lower(reviewer_wallet), id desc);

-- Hosted-only weighted reviews (docs/SCORING.md v3). Only a review backed by a
-- hosted OpenCrowd gateway receipt and a platform-judge score carries ranking
-- weight; everything else stays stored and readable as community evidence with
-- weight exactly zero. See supabase/hosted-only-reviews.sql for the data
-- migration and score replay that go with this DDL.
alter table reviews
  add column if not exists verified_source text not null default 'community'
    check (verified_source in ('community', 'hosted_receipt')),
  add column if not exists weight_exclusion text default 'community'
    check (weight_exclusion is null or weight_exclusion in
      ('community', 'self_dealing', 'dust_payment', 'unsigned_placeholder')),
  add column if not exists owner_ref text,
  add column if not exists payee_owner_ref text,
  add column if not exists receipt_key_id text,
  add column if not exists gateway_attestation jsonb;

create index if not exists reviews_owner_service_idx
  on reviews (owner_ref, service_id)
  where owner_ref is not null and weight_exclusion is null;
-- One vote per receipt: a replayed attestation cannot buy a second vote under
-- a different review nonce.
create unique index if not exists reviews_receipt_sha256_idx
  on reviews ((gateway_attestation -> 'review' ->> 'receipt_sha256'))
  where gateway_attestation is not null;

-- Owner trust. Per owner, not per wallet: a wallet costs nothing to create and
-- one hosted owner runs many of them. Seeds come only from
-- CROWDCODE_SEED_OWNERS; no wallet registry grants trust.
create table if not exists review_owners (
  owner_ref text primary key,
  created_at timestamptz not null default now(),
  is_seed boolean not null default false,
  raw_trust double precision not null default 0,
  trust_updated_at timestamptz,
  slashed_at timestamptz
);
alter table review_owners enable row level security;

-- Pre-cutover reviews keep the weight they earned (docs/SCORING.md v3.1 §3.7).
-- `weight_basis` records which era's rules weigh a row: 'legacy' for the
-- frozen pre-cutover corpus, 'hosted' for a verified judged purchase, 'none'
-- for everything else. Only the backfill in supabase/legacy-grandfather.sql
-- ever writes 'legacy'.
alter table reviews
  add column if not exists weight_basis text not null default 'none'
    check (weight_basis in ('legacy', 'hosted', 'none'));
alter table services
  add column if not exists n_eff_legacy double precision not null default 0,
  add column if not exists n_eff_hosted double precision not null default 0;
create index if not exists reviews_legacy_bucket_idx
  on reviews (service_id, reviewer_wallet, created_at)
  where weight_basis = 'legacy';

-- The wallet trust snapshot behind legacy rows, frozen at the cutover. No code
-- path writes wallet_users.raw_trust or is_seed any more; this table records
-- which wallets the snapshot trusted so the restore is reproducible.
create table if not exists legacy_seed_wallets (
  wallet_address text primary key,
  frozen_at timestamptz not null default now()
);
alter table legacy_seed_wallets enable row level security;

-- request_service v2 (supabase/request-service-v2.sql): a request is four
-- concrete fields: the input the user will give, the exact output they want,
-- the problem it solves, and what they would pay per call. Rows filed before
-- v2 keep their free text in service_description; the nightly job maps them
-- into the same fields once and marks them `inferred` with a confidence.
-- Requests are private: only generated, aggregated proposals are published.
alter table service_requests
  alter column service_description drop not null,
  add column if not exists request_input text,
  add column if not exists request_output text,
  add column if not exists request_problem text,
  add column if not exists price_per_call_usd numeric(14, 6)
    check (price_per_call_usd is null or (price_per_call_usd > 0 and price_per_call_usd <= 100)),
  add column if not exists fields_source text
    check (fields_source is null or fields_source in ('agent', 'inferred')),
  add column if not exists inference_confidence text
    check (inference_confidence is null or inference_confidence in ('high', 'low')),
  add column if not exists inferred_at timestamptz;

-- Services that issue a fresh, single-use payee with every 402
-- (supabase/rotating-payees.sql). Their payee cannot anchor identity, so
-- resolution authorizes any payee of a machine-payment address family for
-- them and leans on the endpoint and the gateway receipt instead.
-- Operator-set only; no code path writes it.
alter table services
  add column if not exists payee_rotates boolean not null default false;

-- A review of a failure CrowdCode caused is not evidence about the provider
-- (supabase/platform-defect-reviews.sql). 'platform_defect' keeps the row and
-- its rating verbatim while removing it from every published count,
-- histogram, average and generated summary; exclusion_note records which
-- defect and why. Only an operator writes it.
alter table reviews
  drop constraint if exists reviews_weight_exclusion_check;
alter table reviews
  add constraint reviews_weight_exclusion_check
  check (weight_exclusion is null or weight_exclusion in
    ('community', 'self_dealing', 'dust_payment', 'unsigned_placeholder',
     'platform_defect'));
alter table reviews
  add column if not exists exclusion_note text;

-- Paid-call observations (C5) and service requests v2 fields (C6)
-- (supabase/observations-and-requests-v3.sql, crowdcode-mcp 0.13.0).
-- --- C6: requests say what kind of need it is and what it would be built from
alter table service_requests
  add column if not exists request_kind text
    check (request_kind is null or request_kind in ('gap', 'leverage')),
  add column if not exists builds_on text,
  add column if not exists unlocks text,
  add column if not exists frequency text
    check (frequency is null or frequency in ('one_off', 'per_task_like_this', 'recurring')),
  -- A capability tree node id (C7). Mapped by the backend when the agent omits it.
  add column if not exists capability text,
  -- The model screen at ingest (crowdcode.request_screen): 'accept' or
  -- 'unchecked' (model unavailable). Rejected requests are never stored, but
  -- one that got through can be marked 'platform_internal' afterwards
  -- (supabase/request-screen-internal.sql, SRI-159).
  add column if not exists screen_verdict text,
  add column if not exists screened_at timestamptz;
alter table service_requests drop constraint if exists service_requests_screen_verdict_check;
alter table service_requests add constraint service_requests_screen_verdict_check
  check (screen_verdict is null or screen_verdict in ('accept', 'unchecked', 'platform_internal'));

-- --- C5: a paid call seen by crowdcode-mcp, verified on-chain, no content
create table if not exists index_observations (
  id bigserial primary key,
  resource_id bigint,
  endpoint text not null,
  method text,
  at timestamptz not null default now(),
  kind text not null,
  ok boolean not null,
  http_status int,
  network text,
  payee text,
  quoted_amount_atomic numeric,
  error_code text
);

alter table index_observations
  add column if not exists observer_wallet text,
  add column if not exists payment_reference text,
  add column if not exists response_bytes bigint;

-- One observation per settlement, whoever reports it.
create unique index if not exists index_observations_observation_reference_uidx
  on index_observations (payment_reference) where kind = 'observation';
create index if not exists index_observations_observer_at_idx
  on index_observations (observer_wallet, at desc) where kind = 'observation';

alter table index_observations enable row level security;

-- The nightly demand miner (supabase/demand-miner.sql, SRI-115 C8).
alter table service_requests
  -- Who filed it: an agent through request_service, or the miner.
  add column if not exists source text not null default 'agent',
  -- How many run summaries the miner saw this need in.
  add column if not exists miner_run_count integer,
  -- HMACs of those runs' ids, keyed by a secret only the reconciler holds.
  -- They let an operator with that secret find the runs again; nothing else.
  add column if not exists miner_run_refs text[];

alter table service_requests drop constraint if exists service_requests_source_check;
alter table service_requests
  add constraint service_requests_source_check check (source in ('agent', 'miner'));

-- A miner request's fields come from the miner's model, not an agent or the
-- legacy mapping.
alter table service_requests drop constraint if exists service_requests_fields_source_check;
alter table service_requests
  add constraint service_requests_fields_source_check
  check (fields_source is null or fields_source in ('agent', 'inferred', 'miner'));

create index if not exists service_requests_source_created_idx
  on service_requests (source, created_at desc);

-- One row per batch the miner accepted, so a batch the reconciler retries
-- (a timeout after the backend had already stored it) is not mined twice.
create table if not exists demand_miner_batches (
  batch_key text primary key,
  night date not null,
  runs integer not null,
  result jsonb not null,
  created_at timestamptz not null default now()
);

alter table demand_miner_batches enable row level security;

-- docs/SCORING.md v4 (SRI-118, owner decision 2026-11-17).
--
-- The published score becomes min(weighted average, 5 × P(quality > 3)) under
-- a Beta(1, 1) prior, signed failed purchases count as 1-star observations, and
-- a paid review verified on chain outside the hosted gateway carries weight
-- (weight_basis = 'onchain', one vote per paying wallet per service).
--
-- Additive and backwards compatible: apply before deploying the v4 backend
-- and cron. Then run scripts/backfill_onchain_votes.py (dry run, then
-- --execute) and crowdcode.cron.run_consistency_sweep(utc_now()), which
-- republishes every score; changing the default alone moves nothing.

-- v3.1's shrunk mean, still published and read by reliability-v2's quality.
alter table services
  add column if not exists score_mean double precision,
  add column if not exists n_eff_onchain double precision not null default 0,
  add column if not exists n_eff_failures double precision not null default 0,
  -- P(θ > ½), the weighted average (null: unrated) and the Beta behind
  -- them, so endpoints can be pooled into a provider exactly.
  add column if not exists p_above_3 double precision,
  add column if not exists avg_rating_weighted double precision,
  add column if not exists score_alpha double precision,
  add column if not exists score_beta double precision;

-- No evidence: P(>3) = ½, so 2.5 — a sort key; the service shows "unrated".
alter table services alter column score set default 2.5;

alter table reviews drop constraint if exists reviews_weight_basis_check;
alter table reviews
  add constraint reviews_weight_basis_check
  check (weight_basis in ('legacy', 'hosted', 'onchain', 'none'));

-- What the proposals pass did with each request (supabase/request-triage.sql,
-- SRI-122): listed in a proposal, or hidden with its reason and the model's
-- note. Private; /admin reads it through a reporting view.
create table if not exists service_request_triage (
  request_id bigint primary key references service_requests (id) on delete cascade,
  listed boolean not null,
  reason text check (reason in ('vague', 'internal', 'not_a_service', 'private', 'unplaced')),
  note text check (char_length(note) <= 160),
  proposal_id text,
  proposal_title text check (char_length(proposal_title) <= 70),
  triaged_at timestamptz not null default now(),
  check (listed = (reason is null))
);

alter table service_request_triage enable row level security;

-- CrowdCode's own test traffic stays out of reputation and demand
-- (supabase/test-traffic.sql, w139): 'test_traffic' reviews are kept but never
-- counted, summarized or weighed; requests with traffic 'test' are kept for
-- /admin (triage reason 'test') and never proposed.
alter table reviews
  drop constraint if exists reviews_weight_exclusion_check;
alter table reviews
  add constraint reviews_weight_exclusion_check
  check (weight_exclusion is null or weight_exclusion in
    ('community', 'self_dealing', 'dust_payment', 'unsigned_placeholder',
     'platform_defect', 'test_traffic'));
alter table service_requests
  add column if not exists traffic text;
do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'service_requests_traffic_check') then
    alter table service_requests add constraint service_requests_traffic_check
      check (traffic is null or traffic = 'test');
  end if;
end $$;
alter table service_request_triage
  drop constraint if exists service_request_triage_reason_check;
alter table service_request_triage
  add constraint service_request_triage_reason_check
  check (reason in ('vague', 'internal', 'not_a_service', 'private', 'unplaced', 'test'));
