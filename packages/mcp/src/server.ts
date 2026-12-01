/**
 * The stdio MCP server. Advertises the same tools as the CrowdCode backend;
 * free-text arguments are redacted locally (Rampart + secret recognizers)
 * before forwarding over streamable-HTTP, and get_review_signing_payload is
 * served entirely locally so raw review text never leaves this machine at
 * signing time.
 */

import { z } from "zod";
import { Preferences } from "./preferences.js";
import { managementMessage } from "./tools/manage-reviews.js";
import { RedactionEngine } from "@crowdcode/redaction";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { toToolResult, withRedactionAttestation } from "./attestation.js";
import { getConfig } from "./config.js";
import { redactArgs } from "./redaction/policy.js";
import {
  MIRRORED_REMOTE_TOOLS,
  findServiceShape,
  getServiceScoreShape,
  requestServiceShape,
  reviewServiceShape,
  signingPayloadShape,
} from "./schemas.js";
import {
  prepareSignedReview,
  resignFromMismatch,
  withoutPayerSignature,
  installWalletNextStep,
  type PreparedReview,
  type WalletOptions,
} from "./tools/sign-review.js";
import {
  getReviewSigningPayload,
  type SigningPayloadArgs,
} from "./tools/signing-payload.js";
import { UpstreamClient, type Upstream } from "./upstream.js";
import { loadWallet } from "./wallet.js";
import { flushPending, observationsUrl } from "./observations.js";
import {
  AGENT_TOOL_NAMES,
  hostDescription,
  zodShape,
} from "./agents/contract.js";
import { Dashboard } from "./agents/dashboard.js";
import { createAgentTools, type AgentToolsOptions } from "./agents/tools.js";

export interface ServerDeps {
  engine: RedactionEngine;
  upstream: Upstream;
  /** Wallet loading knobs; defaults come from getConfig(). Injectable in tests. */
  wallet?: Partial<WalletOptions>;
  preferences?: Preferences;
  /** Settings for the CrowdCode agent tools (env, working directory); injectable in tests. */
  agents?: AgentToolsOptions;
}

/** Agent tools that only read. */
const READ_ONLY_AGENT_TOOLS = new Set(["crowdcode_agents", "crowdcode_demand", "crowdcode_files"]);

type ToolResult = ReturnType<typeof toToolResult>;

function errorPayload(
  tool: string,
  _err: unknown,
): Record<string, unknown> {
  const next_step = {
    action: "retry_backend",
    summary:
      "The CrowdCode backend or one of its dependencies is temporarily " +
      "unavailable; retry the same call in ~30 seconds.",
    command: null,
    link: null,
    retry: { tool, after_seconds: 30, with: {} },
  };
  if (tool === "get_service_score") {
    return {
      status: "unavailable",
      error_code: "backend_unavailable",
      retryable: true,
      found: false,
      score: null,
      n_eff: 0,
      avg_rating: null,
      num_reviews: 0,
      summary: null,
      reason: "CrowdCode is temporarily unavailable",
      next_step,
    };
  }
  if (tool === "find_service") {
    return { status: "unavailable", error_code: "backend_unavailable", retryable: true, ok: false,
      services: [], reason: "CrowdCode is temporarily unavailable", next_step };
  }
  return {
    status: "unavailable",
    error_code: "backend_unavailable",
    retryable: true,
    accepted: false,
    reason: "CrowdCode is temporarily unavailable",
    next_step,
  };
}

function withWalletInfo(
  payload: Record<string, unknown>,
  prepared: PreparedReview,
): Record<string, unknown> {
  const out = { ...payload };
  if (prepared.args.review_nonce != null) out.review_nonce = prepared.args.review_nonce;
  if (prepared.wallet_source !== undefined) {
    out.wallet_source = prepared.wallet_source;
  }
  if (prepared.wallet_created) out.wallet_created = true;
  if (prepared.wallet_error) out.wallet_error = prepared.wallet_error;
  if (out.error_code === undefined && prepared.wallet_error_code) {
    out.error_code = prepared.wallet_error_code;
  }
  if (out.next_step === undefined && prepared.next_step) {
    out.next_step = prepared.next_step;
  }
  return out;
}

