// All network calls from the frontend go through here.
import { config, csrfToken } from "./config.js";

export class ApiError extends Error {
  constructor(status, code) {
    super(code || `HTTP ${status}`);
    this.status = status;
    this.code = code;
  }
}

export const REQUEST_TIMEOUT_MS = 15000;  // one HTTP request
export const RESOLVE_TIMEOUT_MS = 60000;  // a whole resolve, however many polls it takes
const MAX_POLL_GAP_MS = 2000;
const POLL_RETRIES = 2;                    // network blips tolerated in a row while polling

/**
 * POST JSON without ever blocking the page.
 * signal: an AbortSignal to cancel (error code "cancelled").
 * timeoutMs: give up after this long (error code "timeout").
 */
async function postJson(url, body, { signal, timeoutMs = REQUEST_TIMEOUT_MS } = {}) {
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

/** Wait ``ms``, or reject with code "cancelled" as soon as ``signal`` aborts. */
function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) { reject(new ApiError(0, "cancelled")); return; }
    const onAbort = () => { clearTimeout(timer); reject(new ApiError(0, "cancelled")); };
    const timer = setTimeout(() => {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Resolve a free-text description: NER landmarks, the primary landmark and map candidates.
 *
 * The NER model can take seconds, so the server runs it as a background job: this starts
 * the job, then asks for its state until it is done. Nothing blocks the page meanwhile.
 * options.signal:   an AbortSignal to cancel (error code "cancelled").
 * options.onStatus: called with "queued" or "running" while the job is in progress.
 * Rejects with ApiError code "timeout" after RESOLVE_TIMEOUT_MS.
 */
export async function resolveDescription(text, { signal, onStatus, timeoutMs = RESOLVE_TIMEOUT_MS } = {}) {
  const deadline = Date.now() + timeoutMs;
  let reply = await postJson(config.resolveJobUrl, { text }, { signal });
  const job = reply.job;
  let gap = reply.poll_after_ms || 400;
  let failures = 0;
  while (reply.status !== "done") {
    if (onStatus) onStatus(reply.status);
    if (Date.now() + gap > deadline) throw new ApiError(0, "timeout");
    await wait(gap, signal);
    try {
      reply = await postJson(config.resolveJobStatusUrl, { job }, { signal });
      failures = 0;
    } catch (err) {
      // A dropped poll is not a failed job: try again a couple of times before giving up.
      if (!(err instanceof ApiError) || err.code !== "network" || ++failures > POLL_RETRIES) throw err;
    }
    gap = Math.min(Math.round(gap * 1.5), MAX_POLL_GAP_MS);
  }
  return reply.result;
}
