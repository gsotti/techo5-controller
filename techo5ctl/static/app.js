import { h, render } from 'preact';
import { useState, useEffect, useRef, useCallback, useMemo } from 'preact/hooks';
import htm from 'htm';
import { api, upload, uploadWithProgress, initMock, connectEvents, setUnauthorizedHandler } from './api.js';

const html = htm.bind(h);

/* ---------------------------------------------------------------- state */
// Settings depth: 1 simple, 2 intermediate, 3 expert (levels.py). Kept per browser.
const LEVELS = [[1, 'Simple'], [2, 'Intermediate'], [3, 'Expert']];
const savedLevel = (() => { try { return Number(localStorage.getItem('techo5ctl-level')) || 1; } catch { return 1; } })();
// Design, kept per browser: 'auto' (Home Assistant's in its sidebar, TECHO5's elsewhere), 'techo5' or 'ha'.
// theme-ha.css is linked disabled in index.html; turning it on only restates the colours.
const THEMES = [['auto', 'Automatic', "Home Assistant's look inside Home Assistant (its sidebar), TECHO5's anywhere else."],
  ['techo5', 'TECHO5', "The device's own setup page: dark, round."],
  ['ha', 'Home Assistant', "Home Assistant's palette, light or dark as the system is."]];
// The app's sidebar page (ingress) is served under Home Assistant's /api/hassio_ingress/<token>/; a
// Webpage dashboard frames the page. Only the origins in FRAME_ANCESTORS may frame it, so a frame is
// Home Assistant.
const inHomeAssistant = location.pathname.includes('/api/hassio_ingress/') || (() => { try { return window.self !== window.top; } catch { return true; } })();
const savedTheme = (() => { try { const t = localStorage.getItem('techo5ctl-theme'); return THEMES.some(([v]) => v === t) ? t : 'auto'; } catch { return 'auto'; } })();
function applyTheme(t) {
  const link = document.getElementById('theme-ha');
  if (link) link.disabled = !(t === 'ha' || (t === 'auto' && inHomeAssistant));
}
// theme-ha.css trims what Home Assistant's own panel already shows (its title bar) only inside it.
document.documentElement.classList.toggle('in-ha', inHomeAssistant);
applyTheme(savedTheme);
const state = { theme: savedTheme, level: savedLevel, ready: false, setup: false, user: null, via: null, devices: [], groups: [], live: false, toasts: [], modal: null, toc: [] };
const subs = new Set();
function patch(p) { Object.assign(state, p); subs.forEach((f) => f()); }
function useApp() {
  const [, bump] = useState(0);
  useEffect(() => { const f = () => bump((n) => n + 1); subs.add(f); return () => subs.delete(f); }, []);
  return state;
}

const busFns = new Set();
const bus = { emit: (e) => busFns.forEach((f) => f(e)) };
function useBus(fn, types) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    const f = (e) => { if (!types || types.includes(e.type)) ref.current(e); };
    busFns.add(f);
    return () => busFns.delete(f);
  }, []);
}

let toastId = 0;
function toast(msg, kind = 'info') {
  const id = ++toastId;
  patch({ toasts: [...state.toasts, { id, msg, kind }] });
  setTimeout(() => patch({ toasts: state.toasts.filter((t) => t.id !== id) }), kind === 'error' ? 6000 : 3500);
}
const fail = (e) => toast(e && e.message ? e.message : String(e), 'error');

// ask({title, message, fields, ok, danger}) -> Promise<values | null>
function ask(spec) { return new Promise((resolve) => patch({ modal: { ...spec, resolve } })); }
const confirmDlg = (title, message, ok = 'Confirm', danger = true) => ask({ title, message, ok, danger }).then((v) => v !== null);

const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

async function loadDevices() { try { patch({ devices: await api('GET', 'api/devices') }); } catch (e) { if (e.status !== 401) fail(e); } }
async function loadGroups() { try { patch({ groups: await api('GET', 'api/groups') }); } catch (e) { if (e.status !== 401) fail(e); } }
const loadDevicesSoon = debounce(loadDevices, 250);
const loadGroupsSoon = debounce(loadGroups, 250);

function onEvent(e) {
  if (e.type === 'device' || e.type === 'drift' || e.type === 'reconcile' || e.type === 'status' || e.type === 'alert') loadDevicesSoon();
  if (e.type === 'device') loadGroupsSoon();
  bus.emit(e);
}

let stopEvents = null;
async function startSession(user, via = null) {
  patch({ user, via, ready: true });
  await Promise.all([loadDevices(), loadGroups()]);
  if (stopEvents) stopEvents();
  stopEvents = connectEvents(onEvent, (live) => patch({ live }));
}
setUnauthorizedHandler(() => {
  if (stopEvents) { stopEvents(); stopEvents = null; }
  patch({ user: null, via: null, ready: true, live: false });
});

/* --------------------------------------------------------------- routing */
function useRoute() {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => { const f = () => setHash(location.hash); addEventListener('hashchange', f); return () => removeEventListener('hashchange', f); }, []);
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  return { name: parts[0] || 'devices', id: parts[1], parts };
}
const href = (...p) => '#/' + p.map((x) => encodeURIComponent(x)).join('/');

/* ---------------------------------------------------------------- helpers */
const cls = (...a) => a.filter(Boolean).join(' ');
const isSet = (v) => v !== null && v !== undefined;
const rowSet = (r) => (r.is_set !== undefined ? !!r.is_set : rowSet(r));
const importEntries = (r) => (Array.isArray(r) ? r : (r && r.entries) || []);
const fmtVal = (meta, v) => {
  if (!isSet(v)) return '–';
  if (meta && meta.kind === 'switch') return v ? 'on' : 'off';
  return String(v) + (meta && meta.unit && meta.kind === 'number' ? ' ' + meta.unit : '');
};
const optVal = (o) => (o !== null && typeof o === 'object' ? o.value : o);
const optLabel = (o) => (o !== null && typeof o === 'object' ? (o.label ?? o.value) : o);
const groupById = (id) => state.groups.find((g) => String(g.id) === String(id));
const deviceById = (id) => state.devices.find((d) => String(d.id) === String(id));
function groupPath(id) {
  const out = [];
  for (let g = groupById(id), n = 0; g && n < 20; g = groupById(g.parent_id), n++) out.unshift(g);
  return out;
}
function groupDescendantIds(id) {
  const out = [String(id)];
  state.groups.filter((g) => String(g.parent_id) === String(id)).forEach((g) => out.push(...groupDescendantIds(g.id)));
  return out;
}
function devicesInScope(type, id) {
  const live = state.devices.filter((d) => !d.pending);
  if (type === 'fleet') return live;
  if (type === 'model') return live.filter((d) => d.model === id);
  if (type === 'group') { const ids = groupDescendantIds(id); return live.filter((d) => ids.includes(String(d.group_id))); }
  return live.filter((d) => String(d.id) === String(id));
}
function sourceInfo(src) {
  if (!src) return { kind: 'none', label: 'Unmanaged' };
  if (src === 'fleet') return { kind: 'fleet', label: 'Fleet' };
  if (src === 'device') return { kind: 'device', label: 'Device' };
  const [t, ...rest] = src.split(':');
  const id = rest.join(':');
  if (t === 'model') return { kind: 'model', label: `Model: ${id}` };
  if (t === 'group') { const g = groupById(id); return { kind: 'group', label: `Group: ${g ? g.name : id}` }; }
  return { kind: 'none', label: src };
}
function sourceScope(src) {
  if (!src) return null;
  if (src === 'fleet') return ['fleet', 'fleet'];
  const [t, ...rest] = src.split(':');
  return [t, rest.join(':')];
}
// `t` is an ISO time or, as the API sends last_seen, Unix seconds (not the milliseconds Date takes).
const ago = (t) => {
  if (!t) return '';
  const ms = typeof t === 'number' ? t * 1000 : new Date(t).getTime();
  if (!Number.isFinite(ms)) return '';
  const s = Math.max(0, (Date.now() - ms) / 1000);
  if (s < 90) return 'just now';
  if (s < 5400) return Math.round(s / 60) + ' min ago';
  if (s < 129600) return Math.round(s / 3600) + ' h ago';
  return Math.round(s / 86400) + ' d ago';
};
const DESTRUCTIVE = /restart|reboot|reset|factory|forget|wipe|erase|delete/i;

/* ------------------------------------------------------------------ icons */
const Lock = () => html`<svg class="ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path fill="currentColor" d="M8 1a3.5 3.5 0 0 0-3.5 3.5V6H4a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V7a1 1 0 0 0-1-1h-.5V4.5A3.5 3.5 0 0 0 8 1zm-2 3.5a2 2 0 1 1 4 0V6H6z"/></svg>`;
const Dot = ({ on, title }) => html`<span class=${cls('dot', on ? 'on' : 'off')} title=${title || (on ? 'online' : 'offline')}></span>`;

/* ------------------------------------------------------------------ modal */
function Modal() {
  const { modal } = useApp();
  const [vals, setVals] = useState({});
  const first = useRef(null);
  useEffect(() => {
    if (modal) {
      setVals(Object.fromEntries((modal.fields || []).map((f) => [f.name, f.value ?? ''])));
      setTimeout(() => first.current && first.current.focus(), 0);
    }
  }, [modal]);
  if (!modal) return null;
  const close = (v) => { const r = modal.resolve; patch({ modal: null }); r(v); };
  const submit = (e) => { e.preventDefault(); close(vals); };
  return html`<div class="overlay" onMouseDown=${(e) => e.target === e.currentTarget && close(null)} onKeyDown=${(e) => e.key === 'Escape' && close(null)}>
    <form class="dialog" onSubmit=${submit} role="dialog" aria-modal="true">
      <h3>${modal.title}</h3>
      ${modal.message && html`<p>${modal.message}</p>`}
      ${(modal.fields || []).map((f, i) => html`<label class="field"><span>${f.label}</span>
        ${f.type === 'select'
          ? html`<select ref=${i === 0 ? first : null} value=${vals[f.name] ?? ''} onChange=${(e) => setVals({ ...vals, [f.name]: e.target.value })}>
              ${f.options.map((o) => html`<option value=${optVal(o)}>${optLabel(o)}</option>`)}</select>`
          : html`<input ref=${i === 0 ? first : null} type=${f.type || 'text'} value=${vals[f.name] ?? ''} placeholder=${f.placeholder || ''} autocomplete="off"
              onInput=${(e) => setVals({ ...vals, [f.name]: e.target.value })} />`}</label>`)}
      <div class="dialog-actions">
        <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
        <button type="submit" class=${cls('btn', modal.danger ? 'danger' : 'primary')} ref=${(modal.fields || []).length ? null : first}>${modal.ok || 'OK'}</button>
      </div>
    </form></div>`;
}
const Toasts = () => { const { toasts } = useApp(); return html`<div class="toasts" aria-live="polite">${toasts.map((t) => html`<div class=${cls('banner', t.kind === 'error' && 'bad')} key=${t.id}>${t.msg}</div>`)}</div>`; };

/* ------------------------------------------------------------------ login */
function Login() {
  const [f, setF] = useState({ username: '', password: '' });
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('');
    try { const r = await api('POST', 'api/auth/login', { username: f.username.trim() || 'admin', password: f.password }); await startSession((r && r.username) || 'admin'); }
    catch (ex) { setErr(ex.status === 401 ? 'Wrong username or password.' : ex.message); }
    setBusy(false);
  };
  return html`<main class="login"><form onSubmit=${submit}>
    <h1>TECHO5 fleet</h1><p class="sub">Sign in</p>
    <label for="un">Username</label><input id="un" autofocus value=${f.username} placeholder="admin" onInput=${(e) => setF({ ...f, username: e.target.value })} autocomplete="username" autocapitalize="none" />
    <label for="pw">Password</label><input id="pw" type="password" value=${f.password} onInput=${(e) => setF({ ...f, password: e.target.value })} autocomplete="current-password" />
    ${err && html`<p class="bad">${err}</p>`}
    <button type="submit" disabled=${busy || !f.password}>Sign in</button>
  </form></main>`;
}

// First start without ADMIN_PASSWORD: no user exists yet, so the dashboard asks for one.
function Setup() {
  const [f, setF] = useState({ username: 'admin', password: '', again: '' });
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const short = f.password.length > 0 && f.password.length < 8;
  const differ = f.again.length > 0 && f.again !== f.password;
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('');
    try { const r = await api('POST', 'api/setup', { username: f.username.trim(), password: f.password }); patch({ setup: false }); await startSession(r.username); toast(`Welcome, ${r.username}`); }
    catch (ex) { if (ex.status === 409) { patch({ setup: false }); } else setErr(ex.message); }
    setBusy(false);
  };
  return html`<main class="login"><form onSubmit=${submit}>
    <h1>TECHO5 fleet</h1><p class="sub">First start: create the admin account</p>
    <p class="note">No user exists yet. Choose the username and password you will sign in with. You can add more users later under Settings.</p>
    <label for="su">Username</label><input id="su" value=${f.username} onInput=${(e) => setF({ ...f, username: e.target.value })} autocomplete="username" autocapitalize="none" required />
    <label for="sp">Password, at least 8 characters</label><input id="sp" type="password" autofocus value=${f.password} onInput=${(e) => setF({ ...f, password: e.target.value })} autocomplete="new-password" />
    <label for="sa">Password again</label><input id="sa" type="password" value=${f.again} onInput=${(e) => setF({ ...f, again: e.target.value })} autocomplete="new-password" />
    ${(err || short || differ) && html`<p class="bad">${err || (short ? 'At least 8 characters.' : 'The passwords differ.')}</p>`}
    <button type="submit" disabled=${busy || f.password.length < 8 || f.again !== f.password || !f.username.trim()}>Create account and sign in</button>
  </form></main>`;
}

/* -------------------------------------------------------------------- nav */
// The rail, as on a device's own setup page: each tab with a line under it, and under the tab being
// shown what is in it (its devices, groups or models) and the sections of the page open now (state.toc).
const Fragment = ({ children }) => children;
const secId = (n) => 'sec-' + n.toLowerCase().replace(/[^a-z0-9]+/g, '-');

function Toc() {
  const { toc } = useApp();
  if (!toc.length) return null;
  return html`<ul class="toc sec">${toc.map((n) => html`<li key=${n}><a href=${'#' + secId(n)}
    onClick=${(e) => { e.preventDefault(); bus.emit({ type: 'toc', name: n }); }}>${n}</a></li>`)}</ul>`;
}

function GroupToc({ parent, route }) {
  const kids = state.groups.filter((g) => (g.parent_id ?? null) === parent);
  if (!kids.length) return null;
  return html`<ul class="toc">${kids.map((g) => { const on = route.name === 'group' && String(route.id) === String(g.id); return html`<li key=${g.id}>
    <a class=${cls(on && 'on')} href=${href('group', g.id)}>${g.name}</a>${on && html`<${Toc} />`}
    <${GroupToc} parent=${g.id} route=${route} /></li>`; })}</ul>`;
}