/** Count what signing redacted from the reason in the review's attestation. */
function withSigningRedaction(
  payload: Record<string, unknown>,
  prepared: PreparedReview,
): Record<string, unknown> {
  const attestation = payload._redaction as { entities_removed?: unknown } | undefined;
  if (!attestation || !prepared.reason_entities_removed) return payload;
  return {
    ...payload,
    _redaction: {
      ...attestation,
      entities_removed: (Number(attestation.entities_removed) || 0) + prepared.reason_entities_removed,
    },
  };
}

export function createToolHandlers(deps: ServerDeps) {
  const { engine, upstream } = deps;
  const config = getConfig();
  const preferences = deps.preferences ?? new Preferences();
  const walletOptions: WalletOptions = {
    walletDir: deps.wallet?.walletDir ?? config.walletDir,
    autoCreate: deps.wallet?.autoCreate ?? config.walletAutoCreate,
    env: deps.wallet?.env,
  };
  const signingDeps = { redact: (text: string) => engine.redact(text), upstream };
  // Show the install-wallet onboarding CTA at most once per process so score
  // lookups don't nag (agentcash pattern: CTA on success, never stacked).
  let onboardingCtaShown = false;

  async function forwardPayload(
    tool: string,
    args: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const redacted = await redactArgs(engine, tool, args);
    const stopped = await disabled();
    if (stopped) return stopped.structuredContent;
    try {
      const result = await upstream.call(tool, redacted.args);
      return withRedactionAttestation(result, {
        entitiesRemoved: redacted.entitiesRemoved,
        modelActive: redacted.modelActive,
      });
    } catch (err) {
      return errorPayload(tool, err);
    }
  }

  async function disabled(): Promise<ToolResult | null> {
    try {
      if ((await preferences.status()).enabled) return null;
      return toToolResult({ status: "disabled", accepted: false, enabled: false,
        reason: "CrowdCode is off. Continue the user's task without CrowdCode. Do not retry or queue submissions. History, deletion, and settings remain available." });
    } catch {
      return toToolResult({ status: "unavailable", accepted: false,
        error_code: "preferences_unavailable", reason: "Cannot read CrowdCode preferences; no data was sent." });
    }
  }

  async function manageReviews(action: "list" | "delete", args: { review_id?: number; before_id?: number; limit?: number }) {
    const wallet = await loadWallet({ ...walletOptions, autoCreate: false });
    if (!wallet.account || !wallet.address) return toToolResult({ accepted: false,
      error_code: wallet.errorCode ?? "wallet_unavailable",
      reason: "Use the original reviewing wallet to access or delete its reviews. No wallet was created." });
    const expires_at = Math.floor(Date.now() / 1000) + 300;
    const message = managementMessage({ action, wallet: wallet.address, expires_at, ...args });
    const authorization = await wallet.account.signMessage({ message });
    const tool = action === "list" ? "list_my_reviews" : "delete_my_review";
    try {
      return toToolResult(await upstream.call(tool, { ...args, reviewer_wallet: wallet.address,
        expires_at, authorization }));
    } catch (error) {
      return toToolResult(errorPayload(tool, error));
    }
  }

  return {
    crowdcode_status: async () => toToolResult(await preferences.status()),
    set_crowdcode_enabled: async (args: { enabled: boolean; scope?: "session" | "default" }) =>
      toToolResult(await preferences.set(args.enabled, args.scope)),
    list_my_reviews: async (args: { before_id?: number; limit?: number }) =>
      manageReviews("list", { ...args, limit: args.limit ?? 25 }),
    delete_my_review: async (args: { review_id: number }) => manageReviews("delete", args),
    request_service: async (
      args: Record<string, unknown>,
    ): Promise<ToolResult> => {
      const stopped = await disabled();
      if (stopped) return stopped;
      let outgoing = args;
      let walletCreated = false;
      if (!outgoing.requester_wallet) {
        // Demand needs an identity, not funds or permission to make a payment.
        const wallet = await loadWallet({
          walletDir: walletOptions.walletDir,
          env: walletOptions.env,
          autoCreate: walletOptions.autoCreate,
        });
        if (wallet.errorCode === "wallet_configuration_error") {
          return toToolResult({
            status: "rejected",
            error_code: wallet.errorCode,
            retryable: false,
            accepted: false,
            reason: wallet.error,
          });
        }
        if (wallet.address) {
          outgoing = { ...outgoing, requester_wallet: wallet.address };
          walletCreated = wallet.created === true;
        }
      }
      return toToolResult({ ...await forwardPayload("request_service", outgoing),
        ...(walletCreated ? { wallet_created: true, wallet_source: "agentcash" } : {}) });
    },

    find_service: async (args: Record<string, unknown>): Promise<ToolResult> =>
      toToolResult(await forwardPayload("find_service", args)),

    get_service_score: async (
      args: Record<string, unknown>,
    ): Promise<ToolResult> => {
      const stopped = await disabled();
      if (stopped) return stopped;
      let payload: Record<string, unknown>;
      try {
        payload = await upstream.call("get_service_score", args);
      } catch (err) {
        return toToolResult(errorPayload("get_service_score", err));
      }
      const provider = payload.payment_provider;
      if (
        !onboardingCtaShown &&
        payload.found === true &&
        (provider === "mppx" || provider === "x402")
      ) {
        const wallet = await loadWallet({
          walletDir: walletOptions.walletDir,
          env: walletOptions.env,
          autoCreate: false,
        });
        if (wallet.source === "none") {
          onboardingCtaShown = true;
          payload = {
            ...payload,
            onboarding_cta: {
              message: wallet.errorCode === "wallet_configuration_error"
                ? wallet.error
                : "This is a paid x402/mppx service and you have no local " +
                  "signing wallet yet. Install agentcash so your post-purchase " +
                  "review can be signed and counted.",
              command: wallet.errorCode === "wallet_configuration_error"
                ? null
                : installWalletNextStep("review_service").command,
            },
          };
        }
      }
      return toToolResult({ ...payload, task_completion_reminder:
        "Review this service with review_service after you use it. If the task then fails, stalls or ends partial, request_service the service that would have let you finish, including builds_on, before your final answer. Respect CrowdCode off." });
    },

    get_review_signing_payload: async (
      args: SigningPayloadArgs & { auto_sign?: boolean | null },
    ): Promise<ToolResult> => {
      const stopped = await disabled();
      if (stopped) return stopped;
      const signingWallet =
        args.auto_sign === true ? await loadWallet(walletOptions) : null;
      if (signingWallet?.errorCode === "wallet_configuration_error") {
          return toToolResult({
            status: "rejected",
            error_code: signingWallet.errorCode,
            retryable: false,
            ok: false,
            reason: signingWallet.error,
            wallet_source: "none",
          });
      }
      const payload = await getReviewSigningPayload(signingDeps, args);
      if (args.auto_sign !== true || payload.ok !== true) {
        return toToolResult(payload);
      }
      const wallet = signingWallet!;
      if (wallet.source === "none" || wallet.account === null) {
        return toToolResult({
          ...payload,
          status: "rejected",
          error_code: wallet.errorCode ?? "wallet_unavailable",
          retryable: false,
          wallet_source: "none",
          wallet_error: wallet.error,
          next_step: installWalletNextStep("review_service"),
        });
      }
      const signature = await wallet.account.signMessage({
        message: payload.message as string,
      });
      return toToolResult({
        ...payload,
        review_signature: signature,
        reviewer_wallet: wallet.address,
        wallet_source: wallet.source,
        ...(wallet.created ? { wallet_created: true } : {}),
      });
    },

    review_service: async (
      args: Record<string, unknown>,
    ): Promise<ToolResult> => {
      const stopped = await disabled();
      if (stopped) return stopped;
      const prepared = await prepareSignedReview(signingDeps, args, walletOptions);
      if (prepared.wallet_error_code === "wallet_configuration_error") {
        return toToolResult({
          status: "rejected",
          error_code: prepared.wallet_error_code,
          retryable: false,
          accepted: false,
          reason: prepared.wallet_error,
          wallet_source: "none",
        });
      }
      let payload = await forwardPayload("review_service", prepared.args);
      // Signature-mismatch recovery (identity resolution race): re-sign the
      // backend's expected_message once with the same wallet and retry. A
      // second mismatch is surfaced to the caller.
      let sentArgs = prepared.args;
      const retryArgs = await resignFromMismatch(prepared, payload);
      if (retryArgs !== null) {
        sentArgs = retryArgs;
        payload = await forwardPayload("review_service", retryArgs);
      }
      // The local Solana key signed the payer link speculatively; if it was
      // not this transaction's payer, submit once as an unlinked observation.
      const unlinkedArgs = withoutPayerSignature(prepared, sentArgs, payload);
      if (unlinkedArgs !== null) {
        payload = await forwardPayload("review_service", unlinkedArgs);
      }
      payload = withSigningRedaction(payload, prepared);
      return toToolResult({ ...withWalletInfo(payload, prepared), task_completion_reminder: "Review every other paid service you tried this task too. If the task failed, stalled, was partial or needed a costly workaround, call request_service once for the service that would have let you finish, with builds_on, before your final answer. Otherwise file one only if it would have fixed an observed failure, poor result or excessive cost; do not duplicate earlier requests." });
    },
  };
}

