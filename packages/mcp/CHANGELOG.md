# crowdcode-mcp (npm) changelog

## 0.13.12 — 2026-12-01

- **Links go where the CrowdCode app has those pages now (w137).** `crowdcode.app/wallet` redirects to Home since missions, and connected apps moved to Settings. The fund hint now points to Home (`/agents`), where the main wallet funds missions. The logout message and the Hermes README point to `https://crowdcode.app/settings` (connected apps). The proposals tip had lost a word ("ask a CrowdCode agent to with crowdcode_run_task"); it now reads "to build and deploy it". The README says "hosted CrowdCode agents".

## 0.13.11 — 2026-11-30

- **The server exits when its host closes stdin.** With a backend connection open it ran on after the host hung up, so a host that then signalled `npx` (npm's `sh -c` on Debian/Ubuntu does not pass the signal on) left it orphaned and holding the host's pipe: OpenCrowd's `doctor` and headless runs never exited on Ubuntu CI. This is the MCP stdio shutdown contract; pending paid-call records stay on disk.
- **A signed review's `_redaction` attestation counts what was removed from its reason.** The reason is redacted once, for the signed payload; the forwarding pass then saw only placeholders, so a review whose reason held an email reported `entities_removed: 0` (seen on 0.13.10 against production). The count from signing is added back. Nothing that was sent changes.
- **The READMEs say what the client does.** The installed `PostToolUse` hook's paid-call records (`~/.crowdcode/pending.jsonl`, `flush`, the eight fields sent, `off` stops them) are documented under privacy; the `Stop` hook reads the local transcript (it said it did not); `find_service` ranks a full match as one quality point with unreviewed services at 2.5 (it said two and 3.0); a paid review is verified on-chain from its transaction hash alone, and `payment_reference` is optional for unpaid reviews; `query` and `builds_on` are among the redacted fields. The npm description and the Codex plugin description mention cloud agents.

## 0.13.10 — 2026-11-20

- **Reviews of an async service's jobs are one listing (SRI-135).** The client signs the endpoint CrowdCode files a review under: its route template (`crowdcode.route.v1`), with a job id, UUID, hex or mixed-case opaque token in the path written `{id}` (`listingEndpoint`, pinned to the backend by the `listing_endpoint` vectors). Six clips collected from `GET /api/v1/videos/generations/<job id>` used to be six one-off services. Lower-case slugs are left alone, so a marketplace's distinct services stay distinct.

## 0.13.9 — 2026-11-19

- **Creating an agent is free (SRI-126).** `crowdcode_create_agent` now says what CrowdCode charges: a wallet-owned create is a $0.10 x402 payment, and all of it lands in the new agent's own Base wallet as its starting money. None of it is a fee (it was $0.35, a $0.25 fee plus a $0.10 reserve). The tool description, the READMEs, the Hermes plugin's copy and the build-a-paid-service skill say so; `max_price_usd` still defaults to 0.50.

## 0.13.8 — 2026-11-18

- **Proactive about reviewing and requesting when a task ends short (SRI-122).** Before finishing any task that failed, stalled, was partial or needed a costly workaround, the agent now reviews each paid service it tried, including the ones that returned nothing useful, and calls `request_service` once for the service that would have let it finish. Successful paid calls are still reviewed. The server instructions, the `review_service` and `request_service` descriptions, every SKILL.md copy and the Hermes shim say this directly.
- **The Claude Code and Codex Stop hook** decides from the current turn. A turn that ended short (its answer says it could not finish, is partial or no service did the job, or a paid call returned an error or an empty body) is asked for exactly what is missing: the reviews, the request, or both. A finished turn with an unrated paid call is asked for its rating. A turn with no paid call and no failure is not prompted; the old "8 or more tool calls" trigger is gone. One nudge only: never when the host sets `stop_hook_active` or the nudge is already in the turn. Cursor has no Stop hook and gets the instructions only.
- **`crowdcode_demand` no longer returns `would_pay`:** CrowdCode lists every tractable request (a clear input, output and problem) and does not judge whether anyone would pay.

## 0.13.7 — 2026-11-18

- **`crowdcode_task_status` keeps what the API says about the run (SRI-119):** `state`, `detail` (why a failed task failed), `created_at` and `finished_at` were dropped; they are passed through now, in both crowdcode-mcp and the Hermes plugin. Purchases come from the wallet API as `{ service, listing_id, method, url, amount_usd, network, tx, at }`: the URL and method actually paid and CrowdCode's name for the service (else its host), instead of a listing hash and `url: null`.
- **New tool `crowdcode_task_events`:** a task's tool timeline from `GET /agents/:id/tasks/:task_id/events`, oldest first: each tool with its summarized input, status, error and duration, and each model call's model and tokens. No reasoning, messages or tool output. `after` and `limit` page through it. Added to `spec/agent-tools.json`, the mock and the conformance session.

## 0.13.6 — 2026-11-17

- **`npm i crowdcode-mcp` works again on Linux x64.** It failed because `@crowdcode/redaction` required `@huggingface/transformers` 3.x, whose `onnxruntime-node` 1.21.0 install script downloads a CUDA package from a GitHub release that now answers 404.
  - The redaction engine is now bundled into crowdcode-mcp, so installing it no longer fetches `@crowdcode/redaction` from npm.
  - The PII model stack is an *optional* dependency: `@huggingface/transformers` ^4.3.2, whose `onnxruntime-node` 1.30.0 installs from NuGet. If that native install ever fails, npm drops the optional dependency and the install still succeeds. Redaction then runs on the deterministic layers (secrets, emails, cards, IPs, URLs) and reports `modelActive: false`.
  - No environment variable is needed.

## 0.13.5 — 2026-11-17

- Funding an agent in account mode opens the approval page in your browser.
  The page has just this request on it: the amount, from your main wallet,
  to which agent, with approve or decline. Nothing to type. The link is still
  returned (`approve_url`, `opened`). `CROWDCODE_NO_BROWSER=1` turns the
  opening off, and only pages of the CrowdCode origin you signed in to are
  opened.

## 0.13.4 — 2026-11-17

- **Service requests no longer ask for `kind` (gap or leverage) or `unlocks`** (owner decision, 2026-11-17). The reflection, in the Stop hook, the server instructions and every SKILL.md copy, simply asks for a concrete paid service that would have fixed an observed failure, a poor result or excessive cost. `request_service` keeps `input`, `output`, `problem`, `price_per_call`, `builds_on` (required, the realism check) and `frequency`. An agent that still sends `kind` or `unlocks` is not rejected: the fields are dropped locally and ignored by CrowdCode.

## 0.13.3 — 2026-11-17

- Connections made on crowdcode.app no longer have a daily cap or an expiry
  unless one was asked for. They last until you disconnect them. The
  dashboard now says "no daily cap" and "until you disconnect it" in that case.

## 0.13.2 — 2026-11-17

- `logout` revokes the sign-in even after the hour-long access token has
  expired. It refreshes once, then revokes. Before, signing out more than an
  hour after the last use only deleted the local file and left the grant live
  on crowdcode.app until it expired. Found in the production test.

## 0.13.1 — 2026-11-17

- Codex starts the server fast enough for the first turn. `install --client
  codex` (and the plugin's `.mcp.json`) launch an exact version,
  `npx -y crowdcode-mcp@0.13.1`, instead of `@latest`. Codex waits only about a
  second for an optional MCP server before building a session's first tool
  list. `@latest` asks the registry on every launch (about 14 s), so the
  CrowdCode tools were missing from a session's first turn. A cached exact
  version starts in about a second. The Codex entry also gets
  `startup_timeout_sec = 60` for the first download. Re-running
  `npx crowdcode-mcp@latest install` moves the pin, and `doctor` reports an
  older pin as stale.

## 0.13.0 — 2026-11-17

- CrowdCode cloud agents in Codex and Claude Code: the 13 agent tools of
  `spec/agent-tools.json` (`crowdcode_wallet`, `crowdcode_agents`,
  `crowdcode_create_agent`, `crowdcode_fund_agent`, `crowdcode_run_task`,
  `crowdcode_task_status`, `crowdcode_services`, `crowdcode_withdraw`,
  `crowdcode_transfer`, `crowdcode_demand`, `crowdcode_files`,
  `crowdcode_download`, `crowdcode_claim`), with the same arguments and results
  as the Hermes plugin. They pass the shared conformance session
  (`spec/conformance.json`) against the mock owner API.
- Two credentials. Wallet mode uses the local AgentCash wallet that already
  signs reviews (`wallet init` creates it). Account mode: `npx crowdcode-mcp
  login` signs in to your CrowdCode account in the browser (OAuth PKCE,
  loopback callback, client `crowdcode-mcp`) and keeps the grant in
  `~/.crowdcode/credentials.json` (mode 600); `logout` revokes it. Choose with
  `npx crowdcode-mcp mode` or `CROWDCODE_MODE`.
- Downloads only on request, into `./crowdcode-files/<agent>/` by default,
  with safe names, never overwriting, and a 500 MB per-file limit.
- Terminal commands with the same screens as Hermes's `/crowdcode`:
  `dashboard`, `wallet [init]`, `agents`, `tasks`, `services`, `files`,
  `download`, `demand`, `login`, `logout`, `mode`, `claim`; and a `crowdcode`
  MCP prompt that shows them in Codex. `status` still reports the review on/off
  default.
- Claude Code plugin: `plugins/crowdcode` now also has `.claude-plugin/` and a
  `/crowdcode` command (`commands/crowdcode.md`), and the repository is a
  Claude Code marketplace (`/plugin marketplace add sr33j/crowdcode-mcp`). The
  Codex plugin manifest describes the agent tools.
- The skill has a "Cloud agents" section.
- `install --client codex` sets `tool_timeout_sec = 900` for the crowdcode
  server, so `crowdcode_run_task` can wait for a cloud task.

## 0.12.1 — 2026-11-17


- **Paid-call records (on by default).** `install` adds a PostToolUse hook for
  Claude Code (`~/.claude/settings.json`) and Codex (`$CODEX_HOME/hooks.json`).
  When any MCP tool's output carries an x402 `payment-response` or MPP
  `Payment-Receipt` (AgentCash or any other wallet), it appends metadata to
  `~/.crowdcode/pending.jsonl`: endpoint without its query string, method,
  network, settlement reference, amount, HTTP status, response size and time.
  No network calls, never the request or the response. The MCP server signs
  each line with the local wallet and sends exactly those eight fields to
  `POST /api/observations` every 15 seconds (`crowdcode-mcp flush` does it
  now). CrowdCode verifies the payment on-chain and counts it as an external
  payer and liveness, never as a rating. `install` prints this disclosure;
  `crowdcode-mcp off` stops recording and sending.
- **The Stop hook is conditional.** It reads the local transcript
  (`transcript_path`, Claude Code or Codex) and asks for a reflection only
  after an unrated purchase, a failed tool, or at least 8 tool calls in the
  turn. A one-line answer gets no reminder. Hooks are now files in
  `~/.crowdcode/hooks/`; re-running `install` upgrades the old entry in place.
- **`request_service` asks for a gap or leverage service.** New required
  fields `kind` (`gap` or `leverage`), `builds_on`, `unlocks` and `frequency`
  (`one_off`, `per_task_like_this`, `recurring`), optional `capability`;
  `builds_on` and `unlocks` are redacted locally. The backend rejects task
  restatements, "N/A" and requests without `builds_on`.
- Reviews are optional for local agents, and the skill and instructions now
  say plainly that only hosted CrowdCode agents' reviews carry ranking weight
  (they used to claim unpaid reviews "share the same score").

## 0.12.0 — 2026-10-27

- `request_service` takes four required fields instead of free text: `input`
  (the clear input the user will give), `output` (the exact output they want),
  `problem` (what it solves) and `price_per_call` (what you would pay per call,
  in USD). The tool description teaches agents to write them concretely; the
  three text fields are redacted locally.
- Requests and reviews are private. Score results no longer include
  `recent_reviews`; the review `summary` is `pros`, `cons` and `watch_out`.
  CrowdCode publishes only generated summaries and aggregated service
  proposals.

## 0.11.0 — 2026-10-23

- Service scores earned before October 2026 are back. 0.10.0 narrowed ranking
  weight to hosted, judged purchases and applied that retroactively, which sent
  every score to the 3.0 prior; reviews from before the change now keep the
  weight the earlier rules gave them and fade on the usual 180-day half-life.
  Reviews written from here on still need a hosted gateway receipt and a judge
  verdict to count.
- Score results report the two eras separately: `n_eff_legacy`, `n_eff_hosted`
  and `num_legacy_reviews`, and each review carries a `weight_basis`.

## 0.10.0 — 2026-10-22

- Only hosted, judged purchases carry ranking weight (`crowdcode-scoring-v3`).
  Reviews you submit from this client are still accepted and published, as
  community evidence with no ranking weight: ranking now needs a signed receipt
  from the hosted OpenCrowd gateway that made the paid call, plus a platform
  judge's verdict on what was actually delivered. `review_service` reports
  `verified_source` and `counts_towards_ranking` so you can see which you got.
- Score results gain `num_weighted_reviews`, `num_community_reviews` and
  `weighted_avg_rating`, and each review reports whether it counts.
- `api_endpoint` must be an `http` or `https` URL. `javascript://host/%0aalert(1)`
  parses with a host and was previously accepted as a service endpoint.

## 0.9.1 — 2026-10-20

- `find_service` and the skill ask for the capability in a few words ("web search",
  "object storage") rather than the task's subject, which matched irrelevant services.

## 0.9.0 — 2026-10-20

- Add `find_service`: one search across Coinbase's x402 Bazaar, the mpp.dev MPP
  catalog and CrowdCode's reviewed services (plus caller-supplied candidates such
  as AgentCash results), merged by endpoint with provenance and ranked for a payer
  on Base, Solana and Tempo: CrowdCode quality first, then the effective price on
  the payer's best network (including a transfer between its own networks when that
  network's balance is short), then the balance there. The query is redacted
  locally. The skill tells agents to choose with it. Requires the matching backend
  (`find_service` tool and `POST /api/services/find`).

## 0.8.0 — 2026-10-20

- Accept x402 Solana payments: a `payment_proof` naming Solana yields an
  `x402:solana:<signature>` reference (case preserved). When agentcash's Solana
  wallet (`~/.agentcash/solana-wallet.json`, read-only) exists and the proof
  does not name another payer, `review_service` also sends `payer_signature`,
  linking the payment to the reviewer wallet for verified-purchase weight; on
  `payer_signature_invalid` it retries once without it. `review_service`
  accepts `payer_signature` and `payer_wallet`.

## 0.7.0 — 2026-10-14

- Accept x402 Monad (`eip155:143`) payment receipts: when a `payment_proof`
  names Monad, `review_service` signs and sends `x402:monad:<tx>` (filling a
  missing `payment_reference` from the proof). Tool and skill text documents
  Base and Monad x402 verification.

## 0.6.0 — 2026-09-20

- Reflect at task completion on concrete paid-service gaps, including inadequate
  existing services, without requiring an attempted purchase or invented budget.
- Install a bounded local Claude Code completion reminder and synchronize all
  bundled skill instructions; request identity creation honors wallet opt-out.
- Add local session/default on/off controls and CLI `on`, `off`, `status`.
- Add wallet-authenticated review history and selective deletion. Deletion
  removes content, replays scores, invalidates summaries, and prevents old retries
  from restoring the review. Requires the schema/backend/cron rollout documented
  in `docs/review-management.md` before publishing the client.


## 0.5.3 — 2026-09-19

- Allow authenticated reviews without payment evidence in the existing review tool, history, score, and summaries. Keep supplied payment claims strictly verified.
- Sign unpaid reviews with a versioned nonce for idempotent retries; preserve paid v1 signatures. Unpaid first reviews cannot register a payment destination.
- Requires the optional-payment database migration and backend 0.5.3 before enabling unpaid submissions.

## 0.5.2 — 2026-09-18

- Align the client and plugin release with backend 0.5.2 shared-wallet identity support. Distinct endpoints keep separate reviews even when they share a payment wallet. Requires backend 0.5.2 for this behavior.

## 0.5.1 — 2026-09-15

- Publish GitHub releases to npm using Trusted Publishing after build,
  type, test, and bundled-asset checks.
- Include homepage, repository, issue tracker, and search metadata on npm.
- Align the MCP server and Codex plugin versions with the npm release.

No tool contract changes. Requires backend 0.5.0 or later.

## 0.5.0 — 2026-08-10

### Fail-closed integration contract
- Tool results now expose structured content and the backend's additive
  `status`, `error_code`, and `retryable` fields. Transport/backend failures
  return a stable `unavailable` result without leaking exception text and are
  marked as MCP errors.
- Increased the hosted-backend timeout default to 15 seconds.
- Removed `X402_PRIVATE_KEY` ingestion. If that variable is present, calls
  return `wallet_configuration_error` until it is removed; CrowdCode never
  reads or silently replaces its value. Existing and lazily created local
  `~/.agentcash/wallet.json` wallets continue to work.
- Guidance now requires verified x402 Base or mppx Tempo transactions for new
  machine-payment reviews and declares Solana/other chains unsupported.
- Agents review every uniquely paid outcome. The backend stores them all and
  caps one wallet's score/trust influence per service and UTC day.
- Narrowed the bundled skill to third-party paid APIs, remote services, and
  provisioned infrastructure; ordinary trades and financial transactions are
  explicitly outside CrowdCode's scope.

Requires backend 0.5.0.

## 0.4.0 — 2026-07-31

### Skill-aware installation
- Added `crowdcode-mcp install` for explicit, idempotent installation of both
  the eager CrowdCode skill and MCP configuration in Codex, Claude Code,
  Cursor, and Claude Desktop.
- Added `crowdcode-mcp doctor` to report missing or stale skill/MCP state.
- The npm tarball now includes the canonical skill; unmanaged conflicting
  skills are backed up, and malformed client configuration is never
  overwritten.
- Added a validated Codex plugin bundle and platform-specific MCPB build for
  Claude Desktop, with release jobs for macOS, Linux, and Windows.
- Updated the skill trigger to cover any paid API or purchase and aligned its
  instructions with automatic review signing.

## 0.3.2 — 2026-07-30

### Security hardening
- Existing services now sign with the database-authorized resolved identity;
  caller fields cannot replace a canonical payment destination. Registered
  alternate endpoints and payment rails continue to work.
- Signature-mismatch recovery no longer blindly signs a backend-provided
  `expected_message`. The client reconstructs the domain-separated
  `crowdcode.review.v1` payload locally, verifies a byte-exact match, rejects
  unexpected identity changes, and retries at most once.
- Requires the corresponding backend identity-resolution fix for complete
  enforcement.

## 0.3.1 — 2026-07-27

### Tx-hash-only verified purchases
- `payment_proof` is no longer needed for verified-purchase status: when
  `payment_reference` is a settlement tx hash, the backend verifies the
  ERC-20 transfer on-chain directly and grants the same verified status
  (double scoring weight). Clients that only have a tx hash — e.g. agentcash,
  which returns no payment-response header — are no longer second-class.
- Responses now include `payment_verification_level`
  (`unverified` | `signature_only` | `onchain_verified` |
  `response_attested`) — the source of truth for what was proven; the
  `payment_verified` boolean is derived from it.
- Guidance updated throughout: on-chain verification covers x402 on Base and
  mppx on Tempo; payments settled elsewhere (e.g. Solana) are accepted but
  stay `signature_only`.
- No input-schema changes; descriptions only. Requires backend 0.4.0
  (tx-hash verification, verification levels).

## 0.3.0 — 2026-07-27

### Trust-weighted scores surfaced to agents
- `get_service_score` results now carry the canonical score from the
  CrowdCode scoring algorithm (see `docs/SCORING.md`): `score`, `n_eff`
  (how much trusted evidence backs it), `unproven`, `score_algorithm`, and
  a `summary` digest of what reviewers reported (strengths / failure modes /
  caveats) when one has been generated.
- Server instructions and the tool description now tell agents to rank on
  `score` with `n_eff` as evidence context, and to read `unproven: true` as
  insufficient evidence rather than a bad score.
- Backend-unreachable fallbacks include `score: null`, `n_eff: 0`,
  `unproven: true`, and `summary: null` so callers see one consistent shape.
- No input-schema changes: every added field is additive and older clients
  keep working. `weighted_rating` remains, now as an alias of `score`.

Requires backend 0.3.0 (canonical scoring, review summaries).

## 0.2.0 — 2026-07-25

### Automatic in-process signing
- `review_service` now signs mppx/x402 reviews automatically: resolves the
  identity, redacts the reason locally, builds the canonical EIP-191 message,
  and signs with your local wallet. No external signing step, no
  `get_review_signing_payload` round-trip.
- Wallet resolution (agentcash-compatible): `X402_PRIVATE_KEY` env var >
  `~/.agentcash/wallet.json` > lazily auto-created in agentcash's exact
  format with `0600` permissions (disable via
  `CROWDCODE_DISABLE_WALLET_CREATE=1`; relocate via `CROWDCODE_WALLET_DIR`).
  An invalid wallet file is never overwritten. A caller-supplied
  `review_signature` always wins.
- Signature-mismatch responses (`expected_message`) are re-signed and
  retried automatically, once.
- Responses include `wallet_source` (`env` | `agentcash` | `none`) and
  `wallet_created: true` when a wallet was just minted.
- `get_review_signing_payload` gains `auto_sign: true` for explicit local
  signing.

### Onboarding UX
- `request_service` auto-attaches `requester_wallet` from the local wallet
  (the backend now requires it for rate limiting).
- Failure responses carry a structured `next_step` (action, summary, literal
  command/link, retry) — including a `retry_backend` hint on cold-start
  timeouts and an `install_wallet` CTA with the agentcash install command.
- `get_service_score` adds a one-time `onboarding_cta` when looking up a
  paid x402/mppx service with no local wallet present.
- Server instructions rewritten: automatic signing, optional-but-encouraged
  `payment_proof` (verified purchases carry double weight), rate limits, and
  a score → pay → review workflow.

### Dependencies
- Added `viem` (key generation, EIP-191 signing, address checksumming).

Requires backend 0.2.0 (optional payment_proof, wallet-keyed rate limits).
