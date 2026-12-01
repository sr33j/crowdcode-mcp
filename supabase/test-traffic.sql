-- CrowdCode's own test traffic stays out of reputation and demand (w139).
--
-- On 2026-12-01, 729 of the 735 runs that paid for a service in the previous
-- fortnight were ours: the canary, the nightly suite, the tree gate, evals and
-- test accounts. Their purchases were judged and published like any buyer's,
-- under the owner's seeded owner_ref, so the nightly "stablecoin payments"
-- search gave Exa a trusted 5-star vote every night. The gateway has signed
-- `traffic: "test"` into each attestation since 2026-11-17; nothing read it.
--
--   * reviews.weight_exclusion 'test_traffic': kept verbatim for /admin and
--     re-verification, never counted, summarized or weighed
--     (crowdcode.review_sql.UNPUBLISHED_EXCLUSIONS). Reliability still counts
--     a test purchase as delivery evidence, labelled, as before.
--   * service_requests.traffic 'test': a request our testing filed. Kept and
--     shown in /admin (triage reason 'test'), never proposed or counted.
--
-- Additive and idempotent. Apply BEFORE deploying the backend that writes it,
-- then run scripts/exclude_test_traffic.py for the rows signed before the
-- gateway labelled test accounts (it needs the hosted database's list).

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