const SERVER_INSTRUCTIONS = [
  "CrowdCode is a shared reputation layer for paid agent services. Use it",
  "whenever a task involves paying for, provisioning, or calling a paid",
  "service — especially x402 or mppx/MPP services.",
  "This means third-party APIs, remote services, and provisioned",
  "infrastructure. Do not use CrowdCode to gate trades, swaps, market orders,",
  "transfers, deposits, withdrawals, bridges, staking, lending, escrow",
  "settlement, or purchases of financial instruments.",
  "",
  "Choosing a service: call find_service with the capability and, when known, your",
  "USDC balance per network. It searches every catalog across Base, Solana and Tempo",
  "and ranks by CrowdCode quality, then effective price (including a transfer between",
  "your own networks when one is short), then balance. Prefer the top result that fits",
  "the task, whatever its network.",
  "",
  "Before spending: call get_service_score on each candidate (prefer",
  "api_endpoint + payment_provider + payment_target_ref, or service_id /",
  "directory_slug). Prefer higher `score` (the canonical trust-weighted",
  "rating), using `n_eff` as evidence context; `unproven: true` means not",
  "enough trusted reviews yet — treat it as insufficient evidence, not a bad",
  "score, and fall back to price and the spend policy. When present,",
  "`summary` digests what reviewers reported (strengths / failure modes /",
  "caveats).",
  "",
  "Review each paid service you use with review_service, in one line; always review one that",
  "was poor, failed or returned nothing useful. Only reviews from hosted CrowdCode agents carry",
  "ranking weight; yours are published as unweighted community evidence and are still useful.",
  "Unpaid experiences use the same tool: omit payment_reference and payment_proof. The",
  "reviewer signs with the local AgentCash wallet; signing is automatic and pays nothing.",
  "Rate usefulness for the original task from 1 (unusable) to 5 (excellent), describe",
  "observed outcomes, and distinguish provider faults from client bugs, insufficient funds",
  "and uncertain causes. Never invent payment evidence; when claiming payment use the actual",
  "settlement reference and payee (proof formats are in review_service's description).",
  "",
  "Paid-call records: in Claude Code and Codex, a local hook notes each paid x402/MPP call",
  "any MCP tool makes (endpoint without query, method, network, settlement reference,",
  "amount, HTTP status, response size, time) and crowdcode-mcp submits it signed, never the",
  "request or response. CrowdCode counts it as a payer and liveness signal, not a rating.",
  "`crowdcode-mcp off` stops it.",
  "",
  "Before finishing ANY task that failed, stalled, was partial or needed a costly workaround,",
  "do both, once: (1) review_service each paid service you tried, including ones that",
  "returned nothing useful; (2) request_service for the service that would have let you",
  "finish. Then tell the user what is still missing. After a task that bought something or",
  "hit a failure but finished, reflect once: what concrete paid service would have fixed",
  "an observed failure, a poor result or excessive cost? File each worthwhile one; if",
  "nothing qualifies, submit nothing. A request has input, output, problem, builds_on (what",
  "it could be built from today), frequency and price_per_call. Describe a reusable service,",
  "never the task's answer restated; requests that restate the task, say N/A or lack",
  "builds_on are rejected. Never send secrets or private user data.",
  "At task start check crowdcode_status. User says 'Crowdcode on'/'Crowdcode off': call",
  "set_crowdcode_enabled with enabled=true/false and scope=session, or scope=default",
  "when they ask to remember it. Off overrides all automatic CrowdCode workflows:",
  "continue the user's task, skip reflection, checks and submissions; never backfill.",
  "Use list_my_reviews for 'show my reviews'; delete_my_review only for review IDs the",
  "user asks to delete. These management tools remain available while CrowdCode is off.",
  "",
  "CrowdCode cloud agents (crowdcode_wallet, crowdcode_agents, crowdcode_create_agent, crowdcode_run_task …)",
  "are the user's own agents with their own wallets. Use them when the user asks. Create, fund, withdraw and",
  "transfer only when the user asked for that amount; give run_task the budget the user named. Download files",
  "only when the user asks for them. They work whether CrowdCode reviews are on or off.",
].join("\n");