const TABS = [
  ['devices', 'device', 'Devices', 'Adopt, status and drift'],
  ['fleet', null, 'Fleet', 'Defaults for every device'],
  ['groups', 'group', 'Groups', 'Rooms and nested groups'],
  ['firmware', null, 'Firmware', 'Builds offered to devices'],
  ['backups', null, 'Backups', 'Settings, and the way back to Fire OS'],
  ['audit', null, 'Audit', 'Every write, newest first'],
  ['settings', null, 'Settings', 'Drift policy, Home Assistant'],
  ['models', 'model', 'Models', 'Per-model defaults'],
];

function Nav({ route }) {
  const { devices } = useApp();
  const models = [...new Set(devices.filter((d) => !d.pending && d.model).map((d) => d.model))].sort();
  const drift = devices.reduce((n, d) => n + (d.drift_count || 0), 0);
  const pending = devices.filter((d) => d.pending).length;
  // On a phone the tabs are one row that scrolls (theme-ha.css): keep the open tab in view.
  const rail = useRef(null);
  useEffect(() => {
    const n = rail.current, a = n && n.querySelector('a.on');
    if (a && n.scrollWidth > n.clientWidth) n.scrollLeft = a.offsetLeft - (n.clientWidth - a.offsetWidth) / 2;
  }, [route.name]);
  const kids = (name) => {
    if (name === 'devices') return html`<ul class="toc">${devices.map((d) => { const on = route.name === 'device' && String(route.id) === String(d.id); return html`<li key=${d.id}>
      <a class=${cls(on && 'on')} href=${href('device', d.id)}><${Dot} on=${d.online} />${d.name}</a>${on && html`<${Toc} />`}</li>`; })}</ul>`;
    if (name === 'groups') return html`<${GroupToc} parent=${null} route=${route} />`;
    if (name === 'models') return models.length ? html`<ul class="toc">${models.map((m) => { const on = route.name === 'model' && route.id === m; return html`<li key=${m}>
      <a class=${cls(on && 'on')} href=${href('model', m)}>${m}</a>${on && html`<${Toc} />`}</li>`; })}</ul>` : null;
    if (name === 'fleet') return html`<${Toc} />`;
    return null;
  };
  return html`<nav class="rail" ref=${rail}>${TABS.map(([name, child, title, blurb]) => {
    const on = route.name === name || route.name === child;
    const pills = name === 'devices' && (pending || drift) ? html`<span class="pills">${pending ? html`<span class="pill warn">${pending} new</span>` : ''}${drift ? html`<span class="pill drift">${drift} drift</span>` : ''}</span>` : '';
    return html`<${Fragment} key=${name}><a class=${cls(on && 'on')} aria-current=${on && !route.id ? 'page' : undefined} href=${href(name)}>${pills}${title}<small>${blurb}</small></a>${on && kids(name)}</${Fragment}>`;
  })}</nav>`;
}

function Top() {
  const { devices, live, user, via } = useApp();
  const n = devices.filter((d) => !d.pending).length;
  const online = devices.filter((d) => !d.pending && d.online).length;
  const signOut = async () => { try { await api('POST', 'api/auth/logout'); } catch { /* already out */ } if (stopEvents) { stopEvents(); stopEvents = null; } patch({ user: null }); };
  return html`<div class="top"><div><h1>TECHO5 fleet</h1>
      <p class="sub">${n} device${n === 1 ? '' : 's'}, ${online} online</p></div>
    <div class="who"><span title=${live ? 'live updates connected' : 'reconnecting'}><${Dot} on=${live} />${live ? 'Live' : 'Offline'}</span>
      ${user && user !== true && html`<a class="muted" href="#/settings" title="Account and users">${user}</a>`}
      ${!via && html`<button type="button" class="quiet" onClick=${signOut} title=${user && user !== true ? 'Signed in as ' + user : ''}>Sign out</button>`}</div></div>`;
}

/* ---------------------------------------------------------- setting controls */
// As on the device's own page: the label above a full-width field, a switch is a checkbox line.
let ctlSeq = 0;
function NumberControl({ meta, value, onChange, disabled, id }) {
  const { min = 0, max = 100, step = 1 } = meta;
  const [draft, setDraft] = useState(null);
  const shown = draft ?? (isSet(value) ? value : '');
  const decimals = (String(step).split('.')[1] || '').length;
  const norm = (n) => {
    if (Number.isNaN(n)) return null;
    n = Math.min(max, Math.max(min, Math.round((n - min) / step) * step + min));
    return Number(n.toFixed(decimals));
  };
  const commit = (n) => { n = norm(Number(n)); setDraft(null); if (n !== null && n !== value) onChange(n); };
  return html`<input id=${id} type="number" min=${min} max=${max} step=${step} value=${shown} disabled=${disabled}
    onInput=${(e) => setDraft(e.target.value)}
    onBlur=${(e) => { if (draft !== null && e.target.value !== '') commit(e.target.value); else setDraft(null); }}
    onKeyDown=${(e) => e.key === 'Enter' && e.target.blur()} />`;
}

function TextControl({ meta, value, onChange, disabled, id }) {
  const [draft, setDraft] = useState(null);
  const shown = draft ?? (isSet(value) ? value : '');
  const commit = () => { if (draft !== null && draft !== value) onChange(draft); setDraft(null); };
  return html`<input id=${id} type="text" maxlength=${meta.max_length || undefined} value=${shown} disabled=${disabled} autocomplete="off"
    onInput=${(e) => setDraft(e.target.value)} onBlur=${commit} onKeyDown=${(e) => { if (e.key === 'Enter') e.target.blur(); if (e.key === 'Escape') { setDraft(null); e.target.blur(); } }} />`;
}

function SelectControl({ meta, value, onChange, disabled, id }) {
  const opts = (meta.options || []).map((o) => [optVal(o), optLabel(o)]);
  if (isSet(value) && !opts.some(([v]) => v === value)) opts.unshift([value, `${value} (not offered)`]);
  return html`<select id=${id} value=${isSet(value) ? value : ''} disabled=${disabled} onChange=${(e) => onChange(e.target.value)}>
    ${!isSet(value) && html`<option value="" disabled>–</option>`}
    ${opts.map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select>`;
}

// The label of a number says its range, as the device's own page does ("Volume, 0 to 30").
function labelText(meta, key) {
  const n = meta.name || key;
  if (meta.kind !== 'number') return n;
  const has = (x) => x !== undefined && x !== null;
  return `${n}${has(meta.min) && has(meta.max) ? `, ${meta.min} to ${meta.max}` : ''}${meta.unit ? ` ${meta.unit}` : ''}`;
}

function belowLabel(b) {
  if (b.device_id !== undefined) { const d = deviceById(b.device_id); return ['Device', d ? d.name : b.device_id, href('device', b.device_id)]; }
  if (b.group_id !== undefined) { const g = groupById(b.group_id); return ['Group', g ? g.name : b.group_id, href('group', b.group_id)]; }
  if (b.model !== undefined) return ['Model', b.model, href('model', b.model)];
  return ['', JSON.stringify(b), null];
}
function BelowNote({ items, meta }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const f = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    addEventListener('mousedown', f);
    return () => removeEventListener('mousedown', f);
  }, [open]);
  return html`<span class="below" ref=${ref}>
    <button type="button" class="link" onClick=${() => setOpen(!open)}>overridden on ${items.length} below</button>
    ${open && html`<div class="popover"><ul>${items.map((b) => { const [k, n, l] = belowLabel(b); return html`<li><span class="k">${k}</span> ${l ? html`<a href=${l}>${n}</a>` : n}<span class="v">${fmtVal(meta, b.value)}</span></li>`; })}</ul></div>`}
  </span>`;
}

/* ------------------------------------------------------------ setting row */
// Whether the devices have a managed value: on a device page what it reports, on the other pages how many
// of the devices this value reaches report it (row.applied, from the server).
const sameVal = (a, b) => (typeof a === 'number' && typeof b === 'number' ? Math.abs(a - b) <= 1e-4 * Math.max(1, Math.abs(a)) : a === b);

function Applied({ row, meta, isDevice, shown, managed }) {
  const { devices } = useApp();
  const name = (i) => (devices.find((d) => d.id === i) || {}).name || i;
  if (isDevice) {
    if (!managed || row.drift) return null;
    const dev = devices.find((d) => d.id === row.device_id) || {};
    if (dev.online === false) return html`<span class="applied off">device offline</span>`;
    if (row.reported === null || row.reported === undefined) return html`<span class="applied wait">device has not reported it yet</span>`;
    return sameVal(row.reported, shown) ? html`<span class="applied ok">✓ device has it</span>`
      : html`<span class="applied wait">applying… device has ${fmtVal(meta, row.reported)}</span>`;
  }
  const a = row.applied;
  if (!a || !a.total) return a && row.is_set ? html`<span class="applied off">reaches no device</span>` : null;
  const parts = [];
  if (a.waiting.length) parts.push(html`<span class="wait" title=${a.waiting.map(name).join(', ')}>${a.waiting.length} not yet</span>`);
  if (a.offline.length) parts.push(html`<span class="off" title=${a.offline.map(name).join(', ')}>${a.offline.length} offline</span>`);
  return html`<span class=${cls('applied', a.ok.length === a.total ? 'ok' : 'part')} title=${a.ok.length ? 'Has it: ' + a.ok.map(name).join(', ') : ''}>
    ${a.ok.length === a.total ? '✓ ' : ''}on ${a.ok.length} of ${a.total} device${a.total === 1 ? '' : 's'}${parts.length ? html` · ${parts.map((p, i) => html`${i ? ', ' : ''}${p}`)}` : ''}</span>`;
}

function SettingRow({ row, scope, onSet, onReset, onResolve, knownModels, busy }) {
  const { meta, key } = row;
  const [id] = useState(() => 'f' + (++ctlSeq));
  const isDevice = scope.type === 'device';
  const prot = !!(meta.protected || row.protected);
  const locked = prot && !isDevice;
  const own = rowSet(row);
  const inh = isSet(row.inherited_value);
  const shown = own ? row.value : inh ? row.inherited_value : isDevice ? (row.reported ?? row.effective) : null;
  let src;
  if (own) src = { kind: 'this', label: isDevice ? 'Set on this device' : 'Set here' };
  else if (inh) src = sourceInfo(row.inherited_from);
  else if (isDevice) src = { kind: 'none', label: "Device's own value" };
  else src = { kind: 'none', label: 'Unmanaged' };
  const missing = !isDevice && row.models ? knownModels.filter((m) => !row.models.includes(m)) : [];
  const keyTag = html`<code class="key">${key}</code>${meta.level === 3 ? html`<span class="lvltag" title="Expert setting">expert</span>` : ''}${prot && html`<span class="lockmark" title="Protected: only set on a device"><${Lock} /></span>`}`;
  const p = { meta, value: shown, disabled: busy, onChange: (v) => onSet(key, v), id };
  let control;
  if (locked) control = html`<label>${meta.name || key}${keyTag}</label><p class="lockedval"><${Lock} /> ${fmtVal(meta, shown)} · set on each device</p>`;
  else if (meta.kind === 'switch') control = html`<p class="chk"><label><input type="checkbox" checked=${!!shown} disabled=${busy} onChange=${(e) => onSet(key, e.target.checked)} /> ${meta.name || key}${keyTag}</label></p>`;
  else {
    const C = meta.kind === 'number' ? NumberControl : meta.kind === 'select' ? SelectControl : TextControl;
    control = html`<label for=${id}>${labelText(meta, key)}${keyTag}</label><${C} ...${p} />`;
  }
  return html`<div class=${cls('set', !own && 'inherited', row.drift && 'drifted')} data-key=${key}>
    ${control}
    <p class="from"><span class=${cls('badge', src.kind)}>${src.label}</span>
      <${Applied} row=${{ ...row, device_id: isDevice ? scope.id : undefined }} meta=${meta} isDevice=${isDevice} shown=${shown} managed=${own || inh} />
      ${own && !locked && html`<button type="button" class="link" onClick=${() => onReset(key)}>Reset to inherit</button>`}
      ${(row.overridden_below || []).length ? html`<${BelowNote} items=${row.overridden_below} meta=${meta} />` : ''}
      ${missing.length ? html`<span class="notOn">not on ${missing.join(', ')}</span>` : ''}</p>
    ${isDevice && row.drift ? html`<div class="banner drift">
      Changed on the device: it reports <b>${fmtVal(meta, row.reported)}</b>, the fleet says <b>${fmtVal(meta, row.effective)}</b>.
      <button type="button" class="btn sm" onClick=${() => onResolve(row, 'reapply')}>Re-apply</button>
      <button type="button" class="btn sm" onClick=${() => onResolve(row, 'keep')}>Keep as device override</button></div>` : ''}
  </div>`;
}

// A card, as the device page's <details class="card">: shut, its title and a line about it.
function Card({ name, title, sum, open, onToggle, children }) {
  return html`<details class="card" id=${secId(name)} open=${open} onToggle=${(e) => onToggle && onToggle(e.currentTarget.open)}>
    <summary><span class="ttl">${title}</span>${sum !== undefined && html`<span class="sum">${sum}</span>`}</summary>
    <div class="in">${children}</div></details>`;
}

/* --------------------------------------------------------- scope settings */
// Which cards a browser left open, per scope page, as the device page keeps them per tab (cardScript).
const openKey = (type, id) => `techo5ctl-open-${type}:${id}`;
const getOpen = (k) => { try { const a = JSON.parse(localStorage.getItem(k) || '[]'); return Array.isArray(a) ? a : []; } catch { return []; } };
const putOpen = (k, a) => { try { a.length ? localStorage.setItem(k, JSON.stringify(a)) : localStorage.removeItem(k); } catch { /* no storage */ } };

