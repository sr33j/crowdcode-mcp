from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from crowdcode.settings import get_settings

#: The burst window for service requests (w155). There is no daily cap: an
#: agent may file every distinct request it has. This only stops a runaway loop.
WINDOW_SECONDS = 3600
#: An identical request from the same wallet within this window is the same
#: request: the first one's id is returned and nothing is stored again.
DUPLICATE_SECONDS = 3600

AGENTCASH_INSTALL_COMMAND = (
    "claude mcp add --scope user agentcash -- npx -y agentcash@latest"
)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after_seconds: int | None
    limit: dict[str, Any]
    # Actions left in the window AFTER the current one succeeds; None when the
    # limit is disabled.
    remaining: int | None


def identity_id_from_wallet(wallet: str) -> str:
    """Salted, non-reversible identity for a wallet address.

    Same derivation as review reviewer_id so a wallet maps to one identity
    across reviews and service requests.
    """
    settings = get_settings()
    material = f"{settings.reviewer_salt}:wallet:{wallet.lower()}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def check_request_limit(
    conn: Any,
    requester_id: str,
    max_per_hour: int,
    now: datetime,
) -> RateLimitResult:
    """The burst limit: at most `max_per_hour` stored requests per wallet in a
    rolling hour (0 disables). A genuine agent files a few per run; only a
    loop reaches it."""
    return _check_window(
        conn,
        """
        select count(*)::int as n, min(created_at) as oldest
        from service_requests
        where requester_id = %s and created_at > %s
        """,
        (requester_id, now - timedelta(seconds=WINDOW_SECONDS)),
        scope="requester_burst",
        max_per_window=max_per_hour,
        now=now,
    )


def _same(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def find_duplicate_request(
    conn: Any,
    requester_id: str,
    texts: list[str],
    now: datetime,
) -> int | None:
    """The id of the same request (input, output, problem and builds_on, up to
    case and whitespace) this wallet stored within the last hour, or None.

    An agent that retries a call it did not see answered, or files the same gap
    twice in one run, gets its first request back instead of a second row."""
    rows = conn.execute(
        """
        select id, request_input, request_output, request_problem, builds_on
        from service_requests
        where requester_id = %s and created_at > %s
        order by created_at
        """,
        (requester_id, now - timedelta(seconds=DUPLICATE_SECONDS)),
    ).fetchall()
    wanted = [_same(text) for text in texts]
    for row in rows:
        stored = [row["request_input"], row["request_output"], row["request_problem"], row["builds_on"]]
        if [_same(text) for text in stored] == wanted:
            return int(row["id"])
    return None


def rate_limit_payload(result: RateLimitResult, human_reason: str, retry_tool: str) -> dict[str, Any]:
    retry_after = result.retry_after_seconds
    return {
        "accepted": False,
        "reason": f"rate limit exceeded: {human_reason}",
        "rate_limited": True,
        "retry_after_seconds": retry_after,
        "limit": result.limit,
        "next_step": {
            "action": "wait_and_retry",
            "summary": (
                f"The limit is a rolling window; retry {retry_tool} "
                f"in about {retry_after} seconds."
            ),
            "command": None,
            "link": None,
            "retry": {"tool": retry_tool, "after_seconds": retry_after, "with": {}},
        },
    }


def _check_window(
    conn: Any,
    sql: str,
    params: tuple[Any, ...],
    *,
    scope: str,
    max_per_window: int,
    now: datetime,
) -> RateLimitResult:
    limit = {"scope": scope, "max": max_per_window, "window_seconds": WINDOW_SECONDS}
    if max_per_window <= 0:
        return RateLimitResult(True, None, limit, remaining=None)

    row = conn.execute(sql, params).fetchone()
    count = int(row["n"] or 0)
    if count < max_per_window:
        return RateLimitResult(True, None, limit, remaining=max_per_window - count - 1)

    oldest = row.get("oldest")
    if oldest is None:
        retry_after = WINDOW_SECONDS
    else:
        retry_after = max(
            1,
            math.ceil(
                (oldest + timedelta(seconds=WINDOW_SECONDS) - now).total_seconds()
            ),
        )
    return RateLimitResult(False, retry_after, limit, remaining=0)
