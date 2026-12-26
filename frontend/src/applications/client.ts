/**
 * M07B application workspace HTTP client (task 12, ADR 0010).
 *
 * Implements the frozen `ApplicationClient` port from `contracts.ts` against
 * the relative JSON routes owned by task 06 (registered by task 13):
 *
 *   GET  /career-profile                     -> CareerProfile
 *   PUT  /career-profile                     -> CareerProfile
 *   GET  /applications/entry/{handle}        -> EntryContext   (no-store read)
 *   GET  /applications?status&limit&offset   -> ApplicationList
 *   POST /applications                       -> ApplicationDetail
 *   GET  /applications/{id}                  -> ApplicationDetail
 *   PUT  /applications/{id}                  -> ApplicationDetail
 *   POST /applications/{id}/status           -> ApplicationDetail
 *   POST /applications/{id}/delete           -> DeleteResult
 *
 * The client reuses the shell's `requestJson` helper (exported from
 * `../api`) so every request keeps the existing semantics: `cache:
 * "no-store"`, `redirect: "error"`, the bounded timeout, the generation
 * counter behind Shell privacy invalidation, and the apiAvailability
 * no-store error signaling (a 503 `unavailable` or a network failure
 * conceals the shell; a 503 `writer_busy` does not, because reads remain
 * available). The helper also recognizes the M07B error envelope
 * (`{ error, message }` at the top level) in addition to the FastAPI
 * `detail` shape.
 *
 * Guarantees owned here:
 * - Every mutation preflights the ACTUAL serialized UTF-8 bytes against
 *   MAX_REQUEST_BYTES (16 KiB) before sending; an oversized body throws
 *   `ApplicationClientError` with code `body_too_large` and nothing is
 *   sent, so unsent edits stay with the caller.
 * - Errors are converted to `ApplicationClientError` carrying a frozen
 *   `ApplicationErrorCode`. A well-behaved server always sends the frozen
 *   envelope; the status-based fallback only covers guards/proxies that
 *   answer outside the envelope.
 * - No method accepts catalog fields for identity, availability or display
 *   text; `basis` tokens are passed through opaque, never interpreted.
 * - Nothing is persisted to URLs beyond the frozen route shape (local
 *   numeric IDs only), browser storage, or logs.
 */

import { ApiError, requestJson } from "../api";
import {
  ApplicationClientError,
  MAX_LIST_LIMIT,
  MAX_REQUEST_BYTES,
  type ApplicationClient,
  type ApplicationErrorCode,
  type ApplicationList,
  type ApplicationListQuery,
  type CareerProfile,
  type CareerProfilePut,
  type CreateApplicationRequest,
  type DeleteApplicationRequest,
  type DeleteResult,
  type EntryContext,
  type ApplicationDetail,
  type StatusTransitionRequest,
  type UpdateApplicationRequest,
} from "./contracts";

const ERROR_CODES: ReadonlySet<string> = new Set<ApplicationErrorCode>([
  "not_found",
  "stale_revision",
  "stale_target",
  "stale_basis",
  "invalid_transition",
  "conflict",
  "ambiguous_target",
  "writer_busy",
  "unavailable",
  "validation_error",
  "body_too_large",
]);

/** Static message for a client-side byte-budget preflight failure. Never
 *  echoes the rejected content. */
const BODY_TOO_LARGE_MESSAGE =
  "This change is too large to save in one write (16 KiB UTF-8 limit). Trim the text and retry; your edits are kept.";

/** Fallback code when a response arrives outside the frozen envelope
 *  (host guard, proxy, or network failure). A task-06 server always sends
 *  the envelope, so this only shapes honest error display. */
function fallbackCode(status: number): ApplicationErrorCode {
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  if (status === 413) return "body_too_large";
  if (status === 422) return "validation_error";
  return "unavailable";
}

function toApplicationError(error: unknown): ApplicationClientError {
  if (error instanceof ApplicationClientError) return error;
  if (error instanceof ApiError) {
    const code =
      error.code != null && ERROR_CODES.has(error.code)
        ? (error.code as ApplicationErrorCode)
        : fallbackCode(error.status);
    return new ApplicationClientError(error.status, code, error.message);
  }
  // Network failure, timeout or aborted request: infrastructure unavailable.
  return new ApplicationClientError(
    0,
    "unavailable",
    "The request could not be completed. Check the connection and retry.",
  );
}

/** Serialize and preflight the actual UTF-8 byte length of the body. */
function encodeBody(body: unknown): string {
  const serialized = JSON.stringify(body);
  if (typeof serialized !== "string") {
    throw new ApplicationClientError(422, "validation_error", "The request body could not be serialized.");
  }
  const bytes = new TextEncoder().encode(serialized).length;
  if (bytes > MAX_REQUEST_BYTES) {
    throw new ApplicationClientError(413, "body_too_large", BODY_TOO_LARGE_MESSAGE);
  }
  return serialized;
}

function requireLocalId(value: number, what: string): number {
  if (!Number.isInteger(value) || value < 1) {
    throw new ApplicationClientError(422, "validation_error", `A valid local ${what} is required.`);
  }
  return value;
}

export function createApplicationClient(): ApplicationClient {
  const read = async <T>(path: string): Promise<T> => {
    try {
      return await requestJson<T>(path);
    } catch (error) {
      throw toApplicationError(error);
    }
  };

  const mutate = async <T>(path: string, method: "PUT" | "POST", body: unknown): Promise<T> => {
    // Preflight BEFORE sending: an oversized body never leaves the client.
    const serialized = encodeBody(body);
    try {
      return await requestJson<T>(path, {
        method,
        headers: { "Content-Type": "application/json" },
        body: serialized,
      });
    } catch (error) {
      throw toApplicationError(error);
    }
  };

  return {
    getProfile: async () => read<CareerProfile>("/career-profile"),

    putProfile: async (body: CareerProfilePut) =>
      mutate<CareerProfile>("/career-profile", "PUT", body),

    getEntryContext: async (handle: number) =>
      read<EntryContext>(`/applications/entry/${requireLocalId(handle, "handle")}`),

    listApplications: async (query: ApplicationListQuery) => {
      const p = new URLSearchParams();
      if (query.status != null) p.set("status", query.status);
      const limit = Math.min(Math.max(Math.trunc(query.limit ?? 20), 1), MAX_LIST_LIMIT);
      const offset = Math.max(Math.trunc(query.offset ?? 0), 0);
      p.set("limit", String(limit));
      p.set("offset", String(offset));
      return read<ApplicationList>(`/applications?${p.toString()}`);
    },

    createOrResume: async (body: CreateApplicationRequest) =>
      mutate<ApplicationDetail>("/applications", "POST", {
        target_handle: requireLocalId(body.target_handle, "handle"),
        basis: body.basis,
      }),

    getApplication: async (id: number) =>
      read<ApplicationDetail>(`/applications/${requireLocalId(id, "application id")}`),

    updateApplication: async (id: number, body: UpdateApplicationRequest) =>
      mutate<ApplicationDetail>(
        `/applications/${requireLocalId(id, "application id")}`,
        "PUT",
        body,
      ),

    transitionStatus: async (id: number, body: StatusTransitionRequest) =>
      mutate<ApplicationDetail>(
        `/applications/${requireLocalId(id, "application id")}/status`,
        "POST",
        body,
      ),

    deleteApplication: async (id: number, body: DeleteApplicationRequest) =>
      mutate<DeleteResult>(
        `/applications/${requireLocalId(id, "application id")}/delete`,
        "POST",
        body,
      ),
  };
}