function ScopeSettings({ type, id, title, sub, head, before }) {
  const app = useApp();
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  const [q, setQ] = useState('');
  const [onlyHere, setOnlyHere] = useState(false);
  const store = openKey(type, id);
  const [opened, setOpened] = useState(() => new Set(getOpen(store)));
  const [busyKey, setBusyKey] = useState(null);
  const base = `api/scopes/${type}/${encodeURIComponent(id)}/settings`;
  const setOpen = (s) => { setOpened(s); putOpen(store, [...s]); };

  const load = useCallback(async () => {
    try {
      const [scoped, catalog, dev] = await Promise.all([
        api('GET', base), api('GET', 'api/catalog'),
        type === 'device' ? api('GET', `api/devices/${encodeURIComponent(id)}/settings`) : Promise.resolve(null),
      ]);
      const cat = Object.fromEntries(catalog.map((c) => [c.key, c]));
      const sc = Object.fromEntries(scoped.map((r) => [r.key, r]));
      let list;
      if (dev) {
        list = dev.map((d) => ({ value: null, is_set: false, inherited_value: null, inherited_from: null, overridden_below: [], ...(sc[d.key] || {}), ...d, meta: d.meta || (sc[d.key] || {}).meta }));
      } else list = scoped;
      list = list.map((r) => ({ ...r, meta: r.meta || (cat[r.key] || {}).meta || { kind: 'text', name: r.key }, section: r.meta.section || (cat[r.key] || {}).section || 'Other', models: r.models || (cat[r.key] || {}).models }));
      setRows(list); setErr(null);
    } catch (e) { if (e.status !== 401) setErr(e.message); }
  }, [base]);
  const loadSoon = useMemo(() => debounce(load, 300), [load]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => () => patch({ toc: [] }), []);
  useBus((e) => { if (type !== 'device' || String(e.device_id) === String(id) || !e.device_id) loadSoon(); }, ['state', 'drift', 'device', 'reconcile']);
  useBus((e) => {
    setOpened((s) => { const n = new Set(s); n.add(e.name); putOpen(store, [...n]); return n; });
    setTimeout(() => { const el = document.getElementById(secId(e.name)); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 0);
  }, ['toc']);

  const patchRow = (key, p) => setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...p } : r)));
  const onSet = async (key, value) => {
    const prev = rows.find((r) => r.key === key);
    patchRow(key, { value, is_set: true }); setBusyKey(key);
    try {
      const r = await api('PUT', `${base}/${encodeURIComponent(key)}`, { value });
      const sk = r && r.skipped_models;
      if (sk && (Array.isArray(sk) ? sk.length : Object.keys(sk).length)) toast(`${key}: skipped on ${Array.isArray(sk) ? sk.join(', ') : Object.keys(sk).join(', ')} (value not valid there)`, 'error');
      loadSoon();
    } catch (e) { fail(e); patchRow(key, { value: prev.value, is_set: prev.is_set }); }
    setBusyKey(null);
  };
  const onReset = async (key) => {
    setBusyKey(key);
    try { await api('DELETE', `${base}/${encodeURIComponent(key)}`); await load(); } catch (e) { fail(e); }
    setBusyKey(null);
  };
  const onResolve = async (row, how) => {
    try {
      if (how === 'keep') {
        await api('PUT', `api/scopes/device/${encodeURIComponent(id)}/settings/${encodeURIComponent(row.key)}`, { value: row.reported });
        toast(`${row.key}: kept as device override`);
      } else {
        // No dedicated endpoint: re-writing the winning scope's value makes the backend reconcile.
        const sc = sourceScope(row.source) || ['device', id];
        await api('PUT', `api/scopes/${sc[0]}/${encodeURIComponent(sc[1])}/settings/${encodeURIComponent(row.key)}`, { value: row.effective });
        toast(`${row.key}: re-applied`);
      }
      loadSoon();
    } catch (e) { fail(e); }
  };

  if (err) return html`<p class="err">Could not load settings: ${err} <button class="link" onClick=${load}>retry</button></p>`;
  if (!rows) return html`<p class="muted">Loading settings…</p>`;

  const knownModels = [...new Set(app.devices.filter((d) => !d.pending && d.model).map((d) => d.model))].sort();
  const needle = q.trim().toLowerCase();
  const level = app.level;
  const lvl = (r) => r.meta.level || 2;
  // A level shows its settings and those below it; a setting set here or drifting shows at every level,
  // so nothing managed is out of sight. Finding looks through every level.
  const inLevel = (r) => lvl(r) <= level || rowSet(r) || r.drift;
  const visible = rows.filter((r) => (needle ? r.key.toLowerCase().includes(needle) || (r.meta.name || '').toLowerCase().includes(needle) : inLevel(r))
    && (!onlyHere || rowSet(r) || r.drift));
  const hiddenByLevel = needle ? 0 : rows.filter((r) => !inLevel(r)).length;
  const sections = {};
  visible.forEach((r) => { (sections[r.section] = sections[r.section] || []).push(r); });
  // Most important first: simple before intermediate before expert, then by importance (levels.py).
  Object.values(sections).forEach((l) => l.sort((x, y) => lvl(x) - lvl(y) || (x.meta.rank ?? 999) - (y.meta.rank ?? 999) || x.key.localeCompare(y.key)));
  const secRank = {};
  rows.forEach((r) => { secRank[r.section] = r.meta.section_rank ?? 99; });
  const order = (a, b) => (secRank[a] ?? 99) - (secRank[b] ?? 99) || a.localeCompare(b);
  const names = Object.keys(sections).sort(order);
  const allNames = names;
  if (allNames.join('|') !== state.toc.join('|')) setTimeout(() => patch({ toc: allNames }), 0);
  const setCount = rows.filter(rowSet).length;
  const shownVal = (r) => (rowSet(r) ? r.value : isSet(r.inherited_value) ? r.inherited_value : type === 'device' ? (r.reported ?? r.effective) : null);

  return html`<div class="tabhead"><form class="find" role="search" onSubmit=${(e) => e.preventDefault()}>
      <label class="vh" for="find">Find a setting</label>
      <input id="find" type="search" value=${q} placeholder=${`Find a setting (${rows.length})`} autocomplete="off" onInput=${(e) => setQ(e.target.value)} />
      ${q && html`<button type="button" class="quiet" onClick=${() => setQ('')}>Clear</button>`}${head}</form>
      <h2>${title}</h2></div>${sub && html`<p class="lead">${sub}</p>`}
    <p class="cardbar"><button class="link" onClick=${() => setOpen(new Set(allNames))}>Open all</button><button class="link" onClick=${() => setOpen(new Set())}>Close all</button>
      <span class="levels" role="radiogroup" aria-label="Settings level">${LEVELS.map(([n, label]) => html`<button type="button" role="radio" aria-checked=${level === n}
        class=${cls('lvl', level === n && 'on')} onClick=${() => { patch({ level: n }); try { localStorage.setItem('techo5ctl-level', String(n)); } catch { /* no storage */ } }}>${label}</button>`)}</span>
      <label><input type="checkbox" checked=${onlyHere} onChange=${(e) => setOnlyHere(e.target.checked)} /> Only what is set here</label>
      <span class="muted">${setCount} set ${type === 'device' ? 'on this device' : 'here'}${hiddenByLevel ? ` · ${hiddenByLevel} more in ${level === 1 ? 'Intermediate and Expert' : 'Expert'}` : ''}</span></p>
    ${names.length === 0 && html`<p class="note">Nothing matches.</p>`}
    <div class="cards">${!needle && !onlyHere && before}<${Actions} type=${type} id=${id} hide=${!!needle || onlyHere} />${type === 'fleet' ? html`<${WakeLibrary} hide=${!!needle || onlyHere} />` : html`<${WakeUpload} type=${type} id=${id} hide=${!!needle || onlyHere} />`}
    ${!needle && !onlyHere && names.length ? html`<h3>Settings</h3>` : ''}${names.map((n) => {
      const list = sections[n];
      const nset = list.filter((r) => rowSet(r)).length;
      const ndrift = list.filter((r) => r.drift).length;
      const nwait = list.filter((r) => (r.applied ? r.applied.waiting.length > 0
        : type === 'device' && !r.drift && (rowSet(r) || isSet(r.inherited_value)) && r.reported != null && !sameVal(r.reported, rowSet(r) ? r.value : r.inherited_value))).length;
      const withVal = list.filter((r) => isSet(shownVal(r)));
      const vals = withVal.length
        ? withVal.slice(0, 3).map((r) => `${r.meta.name || r.key} ${fmtVal(r.meta, shownVal(r))}`).join(' · ') + (withVal.length > 3 ? ' …' : '')
        : `${list.length} setting${list.length === 1 ? '' : 's'}, none managed`;
      const sum = html`${ndrift ? html`<span class="pill drift">${ndrift} drift</span>` : ''}${nwait ? html`<span class="pill wait">${nwait} applying</span>` : ''}${nset ? html`<span class="pill warn">${nset} set</span>` : ''}${vals}`;
      return html`<${Card} key=${n} name=${n} title=${n} sum=${sum} open=${!!needle || opened.has(n)}
        onToggle=${(o) => { if (needle || o === opened.has(n)) return; const s = new Set(opened); o ? s.add(n) : s.delete(n); setOpen(s); }}>
        ${list.map((r) => html`<${SettingRow} key=${r.key} row=${r} scope=${{ type, id }} knownModels=${knownModels}
          busy=${busyKey === r.key} onSet=${onSet} onReset=${onReset} onResolve=${onResolve} />`)}</${Card}>`;
    })}</div>`;
}

/* ---------------------------------------------------------------- actions */
function Actions({ type, id, hide }) {
  const [actions, setActions] = useState(null);
  const [busy, setBusy] = useState(null);
  const devs = devicesInScope(type, id);
  const sig = devs.map((d) => d.id).join(',');
  useEffect(() => {
    let dead = false;
    (async () => {
      // The contract lists actions per device only: take the union over up to 8 devices in scope.
      const sample = devs.filter((d) => d.online).slice(0, 8);
      const lists = await Promise.all(sample.map((d) => api('GET', `api/devices/${encodeURIComponent(d.id)}/actions`).catch(() => [])));
      const m = new Map();
      lists.flat().filter((a) => type === 'device' || !a.protected).forEach((a) => m.set(a.key, a));
      if (!dead) setActions([...m.values()]);
    })();
    return () => { dead = true; };
  }, [type, id, sig]);
  const [open, setOpenA] = useState(() => getOpen(openKey(type, id)).includes('__actions'));
  if (!actions || hide) return null;
  const online = devs.filter((d) => d.online).length;
  const run = async (a) => {
    const target = type === 'device' ? 'this device' : `${online} online device${online === 1 ? '' : 's'}`;
    if (DESTRUCTIVE.test(a.key + ' ' + (a.name || '')) && !(await confirmDlg(`${a.name || a.key}?`, `This will run "${a.name || a.key}" on ${target}.`, a.name || a.key))) return;
    setBusy(a.key);
    try {
      const r = await api('POST', `api/scopes/${type}/${encodeURIComponent(id)}/actions/${encodeURIComponent(a.key)}`, {});
      const n = (x) => (Array.isArray(x) ? x.length : Number(x) || 0);
      const extra = r ? [['offline', r.offline], ['failed', r.failed], ['without action', r.without_action]].filter(([, x]) => n(x)).map(([l, x]) => `${n(x)} ${l}`) : [];
      toast(`${a.name || a.key}: pressed on ${r ? n(r.pressed) : '?'}${extra.length ? ', ' + extra.join(', ') : ''}`, extra.length ? 'error' : 'info');
    } catch (e) { fail(e); }
    setBusy(null);
  };
  const toggle = (o) => { if (o === open) return; setOpenA(o); const k = openKey(type, id); const a = getOpen(k).filter((x) => x !== '__actions'); if (o) a.push('__actions'); putOpen(k, a); };
  const sum = type === 'device' ? `${actions.length} buttons` : `${actions.length} buttons, sent to ${online} online of ${devs.length}`;
  return html`<${Card} name="__actions" title="Buttons" sum=${sum} open=${open} onToggle=${toggle}>
    ${actions.length === 0 ? html`<p class="note">No buttons${online ? '' : ' (no device online)'}.</p>` : html`<div class="deckrow">${actions.map((a) =>
      html`<button class=${DESTRUCTIVE.test(a.key + ' ' + (a.name || '')) ? 'danger' : 'quiet'} disabled=${busy === a.key || !online} onClick=${() => run(a)}>${a.name || a.key}</button>`)}</div>`}
  </${Card}>`;
}

/* ------------------------------------------------------ wake word upload */
// A microWakeWord model (.zip with its .json and .tflite) sent to the online devices of this scope. The
// controller lets itself in on each device's setup page from the API link and sends it there.
function WakeUpload({ type, id, hide }) {
  const devs = devicesInScope(type, id);
  const online = devs.filter((d) => d.online).length;
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState(null);
  const [open, setOpenW] = useState(() => getOpen(openKey(type, id)).includes('__wakeupload'));
  if (hide) return null;
  const toggle = (o) => { if (o === open) return; setOpenW(o); const k = openKey(type, id); const a = getOpen(k).filter((x) => x !== '__wakeupload'); if (o) a.push('__wakeupload'); putOpen(k, a); };
  const name = (did) => (devs.find((d) => d.id === did) || {}).name || did;
  const send = async (e) => {
    e.preventDefault();
    if (!file) return;
    const target = type === 'device' ? 'this device' : `${online} online device${online === 1 ? '' : 's'}`;
    if (!(await confirmDlg(`Send ${file.name}?`, `The wake word goes to ${target}. On each, the controller opens the setup page for a moment and lets itself in from the API link; the screen says a browser was let in.`, 'Send', false))) return;
    setBusy(true); setRes(null);
    try {
      const form = new FormData(); form.append('file', file);
      const r = await upload(`api/scopes/${type}/${encodeURIComponent(id)}/wakewords`, form);
      setRes(r);
      toast(`${r.word}: sent to ${r.uploaded.length}${r.failed.length ? `, failed on ${r.failed.length}` : ''}`, r.failed.length ? 'error' : 'info');
    } catch (ex) { fail(ex); }
    setBusy(false);
  };
  return html`<${Card} name="__wakeupload" title="Upload a wake word" sum=${res ? `${res.word}: sent to ${res.uploaded.length}` : 'microWakeWord .zip'} open=${open} onToggle=${toggle}>
    <p class="note">A .zip with the model's <code>.json</code> and <code>.tflite</code> (microWakeWord). Once sent, choose it as <a href=${'#' + secId('Wake word')} onClick=${(e) => { e.preventDefault(); bus.emit({ type: 'toc', name: 'Wake word' }); }}>Wake word</a>, the first two settings in the Wake word card. A device keeps up to 8 words sent this way.</p>
    <form onSubmit=${send}>
      <label for=${'wz-' + type + id}>Wake word .zip</label>
      <input id=${'wz-' + type + id} type="file" accept=".zip,application/zip" onChange=${(e) => { setFile(e.target.files[0] || null); setRes(null); }} />
      <p><button class="btn primary" disabled=${busy || !file || !online}>${busy ? 'Sending…' : `Send to ${type === 'device' ? 'this device' : `${online} online device${online === 1 ? '' : 's'}`}`}</button></p>
    </form>
    ${res && html`<ul class="results">
      ${res.uploaded.map((u) => html`<li key=${u.id}><span class="ok">✓</span> ${name(u.id)}: ${u.answer}</li>`)}
      ${res.failed.map((u) => html`<li key=${u.id}><span class="bad">✗</span> ${name(u.id)}: ${u.error}</li>`)}
      ${res.offline.map((i) => html`<li key=${i} class="muted">${name(i)}: offline</li>`)}
      ${res.unsupported.map((i) => html`<li key=${i} class="muted">${name(i)}: cannot take wake words (no setup page let-in)</li>`)}</ul>`}
  </${Card}>`;
}

