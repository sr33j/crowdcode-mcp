#!/usr/bin/env python3
"""Take CrowdCode's own test traffic out of reputation and demand (w139).

The hosted gateway signs `traffic: "test"` into the attestation of a purchase
our own testing made, and from this release the backend stores such a review
as `weight_exclusion = 'test_traffic'`: kept verbatim, never counted,
summarized or weighed (crowdcode.review_sql). This script does the same for
what was stored before:

* reviews whose signed attestation already says `traffic: "test"`;
* reviews of purchases the hosted database knows were ours but signed before
  the gateway labelled them (attestations from before 2026-11-17 carry no
  label, and until w139 a test *account's* agents were labelled `owner`):
  `--attempts FILE`, one payment attempt id per line;
* service requests filed by our own agents' wallets: `--wallets FILE`, one
  address per line, which become `traffic = 'test'` (kept, shown in /admin,
  never proposed).

The two files come from the hosted database, which this backend never reads.
What counts as ours is one rule there: an agent with `internal_at`, or an
account whose `internal_kind` is `test` or `reviewer`. The owner's own account
(`internal_kind = 'owner'`) is real use and stays counted:

    psql "$DATABASE_URL_APP" -At -c "select p.id from opencrowd.payment_attempts p
      join opencrowd.agents a on a.id = p.agent_id join opencrowd.users u on u.id = a.user_id
      where p.receipt_payload is not null
        and (a.internal_at is not null or u.internal_kind in ('test', 'reviewer'))" > attempts.txt
    psql "$DATABASE_URL_APP" -At -c "select lower(a.wallet_address) from opencrowd.agents a
      join opencrowd.users u on u.id = a.user_id where a.wallet_address is not null
        and (a.internal_at is not null or u.internal_kind in ('test', 'reviewer'))" > wallets.txt

Dry run by default; it prints what would change and every service whose
published score would move:

    python scripts/exclude_test_traffic.py --attempts attempts.txt --wallets wallets.txt
    python scripts/exclude_test_traffic.py --attempts attempts.txt --wallets wallets.txt --apply

Applying replays every owner's trust and every stored score (the hourly
consistency sweep, crowdcode.cron.replay_scores) in the same transaction, and
clears `services.last_summarized_at` for the services it touched so the next
cron run regenerates their summaries from the reviews that remain. A review
already excluded as a platform defect is left alone. Safe to rerun.

Requires DATABASE_URL and supabase/test-traffic.sql applied.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from crowdcode.cron import replay_scores
from crowdcode.db import connect
from crowdcode.payments import utc_now
from crowdcode.review_management import lock_review_writes
from crowdcode.review_sql import EXCLUSION_PLATFORM_DEFECT, EXCLUSION_TEST_TRAFFIC

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
WALLET_RE = re.compile(r"^0x[0-9a-f]{40}$")
NOTE = "CrowdCode's own test traffic (w139): kept for /admin, never counted."
SCORE_COLUMNS = "id, name, score, n_eff"


def read_ids(path: str | None, pattern: re.Pattern[str], what: str) -> list[str]:
    if not path:
        return []
    values = [line.strip().lower() for line in Path(path).read_text().splitlines() if line.strip()]
    bad = [value for value in values if not pattern.match(value)]
    if bad:
        raise SystemExit(f"{path}: {len(bad)} line(s) are not {what}, e.g. {bad[0]!r}")
    return sorted(set(values))


def planned_reviews(conn, attempts: list[str]) -> list[dict]:
    return conn.execute(
        """
        select id, service_id, rating, weight_exclusion
        from reviews
        where gateway_attestation is not null
          and coalesce(weight_exclusion, '') not in (%s, %s)
          and (gateway_attestation->'review'->>'traffic' = 'test'
               or gateway_attestation->'receipt'->>'attempt_id' = any(%s))
        order by id
        """,
        (EXCLUSION_PLATFORM_DEFECT, EXCLUSION_TEST_TRAFFIC, attempts),
    ).fetchall()


def scores(conn) -> dict[str, dict]:
    return {row["id"]: row for row in conn.execute(f"select {SCORE_COLUMNS} from services").fetchall()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--attempts", help="file of payment attempt ids our own testing made")
    parser.add_argument("--wallets", help="file of our own agents' wallet addresses")
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = parser.parse_args(argv)
    attempts = read_ids(args.attempts, UUID_RE, "attempt ids")
    wallets = read_ids(args.wallets, WALLET_RE, "EVM addresses")
    now = utc_now()

    with connect() as conn:
        lock_review_writes(conn)
        reviews = planned_reviews(conn, attempts)
        requests = conn.execute(
            "select count(*)::int as n from service_requests where traffic is null and lower(requester_wallet) = any(%s)",
            (wallets,),
        ).fetchone()["n"]
        by_kind: dict[str, int] = {}
        for row in reviews:
            key = row["weight_exclusion"] or "weighted"
            by_kind[key] = by_kind.get(key, 0) + 1
        services = sorted({row["service_id"] for row in reviews})
        print(f"reviews to exclude: {len(reviews)} across {len(services)} service(s), by current state {by_kind}")
        print(f"service requests to mark test: {requests}")
        if not reviews and not requests:
            print("nothing to do")
            return 0

        before = scores(conn)
        conn.execute(
            "update reviews set weight_exclusion = %s, exclusion_note = %s where id = any(%s)",
            (EXCLUSION_TEST_TRAFFIC, NOTE, [row["id"] for row in reviews]),
        )
        conn.execute(
            "update service_requests set traffic = 'test' where traffic is null and lower(requester_wallet) = any(%s)",
            (wallets,),
        )
        # The summary is generated from the reviews that count, so it is
        # regenerated rather than edited.
        conn.execute("update services set last_summarized_at = null where id = any(%s)", (services,))
        # Trust is earned from reviews, so removing some moves owners' trust and,
        # through it, scores of services they did not touch: replay everything.
        replay_scores(conn, now)
        after = scores(conn)
        moved = sorted(
            (sid for sid in after if sid in before
             and abs(float(after[sid]["score"]) - float(before[sid]["score"])) > 1e-6),
            key=lambda sid: abs(float(after[sid]["score"]) - float(before[sid]["score"])),
            reverse=True,
        )
        print(f"\nscores that move: {len(moved)}")
        for sid in moved[:40]:
            b, a = before[sid], after[sid]
            print(f"  {float(b['score']):.3f} -> {float(a['score']):.3f}  n_eff {float(b['n_eff']):.2f} -> "
                  f"{float(a['n_eff']):.2f}  {a['name']}")
        if not args.apply:
            conn.rollback()
            print("\ndry run: nothing written; rerun with --apply")
            return 0
        conn.commit()
        print(f"\nexcluded {len(reviews)} review(s), marked {requests} request(s), replayed every score")
    return 0


if __name__ == "__main__":
    sys.exit(main())
