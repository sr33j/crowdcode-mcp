/**
 * Transparent in-process signing for review_service.
 *
 * For mppx/x402 reviews where the caller did not supply review_signature,
 * this builds the canonical message (identity-merge + local redaction via
 * getReviewSigningPayload), signs it with the local agentcash wallet, and
 * augments the outgoing arguments — so an agent can call review_service
 * end-to-end with no external signing step. A
 * caller-supplied signature always wins.
 *
 * The signature covers the REDACTED reason; the redaction engine memoizes,
 * so the later per-forward redaction pass produces the byte-identical string
 * the backend hashes when rebuilding the payload.
 */

import { randomUUID } from "node:crypto";
import {
  buildIdentity,
  normalizePaymentProvider,
  type ServiceIdentity,
} from "../canonical/identity.js";
import { canonicalReviewPayload } from "../canonical/payload.js";
import { payerLinkMessage, solanaReferenceSignature } from "../canonical/solana.js";
import { x402PaymentReference, x402ProofPayer } from "../canonical/x402.js";
import {
  loadSolanaWallet,
  loadWallet,
  type LoadedWallet,
  type SolanaWallet,
  type WalletSource,
} from "../wallet.js";
import { getReviewSigningPayload, type SigningDeps } from "./signing-payload.js";

export const AGENTCASH_INSTALL_COMMAND =
  "claude mcp add --scope user agentcash -- npx -y agentcash@latest";

export interface NextStep {
  action: string;
  summary: string;
  command: string | null;
  link: string | null;
  retry: { tool: string; after_seconds: number | null; with: Record<string, unknown> } | null;
}

export function installWalletNextStep(retryTool: string): NextStep {
  return {
    action: "install_wallet",
    summary:
      "No local signing wallet found. Install agentcash so crowdcode-mcp can " +
      "sign automatically, then retry " +
      retryTool +
      ".",
    command: AGENTCASH_INSTALL_COMMAND,
    link: null,
    retry: { tool: retryTool, after_seconds: null, with: {} },
  };
}

export interface WalletOptions {
  walletDir?: string;
  autoCreate: boolean;
  env?: NodeJS.ProcessEnv;
}

export interface PreparedReview {
  args: Record<string, unknown>;
  /** Set when local signing was attempted (mppx/x402, no caller signature). */
  wallet_source?: WalletSource;
  wallet_created?: boolean;
  wallet_error?: string;
  wallet_error_code?: string;
  next_step?: NextStep;
  /** Wallet used for signing — kept so a signature-mismatch retry can re-sign. */
  wallet?: LoadedWallet;
  /** Locally constrained review fields used to validate any retry message. */
  signed_payload?: {
    identity: ServiceIdentity;
    rating: number;
    reason: string;
    payment_reference?: string | null;
    review_nonce?: string | null;
  };
  signed: boolean;
  /**
   * Local agentcash Solana wallet that signed payer_signature for an x402
   * Solana review. Signing is speculative (the backend, not the client,
   * reads the transaction's payer), so a payer_signature_invalid rejection
   * is retried once without it, as an unlinked observation.
   */
  payer_wallet?: SolanaWallet;
  /**
   * Entities removed from `reason` when it was redacted for the signed
   * payload. The forwarding pass sees the placeholders and finds none, so the
   * attestation adds these back.
   */
  reason_entities_removed?: number;
}

function isMachineProvider(value: unknown): boolean {
  if (typeof value !== "string") return false;
  try {
    const provider = normalizePaymentProvider(value);
    return provider === "mppx" || provider === "x402";
  } catch {
    // Unknown provider: forward as-is and let the backend produce its error.
    return false;
  }
}

function mayBeX402(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  try {
    const provider = normalizePaymentProvider(String(value));
    return provider === null || provider === "x402";
  } catch {
    return false;
  }
}