/* ------------------------------------------------------ wake word library */
// The fleet's words: kept by the controller and installed on every device that lacks one, when it
// connects (new devices too) and right after an upload. Removing one stops sending it; devices keep it.
function WakeLibrary({ hide }) {
  const { devices } = useApp();
  const [lib, setLib] = useState(null);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpenW] = useState(() => getOpen(openKey('fleet', 'fleet')).includes('__wakelib'));
  const load = useCallback(() => api('GET', 'api/wakewords').then(setLib, fail), []);
  useEffect(() => { if (open) load(); }, [open]);
  if (hide) return null;
  const toggle = (o) => { if (o === open) return; setOpenW(o); const k = openKey('fleet', 'fleet'); const a = getOpen(k).filter((x) => x !== '__wakelib'); if (o) a.push('__wakelib'); putOpen(k, a); };
  const name = (did) => ((devices || []).find((d) => d.id === did) || {}).name || did;
  const add = async (e) => {
    e.preventDefault();
    if (!file) return;
    if (!(await confirmDlg(`Add ${file.name} to the fleet?`, 'The controller keeps it and installs it on every device: the online ones now, the others (and new ones) when they connect. A word with the same phrase is replaced.', 'Add', false))) return;
    setBusy(true);
    try {
      const form = new FormData(); form.append('file', file);
      const r = await upload('api/wakewords', form);
      setLib({ ...(lib || {}), words: r.words });
      toast(`${r.word.phrase}: installed on ${r.installed.length}${r.failed.length ? `, failed on ${r.failed.length}` : ''}`, r.failed.length ? 'error' : 'info');
      setFile(null); e.target.reset();
    } catch (ex) { fail(ex); }
    setBusy(false);
  };
  const remove = async (w) => {
    const v = await ask({ title: `Remove ${w.phrase} from the library?`, message: 'The controller stops installing it.', ok: 'Remove',
      fields: [{ name: 'where', label: 'And on the devices', type: 'select', value: 'devices', options: [
        { value: 'devices', label: 'Remove it from every device too (offline ones when they connect)' },
        { value: 'keep', label: 'Leave it on the devices that have it' }] }] });
    if (!v) return;
    try {
      const r = await api('DELETE', `api/wakewords/${encodeURIComponent(w.key)}${v.where === 'devices' ? '?devices=1' : ''}`);
      if (r.from_devices) toast(`${w.phrase}: removed from ${r.removed_on.length}${r.failed.length ? `, refused by ${r.failed.length}: ${r.failed.map((f) => `${name(f.id)} (${f.error})`).join(', ')}` : ''}`, r.failed.length ? 'error' : 'info');
      load();
    } catch (ex) { fail(ex); }
  };
  const keep = async (r) => {
    try { await api('DELETE', `api/wakewords/removals/${encodeURIComponent(r.key)}`); load(); } catch (ex) { fail(ex); }
  };
  const removals = (lib && lib.removals) || [];
  const words = (lib && lib.words) || [];
  const status = (w) => {
    const parts = [`on ${w.have.length}`];
    if (w.missing.length) parts.push(`missing on ${w.missing.length}: ${w.missing.map(name).join(', ')}`);
    if (w.unknown.length) parts.push(`${w.unknown.length} offline or without install: ${w.unknown.map(name).join(', ')}`);
    return parts.join(' · ');
  };
  return html`<${Card} name="__wakelib" title="Wake words for every device" sum=${lib ? `${words.length} in the library` : 'microWakeWord .zip'} open=${open} onToggle=${toggle}>
    <p class="note">A .zip with the model's <code>.json</code> and <code>.tflite</code> (microWakeWord). The controller keeps it and installs it on every device that lacks it: the online ones now, the others and new devices when they connect. Then choose it as <a href=${'#' + secId('Wake word')} onClick=${(e) => { e.preventDefault(); bus.emit({ type: 'toc', name: 'Wake word' }); }}>Wake word</a>. A device keeps up to ${(lib && lib.max) || 8} words sent this way, so the library does too.</p>
    ${words.length ? html`<div class="tblwrap"><table class="tbl"><thead><tr><th>Phrase</th><th>Devices</th><th></th></tr></thead><tbody>
      ${words.map((w) => html`<tr key=${w.key}><td>${w.phrase}<div class="muted">${w.file}</div></td><td>${status(w)}</td>
        <td><button class="btn" onClick=${() => remove(w)}>Remove</button></td></tr>`)}</tbody></table></div>`
      : lib && html`<p class="muted">No words in the library yet.</p>`}
    ${removals.length > 0 && html`<p><b>Being removed from the devices</b></p>
      <p class="note">Each device that has one of these is asked to remove it when it connects. A word one of its wake word slots listens for stays until another is chosen; built-in words are never removed.</p>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Phrase</th><th>Still on</th><th></th></tr></thead><tbody>
      ${removals.map((r) => html`<tr key=${r.key}><td>${r.phrase}</td>
        <td>${r.still_on.length ? r.still_on.map(name).join(', ') : html`<span class="ok">none of the online devices</span>`}${r.unknown.length ? html`<div class="muted">${r.unknown.length} offline or without removal: ${r.unknown.map(name).join(', ')}</div>` : ''}</td>
        <td><button class="btn" onClick=${() => keep(r)}>Stop removing</button></td></tr>`)}</tbody></table></div>`}
    <form onSubmit=${add}>
      <label for="wz-lib">Wake word .zip</label>
      <input id="wz-lib" type="file" accept=".zip,application/zip" onChange=${(e) => setFile(e.target.files[0] || null)} />
      <p><button class="btn primary" disabled=${busy || !file}>${busy ? 'Adding…' : 'Add to every device'}</button></p>
    </form>
  </${Card}>`;
}

/* ------------------------------------------------- device: log, firmware, backups */
const enc = encodeURIComponent;
const mbOf = (n) => (n >= 1073741824 ? `${(n / 1073741824).toFixed(2)} GB` : `${(n / 1048576).toFixed(1)} MB`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : '–');
const LOG_RANK = { controller: 0, error: 1, warn: 2, info: 3, config: 3, debug: 5, verbose: 6 };

// The device's log as the controller keeps it (the newest 2000 lines, in memory): what it said before it
// went offline, and live while it is online. Asked for every 2 s while the card is open.
function DeviceLog({ id }) {
  const [lines, setLines] = useState([]);
  const [meta, setMeta] = useState(null);
  const [paused, setPaused] = useState(false);
  const [min, setMin] = useState('info');
  const [needle, setNeedle] = useState('');
  const last = useRef(0);
  const pausedRef = useRef(false);
  const box = useRef(null);
  const stick = useRef(true);
  pausedRef.current = paused;
  useEffect(() => {
    let dead = false; let timer;
    last.current = 0; setLines([]);
    const poll = async () => {
      if (!pausedRef.current) {
        try {
          const r = await api('GET', `api/devices/${enc(id)}/logs?after=${last.current}&limit=${last.current ? 2000 : 1000}`);
          if (dead) return;
          setMeta(r);
          if (r.lines.length) {
            last.current = r.lines[r.lines.length - 1].seq;
            setLines((l) => [...l, ...r.lines].slice(-2000));
          }
        } catch (e) { if (!dead && e.status !== 401) setMeta((m) => ({ ...(m || {}), error: e.message })); }
      }
      if (!dead) timer = setTimeout(poll, 2000);
    };
    poll();
    return () => { dead = true; clearTimeout(timer); };
  }, [id]);
  useEffect(() => { if (stick.current && box.current) box.current.scrollTop = box.current.scrollHeight; }, [lines, min, needle]);
  const n = needle.trim().toLowerCase();
  const shown = lines.filter((l) => (LOG_RANK[l.level] ?? 3) <= LOG_RANK[min] && (!n || l.text.toLowerCase().includes(n)));
  const text = () => shown.map((l) => `${new Date(l.at * 1000).toISOString()} ${l.level.toUpperCase()} ${l.text}`).join('\n');
  const save = () => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text() + '\n'], { type: 'text/plain' }));
    a.download = `techo5-log-${id}.txt`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  const t = (at) => new Date(at * 1000).toLocaleTimeString();
  return html`<div class="logbar">
      <select aria-label="Least level shown" value=${min} onChange=${(e) => setMin(e.target.value)}>
        ${['error', 'warn', 'info', 'debug'].map((l) => html`<option value=${l}>${l === 'warn' ? 'warnings' : l === 'error' ? 'errors' : l} and above</option>`)}</select>
      <input type="search" placeholder="Find" aria-label="Find in the log" value=${needle} onInput=${(e) => setNeedle(e.target.value)} />
      <button type="button" class="quiet" onClick=${() => setPaused(!paused)}>${paused ? 'Resume' : 'Pause'}</button>
      <button type="button" class="quiet" disabled=${!shown.length} onClick=${save}>Download</button></div>
    <div class="devlog" ref=${box} role="log" onScroll=${(e) => { const b = e.currentTarget; stick.current = b.scrollHeight - b.scrollTop - b.clientHeight < 40; }}>
      ${shown.map((l) => html`<div key=${l.seq} class=${'ll ll-' + l.level}><span class="lt">${t(l.at)}</span>${l.text}</div>`)}
      ${!shown.length && html`<div class="muted">${meta ? (lines.length ? 'Nothing at this level or with these words.' : 'No lines yet.') : 'Loading…'}</div>`}</div>
    <p class="note">${meta && meta.error ? html`<span class="bad">${meta.error}</span> · ` : ''}${meta ? (meta.online ? 'Live' : 'Offline: the last lines before it went') : ''}${paused ? ' (paused)' : ''}.
      The controller keeps the newest 2000 lines of each device in its memory only, from the level set by <code>DEVICE_LOG_LEVEL</code> (${meta ? meta.level : '…'}). They can name rooms and devices.</p>`;
}

// What the device says about updates, and the two things it can be asked.
function DeviceFirmware({ d }) {
  const st = d.status || {};
  const fw = st.firmware || {};
  const [busy, setBusy] = useState(false);
  const run = async (install) => {
    if (install && !(await confirmDlg(`Install ${fw.latest} on ${d.name}?`, 'The device downloads it and restarts into it; it goes back to what it runs now if the new version does not start.', 'Install', false))) return;
    setBusy(true);
    try { await api('POST', `api/devices/${enc(d.id)}/update`, { install }); toast(install ? `${d.name}: installing ${fw.latest}` : `${d.name}: looking for updates`); } catch (e) { fail(e); }
    setBusy(false);
  };
  if (!d.online) return html`<p class="muted">Offline. It runs <code>${d.version || '–'}</code>.</p>`;
  const newer = fw.latest && fw.latest !== (fw.current || d.version);
  return html`<dl class="kv">
      <dt>Runs</dt><dd><code>${fw.current || d.version || '–'}</code></dd>
      <dt>Offered</dt><dd>${fw.latest ? html`<code>${fw.latest}</code>${newer ? '' : html` <span class="ok">up to date</span>`}` : html`<span class="muted">–</span>`}</dd>
      ${fw.in_progress && html`<dt>Installing</dt><dd><progress max="100" value=${fw.progress ?? undefined}></progress> ${fw.progress !== null && fw.progress !== undefined ? `${Math.round(fw.progress)} %` : ''}</dd>`}
      ${st.update_status && html`<dt>Last update</dt><dd>${st.update_status}</dd>`}
      ${typeof st.free_space === 'number' && html`<dt>Free space</dt><dd>${mbOf(st.free_space * 1024)}</dd>`}</dl>
    <p><button type="button" class="quiet" disabled=${busy} onClick=${() => run(false)}>Check for updates</button>
      ${newer && !fw.in_progress && html` <button type="button" class="btn primary" disabled=${busy} onClick=${() => run(true)}>Install ${fw.latest}</button>`}</p>`;
}

// Settings backups of this device, and restoring one onto it: its own, or another device's (a replacement).
function DeviceBackups({ d }) {
  const [data, setData] = useState(null);
  const [all, setAll] = useState([]);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState(null);      // {backup, lists, notes}
  const load = useCallback(async () => {
    try {
      const [mine, every] = await Promise.all([api('GET', `api/devices/${enc(d.id)}/backups`), api('GET', 'api/backups')]);
      setData(mine); setAll(every.backups);
    } catch (e) { fail(e); }
  }, [d.id]);
  useEffect(() => { load(); }, [load]);
  const now = async () => {
    setBusy(true);
    try { const r = await api('POST', `api/devices/${enc(d.id)}/backups`, {}); toast(r.unchanged ? 'Nothing changed since the last backup; it is marked current' : 'Backup kept'); load(); } catch (e) { fail(e); load(); }
    setBusy(false);
  };
  const look = async (b) => {
    setBusy(true); setPreview(null);
    try { setPreview({ backup: b, ...(await api('POST', `api/devices/${enc(d.id)}/restore`, { backup_id: b.id })) }); } catch (e) { fail(e); }
    setBusy(false);
  };
  const apply = async () => {
    const b = preview.backup;
    if (!(await confirmDlg(`Restore onto ${d.name}?`, `The settings from ${b.device_name || b.device_id} of ${when(b.taken_at)} replace the device's, and it restarts its software.`, 'Restore and restart'))) return;
    setBusy(true);
    try { await api('POST', `api/devices/${enc(d.id)}/restore`, { backup_id: b.id, apply: true }); toast(`${d.name}: restored, restarting`); setPreview(null); } catch (e) { fail(e); }
    setBusy(false);
  };
  const del = async (b) => {
    if (!(await confirmDlg('Delete this backup?', `${when(b.taken_at)}, ${b.reason}. It cannot be brought back.`, 'Delete'))) return;
    try { await api('DELETE', `api/backups/${b.id}`); load(); } catch (e) { fail(e); }
  };
  if (!data) return html`<p class="muted">Loading…</p>`;
  const others = all.filter((b) => b.device_id !== d.id);
  const cfg = data.config;
  return html`<p class="note">The device's settings file, as its setup page hands it over: without keys, tokens or passwords. ${cfg.auto ? `Taken on its own every ${cfg.every_hours} h, the newest ${cfg.keep} kept` : 'Automatic backups are off'} (Settings); ones taken here stay until deleted.</p>
    ${data.error && html`<p class="bad">Last try ${when(data.error.at)}: ${data.error.error}</p>`}
    <p><button type="button" class="btn primary" disabled=${busy || !data.can} onClick=${now}>${busy ? 'Working…' : 'Back up now'}</button>
      ${!data.can && html` <span class="muted">${d.online ? 'Its firmware cannot let the controller in.' : 'Offline.'}</span>`}</p>
    ${data.backups.length ? html`<div class="tblwrap"><table class="tbl"><thead><tr><th>Taken</th><th>Software</th><th>Size</th><th></th></tr></thead><tbody>
      ${data.backups.map((b) => html`<tr key=${b.id}><td>${when(b.taken_at)}<div class="muted">${b.reason === 'auto' ? 'automatic' : 'by hand'}${b.confirmed_at - b.taken_at > 60 ? `, still current ${when(b.confirmed_at)}` : ''}</div></td>
        <td><code>${b.software || '–'}</code></td><td>${(b.size / 1024).toFixed(1)} kB</td>
        <td class="nowrap"><a class="btn" href=${`api/backups/${b.id}/file`} download>Download</a>
          <button type="button" class="btn" disabled=${busy || !data.can} onClick=${() => look(b)}>Restore…</button>
          <button type="button" class="link danger" onClick=${() => del(b)}>Delete</button></td></tr>`)}</tbody></table></div>`
      : html`<p class="muted">No backups of this device yet.</p>`}
    ${others.length > 0 && html`<label for=${'rb-' + d.id}>Restore another device's backup onto this one</label>
      <select id=${'rb-' + d.id} disabled=${busy || !data.can} onChange=${(e) => { const b = others.find((x) => String(x.id) === e.target.value); e.target.value = ''; if (b) look(b); }}>
        <option value="">Choose a backup…</option>
        ${others.map((b) => html`<option value=${b.id}>${b.device_name || b.device_id} (${b.model || '?'}) · ${when(b.taken_at)}</option>`)}</select>`}
    ${preview && html`<div class="preview"><b>${preview.backup.device_name || preview.backup.device_id}, ${when(preview.backup.taken_at)}</b>
      <p class="note">What ${d.name} says it would change:</p>
      ${preview.lists.map((l) => html`<p>${l.title}</p><ul>${l.items.map((i) => html`<li>${i}</li>`)}</ul>`)}
      ${preview.notes.map((n) => html`<p class="note">${n}</p>`)}
      <p><button type="button" class="btn danger" disabled=${busy} onClick=${apply}>Restore and restart</button>
        <button type="button" class="btn" onClick=${() => setPreview(null)}>Cancel</button></p></div>`}`;
}

