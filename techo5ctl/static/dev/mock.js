// Development mock for api(): enabled with ?mock=1. In-memory, resets on reload.
import { ApiError } from '../api.js';

const sw = (name, section, extra = {}) => ({ kind: 'switch', name, section, ...extra });
const num = (name, section, min, max, step, unit, extra = {}) => ({ kind: 'number', name, section, min, max, step, unit, ...extra });
const sel = (name, section, options, extra = {}) => ({ kind: 'select', name, section, options, ...extra });
const txt = (name, section, max_length, extra = {}) => ({ kind: 'text', name, section, max_length, ...extra });

const ALL = ['biscuit', 'cannoli', 'cronos'];
const SCREEN = ['cannoli', 'cronos'];
// key -> [meta, models, default]
const CATALOG = {
  speaker_volume: [num('Speaker volume', 'Speaker', 0, 30, 1, '', {}), ALL, 12],
  speaker_mute: [sw('Speaker mute', 'Speaker'), ALL, false],
  speaker_bass: [num('Bass', 'Speaker', -6, 6, 0.5, 'dB'), ALL, 0],
  wake_word: [sel('Wake word', 'Wake word', ['alexa', 'hey_jarvis', 'okay_nabu', 'hey_mycroft']), ALL, 'okay_nabu'],
  wake_sensitivity: [num('Wake sensitivity', 'Wake word', 0, 100, 5, '%'), ALL, 60],
  wake_sound_enabled: [sw('Wake sound', 'Wake word'), ALL, true],
  microphone_mute: [sw('Microphone mute', 'Privacy', { protected: true }), ALL, false],
  microphone_gain: [num('Microphone gain', 'Microphone', 0, 24, 1, 'dB'), ALL, 9],
  camera_shutter: [sw('Camera shutter closed', 'Privacy', { protected: true }), SCREEN, true],
  ssh: [sw('SSH server', 'Security', { protected: true, entity_category: 'config' }), ALL, false],
  setup_page: [sw('Setup page', 'Security', { protected: true, entity_category: 'config' }), ALL, false],
  remote_api: [sw('Remote API', 'Security', { protected: true, entity_category: 'config' }), ALL, true],
  settings_lock: [sw('Settings lock', 'Security', { protected: true }), ALL, false],
  screen_brightness: [num('Screen brightness', 'Screen', 5, 100, 5, '%'), SCREEN, 70],
  screen_timeout: [num('Screen timeout', 'Screen', 0, 600, 10, 's'), SCREEN, 60],
  screen_clock_style: [sel('Clock style', 'Screen', ['analog', 'digital', 'minimal']), SCREEN, 'digital'],
  night_mode: [sw('Night mode', 'Screen'), SCREEN, false],
  night_mode_start: [txt('Night mode start (HH:MM)', 'Screen', 5), SCREEN, '22:00'],
  ring_brightness: [num('Ring brightness', 'Light ring', 0, 100, 5, '%'), ALL, 40],
  ring_idle_effect: [sel('Idle effect', 'Light ring', ['off', 'breathe', 'spin', 'solid']), ALL, 'off'],
  ring_listening_color: [txt('Listening color (hex)', 'Light ring', 7), ALL, '#2f80ed'],
  update_channel: [sel('Update channel', 'Updates', ['stable', 'dev']), ALL, 'stable'],
  update_auto_install: [sw('Auto-install updates', 'Updates', { protected: true }), ALL, false],
  hostname: [txt('Hostname', 'Network', 32, { protected: true }), ALL, ''],
  wifi_power_save: [sw('Wi-Fi power save', 'Network'), ALL, false],
  timezone: [txt('Timezone', 'System', 40), ALL, 'Europe/Vienna'],
  temperature_unit: [sel('Temperature unit', 'System', ['celsius', 'fahrenheit']), SCREEN, 'celsius'],
  led_status_enabled: [sw('Status LED', 'System'), ['biscuit'], true],
};
// Levels and importance as the server's levels.py gives them (1 simple, 2 intermediate, 3 expert).
const LEVEL = { speaker_volume: 1, speaker_mute: 1, wake_word: 1, microphone_mute: 1, screen_brightness: 1, night_mode: 1,
  ring_brightness: 1, update_auto_install: 1, speaker_bass: 2, wake_sound_enabled: 2, screen_timeout: 2, screen_clock_style: 2,
  night_mode_start: 2, ring_idle_effect: 2, ring_listening_color: 2, camera_shutter: 2, setup_page: 2, timezone: 2,
  temperature_unit: 2, led_status_enabled: 2, wifi_power_save: 2 };
