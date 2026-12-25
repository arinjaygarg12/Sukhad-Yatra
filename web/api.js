// API client for Sukhad Yatra FastAPI backend with station search, CAPTCHA, and cold-start retry.

const RETRYABLE_STATUSES = new Set([500, 502, 503, 504]);
const PERMANENT_502_MARKERS = [
  "authentication failed",
  "invalid api key",
  "not configured",
  "credit",
  "http 401",
  "http 402",
  "http 403",
];

function getToken() {
  try {
    return (localStorage.getItem("sy_api_token") || "").trim();
  } catch {
    return "";
  }
}

function authHeaders(extra = {}) {
  const token = getToken();
  const headers = { Accept: "application/json", ...extra };
  if (token) headers["X-App-Token"] = token;
  return headers;
}

async function parseErrorPayload(resp) {
  try {
    const body = await resp.json();
    if (body && typeof body === "object") {
      return {
        detail: typeof body.detail === "string" ? body.detail : `HTTP ${resp.status}`,
        captchaRequired: Boolean(body.captcha_required),
      };
    }
  } catch {
    // ignore non-JSON gateway HTML
  }
  return { detail: `HTTP ${resp.status}`, captchaRequired: false };
}

function isRetryable502(detail) {
  const low = String(detail || "").toLowerCase();
  return !PERMANENT_502_MARKERS.some((marker) => low.includes(marker));
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function fetchMeta() {
  const resp = await fetch("/api/meta", { headers: authHeaders() });
  if (!resp.ok) throw new Error((await parseErrorPayload(resp)).detail);
  return resp.json();
}

export async function searchStations(
  query,
  { limit = 15, includePlaces = true, remote = "auto", signal } = {}
) {
  const params = new URLSearchParams({
    q: query || "",
    limit: String(limit),
    include_places: includePlaces ? "true" : "false",
    remote,
  });
  const resp = await fetch(`/api/stations/search?${params.toString()}`, {
    headers: authHeaders(),
    signal,
  });
  if (!resp.ok) {
    throw new Error((await parseErrorPayload(resp)).detail);
  }
  return resp.json();
}

export async function fetchCaptchaChallenge({ signal } = {}) {
  const resp = await fetch("/api/captcha/new", {
    headers: authHeaders(),
    cache: "no-store",
    signal,
  });
  if (!resp.ok) {
    throw new Error((await parseErrorPayload(resp)).detail);
  }
  return resp.json();
}

export async function verifyCaptchaChallenge(captchaId, captchaAnswer) {
  const resp = await fetch("/api/captcha/verify", {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      captcha_id: captchaId,
      captcha_answer: captchaAnswer,
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data.verified) {
    const err = new Error(data.detail || `CAPTCHA verification failed (HTTP ${resp.status})`);
    err.status = resp.status;
    err.captchaRequired = true;
    throw err;
  }
  return data;
}

export async function fetchNearbyHubs(
  { origin, dest, originCode, destCode, originRadiusKm, destRadiusKm },
  { signal } = {}
) {
  const params = new URLSearchParams({
    origin: origin || "",
    dest: dest || "",
    origin_code: originCode || "",
    dest_code: destCode || "",
    origin_radius_km: String(originRadiusKm),
    dest_radius_km: String(destRadiusKm),
  });
  const resp = await fetch(`/api/hubs/nearby?${params.toString()}`, {
    headers: authHeaders(),
    signal,
  });
  if (!resp.ok) {
    throw new Error((await parseErrorPayload(resp)).detail);
  }
  return resp.json();
}

export async function optimizeRoutes(payload, { captchaToken, onRetry, signal } = {}) {
  const maxAttempts = 3;
  const backoffs = [1500, 3500];

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let resp;
    try {
      const extraHeaders = { "Content-Type": "application/json" };
      if (captchaToken) extraHeaders["X-Captcha-Token"] = captchaToken;
      resp = await fetch("/api/optimize", {
        method: "POST",
        headers: authHeaders(extraHeaders),
        body: JSON.stringify(payload),
        signal,
      });
    } catch (err) {
      if (err && err.name === "AbortError") throw err;
      if (attempt < maxAttempts) {
        if (onRetry) onRetry(attempt + 1, maxAttempts);
        await delay(backoffs[attempt - 1] || 3000);
        continue;
      }
      throw new Error("Unable to reach the journey optimizer server. Please check your connection.");
    }

    if (resp.ok) {
      const data = await resp.json();
      const usesLeftRaw = resp.headers.get("X-Captcha-Uses-Remaining");
      return {
        data,
        cacheStatus: resp.headers.get("X-Cache") || "MISS",
        captchaUsesRemaining: usesLeftRaw !== null ? Number(usesLeftRaw) : null,
      };
    }

    const parsedErr = await parseErrorPayload(resp);
    const isCaptchaFail =
      resp.status === 403 &&
      (resp.headers.get("X-Captcha-Required") === "true" || parsedErr.captchaRequired);

    const canRetry =
      !isCaptchaFail &&
      RETRYABLE_STATUSES.has(resp.status) &&
      (resp.status !== 502 || isRetryable502(parsedErr.detail));

    if (canRetry && attempt < maxAttempts) {
      if (onRetry) onRetry(attempt + 1, maxAttempts);
      await delay(backoffs[attempt - 1] || 3000);
      continue;
    }

    const error = new Error(parsedErr.detail);
    error.status = resp.status;
    error.captchaRequired = isCaptchaFail;
    throw error;
  }

  throw new Error("Search failed after retries.");
}