// The backup the installer made before TECHO5 went on the unit (Fire OS's partitions): kept here as well.
function StockRows({ list, onChange, showDevice }) {
  const [open, setOpen] = useState(null);
  const del = async (b) => {
    if (!(await confirmDlg('Delete this installer backup?', `${b.label || 'Backup ' + b.id}, ${mbOf(b.total)}. If no other copy exists, the way back to Fire OS for this unit is gone with it.`, 'Delete'))) return;
    try { await api('DELETE', `api/stock/${b.id}`); onChange(); } catch (e) { fail(e); }
  };
  return html`<div class="tblwrap"><table class="tbl"><thead><tr><th>Backup</th><th>Size</th><th></th></tr></thead><tbody>
    ${list.map((b) => html`<tr key=${b.id}><td><b>${b.label || 'Backup ' + b.id}</b>${showDevice && html` · ${b.device_name || b.device_id}`}
        <div class="muted">${when(b.uploaded_at)} by ${b.uploaded_by}${b.note ? ` · ${b.note}` : ''}</div>
        ${b.holds.length > 0 && html`<div class="small">${b.holds.join('; ')}</div>`}
        ${b.sums && html`<div class=${b.sums === 'ok' ? 'small ok' : 'small bad'}>SHA256SUMS: ${b.sums === 'ok' ? 'every file checks out' : b.sums}</div>`}
        ${open === b.id && html`<ul class="small">${b.files.map((f) => html`<li><a href=${`api/stock/${b.id}/file?path=${enc(f.path)}`} download><code>${f.path}</code></a> ${mbOf(f.size)}</li>`)}</ul>`}</td>
      <td class="nowrap">${mbOf(b.total)}<div class="muted">${b.files.length} files</div></td>
      <td class="nowrap"><a class="btn" href=${`api/stock/${b.id}/file`} download>Download .tar</a>
        <button type="button" class="link" onClick=${() => setOpen(open === b.id ? null : b.id)}>${open === b.id ? 'Hide files' : 'Files'}</button>
        <button type="button" class="link danger" onClick=${() => del(b)}>Delete</button></td></tr>`)}</tbody></table></div>`;
}

function DeviceStock({ d }) {
  const [list, setList] = useState(null);
  const [note, setNote] = useState('');
  const [prog, setProg] = useState(null);       // [sent, total] while uploading
  const folder = useRef(null);
  const archive = useRef(null);
  const load = useCallback(async () => {
    try { setList((await api('GET', `api/devices/${enc(d.id)}/stock`)).backups); } catch (e) { fail(e); }
  }, [d.id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (folder.current) folder.current.setAttribute('webkitdirectory', ''); }, [list]);
  const send = async (files, asArchive) => {
    if (!files.length) return;
    const form = new FormData();
    form.append('note', note);
    for (const f of files) form.append(asArchive ? 'archive' : 'file', f, asArchive ? f.name : (f.webkitRelativePath || f.name));
    setProg([0, [...files].reduce((n, f) => n + f.size, 0)]);
    try {
      const r = await uploadWithProgress(`api/devices/${enc(d.id)}/stock`, form, (a, b) => setProg([a, b]));
      toast(`${r.label || 'Backup'}: ${r.files.length} files kept${r.sums === 'ok' ? ', checksums match' : ''}`);
      setNote(''); load();
    } catch (e) { fail(e); }
    setProg(null);
    if (folder.current) folder.current.value = '';
    if (archive.current) archive.current.value = '';
  };
  if (!list) return html`<p class="muted">Loading…</p>`;
  return html`<p class="note">The backup the installer made of this unit before TECHO5 went on it: Fire OS's partitions, the way back to Amazon's software (and the speaker tuning and the Home Assistant key). It is on the computer that ran the installer, in <code>${'backups/<serial>'}</code>; keep a copy here too. Kept encrypted; each download is in the audit. Writing one back goes as the installer's guide says, from TWRP or fastboot, not from here.</p>
    ${list.length ? html`<${StockRows} list=${list} onChange=${load} />` : html`<p class="muted">None kept for this device yet.</p>`}
    <label for=${'sn-' + d.id}>Note (optional)</label>
    <input id=${'sn-' + d.id} value=${note} maxlength="2000" placeholder="e.g. before the first install, Fire OS 6.5.7.5" onInput=${(e) => setNote(e.target.value)} />
    <div class="btns">
      <label class="btn primary">Upload the folder…<input ref=${folder} type="file" multiple hidden disabled=${!!prog} onChange=${(e) => send(e.target.files, false)} /></label>
      <label class="btn">Upload a .zip or .tar…<input ref=${archive} type="file" hidden accept=".zip,.tar,.gz,.tgz,.xz,.bz2" disabled=${!!prog} onChange=${(e) => send(e.target.files, true)} /></label>
    </div>
    ${prog && html`<p><progress max=${prog[1] || 1} value=${prog[0]}></progress> ${mbOf(prog[0])} of ${mbOf(prog[1])}${prog[0] >= prog[1] ? ', encrypting…' : ''}</p>`}
    <p class="small muted">Choose the unit's own folder (the one named by its serial). Several GB take a while; behind a proxy with an upload limit, copy it to the controller and run <code>${`python -m techo5ctl.stock add --device ${d.id} <folder>`}</code> in its container.</p>`;
}

function StockOrphans() {
  const { devices } = useApp();
  const [list, setList] = useState([]);
  const load = useCallback(async () => {
    try { setList((await api('GET', 'api/stock')).backups); } catch (e) { fail(e); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const gone = list.filter((b) => !devices.some((x) => x.id === b.device_id));
  if (!gone.length) return null;
  return html`<fieldset><legend>Installer backups of removed devices</legend>
    <p class="note">Kept when a device is removed: they are still its way back to Fire OS.</p>
    <${StockRows} list=${gone} onChange=${load} showDevice /></fieldset>`;
}

/* ----------------------------------------------------------------- pages */
function PageHead({ title, sub, children }) {
  return html`<div class="tabhead">${children ? html`<div class="head-actions">${children}</div>` : html`<span></span>`}<h2>${title}</h2></div>${sub && html`<p class="lead">${sub}</p>`}`;
}

function ScopePage({ type, id, title, sub }) {
  const n = devicesInScope(type, id).length;
  return html`<${ScopeSettings} key=${type + id} type=${type} id=${id} title=${title} sub=${sub || `${n} device${n === 1 ? '' : 's'}`} />`;
}

function GroupSelect({ value, onChange, exclude, none = '(none)', id }) {
  const { groups } = useApp();
  const banned = exclude !== undefined ? groupDescendantIds(exclude) : [];
  const flat = [];
  const walk = (parent, depth) => groups.filter((g) => (g.parent_id ?? null) === parent).forEach((g) => { flat.push([g, depth]); walk(g.id, depth + 1); });
  walk(null, 0);
  return html`<select id=${id} value=${value ?? ''} onChange=${(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}>
    <option value="">${none}</option>
    ${flat.filter(([g]) => !banned.includes(String(g.id))).map(([g, d]) => html`<option value=${g.id}>${' '.repeat(d)}${g.name}</option>`)}</select>`;
}

function AdoptForm({ device, imports }) {
  const match = imports.find((i) => (i.mac && device.mac && i.mac.toLowerCase() === device.mac.toLowerCase()) || (i.title && i.title === device.name) || (i.host && i.host === device.ip)
    || (i.device_id && String(i.device_id) === String(device.id)));
  const [psk, setPsk] = useState('');
  const [busy, setBusy] = useState(false);
  const go = async (e) => {
    e.preventDefault(); setBusy(true);
    try { await api('POST', `api/devices/${encodeURIComponent(device.id)}/adopt`, { psk: psk.trim() }); toast(`Adopted ${device.name}`); await loadDevices(); }
    catch (ex) { fail(ex); }
    setBusy(false);
  };
  return html`<form class="adopt" onSubmit=${go}>
    <input type="password" placeholder="Noise PSK (base64)" value=${psk} onInput=${(e) => setPsk(e.target.value)} autocomplete="off" />
    ${imports.length ? html`<select value="" onChange=${(e) => { setPsk(e.target.value); e.target.value = ''; }}>
      <option value="">from Home Assistant…</option>
      ${[...(match ? [match] : []), ...imports.filter((i) => i !== match)].map((i) => html`<option value=${i.psk}>${i === match ? '✓ ' : ''}${i.title || i.host || i.mac}</option>`)}</select>` : ''}
    <button class="btn primary" disabled=${busy || !psk.trim()}>Adopt</button></form>`;
}

function ManualAdd() {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ host: '', port: '6053', psk: '' });
  const [busy, setBusy] = useState(false);
  const go = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      await api('POST', 'api/devices', { host: f.host.trim(), port: Number(f.port) || 6053, psk: f.psk.trim() });
      toast(`Added ${f.host}`); setF({ host: '', port: '6053', psk: '' }); setOpen(false); await loadDevices();
    } catch (ex) { fail(ex); }
    setBusy(false);
  };
  if (!open) return html`<button class="btn" onClick=${() => setOpen(true)}>Add device manually</button>`;
  return html`<form class="manual" onSubmit=${go}>
    <input placeholder="host or IP" value=${f.host} onInput=${(e) => setF({ ...f, host: e.target.value })} required />
    <input class="port" type="number" placeholder="port" value=${f.port} onInput=${(e) => setF({ ...f, port: e.target.value })} />
    <input type="password" placeholder="Noise PSK" value=${f.psk} onInput=${(e) => setF({ ...f, psk: e.target.value })} required />
    <button class="btn primary" disabled=${busy}>Add</button><button type="button" class="btn" onClick=${() => setOpen(false)}>Cancel</button></form>`;
}

function DevicesPage() {
  const { devices } = useApp();
  const [imports, setImports] = useState([]);
  useEffect(() => { api('GET', 'api/import/ha').then((r) => setImports(importEntries(r))).catch(() => {}); }, []);
  const pending = devices.filter((d) => d.pending);
  const known = devices.filter((d) => !d.pending);
  const assign = async (d, gid) => { try { await api('PATCH', `api/devices/${encodeURIComponent(d.id)}`, { group_id: gid }); await Promise.all([loadDevices(), loadGroups()]); } catch (e) { fail(e); } };
  const forget = async (d) => {
    if (!(await confirmDlg(`Forget ${d.name}?`, 'The controller stops managing this device. Its settings stay as they are.', 'Forget'))) return;
    try { await api('DELETE', `api/devices/${encodeURIComponent(d.id)}`); await Promise.all([loadDevices(), loadGroups()]); } catch (e) { fail(e); }
  };
  return html`<${PageHead} title="Devices" sub=${`${known.length} managed, ${pending.length} pending`}><${ManualAdd} /></${PageHead}>
    ${pending.length ? html`<fieldset><legend>Waiting for adoption</legend>
      ${pending.map((d) => html`<div class="pend-row" key=${d.id}><div><b>${d.name}</b> <code>${d.ip}</code> ${d.mac && html`<code class="muted">${d.mac}</code>`}</div><${AdoptForm} device=${d} imports=${imports} /></div>`)}</fieldset>` : ''}
    <div class="tblwrap"><table class="tbl devtbl"><thead><tr><th></th><th>Name</th><th>Model</th><th>Version</th><th>IP</th><th>Group</th><th>Drift</th><th>Seen</th><th></th></tr></thead>
      <tbody>${known.map((d) => html`<tr key=${d.id}>
        <td class="dv-dot"><${Dot} on=${d.online} /></td>
        <td class="dv-name"><a href=${href('device', d.id)}><b>${d.name}</b></a></td>
        <td class="dv-model">${d.model ? html`<a href=${href('model', d.model)}>${d.model}</a>` : '–'}</td>
        <td class="dv-ver"><code>${d.version || '–'}</code></td><td class="dv-ip"><code>${d.ip || '–'}</code></td>
        <td class="dv-group"><${GroupSelect} value=${d.group_id} onChange=${(g) => assign(d, g)} /></td>
        <td class="dv-drift">${d.drift_count ? html`<span class="pill drift">${d.drift_count}</span>` : html`<span class="muted">0</span>`}</td>
        <td class="dv-seen muted">${d.online ? 'now' : ago(d.last_seen)}</td>
        <td class="dv-act"><button class="link" onClick=${() => forget(d)}>Forget</button></td></tr>`)}
        ${known.length === 0 && html`<tr><td colspan="9" class="muted pad">No devices yet. Adopt a discovered one or add by host.</td></tr>`}</tbody></table></div>`;
}