const SECTIONS = ['Speaker', 'Wake word', 'Screen', 'Light ring', 'Microphone', 'Privacy', 'Security', 'Updates', 'Network', 'System'];
const META = Object.fromEntries(Object.entries(CATALOG).map(([k, [m]], i) => [k, { icon: 'mdi:cog', entity_category: null, ...m,
  level: LEVEL[k] || 3, rank: i, section_rank: SECTIONS.indexOf(m.section) }]));
Object.values(META).forEach((m) => { m.protected = !!m.protected; });
const SECTION = Object.fromEntries(Object.entries(CATALOG).map(([k, [m]]) => [k, m.section]));
const MODELS_OF = Object.fromEntries(Object.entries(CATALOG).map(([k, [, ms]]) => [k, ms]));

let nextId = 20;
const devices = [
  { id: 'd1', mac: 'AA:BB:CC:00:00:01', name: 'kitchen-dot', model: 'biscuit', version: '0.9.4', ip: '192.168.1.41', online: true, group_id: 2, pending: false },
  { id: 'd2', mac: 'AA:BB:CC:00:00:02', name: 'living-show', model: 'cannoli', version: '0.9.4', ip: '192.168.1.42', online: true, group_id: 1, pending: false },
  { id: 'd3', mac: 'AA:BB:CC:00:00:03', name: 'emma-show', model: 'cannoli', version: '0.9.3', ip: '192.168.1.43', online: true, group_id: 4, pending: false },
  { id: 'd4', mac: 'AA:BB:CC:00:00:04', name: 'hall-dot', model: 'biscuit', version: '0.9.4', ip: '192.168.1.44', online: false, group_id: 1, pending: false },
  { id: 'd5', mac: 'AA:BB:CC:00:00:05', name: 'office-cronos', model: 'cronos', version: '0.9.4', ip: '192.168.1.45', online: true, group_id: null, pending: false },
  { id: 'd6', mac: 'AA:BB:CC:00:00:06', name: 'noah-dot', model: 'biscuit', version: '0.9.4', ip: '192.168.1.46', online: true, group_id: 4, pending: false },
  { id: 'd7', mac: 'AA:BB:CC:00:00:07', name: 'techo5-7f3a21', model: '', version: '', ip: '192.168.1.47', online: false, group_id: null, pending: true },
];
const groups = [
  { id: 1, name: 'Upstairs', parent_id: null },
  { id: 2, name: 'Downstairs', parent_id: null },
  { id: 3, name: "Kids' rooms", parent_id: 1 },
  { id: 4, name: 'Emma', parent_id: 3 },
];
const listeners = new Set();
const emit = (e) => listeners.forEach((f) => f(e));
const scopeVals = new Map(); // "type:id:key" -> value
const sk = (t, i, k) => `${t}:${i}:${k}`;
const reported = {}; // device id -> {key: value}
const audit = [];
let policy = { drift_policy: 'report' };

const hasKey = (d, k) => !d.pending && MODELS_OF[k].includes(d.model);
for (const d of devices) {
  reported[d.id] = {};
  for (const k of Object.keys(CATALOG)) if (hasKey(d, k)) reported[d.id][k] = CATALOG[k][2];
}
const set = (t, i, k, v) => scopeVals.set(sk(t, i, k), v);
set('fleet', 'fleet', 'speaker_volume', 14);
set('fleet', 'fleet', 'update_channel', 'stable');
set('fleet', 'fleet', 'wake_sensitivity', 65);
set('model', 'cannoli', 'screen_brightness', 55);
set('model', 'biscuit', 'ring_brightness', 25);
set('group', 3, 'night_mode', true);
set('group', 3, 'speaker_volume', 8);
set('group', 4, 'speaker_volume', 6);
set('device', 'd2', 'speaker_volume', 18);
set('device', 'd5', 'update_channel', 'dev');
set('device', 'd1', 'microphone_mute', false);

