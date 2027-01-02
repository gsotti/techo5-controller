// One door for every request. Relative URLs only, so the app works behind a
// reverse proxy mounted on a subpath. ?mock=1 swaps in dev/mock.js.
export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

let mock = null;
let onUnauthorized = () => {};
export const setUnauthorizedHandler = (fn) => { onUnauthorized = fn; };

export async function initMock() {
  if (new URLSearchParams(location.search).get('mock') === '1') {
    mock = await import('./dev/mock.js');
  }
  return !!mock;
}

export async function api(method, path, body) {
  path = path.replace(/^\/+/, '');
  let data;
  try {
    if (mock) {
      data = await mock.handle(method, path, body);
    } else {
      const res = await fetch(path, {
        method,
        credentials: 'same-origin',
        headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const text = await res.text();
      let parsed = null;
      try { parsed = text ? JSON.parse(text) : null; } catch { parsed = null; }
      if (!res.ok) {
        const msg = (parsed && (parsed.error || parsed.message || parsed.detail)) || text || res.statusText;
        throw new ApiError(res.status, String(msg));
      }
      data = parsed;
    }
  } catch (e) {
    if (e instanceof ApiError && e.status === 401 && path !== 'api/auth/login') onUnauthorized();
    throw e;
  }
  return data;
}

// A file upload (multipart/form-data): the browser sets the content type and boundary itself.
export async function upload(path, form) {
  path = path.replace(/^\/+/, '');
  if (mock) return mock.handle('POST', path, form);
  const res = await fetch(path, { method: 'POST', credentials: 'same-origin', body: form });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch { parsed = null; }
  if (!res.ok) {
    if (res.status === 401) onUnauthorized();
    throw new ApiError(res.status, String((parsed && parsed.error) || text || res.statusText));
  }
  return parsed;
}

// Live events. Reconnects with backoff; returns a stop function.
export function connectEvents(onEvent, onStatus = () => {}) {
  if (mock) return mock.subscribe(onEvent, onStatus);
  let ws, stopped = false, delay = 1000, timer;
  const open = () => {
    const url = new URL('api/events', location.href);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(url);
    ws.onopen = () => { delay = 1000; onStatus(true); };
    ws.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch { /* ignore junk */ } };
    ws.onclose = () => {
      onStatus(false);
      if (!stopped) { timer = setTimeout(open, delay); delay = Math.min(delay * 2, 15000); }
    };
    ws.onerror = () => ws.close();
  };
  open();
  return () => { stopped = true; clearTimeout(timer); ws && ws.close(); };
}

// A large upload with its progress: onProgress(sent, total) while the body goes out (fetch cannot tell).
export function uploadWithProgress(path, form, onProgress) {
  path = path.replace(/^\/+/, '');
  if (mock) return mock.handle('POST', path, form);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded, e.total); };
    xhr.onerror = () => reject(new ApiError(0, 'the upload broke off'));
    xhr.onload = () => {
      let parsed = null;
      try { parsed = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch { parsed = null; }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(parsed);
      if (xhr.status === 401) onUnauthorized();
      reject(new ApiError(xhr.status, String((parsed && parsed.error) || xhr.responseText || xhr.statusText)));
    };
    xhr.send(form);
  });
}
