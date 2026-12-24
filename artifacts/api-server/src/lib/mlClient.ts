/**
 * Single place for talking to the Python ML service.
 *
 * ML_SERVICE_URL  where the ML service runs (default http://localhost:8000)
 * ML_SERVICE_KEY  shared secret sent as X-ML-Key; the ML service rejects requests without it
 */
import crypto from "crypto";

export const ML_SERVICE_URL = (process.env.ML_SERVICE_URL || "http://localhost:8000").replace(/\/$/, "");
const ML_SERVICE_KEY = process.env.ML_SERVICE_KEY || "";

export function mlHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return {
    "Content-Type": "application/json",
    ...(ML_SERVICE_KEY ? { "X-ML-Key": ML_SERVICE_KEY } : {}),
    ...extra,
  };
}

export function mlFetch(path: string, init: RequestInit = {}): Promise<Response> {
  return fetch(`${ML_SERVICE_URL}${path}`, {
    ...init,
    headers: { ...mlHeaders(), ...((init.headers as Record<string, string>) || {}) },
  });
}

/** True when a request carries the shared ML service key (used for ML → API callbacks). */
export function hasValidMlKey(headerValue: string | undefined): boolean {
  if (!ML_SERVICE_KEY) return false;
  const a = Buffer.from(headerValue || "");
  const b = Buffer.from(ML_SERVICE_KEY);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}