const groupChain = (gid) => {
  const out = [];
  for (let g = groups.find((x) => x.id === gid); g; g = groups.find((x) => x.id === g.parent_id)) out.unshift(g.id);
  return out;
};
const chainOf = (d) => [['fleet', 'fleet'], ['model', d.model], ...groupChain(d.group_id).map((g) => ['group', g]), ['device', d.id]];
const srcStr = (t, i) => (t === 'fleet' ? 'fleet' : t === 'device' ? 'device' : `${t}:${i}`);
function resolve(d, key, skipLast = false) {
  const meta = META[key];
  let res = null;
  const chain = chainOf(d);
  for (const [t, i] of skipLast ? chain.slice(0, -1) : chain) {
    if (meta.protected && t !== 'device') continue;
    if (scopeVals.has(sk(t, i, key))) res = [scopeVals.get(sk(t, i, key)), srcStr(t, i)];
  }
  return res;
}
const descendants = (gid) => {
  const ids = [gid];
  groups.filter((g) => g.parent_id === gid).forEach((g) => ids.push(...descendants(g.id)));
  return ids;
};
const devicesIn = (t, i) => devices.filter((d) => !d.pending && (
  t === 'fleet' || (t === 'model' && d.model === i) ||
  (t === 'group' && descendants(Number(i)).includes(d.group_id)) || (t === 'device' && d.id === i)));
const snap = (d) => ({ ...d, reconciled: d.online, drift_count: driftKeys(d).length, last_seen: d.online ? new Date().toISOString() : '2026-12-12T18:02:11Z', status: statusOf(d) });
// What a device says about updates (the firmware page, the device's Firmware card).
const statusOf = (d) => (!d.online ? {} : {
  firmware: { current: d.version, latest: d.model === 'biscuit' ? 'v1.0.107-custom.1' : d.version, in_progress: d.id === installing, progress: d.id === installing ? 42 : null },
  update_status: 'installed v1.0.106-custom.1 on 2026-12-30', free_space: d.model === 'cannoli' ? 38000 : 412000 });
let installing = null;
let mockSeq = 0;
const mockLog = (d) => {
  const lines = [];
  const words = ['wake word: okay nabu (0.93)', 'assistant: listening', 'assistant: reply 2.1 s', 'wifi: signal -61 dBm', 'update: checked, nothing new'];
  for (let i = 0; i < 6; i++) lines.push({ seq: ++mockSeq, at: Date.now() / 1000 - (6 - i) * 7, level: i === 3 ? 'warn' : 'info', text: words[(mockSeq + i) % words.length] });
  return d.online ? lines : [{ seq: ++mockSeq, at: 1797100000, level: 'error', text: 'wifi: lost the access point' }, { seq: ++mockSeq, at: 1797100004, level: 'controller', text: 'the controller lost the connection' }];
};
let backupsMock = [{ id: 1, device_id: 'AA:BB:CC:00:00:01', device_name: 'Kitchen', model: 'cannoli', software: 'v1.0.106-custom.1', taken_at: 1797300000, confirmed_at: 1797390000, reason: 'auto', sha256: 'ab', size: 5123 }];
let backupCfg = { auto: true, every_hours: 24, keep: 14 };
let alertCfg = { webhook_url: '', after_minutes: 10, muted: [] };
let rollout = { pilots: [], release_after_hours: null };
let removals = [];
let stockMock = [{ id: 1, device_id: 'd1', device_name: 'kitchen-dot', model: 'biscuit', label: 'G090XX0000000001', note: 'before the first install', uploaded_at: 1797200000, uploaded_by: 'admin', total: 110100480, sums: null,
  files: [{ path: 'boot_a.img', size: 16777216, sha256: 'ab' }, { path: 'boot_b.img', size: 16777216, sha256: 'cd' }, { path: 'preloader.img', size: 262144, sha256: 'ef' }, { path: 'home-assistant.key', size: 45, sha256: '01' }],
  holds: ['the boot slots as the installer found them', 'the bootloader partitions: keep them, but never write them back by hand', 'the Home Assistant key'] },
  { id: 2, device_id: 'gone', device_name: 'old-show', model: 'athena', label: 'G091XX0000000002', note: '', uploaded_at: 1797000000, uploaded_by: 'admin', total: 3758096384, sums: 'ok',
  files: [{ path: 'partitions/p20-boot.img', size: 33554432, sha256: 'ab' }, { path: 'partitions/p21-system.img', size: 3221225472, sha256: 'cd' }], holds: ["Fire OS's boot and system (Show 8 2nd gen): the way back to Fire OS"] }];