function DevicePage({ id }) {
  const { devices } = useApp();
  const d = devices.find((x) => String(x.id) === String(id));
  const [imports, setImports] = useState([]);
  useEffect(() => { api('GET', 'api/import/ha').then((r) => setImports(importEntries(r))).catch(() => {}); }, []);
  useEffect(() => {
    const card = sessionStorage.getItem('techo5ctl-scroll');
    if (!card || !d) return;
    sessionStorage.removeItem('techo5ctl-scroll');
    setTimeout(() => { const el = document.getElementById(secId(card)); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 150);
  }, [id, !!d]);
  if (!d) return html`<p class="muted pad">Device not found. <a href=${href('devices')}>Back to devices</a></p>`;
  const rename = async () => {
    const v = await ask({ title: 'Rename device', fields: [{ name: 'name', label: 'Name', value: d.name }], ok: 'Save', danger: false });
    if (v && v.name.trim() && v.name !== d.name) { try { await api('PATCH', `api/devices/${encodeURIComponent(d.id)}`, { name: v.name.trim() }); toast(`Renamed to ${v.name.trim()}; the device restarts to announce it`); loadDevices(); } catch (e) { fail(e); } }
  };
  const assign = async (g) => { try { await api('PATCH', `api/devices/${encodeURIComponent(d.id)}`, { group_id: g }); await Promise.all([loadDevices(), loadGroups()]); } catch (e) { fail(e); } };
  const path = d.group_id !== null && d.group_id !== undefined ? groupPath(d.group_id).map((g) => g.name).join(' / ') : '';
  const sub = html`${d.online ? 'Online' : `Offline, last seen ${ago(d.last_seen) || 'never'}`} · ${d.model || 'unknown model'} · <code>${d.version || '–'}</code> · <code>${d.ip || '–'}</code>`;
  const title = html`<${Dot} on=${d.online} /> ${d.name}`;
  if (d.pending) return html`<${PageHead} title=${title} sub=${sub} /><fieldset><legend>Waiting for adoption</legend><${AdoptForm} device=${d} imports=${imports} /></fieldset>`;
  const chain = `fleet${d.model ? ` → model ${d.model}` : ''}${path ? ' → ' + path.replace(/ \/ /g, ' → ') : ''} → this device`;
  const before = html`<${DeviceCard} name="__group" title="Group" sum=${path || 'No group'} store=${'device:' + d.id}>
      <label for="grp">Group</label><${GroupSelect} id="grp" value=${d.group_id} onChange=${assign} />
      <p class="note">Settings come from ${chain}; the most specific wins.</p></${DeviceCard}>
    <${DeviceCard} name="__key" title="Home Assistant key" sum="For adding the device to Home Assistant" store=${'device:' + d.id}><${HaKey} id=${d.id} /></${DeviceCard}>
    <${DeviceCard} name="__backups" title="Backups" sum="Its settings, kept by the controller" store=${'device:' + d.id} lazy><${DeviceBackups} d=${d} /></${DeviceCard}>
    <${DeviceCard} name="__stock" title="Way back to Fire OS" sum="The installer's backup of this unit" store=${'device:' + d.id} lazy><${DeviceStock} d=${d} /></${DeviceCard}>
    <${DeviceCard} name="__firmware" title="Firmware" sum=${fwSum(d)} store=${'device:' + d.id}><${DeviceFirmware} d=${d} /></${DeviceCard}>
    <${DeviceCard} name="__log" title="Log" sum=${d.online ? 'Live' : 'The last lines before it went offline'} store=${'device:' + d.id} lazy><${DeviceLog} id=${d.id} /></${DeviceCard}>`;
  return html`<${ScopeSettings} key=${'device' + d.id} type="device" id=${d.id} title=${title} sub=${sub}
    head=${html`<button type="button" class="quiet" onClick=${rename}>Rename</button>`} before=${before} />`;
}

// A card of the device page that is not settings, kept open or shut as the setting cards are.
// lazy: the contents exist only while the card is open (they ask the controller for data).
function DeviceCard({ name, title, sum, store, lazy, children }) {
  const k = 'techo5ctl-open-' + store;
  const [open, setO] = useState(() => getOpen(k).includes(name));
  const toggle = (o) => { if (o === open) return; setO(o); const a = getOpen(k).filter((x) => x !== name); if (o) a.push(name); putOpen(k, a); };
  return html`<${Card} name=${name} title=${title} sum=${sum} open=${open} onToggle=${toggle}>${!lazy || open ? children : ''}</${Card}>`;
}

function fwSum(d) {
  const fw = (d.status || {}).firmware || {};
  if (fw.in_progress) return `Installing ${fw.latest || ''}${fw.progress !== null && fw.progress !== undefined ? ` (${Math.round(fw.progress)} %)` : ''}`;
  if (fw.latest && fw.latest !== (fw.current || d.version)) return `${fw.latest} offered`;
  return d.version || '–';
}

// The device's encryption key, for adding it to Home Assistant. Fetched only on "Show", never kept
// past this page, and every reveal is audited server-side.
function HaKey({ id }) {
  const [psk, setPsk] = useState(null);
  useEffect(() => setPsk(null), [id]);
  const show = async () => {
    try { setPsk((await api('GET', `api/devices/${encodeURIComponent(id)}/key`)).psk); } catch (e) { fail(e); }
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(psk); toast('Key copied'); }
    catch { toast('Copy failed: select the key and copy it by hand', 'error'); }
  };
  return html`<p class="note">Home Assistant asks for this encryption key when it adds the device (ESPHome integration).</p>
    ${psk === null
      ? html`<p><button type="button" class="quiet" onClick=${show}>Show key</button></p>`
      : html`<div class="hakey-row"><code class="hakey-val" onClick=${(e) => window.getSelection().selectAllChildren(e.currentTarget)}>${psk}</code>
          <button type="button" class="quiet" onClick=${copy}>Copy</button><button type="button" class="quiet" onClick=${() => setPsk(null)}>Hide</button></div>`}`;
}

function ModelsPage() {
  const { devices } = useApp();
  const models = [...new Set(devices.filter((d) => !d.pending && d.model).map((d) => d.model))].sort();
  return html`<${PageHead} title="Models" sub="Discovered from the devices; settings here apply to every device of that model." />
    <div class="models">${models.map((m) => { const ds = devices.filter((d) => d.model === m); return html`<a class="mcard" href=${href('model', m)}>
      <b>${m}</b><span class="muted">${ds.length} device${ds.length === 1 ? '' : 's'}, ${ds.filter((d) => d.online).length} online</span></a>`; })}
    ${models.length === 0 && html`<p class="muted">No models yet.</p>`}</div>`;
}

function GroupsPage() {
  const { groups, devices } = useApp();
  const [dragOver, setDragOver] = useState(null);
  const assign = async (deviceId, gid) => {
    try { await api('PATCH', `api/devices/${encodeURIComponent(deviceId)}`, { group_id: gid }); await Promise.all([loadDevices(), loadGroups()]); } catch (e) { fail(e); }
  };
  const create = async (parent) => {
    const v = await ask({ title: parent ? `New group in ${groupById(parent).name}` : 'New group', fields: [{ name: 'name', label: 'Name' }], ok: 'Create', danger: false });
    if (v && v.name.trim()) { try { await api('POST', 'api/groups', { name: v.name.trim(), parent_id: parent ?? null }); loadGroups(); } catch (e) { fail(e); } }
  };
  const rename = async (g) => {
    const v = await ask({ title: 'Rename group', fields: [{ name: 'name', label: 'Name', value: g.name }], ok: 'Save', danger: false });
    if (v && v.name.trim() && v.name !== g.name) { try { await api('PATCH', `api/groups/${g.id}`, { name: v.name.trim() }); loadGroups(); } catch (e) { fail(e); } }
  };
  const move = async (g) => {
    const opts = [{ value: '', label: '(top level)' }];
    const walk = (p, dep) => groups.filter((x) => (x.parent_id ?? null) === p).forEach((x) => { if (!groupDescendantIds(g.id).includes(String(x.id))) opts.push({ value: String(x.id), label: ' '.repeat(dep) + x.name }); walk(x.id, dep + 1); });
    walk(null, 0);
    const v = await ask({ title: `Move ${g.name}`, fields: [{ name: 'parent', label: 'New parent', type: 'select', options: opts, value: g.parent_id === null || g.parent_id === undefined ? '' : String(g.parent_id) }], ok: 'Move', danger: false });
    if (v) { try { await api('PATCH', `api/groups/${g.id}`, { parent_id: v.parent === '' ? null : Number(v.parent) }); await Promise.all([loadGroups(), loadDevices()]); } catch (e) { fail(e); } }
  };
  const del = async (g) => {
    if (!(await confirmDlg(`Delete ${g.name}?`, 'Its settings are removed. Child groups and devices move up one level.', 'Delete'))) return;
    try { await api('DELETE', `api/groups/${g.id}`); await Promise.all([loadGroups(), loadDevices()]); } catch (e) { fail(e); }
  };
  const drop = (e, gid) => {
    e.preventDefault(); setDragOver(null);
    const did = e.dataTransfer.getData('text/plain');
    if (did) assign(did, gid);
  };
  const dz = (gid) => ({
    onDragOver: (e) => { e.preventDefault(); setDragOver(String(gid)); },
    onDragLeave: () => setDragOver(null), onDrop: (e) => drop(e, gid === 'none' ? null : gid),
  });
  const chip = (d) => html`<span class="chip" key=${d.id} draggable="true" onDragStart=${(e) => e.dataTransfer.setData('text/plain', String(d.id))}>
    <${Dot} on=${d.online} /><a href=${href('device', d.id)}>${d.name}</a>
    <${GroupSelect} value=${d.group_id} onChange=${(g) => assign(d.id, g)} none="unassigned" /></span>`;
  const node = (g, depth) => html`<div class="gnode" key=${g.id}>
    <div class=${cls('ghead', dragOver === String(g.id) && 'over')} ...${dz(g.id)}>
      <a class="gname" href=${href('group', g.id)}>${g.name}</a>
      <span class="muted">${devices.filter((d) => String(d.group_id) === String(g.id)).length} direct</span>
      <span class="grow"></span>
      <button class="link" onClick=${() => create(g.id)}>+ subgroup</button><button class="link" onClick=${() => rename(g)}>Rename</button>
      <button class="link" onClick=${() => move(g)}>Move</button><button class="link danger" onClick=${() => del(g)}>Delete</button></div>
    <div class="gdevs" ...${dz(g.id)}>${devices.filter((d) => String(d.group_id) === String(g.id)).map(chip)}</div>
    <div class="gkids">${groups.filter((x) => String(x.parent_id) === String(g.id)).map((x) => node(x, depth + 1))}</div></div>`;
  const unassigned = devices.filter((d) => !d.pending && (d.group_id === null || d.group_id === undefined));
  return html`<${PageHead} title="Groups" sub="Nested; a device is in one group and inherits from its ancestors. Drag a device chip onto a group, or use its select."><button class="btn primary" onClick=${() => create(null)}>New group</button></${PageHead}>
    <div class="tree">${groups.filter((g) => g.parent_id === null || g.parent_id === undefined).map((g) => node(g, 0))}
      ${groups.length === 0 && html`<p class="muted pad">No groups yet.</p>`}</div>
    <fieldset class=${cls(dragOver === 'none' && 'over')} ...${dz('none')}><legend>Devices in no group</legend>
      <div class="gdevs">${unassigned.map(chip)}${unassigned.length === 0 && html`<span class="muted">All devices are in a group.</span>`}</div></fieldset>`;
}

function AuditPage() {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => api('GET', 'api/audit?limit=200').then(setRows).catch(fail), []);
  useEffect(() => { load(); }, [load]);
  useBus((e) => {
    if (e.row || e.entry) setRows((r) => [e.row || e.entry, ...(r || [])].slice(0, 200));
    else load();
  }, ['audit']);
  const v = (x) => (x === null || x === undefined ? '–' : typeof x === 'object' ? JSON.stringify(x) : String(x));
  const scope = (r) => r.scope || [r.scope_type, r.scope_id].filter(Boolean).join(':') || '–';
  return html`<${PageHead} title="Audit" sub="Every write, newest first. Updates live." />
    ${!rows ? html`<p class="muted">Loading…</p>` : html`<div class="tblwrap"><table class="tbl"><thead><tr><th>When</th><th>Who</th><th>Scope</th><th>Key</th><th>Old</th><th>New</th><th>Devices</th></tr></thead>
      <tbody>${rows.map((r, i) => html`<tr key=${r.id ?? i}><td class="muted" title=${r.ts}>${r.ts ? new Date(r.ts).toLocaleString() : ''}</td><td>${r.who || r.user || ''}</td><td><code>${scope(r)}</code></td>
        <td><code>${r.key}</code></td><td>${v(r.old ?? r.old_value)}</td><td>${v(r.new ?? r.new_value)}</td><td>${Array.isArray(r.devices) ? r.devices.length : v(r.devices)}</td></tr>`)}
        ${rows.length === 0 && html`<tr><td colspan="7" class="muted pad">No entries.</td></tr>`}</tbody></table></div>`}`;
}