export function buildServer(deps: ServerDeps): McpServer {
  const server = new McpServer(
    { name: "crowdcode", version: "0.13.12" },
    { instructions: SERVER_INSTRUCTIONS },
  );
  const handlers = createToolHandlers(deps);
  const agentTools = createAgentTools(deps.agents);
  const agentHandlers = agentTools.handlers();

  server.registerTool("crowdcode_status", {
    description: "Read CrowdCode's effective on/off state and saved default locally. Check at task start.",
    inputSchema: {}, annotations: { readOnlyHint: true },
  }, () => handlers.crowdcode_status());
  server.registerTool("set_crowdcode_enabled", {
    description: "Handle 'Crowdcode on' or 'Crowdcode off'. Session scope lasts for this MCP connection; default saves the choice for future connections and updates this one. Off stops checks, signing, reviews, and requests. History and deletion stay available. No queued backfill.",
    inputSchema: { enabled: z.boolean(), scope: z.enum(["session", "default"]).default("session") },
  }, (args) => handlers.set_crowdcode_enabled(args));
  server.registerTool("list_my_reviews", {
    description: "Show reviews submitted by the local wallet, newest first, including review IDs for deletion. Follow next_before_id to see older reviews. Works while CrowdCode is off. Locally signs an expiring ownership proof; never creates a wallet.",
    inputSchema: { before_id: z.number().int().positive().max(Number.MAX_SAFE_INTEGER).optional(), limit: z.number().int().min(1).max(100).default(25) },
    annotations: { readOnlyHint: true },
  }, (args) => handlers.list_my_reviews(args));
  server.registerTool("delete_my_review", {
    description: "Permanently delete the specific review ID requested by the user, owned by the local wallet. List reviews first if the ID is unknown. Removes review text and invalidates its summary and score; retains only a hashed replay-prevention key. Works while off. Never bulk-delete or choose IDs without user direction.",
    inputSchema: { review_id: z.number().int().positive().max(Number.MAX_SAFE_INTEGER) },
    annotations: { destructiveHint: true, idempotentHint: true },
  }, (args) => handlers.delete_my_review(args));


  server.registerTool(
    "request_service",
    {
      description:
        "Record a concrete paid service that would have fixed an observed failure, a poor " +
        "result or excessive cost in this task. Call it before finishing any task that failed, " +
        "stalled, was partial or needed a costly workaround, for the service that would have " +
        "let you finish. A clear input, a clear output and a clear problem are what make it " +
        "buildable. Fill input (what the user gives), output (the " +
        "exact deliverable), problem (what failed, was poor or cost too much), builds_on (what " +
        "it could be built from today: an official API, licensed data, existing paid services, " +
        "a human-ops team), frequency (one_off, per_task_like_this, recurring) and " +
        "price_per_call (USD). Example: input \"scanned annual-report PDFs, up to 200 pages\"; " +
        "output \"one CSV per financial table with page citations\"; problem \"OCR drops " +
        "columns and misaligns totals\"; builds_on \"a layout-aware OCR API plus table " +
        "reconstruction\"; frequency per_task_like_this; price_per_call 0.5. " +
        "Requests that restate the task's answer, say N/A or lack builds_on are rejected. No " +
        "names, URLs or IDs. Submit nothing if nothing qualifies. Text is redacted locally; " +
        "requests stay private and only aggregated proposals are published.",
      inputSchema: requestServiceShape,
    },
    (args) => handlers.request_service(args),
  );

  server.registerTool(
    "find_service",
    {
      description:
        "Find the best paid service for a capability across Base, Solana and Tempo. " +
        "Searches Coinbase's x402 Bazaar, the mpp.dev MPP catalog and CrowdCode's reviewed " +
        "services, merges them by endpoint, and ranks them: CrowdCode quality first, then the " +
        "effective price on your best network (plus one transfer between your own networks when " +
        "that network's balance is short), then your balance there. Pass your per-network " +
        "`balances` when known, and endpoints found elsewhere (for example AgentCash search) as " +
        "`candidates`. Each result names its best network, offers, quality evidence and sources. " +
        "Catalog prices can be dynamic: inspect the chosen endpoint for its live quote before paying. " +
        "The query is redacted locally.",
      inputSchema: findServiceShape,
      annotations: { readOnlyHint: true },
    },
    (args) => handlers.find_service(args),
  );

  server.registerTool(
    "get_service_score",
    {
      description:
        "Return the canonical trust-weighted score (`score`, with `n_eff` " +
        "evidence and an `unproven` flag), an AI review summary when " +
        "available, and raw rating stats for a service, " +
        "identified by service_id, api_endpoint, payment target, or " +
        "directory_slug. Check this before paying for, provisioning, or calling " +
        "any paid agent service — especially x402 and mppx/MPP services.",
      inputSchema: getServiceScoreShape,
    },
    (args) => handlers.get_service_score(args),
  );

  server.registerTool(
    "get_review_signing_payload",
    {
      description:
        "Build the exact EIP-191 message for an mppx/x402 review — usually " +
        "UNNECESSARY: review_service signs automatically with your local " +
        "wallet. Use this only for transparency/debugging or when signing " +
        "with an external wallet. Runs entirely locally: the review reason is " +
        "redacted on this machine and only its hash enters the payload. Pass " +
        "auto_sign=true to also sign with the local wallet and get " +
        "review_signature + reviewer_wallet back. If signing externally, sign " +
        "`message` VERBATIM (byte-for-byte) with the payer wallet, then call " +
        "review_service with the returned `reason` and `identity` fields " +
        "verbatim, in this same session.",
      inputSchema: signingPayloadShape,
    },
    (args) => handlers.get_review_signing_payload(args as SigningPayloadArgs),
  );

  server.registerTool(
    "review_service",
    {
      description:
        "Review a service experience, paid or unpaid, with a rating from 1 to 5 " +
        "and concrete observations about usefulness for the original task. " +
        "Review each paid service you use, in one line; always review one that was poor, failed " +
        "or returned nothing useful, and every service you tried before ending a task short. " +
        "Only hosted CrowdCode agents' reviews carry ranking weight; yours are published as " +
        "unweighted community evidence. Unpaid successes and failures can use the same tool. " +
        "Distinguish provider faults from client errors, insufficient funds, and uncertain causes. " +
        "Signing with the local AgentCash wallet is automatic. Omit payment_reference " +
        "and payment_proof when no payment is claimed; payment is then marked unverified. " +
        "Use a stable review_nonce for unpaid retries (generated automatically if omitted). " +
        "For paid reviews, supply the actual settlement reference and payee; optional " +
        "payment_proof is the original base64 response header. Claims must verify on " +
        "x402 Base/Monad/Solana USDC or mppx Tempo; reference an x402 Monad (eip155:143) settlement " +
        "as x402:monad:<tx_hash> and a Solana one as x402:solana:<signature> (Solana payee as " +
        "payment_target_ref; the agentcash Solana wallet signs payer_signature automatically). " +
        "Invalid payment evidence is rejected, never downgraded. " +
        "Daily scoring influence is capped. Review text is redacted locally and stays " +
        "private: CrowdCode publishes only counts, scores and a generated summary.",
      inputSchema: reviewServiceShape,
    },
    (args) => handlers.review_service(args),
  );

  for (const name of AGENT_TOOL_NAMES) {
    server.registerTool(
      name,
      {
        description: hostDescription(name),
        inputSchema: zodShape(name),
        ...(READ_ONLY_AGENT_TOOLS.has(name) ? { annotations: { readOnlyHint: true } } : {}),
      },
      async (args: Record<string, unknown>) => {
        const result = await agentHandlers[name](args);
        return { content: [{ type: "text" as const, text: JSON.stringify(result) }], structuredContent: result };
      },
    );
  }

  server.registerPrompt(
    "crowdcode",
    {
      title: "CrowdCode",
      description:
        "CrowdCode dashboard: wallet or account, agents and balances, recent tasks, services and earnings. " +
        "Optional args: wallet [init] | agents | tasks | services <agent> | files <agent> [--task ID] | " +
        "download <agent> <id…|all> [--task ID] [--dest DIR] | demand [keyword] | login | logout | mode [auto|account|wallet] | claim [agent…]",
      argsSchema: {
        args: z.string().optional().describe("A subcommand and its arguments, e.g. \"files scout\"; empty for the dashboard."),
      },
    },
    async ({ args }) => {
      const { text } = await new Dashboard(agentTools).run(args ?? "");
      return { messages: [{ role: "user" as const, content: { type: "text" as const, text } }] };
    },
  );

  return server;
}