const driftKeys = (d) => Object.keys(reported[d.id] || {}).filter((k) => { const r = resolve(d, k); return r && r[0] !== reported[d.id][k]; });

function reconcile(devs) {
  for (const d of devs) {
    if (!d.online) continue;
    for (const k of Object.keys(reported[d.id])) {
      const r = resolve(d, k);
      if (r && reported[d.id][k] !== r[0]) { reported[d.id][k] = r[0]; emit({ type: 'state', device_id: d.id, key: k, value: r[0] }); }
    }
  }
}

function scopeRows(t, i) {
  const devs = devicesIn(t, i);
  const keys = Object.keys(CATALOG).filter((k) => t === 'fleet' || devs.some((d) => hasKey(d, k)));
  return keys.map((key) => {
    const meta = META[key];
    const own = scopeVals.has(sk(t, i, key));
    let inh = null;
    if (t === 'device') { const d = devices.find((x) => x.id === i); inh = resolve(d, key, true); }
    else if (t === 'fleet') inh = null;
    else {
      const cands = devs.length ? devs : [];
      const d = cands.find((x) => hasKey(x, key));
      const chain = d ? chainOf(d) : [];
      const idx = chain.findIndex(([ct, ci]) => ct === t && String(ci) === String(i));
      for (const [ct, ci] of chain.slice(0, Math.max(idx, 0))) {
        if (meta.protected && ct !== 'device') continue;
        if (scopeVals.has(sk(ct, ci, key))) inh = [scopeVals.get(sk(ct, ci, key)), srcStr(ct, ci)];
      }
    }
    const below = [];
    for (const d of devs) {
      for (const [ct, ci] of chainOf(d)) {
        const isThis = ct === t && String(ci) === String(i);
        if (isThis || !scopeVals.has(sk(ct, ci, key))) continue;
        const depth = ['fleet', 'model', 'group', 'device'];
        if (depth.indexOf(ct) < depth.indexOf(t)) continue;
        if (t === 'group' && ct === 'group' && !descendants(Number(i)).includes(ci)) continue;
        const item = ct === 'device' ? { device_id: ci } : ct === 'group' ? { group_id: ci } : { model: ci };
        if (!below.some((b) => JSON.stringify(b) === JSON.stringify(item))) below.push({ ...item, value: scopeVals.get(sk(ct, ci, key)) });
      }
    }
    return {
      key, meta, models: MODELS_OF[key], protected: meta.protected, is_set: own, value: own ? scopeVals.get(sk(t, i, key)) : null,
      inherited_value: inh ? inh[0] : null, inherited_from: inh ? inh[1] : null, overridden_below: below,
      ...(own && t !== 'device' ? { applied: appliedOf(devs, t, i, key) } : {}),
    };
  });
}

// As the server's _add_applied: the devices this scope's value reaches, and which report it.
function appliedOf(devs, t, i, key) {
  const out = { total: 0, ok: [], waiting: [], offline: [] };
  for (const d of devs) {
    const r = hasKey(d, key) && resolve(d, key);
    if (!r || r[1] !== srcStr(t, i)) continue;
    out.total += 1;
    if (!d.online) out.offline.push(d.id);
    else if ((reported[d.id] || {})[key] === r[0]) out.ok.push(d.id);
    else out.waiting.push(d.id);
  }
  return out;
}

function validate(meta, v) {
  if (meta.kind === 'number' && (typeof v !== 'number' || v < meta.min || v > meta.max)) return 'value out of range';
  if (meta.kind === 'select' && !meta.options.includes(v)) return 'not an option';
  if (meta.kind === 'text' && (typeof v !== 'string' || v.length > meta.max_length)) return 'too long';
  if (meta.kind === 'switch' && typeof v !== 'boolean') return 'not a boolean';
  return null;
}

// -- events

export function subscribe(cb, onStatus) {
  listeners.add(cb);
  setTimeout(() => onStatus && onStatus(true), 50);
  return () => listeners.delete(cb);
}
setInterval(() => {
  const live = devices.filter((d) => d.online && !d.pending);
  const d = live[Math.floor(Math.random() * live.length)];
  const k = 'speaker_volume';
  if (!d || reported[d.id][k] === undefined) return;
  reported[d.id][k] = Math.floor(Math.random() * 31);
  emit({ type: 'state', device_id: d.id, key: k, value: reported[d.id][k] });
  if (driftKeys(d).includes(k)) emit({ type: 'drift', device_id: d.id, key: k });
  emit({ type: 'device', device_id: d.id });
}, 12000);

