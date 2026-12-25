// Lightweight API client with in-memory tokens and automatic refresh-on-401.

const state = {
  accessToken: null,
  refreshToken: null,
  user: null,
};

const listeners = new Set();

export function getState() {
  return { ...state };
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function notify() {
  listeners.forEach((fn) => fn(getState()));
}

export function setSession(accessToken, refreshToken, user) {
  state.accessToken = accessToken;
  state.refreshToken = refreshToken;
  state.user = user;
  notify();
}

export function clearSession() {
  state.accessToken = null;
  state.refreshToken = null;
  state.user = null;
  notify();
}

async function tryRefresh() {
  if (!state.refreshToken) return false;
  const res = await fetch("/api/v1/auth/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: state.refreshToken }),
  });
  if (!res.ok) {
    clearSession();
    return false;
  }
  const data = await res.json();
  setSession(data.access_token, data.refresh_token, state.user);
  return true;
}

export async function apiFetch(path, options = {}) {
  const doFetch = (token) =>
    fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    });

  let res = await doFetch(state.accessToken);
  if (res.status === 401 && state.refreshToken) {
    const ok = await tryRefresh();
    if (ok) res = await doFetch(state.accessToken);
  }
  const contentType = res.headers.get("content-type") || "";
  const body = contentType.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail =
      body && body.detail
        ? typeof body.detail === "string"
          ? body.detail
          : JSON.stringify(body.detail)
        : `HTTP ${res.status}`;
    throw new ApiError(res.status, detail, body);
  }
  return body;
}

export class ApiError extends Error {
  constructor(status, message, body) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

export async function login(username, password) {
  const res = await fetch("/api/v1/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(res.status, (body && body.detail) || "login failed", body);
  }
  const tokens = await res.json();
  const me = await apiFetchWithToken(tokens.access_token, "/api/v1/auth/me");
  setSession(tokens.access_token, tokens.refresh_token, me);
  return me;
}

async function apiFetchWithToken(token, path) {
  const res = await fetch(path, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
  return res.json();
}

export function wsUrl(runId) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const params = new URLSearchParams();
  params.set("token", state.accessToken || "");
  const base = proto + "//" + location.host + "/ws/runs/" + runId;
  return base + "?" + params.toString();
}