function FirmwarePage() {
  const [data, setData] = useState(null);
  const [form, setForm] = useState({ arch: 'arm-dot', version: '', notes: '', rootfs_key: '' });
  const [files, setFiles] = useState({ binary: null, rootfs: null, pack: null, index: null });
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api('GET', 'api/firmware').then(setData).catch(fail), []);
  useEffect(() => { load(); }, [load]);
  const loadSoon = useMemo(() => debounce(load, 1000), [load]);
  useBus(() => loadSoon(), ['status', 'device']);
  const mb = (n) => `${(n / 1048576).toFixed(1)} MB`;
  const [pilots, setPilots] = useState(null);
  const [hours, setHours] = useState('');
  useEffect(() => {
    if (data && pilots === null) {
      setPilots(data.rollout.pilots.map((p) => p.id));
      setHours(data.rollout.release_after_hours ? String(data.rollout.release_after_hours) : '');
    }
  }, [data]);
  const saveRollout = async (e) => {
    e.preventDefault();
    try {
      const r = await api('PUT', 'api/firmware/rollout', { pilots, release_after_hours: hours ? Number(hours) : null });
      toast(r.pilots.length ? `${r.pilots.length} pilot device${r.pilots.length === 1 ? '' : 's'}` : 'No pilots: new builds go to every device at once');
      load();
    } catch (ex) { fail(ex); }
  };
  const release = async (b) => {
    if (!(await confirmDlg(`Offer ${b.version} to every ${b.arch} device?`, 'The devices that are not pilots are then offered it too; where "Install updates automatically" is on, they install it.', 'Release', false))) return;
    try { await api('POST', `api/firmware/${enc(b.arch)}/release`, {}); toast(`${b.version}: offered to every ${b.arch} device`); load(); } catch (ex) { fail(ex); }
  };
  const devUpdate = async (dv, install) => {
    const fw = (dv.status || {}).firmware || {};
    if (install && !(await confirmDlg(`Install ${fw.latest} on ${dv.name}?`, 'The device downloads it and restarts into it.', 'Install', false))) return;
    try { await api('POST', `api/devices/${enc(dv.id)}/update`, { install }); toast(install ? `${dv.name}: installing` : `${dv.name}: looking for updates`); } catch (ex) { fail(ex); }
  };
  // What a device downloads in full: the daemon, and the delta pack or else the whole root filesystem.
  const needs = (b) => (b ? b.binary.size + (b.pack ? b.pack.size : b.rootfs ? b.rootfs.size : 0) : 0);
  const devLine = (dv, b) => {
    const st = dv.status || {};
    const fw = st.firmware || {};
    const low = b && typeof st.free_space === 'number' && st.free_space * 1024 < needs(b) && dv.version !== b.version;
    const newer = fw.latest && fw.latest !== (fw.current || dv.version);
    return html`<div class="fwdev" key=${dv.id}>
      <div><${Dot} on=${dv.online} /> <a href=${href('device', dv.id)}>${dv.name}</a>${dv.pilot ? html` <span class="pill">pilot</span>` : ''}
        <span class=${cls('muted', b && dv.version === b.version && 'ok')}> ${dv.version || ''}${b && dv.version === b.version ? ' ✓' : ''}</span></div>
      ${dv.online && html`<div class="muted small">
        ${fw.in_progress ? html`installing <progress max="100" value=${fw.progress ?? undefined}></progress> ` : newer ? html`offered <code>${fw.latest}</code> ` : ''}
        ${st.update_status ? html`· ${st.update_status} ` : ''}
        ${typeof st.free_space === 'number' ? html`· <span class=${low ? 'bad' : ''} title=${low ? `The build is ${mb(needs(b))} to download` : ''}>${mb(st.free_space * 1024)} free${low ? ', may be too little' : ''}</span>` : ''}</div>`}
      ${dv.online && html`<div class="deckrow"><button class="link" onClick=${() => devUpdate(dv, false)}>Check</button>${newer && !fw.in_progress ? html`<button class="link" onClick=${() => devUpdate(dv, true)}>Install</button>` : ''}</div>`}</div>`;
  };
  const archs = data ? [...new Set([...Object.keys(data.devices), ...data.builds.map((b) => b.arch)])].sort() : [];
  // Rootfs keys the devices of the chosen arch take, when not the arch itself (athena: arm-athena on arm).
  const keysFor = (a) => [...new Set(((data && data.devices[a]) || []).map((d) => d.rootfs_key).filter((k) => k && k !== a))];
  const send = async (e) => {
    e.preventDefault();
    if (!files.binary) return;
    const who = (data.devices[form.arch] || []).length;
    if (!(await confirmDlg(`Offer ${form.version} to ${form.arch}?`, `Every ${form.arch} device built for this controller (${who} known) is offered it in Home Assistant, and installs it on its own where "Install updates automatically" is on. It replaces the build offered now.`, 'Upload', false))) return;
    setBusy(true);
    try {
      const f = new FormData();
      Object.entries(form).forEach(([k, v]) => f.append(k, v));
      f.append('binary', files.binary);
      ['rootfs', 'pack', 'index'].forEach((k) => files[k] && f.append(k, files[k]));
      const b = await upload('api/firmware', f);
      toast(`${b.version} offered to ${b.arch}`);
      setFiles({ binary: null, rootfs: null, pack: null, index: null });
      load();
    } catch (ex) { fail(ex); }
    setBusy(false);
  };
  const remove = async (arch) => {
    if (!(await confirmDlg(`Stop offering ${arch}'s build?`, 'Devices of this architecture then ask their release channel again (GitHub), and are offered the official release.'))) return;
    try { await api('DELETE', `api/firmware/${encodeURIComponent(arch)}`); toast(`${arch}: no build offered`); load(); } catch (ex) { fail(ex); }
  };
  const copy = () => navigator.clipboard && navigator.clipboard.writeText(data.public_key).then(() => toast('Public key copied'));
  if (!data) return html`<${PageHead} title="Firmware" /><p class="muted">Loading…</p>`;
  return html`<${PageHead} title="Firmware" sub="Builds of your own, signed by this controller and offered to its devices before their release channel." />
    <fieldset><legend>Signing key</legend>
      <p class="note">A device takes builds from here only if its firmware was built with this public key and this controller's address (<code>update.customKey</code>, <code>update.customURL</code>). The private half stays in the controller's data folder.</p>
      <p><code class="wrapcode">${data.public_key}</code> <button class="btn" type="button" onClick=${copy}>Copy</button></p></fieldset>
    <fieldset><legend>Automatic builds</legend>
      ${data.autobuild ? html`<p><span class=${data.autobuild.result === 'ok' ? 'ok' : 'bad'}>${data.autobuild.result === 'ok' ? '✓' : '✗'}</span> ${data.autobuild.message}</p>
        <p class="note">Last run ${new Date(data.autobuild.at).toLocaleString()}${data.autobuild.release ? html` · release <code>${data.autobuild.release}</code>` : ''}${data.autobuild.upstream ? html` · upstream <code>${data.autobuild.upstream}</code>` : ''}${data.autobuild.fork ? html` · sglabs <code>${data.autobuild.fork}</code>` : ''}</p>`
        : html`<p class="muted">No automatic build has run yet.</p>`}
      <p class="note">Every hour nero checks for a new official release or new commits on the fork's <code>sglabs</code> branch, merges upstream into it, runs the tests, builds and offers the result here. A conflict or failed test offers nothing and shows here and in Unraid's notifications.</p></fieldset>
    <fieldset><legend>Offered now</legend>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Architecture</th><th>Build</th><th>Devices</th><th></th></tr></thead><tbody>
      ${archs.map((a) => { const b = data.builds.find((x) => x.arch === a); const devs = data.devices[a] || [];
        return html`<tr key=${a}><td><code>${a}</code></td>
          <td>${b ? html`<b>${b.version}</b>${b.stage === 'pilot' ? html` <span class="pill drift">with the pilots</span><div class="muted">since ${new Date(b.pilot_since * 1000).toLocaleString()}; the others are offered <code>${b.previous || '–'}</code></div>
              <button class="btn" type="button" onClick=${() => release(b)}>Release to every device</button>` : ''}<br /><span class="muted">${mb(b.binary.size)} daemon${b.rootfs ? ` · ${mb(b.rootfs.size)} root filesystem${b.rootfs_key && b.rootfs_key !== b.arch ? ` (${b.rootfs_key})` : ''}` : ''}${b.pack ? ' · delta' : ''} · ${new Date(b.uploaded_at * 1000).toLocaleString()}</span>` : html`<span class="muted">none: the release channel</span>`}</td>
          <td>${devs.length ? devs.map((d) => devLine(d, b)) : html`<span class="muted">–</span>`}</td>
          <td>${b && html`<button class="btn danger" type="button" onClick=${() => remove(a)}>Remove</button>`}</td></tr>`; })}
      ${archs.length === 0 && html`<tr><td colspan="4" class="muted pad">No devices and no builds yet.</td></tr>`}</tbody></table></div></fieldset>
    <fieldset><legend>Staged rollout</legend>
      <p class="note">A new build goes to the pilot devices of its architecture first. The others keep being offered the build before it, never nothing: a device the controller offers nothing asks its release channel, which would put the official release over yours. Release it by hand, or let it go on its own once every pilot is online and runs it for the hours below.</p>
      ${pilots === null ? html`<p class="muted">Loading…</p>` : html`<form onSubmit=${saveRollout}>
        ${archs.filter((a) => (data.devices[a] || []).length).map((a) => html`<p class="pilotrow"><code>${a}</code> ${(data.devices[a] || []).map((dv) => html`<label class="check" key=${dv.id}>
          <input type="checkbox" checked=${pilots.includes(dv.id)} onChange=${(e) => setPilots(e.target.checked ? [...pilots, dv.id] : pilots.filter((x) => x !== dv.id))} /> ${dv.name}</label>`)}</p>`)}
        <label for="fw-hours">Release on its own after (hours; empty: only by hand)</label>
        <input id="fw-hours" type="number" min="1" max="720" step="1" value=${hours} onInput=${(e) => setHours(e.target.value)} />
        <p><button class="btn primary">Save</button></p></form>`}</fieldset>
    <fieldset><legend>Upload a build</legend>
      <form onSubmit=${send}>
        <label for="fw-arch">Architecture</label>
        <input id="fw-arch" list="fw-archs" value=${form.arch} onInput=${(e) => setForm({ ...form, arch: e.target.value.trim() })} />
        <datalist id="fw-archs">${archs.map((a) => html`<option value=${a} />`)}</datalist>
        <label for="fw-version">Version</label>
        <input id="fw-version" placeholder="v1.0.106-custom.1" value=${form.version} onInput=${(e) => setForm({ ...form, version: e.target.value.trim() })} />
        <p class="note">Has to rank above what the devices run, as Home Assistant ranks it: the next patch number with a prerelease of your own, e.g. <code>v1.0.106-custom.1</code> on top of v1.0.105.</p>
        <label for="fw-bin">Daemon (echod)</label>
        <input id="fw-bin" type="file" onChange=${(e) => setFiles({ ...files, binary: e.target.files[0] || null })} />
        <label for="fw-rootfs">Root filesystem (.tar.gz, for devices that update by slot: every Echo Dot)</label>
        <input id="fw-rootfs" type="file" accept=".gz,.tgz,application/gzip" onChange=${(e) => setFiles({ ...files, rootfs: e.target.files[0] || null })} />
        <label for="fw-rootfs-key">Root filesystem for board (optional)</label>
        <input id="fw-rootfs-key" list="fw-rootfs-keys" placeholder=${form.arch} value=${form.rootfs_key} onInput=${(e) => setForm({ ...form, rootfs_key: e.target.value.trim() })} />
        <datalist id="fw-rootfs-keys">${keysFor(form.arch).map((k) => html`<option value=${k} />`)}</datalist>
        <p class="note">Empty for the Echo Dots. A board whose root filesystem is its own takes only that one: the 2nd gen Show 8 runs the <code>arm</code> daemon with the root filesystem <code>arm-athena</code>.</p>
        <label for="fw-pack">Delta pack and index (optional, both: <code>mkpack</code>'s .pack and .idx.gz for this root filesystem)</label>
        <input id="fw-pack" type="file" accept=".pack" onChange=${(e) => setFiles({ ...files, pack: e.target.files[0] || null })} />
        <input id="fw-index" type="file" accept=".gz" aria-label="Delta index" onChange=${(e) => setFiles({ ...files, index: e.target.files[0] || null })} />
        <p class="note">With them, an Echo Dot 4th or 5th gen downloads only the files that changed and keeps its running slot to go back to, where the store has no room for the whole tarball.</p>
        <label for="fw-notes">Notes (shown on Home Assistant's update card)</label>
        <textarea id="fw-notes" rows="3" value=${form.notes} onInput=${(e) => setForm({ ...form, notes: e.target.value })}></textarea>
        <p><button class="btn primary" disabled=${busy || !files.binary || !form.version || !form.arch}>${busy ? 'Uploading…' : 'Upload and offer'}</button></p>
      </form></fieldset>`;
}

function Design() {
  const { theme } = useApp();
  const choose = (t) => {
    try { localStorage.setItem('techo5ctl-theme', t); } catch { /* private mode: this page only */ }
    applyTheme(t);
    patch({ theme: t });
  };
  return html`<fieldset><legend>Design</legend><p class="note">For this browser only.${inHomeAssistant ? ' This page is open in Home Assistant.' : ''}</p>
    ${THEMES.map(([v, t, d]) => html`<label class=${cls('radio', theme === v && 'sel')}>
      <input type="radio" name="theme" checked=${theme === v} onChange=${() => choose(v)} /><span><b>${t}</b><br /><span class="muted">${d}</span></span></label>`)}</fieldset>`;
}

