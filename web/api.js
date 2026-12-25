// API client for Sukhad Yatra FastAPI backend with cold-start retry and request cancellation.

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

async function parseErrorDetail(resp) {
  try {
    const body = await resp.json();
    if (body && typeof body.detail === "string") return body.detail;
  } catch {
    // ignore non-JSON gateway HTML
  }
  return `HTTP ${resp.status}`;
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
  if (!resp.ok) throw new Error(await parseErrorDetail(resp));
  return resp.json();
}

export async function searchCities(query, { limit = 12, remote = "auto", signal } = {}) {
  const params = new URLSearchParams({
    q: query || "",
    limit: String(limit),
    remote,
  });
  const resp = await fetch(`/api/cities/search?${params.toString()}`, {
    headers: authHeaders(),
    signal,
  });
  if (!resp.ok) {
    throw new Error(await parseErrorDetail(resp));
  }
  return resp.json();
}

export async function fetchNearbyHubs(
  { origin, dest, originRadiusKm, destRadiusKm },
  { signal } = {}
) {
  const params = new URLSearchParams({
    origin: origin || "",
    dest: dest || "",
    origin_radius_km: String(originRadiusKm),
    dest_radius_km: String(destRadiusKm),
  });
  const resp = await fetch(`/api/hubs/nearby?${params.toString()}`, {
    headers: authHeaders(),
    signal,
  });
  if (!resp.ok) {
    throw new Error(await parseErrorDetail(resp));
  }
  return resp.json();
}

export async function optimizeRoutes(payload, { onRetry, signal } = {}) {
  const maxAttempts = 3;
  const backoffs = [1500, 3500];

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let resp;
    try {
      resp = await fetch("/api/optimize", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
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
      return {
        data,
        cacheStatus: resp.headers.get("X-Cache") || "MISS",
      };
    }

    const detail = await parseErrorDetail(resp);
    const canRetry =
      RETRYABLE_STATUSES.has(resp.status) &&
      (resp.status !== 502 || isRetryable502(detail));

    if (canRetry && attempt < maxAttempts) {
      if (onRetry) onRetry(attempt + 1, maxAttempts);
      await delay(backoffs[attempt - 1] || 3000);
      continue;
    }

    const error = new Error(detail);
    error.status = resp.status;
    throw error;
  }

  throw new Error("Search failed after retries.");
}