export async function prepareSignedReview(
  deps: SigningDeps,
  args: Record<string, unknown>,
  wallet: WalletOptions,
): Promise<PreparedReview> {
  if (args.review_signature || (args.payment_reference != null && args.payment_provider && !isMachineProvider(args.payment_provider))) {
    return { args, signed: false };
  }

  // Sign the chain-qualified reference (x402:monad:<tx>) for x402 receipts
  // settled off Base, so the reference alone tells the backend which chain
  // to verify on.
  if (args.payment_proof != null && mayBeX402(args.payment_provider)) {
    const reference = x402PaymentReference(
      args.payment_reference as string | null | undefined,
      args.payment_proof,
    );
    if (reference !== args.payment_reference) args = { ...args, payment_reference: reference };
  }

  if (args.payment_reference == null) {
    args = { ...args, review_nonce: args.review_nonce ?? randomUUID() };
  }

  const loaded = await loadWallet({
    walletDir: wallet.walletDir,
    autoCreate: wallet.autoCreate,
    env: wallet.env,
  });
  if (loaded.source === "none" || loaded.account === null) {
    return {
      args,
      signed: false,
      wallet_source: "none",
      wallet_error: loaded.error,
      wallet_error_code: loaded.errorCode,
      next_step: installWalletNextStep("review_service"),
    };
  }

  const payload = await getReviewSigningPayload(deps, {
    rating: args.rating as number,
    reason: String(args.reason ?? ""),
    payment_reference: args.payment_reference as string | null | undefined,
    review_nonce: args.review_nonce as string | null | undefined,
    service_id: args.service_id as string | null | undefined,
    api_endpoint: args.api_endpoint as string | null | undefined,
    payment_provider: args.payment_provider as string | null | undefined,
    payment_target_ref: args.payment_target_ref as string | null | undefined,
    directory_slug: args.directory_slug as string | null | undefined,
  });
  if (payload.ok !== true || typeof payload.message !== "string") {
    // Forward unsigned; the backend rejection (plus its next_step) is more
    // actionable than failing locally with a half-built payload.
    return {
      args,
      signed: false,
      wallet_source: loaded.source,
      wallet_created: loaded.created,
      wallet_error: `could not build the signing payload locally: ${String(
        payload.reason ?? "unknown error",
      )}`,
    };
  }

  const signature = await loaded.account.signMessage({
    message: payload.message,
  });
  const identity = buildIdentity(
    payload.identity as Parameters<typeof buildIdentity>[0],
  );
  const signedReason = String(payload.reason);
  const payer =
    args.payer_signature == null && identity.payment_provider === "x402" &&
    solanaReferenceSignature(args.payment_reference) !== null
      ? await solanaPayer(wallet.walletDir, args.payment_proof)
      : null;
  return {
    args: {
      ...args,
      ...(payer && loaded.address
        ? { payer_signature: payer.sign(payerLinkMessage(loaded.address, payload.message)) }
        : {}),
      // Pass the resolved identity verbatim so the backend rebuilds the exact
      // payload that was just signed.
      service_id: identity.service_id,
      api_endpoint: identity.api_endpoint,
      payment_provider: identity.payment_provider,
      payment_target_ref: identity.payment_target_ref,
      directory_slug: identity.directory_slug,
      reason: signedReason,
      reviewer_wallet: loaded.address,
      review_signature: signature,
      signature_scheme: "eip191",
    },
    signed: true,
    wallet_source: loaded.source,
    wallet_created: loaded.created,
    wallet: loaded,
    ...(payer ? { payer_wallet: payer } : {}),
    reason_entities_removed: Number((payload._redaction as { entities_removed?: unknown } | undefined)?.entities_removed) || 0,
    signed_payload: {
      identity,
      rating: args.rating as number,
      reason: signedReason,
      payment_reference: args.payment_reference as string | null | undefined,
    review_nonce: args.review_nonce as string | null | undefined,
    },
  };
}

/**
 * The local Solana wallet, unless the proof names a different payer (then the
 * local key did not pay and its signature could only be rejected).
 */
async function solanaPayer(walletDir: string | undefined, proof: unknown): Promise<SolanaWallet | null> {
  const wallet = await loadSolanaWallet(walletDir);
  const named = x402ProofPayer(proof);
  return wallet && (named === null || named === wallet.address) ? wallet : null;
}

/** Retry args for an unlinked Solana observation after a payer_signature rejection. */
export function withoutPayerSignature(
  prepared: PreparedReview,
  args: Record<string, unknown>,
  response: Record<string, unknown>,
): Record<string, unknown> | null {
  if (!prepared.payer_wallet || response.error_code !== "payer_signature_invalid") return null;
  const { payer_signature: _dropped, ...rest } = args;
  return rest;
}

const SIGNED_IDENTITY_FIELDS = [
  "service_id",
  "api_endpoint",
  "payment_provider",
  "payment_target_ref",
  "directory_slug",
] as const;

function resolvedIdentity(value: unknown): ServiceIdentity | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  const record = value as Record<string, unknown>;
  for (const field of SIGNED_IDENTITY_FIELDS) {
    if (!(field in record)) return null;
    if (record[field] !== null && typeof record[field] !== "string") return null;
  }
  try {
    return buildIdentity(record as Parameters<typeof buildIdentity>[0]);
  } catch {
    return null;
  }
}

function preservesSignedIdentity(
  signed: ServiceIdentity,
  resolved: ServiceIdentity,
): boolean {
  return SIGNED_IDENTITY_FIELDS.every(
    (field) => signed[field] === null || signed[field] === resolved[field],
  );
}

/**
 * Handle the backend's signature-mismatch recovery contract: re-sign the
 * returned message only after reconstructing the constrained CrowdCode review
 * payload locally. Arbitrary server-provided text is never signed.
 */
export async function resignFromMismatch(
  prepared: PreparedReview,
  response: Record<string, unknown>,
): Promise<Record<string, unknown> | null> {
  if (!prepared.signed || !prepared.wallet?.account) return null;
  if (!prepared.signed_payload) return null;
  if (response.accepted !== false) return null;
  if (typeof response.expected_message !== "string") return null;

  const identity = resolvedIdentity(response.resolved_identity);
  if (identity === null) return null;
  if (!preservesSignedIdentity(prepared.signed_payload.identity, identity)) {
    return null;
  }
  const message = canonicalReviewPayload({
    identity,
    rating: prepared.signed_payload.rating,
    reason: prepared.signed_payload.reason,
    paymentReference: prepared.signed_payload.payment_reference,
    reviewNonce: prepared.signed_payload.review_nonce,
  });
  if (message !== response.expected_message) return null;

  const signature = await prepared.wallet.account.signMessage({
    message,
  });
  const address = prepared.wallet.address;
  return {
    ...prepared.args,
    ...(prepared.payer_wallet && address
      ? { payer_signature: prepared.payer_wallet.sign(payerLinkMessage(address, message)) }
      : {}),
    service_id: identity.service_id,
    api_endpoint: identity.api_endpoint,
    payment_provider: identity.payment_provider,
    payment_target_ref: identity.payment_target_ref,
    directory_slug: identity.directory_slug,
    reason: prepared.signed_payload.reason,
    review_signature: signature,
  };
}
