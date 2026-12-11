/** Authenticated loopback API client (HttpOnly cookie + X-KYROS-CSRF in memory only). */

let csrfToken = "";
let onUnauthorized = null;
let onStatusChange = null;

export function setAuthHooks({ unauthorized, statusChange }) {
  onUnauthorized = unauthorized;
  onStatusChange = statusChange;
}

export function setCsrfToken(tok) {
  csrfToken = tok || "";
}

function reportConn(state, text) {
  if (onStatusChange) onStatusChange(state, text);
}

export async function apiJson(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (method !== "GET" && csrfToken) {
    headers["X-KYROS-CSRF"] = csrfToken;
  }

  let res;
  try {
    res = await fetch(url, {
      ...options,
      method,
      headers,
      credentials: "same-origin",
      body: options.body !== undefined && typeof options.body !== "string"
        ? JSON.stringify(options.body)
        : options.body,
    });
  } catch (err) {
    reportConn("bad", "Termux offline");
    throw new Error("Termux backend unreachable at 127.0.0.1.");
  }

  const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
  if (res.status === 401) {
    reportConn("amber", "Locked");
    if (onUnauthorized) onUnauthorized();
    throw new Error(data.error || "Session locked.");
  }
  if (res.status === 202 && data.requires_approval) {
    reportConn("ok", "Termux live");
    return data;
  }
  reportConn("ok", "Termux live");
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

export async function streamPost(url, body, handlers = {}, signal = null) {
  const headers = { "Content-Type": "application/json" };
  if (csrfToken) headers["X-KYROS-CSRF"] = csrfToken;

  let res;
  try {
    res = await fetch(url, {
      method: "POST",
      headers,
      credentials: "same-origin",
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (err.name === "AbortError") throw err;
    reportConn("bad", "Termux offline");
    throw new Error("Termux backend unreachable.");
  }

  if (res.status === 401) {
    reportConn("amber", "Locked");
    if (onUnauthorized) onUnauthorized();
    throw new Error("Session locked.");
  }
  if (!res.ok) {
    const errJson = await res.json().catch(() => ({}));
    throw new Error(errJson.error || `HTTP ${res.status}`);
  }
  reportConn("ok", "Termux live");

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() || "";

    for (const frame of frames) {
      let evName = "message";
      const dataLines = [];
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) evName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
      }
      if (!dataLines.length) continue;
      let payload;
      try {
        payload = JSON.parse(dataLines.join("\n"));
      } catch {
        continue;
      }
      if (handlers[evName]) handlers[evName](payload);
    }
  }
}