function SettingsPage() {
  const [policy, setPolicy] = useState(null);
  const [imports, setImports] = useState(null);
  useEffect(() => {
    api('GET', 'api/policy').then(setPolicy).catch(fail);
    api('GET', 'api/import/ha').then((r) => setImports(importEntries(r))).catch(() => setImports([]));
  }, []);
  const choose = async (drift_policy) => {
    try { setPolicy(await api('PUT', 'api/policy', { drift_policy })); toast(`Drift policy: ${drift_policy}`); } catch (e) { fail(e); }
  };
  const opts = [['report', 'Report', 'Flag drift in the UI and let me choose: re-apply, or keep the device value as an override.'],
    ['enforce', 'Enforce', 'Re-apply the managed value automatically, 5 seconds after a device changes.']];
  return html`<${PageHead} title="Settings" />
    <${Account} /><${Users} /><${Design} /><${AlertSettings} />
    <fieldset><legend>Drift policy</legend><p class="note">What happens when a managed setting is changed on the device or from Home Assistant.</p>
      ${!policy ? html`<p class="muted">Loading…</p>` : opts.map(([v, t, d]) => html`<label class=${cls('radio', policy.drift_policy === v && 'sel')}>
        <input type="radio" name="drift" checked=${policy.drift_policy === v} onChange=${() => choose(v)} /><span><b>${t}</b><br /><span class="muted">${d}</span></span></label>`)}</fieldset>
    <fieldset><legend>Home Assistant import</legend><p class="note">PSKs found in Home Assistant's config entries. Pick one when adopting a device.</p>
      ${!imports ? html`<p class="muted">Loading…</p>` : imports.length === 0 ? html`<p class="muted">Nothing found. Mount Home Assistant's <code>.storage</code> and set <code>HA_STORAGE</code>.</p>`
        : html`<div class="tblwrap"><table class="tbl"><thead><tr><th>Name</th><th>MAC</th><th>PSK</th></tr></thead><tbody>${imports.map((i) => html`<tr><td>${i.title || '–'}</td><td><code>${i.mac || '–'}</code></td><td><code>${i.psk ? i.psk.slice(0, 6) + '…' : '–'}</code></td></tr>`)}</tbody></table></div>`}</fieldset>`;
}

// Offline alerts: a webhook called when a device has been offline for a while, and when it is back.
function AlertSettings() {
  const { devices } = useApp();
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const load = useCallback(() => api('GET', 'api/alerts').then((r) => { setData(r); setForm((f) => f || r.config); }).catch(fail), []);
  useEffect(() => { load(); }, [load]);
  useBus(() => load(), ['alert', 'device']);
  if (!data || !form) return html`<fieldset><legend>Offline alerts</legend><p class="muted">Loading…</p></fieldset>`;
  const save = async (e) => {
    e.preventDefault();
    try { const c = await api('PUT', 'api/alerts', { ...form, after_minutes: Number(form.after_minutes) }); setForm(c); toast(c.webhook_url ? 'Offline alerts on' : 'Offline alerts off'); load(); } catch (ex) { fail(ex); }
  };
  const test = async () => { try { await api('POST', 'api/alerts/test', {}); toast('Test sent'); } catch (ex) { fail(ex); } };
  const known = devices.filter((d) => !d.pending);
  const saved = data.config.webhook_url === form.webhook_url;
  return html`<fieldset><legend>Offline alerts</legend>
    <p class="note">When a device has been offline for a while, the controller sends a JSON POST to this address, and another when it is back. In Home Assistant: an automation with a Webhook trigger, whose action sends <code>{{ trigger.json.message }}</code> as a notification; the address is then <code>${'http://<home-assistant>:8123/api/webhook/<its id>'}</code>. Empty: no alerts.</p>
    <form onSubmit=${save}>
      <label for="al-url">Webhook</label>
      <input id="al-url" type="url" placeholder="http://homeassistant.local:8123/api/webhook/techo5-offline" value=${form.webhook_url} onInput=${(e) => setForm({ ...form, webhook_url: e.target.value })} />
      <label for="al-min">After how many minutes offline</label>
      <input id="al-min" type="number" min="1" max="10080" value=${form.after_minutes} onInput=${(e) => setForm({ ...form, after_minutes: e.target.value })} />
      <p class="field-label">Never alert for (unplugged on purpose)</p>
      <p>${known.map((d) => html`<label class="check" key=${d.id}><input type="checkbox" checked=${form.muted.includes(d.id)}
        onChange=${(e) => setForm({ ...form, muted: e.target.checked ? [...form.muted, d.id] : form.muted.filter((x) => x !== d.id) })} /> ${d.name}</label>`)}</p>
      <p><button class="btn primary">Save</button> <button type="button" class="btn" disabled=${!data.config.webhook_url || !saved} onClick=${test}>Send a test</button></p></form>
    ${data.last_error && html`<p class="bad">Not sent: ${data.last_error}</p>`}
    ${data.offline.length ? html`<p>Offline now: ${data.offline.map((o, i) => html`${i ? ', ' : ''}<a href=${href('device', o.id)}>${o.name}</a> <span class="muted">(${o.minutes} min${o.alerted ? ', alerted' : ''}${o.muted ? ', never alerted' : ''})</span>`)}</p>` : html`<p class="muted">Every device is online.</p>`}
  </fieldset>`;
}

// Every device's backups on one page: its newest settings backup and the installer's backup (the way
// back to Fire OS), with the actions; the details stay on the device's page.
function openDeviceCard(id, card) {
  const k = 'techo5ctl-open-device:' + id;
  putOpen(k, [...getOpen(k).filter((x) => x !== card), card]);
  sessionStorage.setItem('techo5ctl-scroll', card);
  location.hash = href('device', id);
}

function BackupsPage() {
  const { devices } = useApp();
  const [settings, setSettings] = useState(null);
  const [stock, setStock] = useState(null);
  const [busy, setBusy] = useState(null);
  const load = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([api('GET', 'api/backups'), api('GET', 'api/stock')]);
      setSettings(a); setStock(b.backups);
    } catch (e) { fail(e); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const now = async (d) => {
    setBusy(d.id);
    try { const r = await api('POST', `api/devices/${enc(d.id)}/backups`, {}); toast(`${d.name}: ${r.unchanged ? 'nothing changed since the last backup' : 'backup kept'}`); load(); } catch (e) { fail(e); }
    setBusy(null);
  };
  const live = devices.filter((d) => !d.pending);
  if (!settings || !stock) return html`<${PageHead} title="Backups" /><p class="muted">Loading…</p>`;
  const newest = (id) => settings.backups.find((b) => b.device_id === id);
  const ways = (id) => stock.filter((b) => b.device_id === id);
  const noWay = live.filter((d) => !ways(d.id).length).length;
  const cfg = settings.config;
  return html`<${PageHead} title="Backups" sub=${`${live.length} devices · settings ${cfg.auto ? `backed up every ${cfg.every_hours} h` : 'backed up by hand only'} · ${noWay ? `${noWay} without the way back to Fire OS` : 'the way back to Fire OS kept for every device'}`} />
    <fieldset><legend>Devices</legend>
      <p class="note"><b>Settings</b>: the device's settings file, taken by the controller, restored onto it or a replacement. <b>Way back to Fire OS</b>: the backup the installer made before TECHO5 went on the unit, uploaded from the computer that ran it.</p>
      <div class="tblwrap"><table class="tbl"><thead><tr><th>Device</th><th>Settings</th><th>Way back to Fire OS</th></tr></thead><tbody>
      ${live.map((d) => { const b = newest(d.id); const w = ways(d.id); return html`<tr key=${d.id}>
        <td><span class=${cls('dot', d.online ? 'ok' : 'bad')}></span> <a href=${href('device', d.id)}><b>${d.name}</b></a><div class="muted">${d.model || '–'}</div></td>
        <td>${b ? html`${when(b.confirmed_at)}<div class="muted">${b.reason === 'auto' ? 'automatic' : 'by hand'} · ${(b.size / 1024).toFixed(1)} kB</div>` : html`<span class="bad">none yet</span>`}
          <div class="deckrow bk-acts"><button type="button" class="btn sm" disabled=${!d.online || busy === d.id} onClick=${() => now(d)}>${busy === d.id ? 'Working…' : 'Back up now'}</button>
          <button type="button" class="link" onClick=${() => openDeviceCard(d.id, '__backups')}>Restore…</button></div></td>
        <td>${w.length ? w.map((x) => html`<div key=${x.id}><b>${x.label || 'Backup ' + x.id}</b> · ${mbOf(x.total)}${x.sums === 'ok' ? html` · <span class="ok">checksums ok</span>` : x.sums ? html` · <span class="bad">${x.sums}</span>` : ''}
              <div><a href=${`api/stock/${x.id}/file`} download>Download .tar</a></div></div>`)
            : html`<span class="bad">not kept here</span><div><button type="button" class="link" onClick=${() => openDeviceCard(d.id, '__stock')}>Upload…</button></div>`}</td></tr>`; })}
      </tbody></table></div></fieldset>
    <${StockOrphans} /><${BackupSettings} />`;
}

// The settings of the automatic backups.
// When the controller backs up the devices' settings on its own.
function BackupSettings() {
  const [form, setForm] = useState(null);
  useEffect(() => { api('GET', 'api/backups').then((r) => setForm(r.config)).catch(fail); }, []);
  if (!form) return html`<fieldset><legend>Backups</legend><p class="muted">Loading…</p></fieldset>`;
  const save = async (e) => {
    e.preventDefault();
    try { setForm(await api('PUT', 'api/backups/config', { auto: form.auto, every_hours: Number(form.every_hours), keep: Number(form.keep) })); toast('Saved'); } catch (ex) { fail(ex); }
  };
  return html`<fieldset><legend>Backups</legend>
    <p class="note">Each device's settings file, taken over its setup page (without keys, tokens or passwords), kept encrypted in the database. On a device's page: back up now, download, or restore one onto it, its own or another device's.</p>
    <form onSubmit=${save}>
      <label class="check"><input type="checkbox" checked=${form.auto} onChange=${(e) => setForm({ ...form, auto: e.target.checked })} /> Back up every device on its own</label>
      <label for="bk-every">Every how many hours</label>
      <input id="bk-every" type="number" min="1" max="720" value=${form.every_hours} onInput=${(e) => setForm({ ...form, every_hours: e.target.value })} />
      <label for="bk-keep">Automatic backups kept per device</label>
      <input id="bk-keep" type="number" min="1" max="365" value=${form.keep} onInput=${(e) => setForm({ ...form, keep: e.target.value })} />
      <p class="note">A backup equal to the newest one only marks that one as current, so a device whose settings do not change keeps its history.</p>
      <p><button class="btn primary">Save</button></p></form></fieldset>`;
}

function Account() {
  const { user, via } = useApp();
  const empty = { current: '', next: '', again: '' };
  const [f, setF] = useState(empty);
  const [busy, setBusy] = useState(false);
  const bad = f.next && f.next.length < 8 ? 'At least 8 characters.' : f.again && f.again !== f.next ? 'The new passwords differ.' : '';
  const go = async (e) => {
    e.preventDefault(); setBusy(true);
    try { await api('POST', 'api/auth/password', { current: f.current, new: f.next }); setF(empty); toast('Password changed. Your other sessions were signed out.'); }
    catch (ex) { fail(ex); }
    setBusy(false);
  };
  if (via) return html`<fieldset id="account"><legend>Account</legend>
    <p class="note">Signed in as <b>${user}</b> by Home Assistant's sidebar, with no password of its own here.
      Anywhere else, sign in with a user below.</p></fieldset>`;
  return html`<fieldset id="account"><legend>Account</legend>
    <p class="note">Signed in as <b>${user === true ? '' : user}</b>. Changing the password signs out your other browsers.</p>
    <form onSubmit=${go}>
      <input type="text" autocomplete="username" value=${user === true ? '' : user} hidden readonly />
      <label for="pc">Current password</label><input id="pc" type="password" autocomplete="current-password" value=${f.current} onInput=${(e) => setF({ ...f, current: e.target.value })} />
      <label for="pn">New password, at least 8 characters</label><input id="pn" type="password" autocomplete="new-password" value=${f.next} onInput=${(e) => setF({ ...f, next: e.target.value })} />
      <label for="pa">New password again</label><input id="pa" type="password" autocomplete="new-password" value=${f.again} onInput=${(e) => setF({ ...f, again: e.target.value })} />
      ${bad && html`<p class="bad">${bad}</p>`}
      <p><button class="btn primary" disabled=${busy || !f.current || f.next.length < 8 || f.next !== f.again}>Change password</button></p>
    </form></fieldset>`;
}

function Users() {
  const { user } = useApp();
  const [rows, setRows] = useState(null);
  const load = () => api('GET', 'api/users').then(setRows).catch(fail);
  useEffect(() => { load(); }, []);
  const add = async () => {
    const v = await ask({ title: 'Add user', message: 'Every user can do everything in the dashboard.', ok: 'Add', danger: false,
      fields: [{ name: 'username', label: 'Username (a-z, 0-9, . _ -)' }, { name: 'password', label: 'Password, at least 8 characters', type: 'password' }] });
    if (!v) return;
    try { await api('POST', 'api/users', { username: v.username.trim(), password: v.password }); toast(`Added ${v.username.trim().toLowerCase()}`); load(); } catch (e) { fail(e); }
  };
  const reset = async (u) => {
    const v = await ask({ title: `New password for ${u.username}`, message: 'Their open sessions are signed out.', ok: 'Set password', danger: false,
      fields: [{ name: 'password', label: 'Password, at least 8 characters', type: 'password' }] });
    if (!v) return;
    try { await api('PUT', `api/users/${encodeURIComponent(u.username)}/password`, { password: v.password }); toast(`Password set for ${u.username}`); load(); } catch (e) { fail(e); }
  };
  const del = async (u) => {
    if (!(await confirmDlg(`Delete ${u.username}?`, 'They are signed out and can no longer sign in.', 'Delete'))) return;
    try { await api('DELETE', `api/users/${encodeURIComponent(u.username)}`); toast(`Deleted ${u.username}`); load(); } catch (e) { fail(e); }
  };
  const when = (t) => (t ? new Date(t * 1000).toLocaleDateString() : '–');
  return html`<fieldset id="users"><legend>Users</legend>
    ${!rows ? html`<p class="muted">Loading…</p>` : html`<div class="tblwrap"><table class="tbl"><thead><tr><th>User</th><th>Created</th><th>Password changed</th><th>Signed in</th><th></th></tr></thead>
      <tbody>${rows.map((u) => html`<tr key=${u.username}><td><b>${u.username}</b>${u.username === user ? html` <span class="muted">(you)</span>` : ''}</td>
        <td class="muted">${when(u.created_at)}</td><td class="muted">${when(u.password_changed_at)}</td><td class="muted">${u.sessions} session${u.sessions === 1 ? '' : 's'}</td>
        <td>${u.username === user ? html`<a class="muted" href="#account">change under Account</a>` : html`<div class="deckrow"><button class="btn" onClick=${() => reset(u)}>Set password</button><button class="btn danger" onClick=${() => del(u)}>Delete</button></div>`}</td></tr>`)}</tbody></table></div>`}
    <p><button class="btn" onClick=${add}>Add user</button></p></fieldset>`;
}

/* -------------------------------------------------------------------- app */
function Page({ route }) {
  const { devices } = useApp();
  switch (route.name) {
    case 'models': return html`<${ModelsPage} />`;
    case 'model': return html`<${ScopePage} type="model" id=${route.id} title=${`Model: ${route.id}`} />`;
    case 'groups': return html`<${GroupsPage} />`;
    case 'group': {
      const g = groupById(route.id);
      if (!g) return html`<p class="muted pad">Group not found.</p>`;
      const path = groupPath(g.id).map((x) => x.name).join(' / ');
      return html`<${ScopePage} type="group" id=${route.id} title=${`Group: ${g.name}`} sub=${html`${path} · ${devicesInScope('group', g.id).length} devices`} />`;
    }
    case 'fleet': return html`<${ScopePage} type="fleet" id="fleet" title="Fleet" sub=${`${devices.filter((d) => !d.pending).length} devices, defaults for everything`} />`;
    case 'device': return html`<${DevicePage} id=${route.id} />`;
    case 'audit': return html`<${AuditPage} />`;
    case 'firmware': return html`<${FirmwarePage} />`;
    case 'backups': return html`<${BackupsPage} />`;
    case 'settings': return html`<${SettingsPage} />`;
    default: return html`<${DevicesPage} />`;
  }
}

function App() {
  const { ready, user, setup } = useApp();
  const route = useRoute();
  if (!ready) return html`<p class="boot">Loading…</p>`;
  if (!user) return html`${setup ? html`<${Setup} />` : html`<${Login} />`}<${Toasts} />`;
  return html`<div class="wrap"><${Top} /><div class="layout"><${Nav} route=${route} /><main><${Page} route=${route} key=${route.parts.join('/')} /></main></div></div><${Modal} /><${Toasts} />`;
}

(async () => {
  await initMock();
  render(html`<${App} />`, document.getElementById('app'));
  // The first call may stall (a frame still starting up, a proxy waking up): give it a few seconds,
  // then ask again, instead of showing "Loading…" for good.
  const whoAmI = async () => {
    for (let i = 0; ; i++) {
      let timer;
      const late = new Promise((_, no) => { timer = setTimeout(() => no(Object.assign(new Error('timeout'), { late: true })), 6000); });
      try { return await Promise.race([api('GET', 'api/auth/me'), late]); }
      catch (e) { if (!e.late || i >= 4) throw e; }
      finally { clearTimeout(timer); }
    }
  };
  try { const me = await whoAmI(); await startSession((me && (me.username || me.user)) || true, (me && me.via) || null); }
  catch (e) {
    let setup = false;
    try { setup = !!(await api('GET', 'api/setup')).needed; } catch { /* older backend */ }
    patch({ ready: true, user: null, setup });
  }
})();