function log(who, scope, key, oldV, newV, n) {
  const row = { id: audit.length + 1, ts: new Date().toISOString(), who, scope, key, old: oldV, new: newV, devices: n };
  audit.unshift(row);
  emit({ type: 'audit', row });
}

const ok = () => ({ ok: true });
const users = [{ username: 'admin', created_at: 1765000000, password_changed_at: null, sessions: 1 },
  { username: 'anna', created_at: 1765500000, password_changed_at: 1765600000, sessions: 0 }];
const bad = (status, msg) => { throw new ApiError(status, msg); };
const authed = () => sessionStorage.getItem('mock_auth') === '1' || new URLSearchParams(location.search).get('auth') === '1';

let wakeLib = [{ key: 'hey_toaster', phrase: 'Hey Toaster', file: 'hey_toaster.tflite', size: 137984, added_at: 1797400000, on: [] }];
const firmware = { autobuild: { at: '2026-12-15T21:00:00Z', result: 'ok', message: 'v1.0.106-sglabs.1 offered for arm-dot arm-brownie (release dot-v1.0.105, upstream 7f0c243c, fork 2af765f2)', version: 'v1.0.106-sglabs.1', release: 'dot-v1.0.105', upstream: '7f0c243c', fork: '2af765f2' }, public_key: 'bW9jay1wdWJsaWMta2V5LW1vY2stcHVibGljLWtleSE=', fetch_path: '/fetch/firmware', builds: [
  { arch: 'arm-dot', version: 'v1.0.106-sglabs.1', notes: '', uploaded_at: 1797300000, stage: 'pilot', pilot_since: 1797300000, previous: 'v1.0.105-sglabs.2', binary: { sha256: 'ab'.repeat(32), size: 41877664 }, rootfs: { sha256: 'cd'.repeat(32), size: 43832173 } }] };