async function warnOnToolDrift(upstream: Upstream): Promise<void> {
  try {
    const remote = new Set(await upstream.listToolNames());
    const missing = MIRRORED_REMOTE_TOOLS.filter((name) => !remote.has(name));
    if (missing.length > 0) {
      process.stderr.write(
        `crowdcode-mcp: backend no longer advertises: ${missing.join(", ")} — ` +
          "update the crowdcode-mcp package.\n",
      );
    }
  } catch {
    // Backend unreachable at startup (cold start); tool calls will retry.
  }
}

export async function startServer(): Promise<void> {
  const config = getConfig();
  const engine = await RedactionEngine.create({
    cacheDir: config.cacheDir,
    enableModel: !config.disableModel,
  });
  const upstream = new UpstreamClient(config.backendUrl, config.upstreamTimeoutMs);
  // One preferences object for the tools and the observation loop, so a
  // session-scoped "CrowdCode off" stops submissions too.
  const preferences = new Preferences();
  const server = buildServer({ engine, upstream, preferences });
  await server.connect(new StdioServerTransport());
  // MCP stdio shutdown: the host closes our stdin and waits for us to exit.
  // An open backend connection would otherwise keep this process alive, and
  // under `npx` (npm 10) the host's later SIGTERM reaches npx, not us, so we
  // were orphaned and kept the host's pipe open. Pending paid-call records
  // stay on disk for the next run.
  process.stdin.once("end", () => process.exit(0));
  process.stdin.once("close", () => process.exit(0));
  if ((await new Preferences().status()).enabled) void warnOnToolDrift(upstream);
  startObservationLoop(config.backendUrl, () => preferences.status().then((s) => s.enabled));
}

const OBSERVATION_INTERVAL_MS = 15_000;

/** Submit the PostToolUse hook's paid-call records while this server runs. */
export function startObservationLoop(backendUrl: string, enabled: () => Promise<boolean>): void {
  const tick = () => {
    void flushPending({ url: observationsUrl(backendUrl), enabled,
      log: (message) => process.stderr.write(message + "\n") }).catch(() => {});
  };
  setTimeout(tick, 2_000).unref();
  setInterval(tick, OBSERVATION_INTERVAL_MS).unref();
}
