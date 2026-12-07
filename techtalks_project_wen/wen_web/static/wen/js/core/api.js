// All network calls from the frontend go through here.
import { config, csrfToken } from "./config.js";

export class ApiError extends Error {
  constructor(status, code) {
    super(code || `HTTP ${status}`);
    this.status = status;
    this.code = code;
  }
}

export const RESOLVE_TIMEOUT_MS = 30000;

/**
 * POST JSON without ever blocking the page.
 * signal: an AbortSignal to cancel (error code "cancelled").
 * timeoutMs: give up after this long (error code "timeout").
 */
async function postJson(url, body, { signal, timeoutMs = RESOLVE_TIMEOUT_MS } = {}) {
  const controller = new AbortController();
  let reason = "";
  const cancel = () => { reason = "cancelled"; controller.abort(); };
  if (signal) {
    if (signal.aborted) throw new ApiError(0, "cancelled");
    signal.addEventListener("abort", cancel, { once: true });
  }
  const timer = setTimeout(() => { reason = "timeout"; controller.abort(); }, timeoutMs);
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken(), Accept: "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
  } catch {
    throw new ApiError(0, reason || "network");
  } finally {
    clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", cancel);
  }
  let data = null;
  try { data = await response.json(); } catch { /* empty body */ }
  if (!response.ok) throw new ApiError(response.status, data && data.error);
  return data;
}

/**
 * Resolve a free-text description: NER landmarks, the primary landmark and map candidates.
 * Pass { signal } to be able to cancel it.
 */
export function resolveDescription(text, options = {}) {
  return postJson(config.resolveUrl, { text }, options);
}