export async function handle(method, path, body) {
  await new Promise((r) => setTimeout(r, 60));
  const [p, qs] = path.split('?');
  const q = new URLSearchParams(qs || '');
  const seg = p.split('/').slice(1); // drop "api"
  if (seg[0] === 'setup') {
    const needed = new URLSearchParams(location.search).get('setup') === '1' && !authed();
    if (method === 'GET') return { needed };
    if (!needed) bad(409, 'already set up');
    sessionStorage.setItem('mock_auth', '1');
    return { username: body.username || 'admin' };
  }
  if (seg[0] === 'users') {
    if (!authed()) bad(401, 'not signed in');
    if (method === 'POST') { users.push({ username: body.username, created_at: Date.now() / 1000, password_changed_at: null, sessions: 0 }); return users.at(-1); }
    if (method === 'DELETE') { users.splice(users.findIndex((u) => u.username === seg[1]), 1); return ok(); }
    if (method === 'PUT') return ok();
    return users;
  }
  if (seg[0] === 'auth') {
    if (seg[1] === 'login') {
      if (!body || !body.password) bad(401, 'wrong username or password');
      sessionStorage.setItem('mock_auth', '1');
      return { username: body.username || 'admin' };
    }
    if (seg[1] === 'password') { if (body.current === 'wrong') bad(400, 'current password is wrong'); return ok(); }
    if (seg[1] === 'logout') { sessionStorage.removeItem('mock_auth'); return ok(); }
    if (!authed()) bad(401, 'not signed in');
    return { username: 'admin' };
  }
  if (!authed()) bad(401, 'not signed in');
  const [a, b, c, d, e] = seg;
  if (a === 'devices') {
    if (b && c === 'key') return { psk: 'bW9ja21vY2ttb2NrbW9ja21vY2ttb2NrbW9ja21vY2s=' };
    if (!b) {
      if (method === 'POST') {
        const dev = { id: `d${nextId++}`, mac: 'AA:BB:CC:00:00:' + nextId, name: body.host, model: 'biscuit', version: '0.9.4', ip: body.host, online: true, group_id: null, pending: false };
        devices.push(dev); reported[dev.id] = {};
        return snap(dev);
      }
      return devices.map(snap);
    }
    const dev = devices.find((x) => x.id === b);
    if (!dev) bad(404, 'no such device');
    if (!c) {
      if (method === 'DELETE') { devices.splice(devices.indexOf(dev), 1); emit({ type: 'device' }); return ok(); }
      if (method === 'PATCH') {
        if ('name' in body) dev.name = body.name;
        if ('group_id' in body) { dev.group_id = body.group_id; reconcile([dev]); }
        emit({ type: 'device', device_id: dev.id });
        return snap(dev);
      }
      return snap(dev);
    }
    if (c === 'adopt') {
      if (!body.psk) bad(400, 'psk required');
      Object.assign(dev, { pending: false, online: true, model: 'cannoli', version: '0.9.4' });
      reported[dev.id] = {};
      for (const k of Object.keys(CATALOG)) if (hasKey(dev, k)) reported[dev.id][k] = CATALOG[k][2];
      log('admin', `device:${dev.name}`, '(adopted)', null, null, 1);
      emit({ type: 'device', device_id: dev.id });
      return snap(dev);
    }
    if (c === 'settings') {
      return Object.keys(reported[dev.id]).map((key) => {
        const r = resolve(dev, key);
        const rep = reported[dev.id][key];
        return { key, meta: META[key], reported: rep, effective: r ? r[0] : rep, source: r ? r[1] : 'device', managed: !!r, drift: !!r && r[0] !== rep, protected: META[key].protected };
      });
    }
    if (c === 'actions') return ACTIONS;
    if (c === 'stock') {
      if (method === 'POST') { const n = { ...stockMock[0], id: Date.now(), device_id: dev.id, device_name: dev.name, label: 'G0MOCK', uploaded_at: Date.now() / 1000, note: body.get ? body.get('note') : '' }; stockMock = [n, ...stockMock]; return n; }
      return { backups: stockMock.filter((x) => x.device_id === dev.id) };
    }
    if (c === 'logs') return { lines: Number(q.get('after') || 0) && !dev.online ? [] : mockLog(dev).filter((l) => l.seq > Number(q.get('after') || 0)), online: dev.online, level: 'info' };
    if (c === 'update') { if (!dev.online) bad(409, 'the device is offline or has no update entity'); if (body.install) { installing = dev.id; emit({ type: 'status', device_id: dev.id }); } return ok(); }
    if (c === 'backups') {
      if (method === 'POST') { if (!dev.online) bad(409, 'the device is offline'); const b = { id: Date.now(), device_id: dev.id, device_name: dev.name, model: dev.model, software: dev.version, taken_at: Date.now() / 1000, confirmed_at: Date.now() / 1000, reason: 'manual', sha256: 'cd', size: 5200, unchanged: false }; backupsMock = [b, ...backupsMock]; return b; }
      return { backups: backupsMock.filter((b) => b.device_id === dev.id), error: null, can: dev.online, config: backupCfg };
    }
    if (c === 'restore') {
      if (!dev.online) bad(409, 'the device is offline');
      return { lists: [{ title: 'This file would change', items: ['The speaker', 'Wake word', 'The screen'] }, { title: 'These will need entering again on this device:', items: ["Music Assistant's token"] }], notes: ['Settings the file does not name are left as they are.'], ...(body.apply ? { applied: true } : {}) };
    }
  }
  if (a === 'groups') {
    if (!b) {
      if (method === 'POST') { const g = { id: nextId++, name: body.name, parent_id: body.parent_id ?? null }; groups.push(g); return g; }
      return groups.map((g) => ({ ...g, device_ids: devices.filter((x) => x.group_id === g.id).map((x) => x.id) }));
    }
    const g = groups.find((x) => x.id === Number(b));
    if (!g) bad(404, 'no such group');
    if (method === 'PATCH') {
      if ('parent_id' in body && body.parent_id !== null && descendants(g.id).includes(Number(body.parent_id))) bad(400, 'cannot move a group into itself');
      Object.assign(g, body);
      reconcile(devices);
      return g;
    }
    if (method === 'DELETE') {
      groups.splice(groups.indexOf(g), 1);
      groups.filter((x) => x.parent_id === g.id).forEach((x) => { x.parent_id = g.parent_id; });
      devices.filter((x) => x.group_id === g.id).forEach((x) => { x.group_id = g.parent_id; });
      return ok();
    }
  }
  if (a === 'catalog') {
    const model = q.get('model');
    return Object.keys(CATALOG).filter((k) => !model || MODELS_OF[k].includes(model))
      .map((key) => ({ key, section: SECTION[key], meta: META[key], models: MODELS_OF[key] }));
  }
  if (a === 'scopes') {
    const t = b, i = c;
    if (d === 'settings' && !e) return scopeRows(t, i);
    if (d === 'settings' && e) {
      const meta = META[e];
      if (!meta) bad(404, 'unknown key');
      const devs = devicesIn(t, i);
      const old = scopeVals.get(sk(t, i, e)) ?? null;
      if (method === 'PUT') {
        if (meta.protected && t !== 'device') bad(400, 'protected key: device scope only');
        const err = validate(meta, body.value);
        if (err) bad(400, err);
        scopeVals.set(sk(t, i, e), body.value);
      } else scopeVals.delete(sk(t, i, e));
      reconcile(devs);
      log('admin', t === 'fleet' ? 'fleet' : `${t}:${i}`, e, old, method === 'PUT' ? body.value : null, devs.length);
      return method === 'PUT' ? { ok: true, devices: devs.length, skipped_models: [] } : { changed: old !== null };
    }
    if (d === 'wakewords') {
      const devs = devicesIn(t, i);
      const name = body && body.get ? (body.get('file') || {}).name || 'word.zip' : 'word.zip';
      return { word: name.replace(/\.zip$/i, '').replace(/[_-]+/g, ' '), uploaded: devs.filter((x) => x.online).map((x) => ({ id: x.id, answer: 'Hey Toaster (hey_toaster)' })),
        failed: [], offline: devs.filter((x) => !x.online).map((x) => x.id), unsupported: [] };
    }
    if (d === 'actions') {
      const devs = devicesIn(t, i).filter((x) => x.online);
      log('admin', t === 'fleet' ? 'fleet' : `${t}:${i}`, `action:${e}`, null, null, devs.length);
      return { pressed: devs.map((x) => x.id), offline: devicesIn(t, i).length - devs.length, failed: [], without_action: [] };
    }
  }
  if (a === 'policy') {
    if (method === 'PUT') policy = { ...policy, ...body };
    return policy;
  }
  if (a === 'audit') return audit.slice(0, Number(q.get('limit') || 100));
  if (a === 'stock') {
    if (method === 'DELETE') { stockMock = stockMock.filter((x) => String(x.id) !== b); return { deleted: b }; }
    return { backups: stockMock };
  }
  if (a === 'backups') {
    if (b === 'config') { backupCfg = { ...backupCfg, ...body }; return backupCfg; }
    if (method === 'DELETE') { backupsMock = backupsMock.filter((x) => String(x.id) !== b); return { deleted: b }; }
    return { backups: backupsMock, config: backupCfg };
  }
  if (a === 'alerts') {
    if (b === 'test') { if (!alertCfg.webhook_url) bad(400, 'set a webhook first'); return ok(); }
    if (method === 'PUT') { if (body.webhook_url && !/^https?:\/\/./.test(body.webhook_url)) bad(400, 'the webhook has to be an http or https address'); alertCfg = { ...alertCfg, ...body }; return alertCfg; }
    return { config: alertCfg, last_error: null, offline: devices.filter((x) => !x.pending && !x.online).map((x) => ({ id: x.id, name: x.name, since: 1797100000, minutes: 95, alerted: !!alertCfg.webhook_url, muted: alertCfg.muted.includes(x.id) })) };
  }
  if (a === 'wakewords') {
    const status = (w) => {
      const live = devices.filter((x) => !x.pending);
      return { ...w, have: live.filter((x) => x.online && w.on.includes(x.id)).map((x) => x.id),
        missing: [], unknown: live.filter((x) => !x.online).map((x) => x.id) };
    };
    const list = () => wakeLib.map(status);
    const rem = () => removals.map((r) => ({ ...r, still_on: [], unknown: devices.filter((x) => !x.pending && !x.online).map((x) => x.id) }));
    if (method === 'DELETE' && b === 'removals') { removals = removals.filter((r) => r.key !== c); return { removals: rem() }; }
    if (method === 'DELETE') {
      const w = wakeLib.find((x) => x.key === b);
      wakeLib = wakeLib.filter((x) => x.key !== b);
      const from = q.get('devices') === '1';
      if (from && w) removals = [...removals, { key: b, phrase: w.phrase, removed_at: Date.now() / 1000 }];
      return { removed: b, from_devices: from, removed_on: from ? devices.filter((x) => x.online && !x.pending).map((x) => x.id) : [], failed: [], removals: rem() };
    }
    if (method === 'POST') {
      const name = body && body.get ? (body.get('file') || {}).name || 'word.zip' : 'word.zip';
      const phrase = name.replace(/\.zip$/i, '').replace(/[_-]+/g, ' ');
      const key = phrase.toLowerCase().replace(/[^a-z0-9]+/g, '_');
      const on = devices.filter((x) => x.online && !x.pending).map((x) => x.id);
      wakeLib = [...wakeLib.filter((w) => w.key !== key), { key, phrase, file: name.replace(/\.zip$/i, '.tflite'), size: 137984, added_at: Date.now() / 1000, on }];
      return { word: wakeLib[wakeLib.length - 1], installed: on.map((id) => ({ id, key, answer: `${phrase} (${key})` })), failed: [], words: list() };
    }
    return { words: list(), removals: rem(), max: 8 };
  }
  if (a === 'firmware') {
    if (method === 'DELETE') { firmware.builds = firmware.builds.filter((x) => x.arch !== b); return { removed: b }; }
    if (b === 'rollout') { rollout = { pilots: body.pilots.map((id) => ({ id, arch: 'arm-dot' })), release_after_hours: body.release_after_hours }; return rollout; }
    if (c === 'release') { const x = firmware.builds.find((y) => y.arch === b); x.stage = 'all'; x.previous = null; return x; }
    if (method === 'POST') {
      const get = (k) => (body && body.get ? body.get(k) : '');
      if (!/^v?\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?(_[0-9A-Za-z.-]+)?$/.test(get('version'))) bad(400, 'the version has to be vX.Y.Z, optionally -prerelease and _build (e.g. v1.0.106-sglabs.1)');
      const r = get('rootfs');
      const build = { arch: get('arch'), version: get('version'), notes: get('notes'), uploaded_at: Date.now() / 1000,
        binary: { sha256: 'ab'.repeat(32), size: get('binary').size }, ...(r ? { rootfs: { sha256: 'cd'.repeat(32), size: r.size } } : {}),
        rootfs_key: r ? (get('rootfs_key') || get('arch')) : null };
      firmware.builds = [...firmware.builds.filter((x) => x.arch !== build.arch), build];
      return build;
    }
    const devs = {};
    devices.filter((x) => !x.pending).forEach((x) => { const k = { biscuit: 'arm-dot', radar: 'arm-dot', donut: 'arm-donut', brownie: 'arm-brownie', cannoli: 'arm-cannoli', athena: 'arm' }[x.model]; if (k) (devs[k] = devs[k] || []).push({ id: x.id, name: x.name, model: x.model, version: x.version, rootfs_key: x.model === 'athena' ? 'arm-athena' : k, online: x.online, pilot: rollout.pilots.some((p) => p.id === x.id), status: statusOf(x) }); });
    return { ...firmware, rollout, devices: devs };
  }
  if (a === 'import' && b === 'ha') {
    return {
      available: true,
      entries: [
        { title: 'techo5-7f3a21', host: '192.168.1.47', mac: 'AA:BB:CC:00:00:07', device_id: null, psk: 'bW9ja21vY2ttb2NrbW9ja21vY2ttb2NrbW9ja21vY2s=' },
        { title: 'attic-dot', host: '192.168.1.99', mac: 'AA:BB:CC:00:00:99', device_id: null, psk: 'YXR0aWNhdHRpY2F0dGljYXR0aWNhdHRpY2F0dGljYXQ=' },
      ],
    };
  }
  bad(404, `mock: no route ${method} ${path}`);
}

const ACTIONS = [
  { key: 'restart', name: 'Restart' },
  { key: 'check_for_updates', name: 'Check for updates', protected: true },
  { key: 'identify', name: 'Flash ring' },
  { key: 'factory_reset', name: 'Factory reset' },
  { key: 'forget_wifi', name: 'Forget Wi-Fi' },
];

// Seed audit
log('admin', 'fleet', 'speaker_volume', 12, 14, 5);
log('admin', 'group:3', 'night_mode', null, true, 1);
audit.reverse().forEach((r, n) => { r.id = n + 1; });
audit.reverse();

reconcile(devices);
reported.d3.speaker_volume = 21; // seeded drift: Emma's Show was turned up by hand
