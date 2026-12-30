/* ==========================================================================
   WattMosaic Engine panel — core.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { slots } from './slots.js';

/* ---------------------------------------------------------------------- *
 * Base path + API client
 * ---------------------------------------------------------------------- */

// Directory of the current document.  Under ingress this is
// /api/hassio_ingress/<token>/; standalone it is /.  Resolving against
// document.baseURI keeps relative links correct when the URL has no slash.
const BASE = (() => {
  const url = new URL('.', document.baseURI);
  return url.pathname.endsWith('/') ? url.pathname : url.pathname + '/';
})();

const API_PREFIX = `${BASE}api/v1`;

//: Under Home Assistant ingress the panel lives at
//: ``/api/hassio_ingress/<token>/``.  That token's session is a 15-minute
//: sliding window held by the Supervisor, renewed on *every* request it
//: proxies.  When the tab is hidden -- or a page sits open overnight -- no
//: request is made, nothing renews the session, and the first request after
//: the window answers 401.  Only the Supervisor can mint a new session, and it
//: does so when the top-level document is reloaded; a script cannot renew it.
const INGRESS = BASE.startsWith('/api/hassio_ingress/');

function clearSessionReloadMark() {
  try {
    sessionStorage.removeItem('wm-session-reload');
  } catch {
    /* sessionStorage unavailable in private mode; nothing to clear */
  }
}

function reloadForSession() {
  // A reload should happen at most once per expiry.  If the fresh document
  // still answers 401, reloading again only flickers the page -- so record the
  // attempt and surface the error instead.  The mark is cleared by the first
  // successful call, so a *later* expiry still recovers.
  try {
    if (sessionStorage.getItem('wm-session-reload') === '1') {
      clearSessionReloadMark();
      throw new ApiError('The Home Assistant session expired.', {
        status: 401,
        code: 'session_expired',
      });
    }
    sessionStorage.setItem('wm-session-reload', '1');
  } catch (err) {
    if (err instanceof ApiError) throw err;
    // sessionStorage can be unavailable (private mode); reload anyway.
  }
  // ``replace`` avoids stacking an unusable entry in history, and keeping the
  // hash means the user lands back on the view they were reading.
  location.replace(location.href);
}

class ApiError extends Error {
  constructor(message, { status = 0, code = 'network_error', retryable = false, detail = '' } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.retryable = retryable;
    this.detail = detail;
  }
}

async function api(path, { method = 'GET', body = null, signal = null } = {}) {
  const init = {
    method,
    cache: 'no-store',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
    signal,
  };
  if (body !== null) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, init);
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    throw new ApiError('The engine did not answer.', { code: 'unreachable' });
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  // A 401 under ingress is normally the Supervisor's expired session: the
  // panel never sends an API token (the gateway trusts the ingress peer), so
  // it cannot be a bad token from this side.  Reloading is the only way to
  // obtain a fresh session -- but the *gateway's* own 401 (a misconfigured
  // WM_API_TOKEN) answers JSON, and reloading cannot fix that.  Distinguish
  // them so a bad token does not put the panel in a reload loop.
  if (response.status === 401 && INGRESS && !(payload && payload.error)) {
    reloadForSession();
    throw new ApiError('The Home Assistant session expired; reloading.', {
      status: 401,
      code: 'session_expired',
    });
  }

  if (!response.ok) {
    const message =
      (payload && payload.error) || `Request failed (HTTP ${response.status})`;
    throw new ApiError(message, {
      status: response.status,
      code: (payload && payload.error) || 'http_error',
      retryable: Boolean(payload && payload.retryable),
      detail: (payload && payload.detail) || '',
    });
  }
  // The session works, so any earlier expiry mark is spent; a later expiry
  // must still be able to reload once.
  if (INGRESS) clearSessionReloadMark();
  return payload;
}

const get = (path, signal) => api(path, { signal });
const post = (path, body) => api(path, { method: 'POST', body });

/* ---------------------------------------------------------------------- *
 * Small DOM helpers
 * ---------------------------------------------------------------------- */

const el = (tag, props = {}, children = []) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = String(value);
    // There is deliberately no ``html`` key: every engine string is inserted
    // as text so a device name can never become markup.
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key === 'style') node.setAttribute('style', value);
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key in node && key !== 'list') {
      try { node[key] = value; } catch { node.setAttribute(key, String(value)); }
    } else {
      node.setAttribute(key, String(value));
    }
  }
  for (const child of [].concat(children)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
};

const frag = (children) => {
  const f = document.createDocumentFragment();
  for (const c of [].concat(children)) {
    if (c === null || c === undefined || c === false) continue;
    f.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return f;
};

const clear = (node) => { while (node.firstChild) node.removeChild(node.firstChild); };

/* ---------------------------------------------------------------------- *
 * Formatting
 * ---------------------------------------------------------------------- */

const num = (value, digits = 0) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return n.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
};

const watts = (value, digits = null) => {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  const abs = Math.abs(n);
  const d = digits === null ? (abs >= 100 ? 0 : abs >= 10 ? 1 : 2) : digits;
  return `${num(n, d)} W`;
};

const kWh = (value) => {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${num(n, n >= 100 ? 1 : 3)} kWh`;
};

const percent = (value, digits = 0) => {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${num(n * 100, digits)}%`;
};

// dev.34 J1: one accounted-for rule shared by the Overview "Accounted for"
// tile at first paint, the 8 s poll and the Still-learning notice.  A tiny
// positive non-legacy share reads "<1%" (never "0%" beside the "Under 0.5%"
// hint); an exact zero reads "0%"; absent stays "—" (HB §18); the legacy flat
// shape keeps its old rounding unchanged.
const accountedText = (value, legacy = false) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  if (!legacy && n > 0 && n < 0.005) return '<1%';
  return percent(n, 0);
};

const duration = (seconds) => {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s < 0) return '—';
  if (s < 60) return `${Math.round(s)}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${Math.round(s % 60)}s`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
};

// dev.48: every panel timestamp is explicit UTC.  A bare local clock time
// beside an engine stamp cannot be compared with the engine logs or with
// another operator's screen, so the zone suffix is always printed and the
// wall time is UTC regardless of the browser's locale.  (``ago`` keeps its
// relative wording; only its future-clock fallback uses this.)
const clock = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
};

const ago = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const s = (Date.now() - d.getTime()) / 1000;
  if (s < -5) return clock(iso);
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  // dev.49: ≥24 h is an explicit UTC calendar date, never a locale date that
  // differs by timezone and hides the year order.
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} UTC`;
};

const titleCase = (text) =>
  String(text ?? '')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());

// Raw CT capture (ADR-0042): HA's recorder is the production history, so an
// engine that keeps no local readings is the default and not a fault.  A null
// value means an engine that does not report the detail at all (or a route that
// failed), which is unknown -- an em dash, never "off".
//
// One helper, used by both the Diagnostics Engine card and the Debug trace view,
// so the two surfaces cannot describe the same setting differently.
const rawCaptureText = (capture) => {
  if (capture === null || capture === undefined) return '—';
  if (!capture.enabled) return 'Off (history comes from the Home Assistant recorder)';
  const days = capture.days;
  if (days === null || days === undefined) return 'On';
  return `On, keeping ${days} day${days === 1 ? '' : 's'}`;
};

const STRINGS = {
  ok: 'OK',
  degraded: 'Degraded',
  reconnecting: 'Reconnecting',
  error: 'Error',
  unknown: 'Unknown',
  good: 'Good',
  stale: 'Stale',
  bad: 'Bad',
  missing: 'Missing',
  candidate: 'Candidate',
  confirmed: 'Confirmed',
  rejected: 'Rejected',
  direct_measured: 'Direct measured',
  inferred: 'Inferred',
  model_estimated: 'Model estimated',
  configured_prior: 'Configured prior',
  identified: 'Identified',
  probable: 'Probable',
  shared: 'Shared CT',
  // Legacy CT role, retired by ADR-0029.  A stored value can still reach the
  // panel, and without this entry ``titleCase`` would render it as a
  // different, wrong label.  It is an alias, not a role.
  dedicated_device: 'Branch CT',
  home_total_only: 'Home total only',
  unmonitored: 'Unmonitored',
  l1: 'L1',
  l2: 'L2',
  both: 'Both legs',
  // Additive labels for the derived mapping matrix and group ranges.  A status
  // the engine invents still falls through ``titleCase`` rather than rendering
  // blank, so this table is a readability improvement, not an allowlist.
  non_identifiable: 'Non-identifiable',
  valid: 'Valid',
  invalid: 'Invalid',
  learning: 'Learning',
  provisional: 'Provisional',
  conflicted: 'Conflicted',
  direct: 'Direct',
  derived: 'Derived',
  indirect: 'Indirect',
  one_to_one: 'One-to-one',
  one_to_many: 'One-to-many',
  many_to_one: 'Many-to-one',
  many_to_many: 'Many-to-many',
  // Additive labels for version history, suspected changes and event evidence.
  // A value the engine invents still falls through ``titleCase``; these are
  // readability improvements, not an allowlist.  SUSPECTED is deliberately
  // distinct from CONFIRMED and must never read as established.
  suspected: 'Suspected',
  pending: 'Pending',
  active: 'Active',
  frozen: 'Frozen',
  rolled_back: 'Rolled back',
  isolated: 'Isolated',
  contaminated: 'Contaminated',
  insufficient_data: 'Insufficient data',
  // Additive source-ledger vocabulary for the matrix diagnostic view.  The
  // engine publishes these ids verbatim; these labels only make them readable
  // and an unknown id still falls through ``titleCase``.  Reasons stay raw.
  ha_state: 'HA state',
  ha_attributes: 'HA attributes',
  smart_plug_measurement: 'Smart plug measurement',
  ct_measurement: 'CT measurement',
  residual_events: 'Residual events',
  learned_models: 'Learned models',
  // Dynamic-topology messaging (OD-51).  The current topology is always
  // authoritative for inference and learning; candidate/unconfirmed states
  // publish a reduced confidence rather than gating.  These read as status,
  // never as a block or a required confirmation.
  topology_dynamic: 'Dynamic topology',
};
const label = (value) => STRINGS[value] || titleCase(value || 'unknown');

const toneFor = (status) => {
  switch (String(status || '').toLowerCase()) {
    case 'ok':
    case 'good':
    case 'confirmed':
    case 'identified':
      return 'ok';
    case 'degraded':
    case 'stale':
    case 'probable':
    case 'candidate':
      return 'warn';
    case 'error':
    case 'bad':
    case 'missing':
    case 'rejected':
      return 'bad';
    default:
      return 'mute';
  }
};

const sourceTone = (source) => {
  switch (source) {
    case 'direct_measured': return 'ok';
    case 'inferred': return 'info';
    case 'model_estimated': return 'accent';
    case 'configured_prior': return 'warn';
    default: return 'mute';
  }
};

const SOURCE_SWATCH = {
  direct_measured: 'var(--ok)',
  inferred: 'var(--info)',
  model_estimated: 'var(--accent)',
  configured_prior: 'var(--warn)',
  unknown: 'var(--mute)',
};


/* ---------------------------------------------------------------------- *
 * Shared components
 * ---------------------------------------------------------------------- */

// ``title`` is forwarded verbatim: the engine puts the measurement evidence
// behind a pill and the reader deserves to see it on hover.  It is inserted
// through ``setAttribute`` by ``el``, so it can never become markup.
const badge = (text, tone = 'mute', { dot = false, title = null } = {}) =>
  el('span', { class: 'badge', dataset: { tone }, title: title || null }, [
    dot ? el('span', { class: 'dot', 'aria-hidden': 'true' }) : null,
    text,
  ]);

const statusBadge = (status) => badge(label(status), toneFor(status), { dot: true });

const TIER_ORDER = [
  'tier_0_unknown',
  'tier_1_modelled',
  'tier_2_inferred',
  'tier_3_measured',
  'tier_4_verified',
];

const tierInfo = (tier) => {
  const key = String(tier || 'tier_0_unknown');
  const index = Math.max(0, TIER_ORDER.indexOf(key));
  const words = key.replace(/^tier_\d_/, '').replace(/_/g, ' ');
  return {
    key,
    index,
    label: titleCase(words || 'unknown'),
    short: `T${index}`,
    tone: ['mute', 'warn', 'info', 'ok', 'ok'][index] || 'mute',
  };
};

const tierBadge = (tier) => {
  const info = tierInfo(tier);
  const bars = el(
    'span',
    { class: 'tier-bars', 'aria-hidden': 'true' },
    TIER_ORDER.map((_, i) => el('i', { class: i <= info.index ? 'on' : '' }))
  );
  return el(
    'span',
    {
      class: 'badge tier',
      dataset: { tone: info.tone },
      title: `${info.key} — an evidence grade, not a probability`,
    },
    [bars, info.label]
  );
};

const statCard = (labelText, value, { unit = null, hint = null, tone = null, id = null } = {}) => {
  const valueNode = el('div', { class: 'stat-value' }, [
    value,
    unit ? el('span', { class: 'unit' }, unit) : null,
  ]);
  if (id) valueNode.id = id;
  return el('div', { class: 'card stat', dataset: tone ? { tone } : {} }, [
    el('div', { class: 'stat-label' }, labelText),
    valueNode,
    hint ? el('div', { class: 'stat-hint' }, hint) : null,
  ]);
};

const card = (title, body, { actions = null, foot = null, flush = false, id = null } = {}) => {
  const node = el('section', { class: 'card' }, [
    el('div', { class: 'card-head' }, [
      el('h2', {}, title),
      el('span', { class: 'spacer' }),
      ...(actions || []),
    ]),
    el('div', { class: `card-body${flush ? ' flush' : ''}` }, body),
    foot ? el('div', { class: 'card-foot' }, foot) : null,
  ]);
  if (id) node.id = id;
  return node;
};

const kv = (rows) =>
  el(
    'dl',
    { class: 'kv' },
    rows
      .filter(([, value]) => value !== undefined)
      .map(([key, value]) => frag([el('dt', {}, key), el('dd', {}, value)]))
  );

const notice = (title, text, tone = 'warn') =>
  el('div', { class: 'notice', dataset: { tone } }, [
    el('div', { class: 'banner-icon', 'aria-hidden': 'true' }, '!'),
    el('div', {}, [el('strong', {}, title), text ? el('p', {}, text) : null]),
  ]);

const emptyState = (title, text, { tone = null, action = null } = {}) =>
  el('div', { class: 'state', dataset: tone ? { tone } : {} }, [
    el('div', { class: 'state-icon', 'aria-hidden': 'true' }, '∅'),
    el('h2', {}, title),
    text ? el('p', {}, text) : null,
    action || null,
  ]);

const errorState = (title, err, retry) =>
  el('div', { class: 'state', dataset: { tone: 'bad' } }, [
    el('div', { class: 'state-icon', 'aria-hidden': 'true' }, '!'),
    el('h2', {}, title),
    el('p', {}, describeError(err)),
    retry ? el('button', { class: 'btn btn-primary', onclick: retry }, 'Try again') : null,
  ]);

const loadingCards = (count = 4) =>
  el(
    'div',
    { class: 'grid cols-4' },
    Array.from({ length: count }, () => el('div', { class: 'skeleton h-stat' }))
  );

const describeError = (err) => {
  if (!err) return 'Something went wrong.';
  if (err instanceof ApiError) {
    if (err.code === 'unreachable') {
      return 'The engine did not answer. It may still be starting, or the App may be stopped.';
    }
    if (err.code === 'engine_unavailable') {
      return 'The engine is running but its inference backend is not wired. Check the App log.';
    }
    if (err.status === 503) return 'The engine is busy or still starting. Retry in a moment.';
    const detail = err.detail ? ` ${err.detail}` : '';
    return `${err.message}.${detail}`.trim();
  }
  return err.message || String(err);
};

/* Toast notifications. */
const toasts = () => document.getElementById('toasts');
const notify = (title, sub = '', tone = 'ok') => {
  const node = el('div', { class: 'toast', dataset: { tone } }, [
    el('strong', {}, title),
    sub ? el('div', { class: 'sub' }, sub) : null,
  ]);
  toasts().append(node);
  setTimeout(() => {
    node.style.opacity = '0';
    node.style.transition = 'opacity .2s ease';
    setTimeout(() => node.remove(), 220);
  }, 4200);
};

/* ---------------------------------------------------------------------- *
 * Discovery lookback windows
 * ---------------------------------------------------------------------- */

//: The windows the Discover card offers, in hours, with the label a person
//: reads.  The engine accepts any value up to 2160 h, but these four are the
//: ones with a known evidence/cost profile: on production recorder history
//: 24 h found 0 groups on light CTs, 48 h found 10, and 168 h found 60.
//: A longer window is strictly better evidence and strictly slower, so the
//: choice is the user's, not a silent default.
const DISCOVER_WINDOWS = Object.freeze([
  { hours: 24, label: '24 h', name: null },
  { hours: 48, label: '48 h', name: null },
  { hours: 72, label: '72 h', name: null },
  { hours: 168, label: '7 days (168 h)', name: '7 days' },
]);

//: A fast first run.  A week of history is the useful window for shared
//: light circuits, but it costs minutes, so it must be an explicit choice.
const DISCOVER_DEFAULT_HOURS = 24;

//: From this window on, a real recorder took minutes (168 h measured 155 s
//: on production).  The loading copy must say so rather than imply a pause.
const DISCOVER_LONG_HOURS = 72;

const discoverWindow = (hours) => {
  const value = Number(hours);
  return DISCOVER_WINDOWS.find((option) => option.hours === value) || null;
};

const discoverWindowName = (hours) => {
  const option = discoverWindow(hours);
  return option ? option.name : null;
};

const discoverWindowLabel = (hours) => {
  const option = discoverWindow(hours);
  return option ? option.label : `${num(hours, 0)} h`;
};

const discoverLongRun = (hours) => {
  const value = Number(hours);
  return Number.isFinite(value) && value >= DISCOVER_LONG_HOURS;
};


/* ---------------------------------------------------------------------- *
 * Application state
 * ---------------------------------------------------------------------- */

const state = {
  view: 'overview',
  deviceId: null,
  //: One-shot group chosen by a #/debug?group=<id> deep link; null otherwise.
  debugGroup: null,
  tiers: null,
  tierMap: new Map(),
  pollTimer: null,
  lastHealth: null,
  lastSnapshot: null,
  lastDevices: null,
  lastMatrix: null,
  lastError: null,
  abort: null,
  devicesFilter: '',
  devicesSort: 'power',
  qualityFilter: 'all',
  // Matrix debug mode.  "debug" turns on the tracing aids (raw ids, change
  // trace, hierarchy breadcrumbs); "filter" narrows the matrix to matching
  // device/reader/circuit labels.  Both survive a re-render/poll like the
  // hierarchy filter does, so typing in the box never resets on refresh.
  matrix: {
    debug: false,
    showRawIds: false,
    filter: '',
    drill: null,           // one-shot route drill {kind, readerId/rowId}
    lastSignature: null,   // signature of the last-rendered matrix payload
    lastChangedAt: null,   // Date.now() of the last observed matrix change
    changeCount: 0,        // how many distinct matrices observed this session
    trace: [],             // newest-first [{at, summary}] of recent changes
  },
  // The hierarchy view's own state lives here, not in the DOM, so a re-render
  // (a poll, a refresh, a route change) does not reset what the user opened.
  tree: {
    open: new Set(),      // node ids the user explicitly expanded
    closed: new Set(),    // node ids the user explicitly collapsed
    filter: '',
  },
  // Placement discovery is explicit: it only runs when the user asks, so its
  // result is kept here and survives a repaint of the same tab.
  discover: {
    data: null,
    running: false,
    error: null,
    //: The window the user selected.  Selecting a window changes this only;
    //: it deliberately does *not* issue a request.  A long window costs
    //: minutes, so a stray click on the selector must never start one -- the
    //: choice takes effect when the user presses Discover.
    window: DISCOVER_DEFAULT_HOURS,
    //: The window the request that produced ``data``/``error`` actually read.
    //: It is pinned when the request starts, so changing the selector after
    //: a run cannot make Apply write a window the card never showed.
    ranWindow: null,
  },
};

const viewRoot = () => document.getElementById('view');

/* ---------------------------------------------------------------------- *
 * Connection indicator
 * ---------------------------------------------------------------------- */

function setConnection(health, err) {
  const node = document.getElementById('conn');
  const text = document.getElementById('conn-text');
  if (!node || !text) return;
  if (err) {
    node.dataset.state = 'offline';
    text.textContent = 'Engine unreachable';
    return;
  }
  const status = String((health && health.status) || 'unknown');
  node.dataset.state = status === 'ok' ? 'ok' : status === 'degraded' ? 'degraded' : status === 'error' ? 'error' : 'offline';
  text.textContent =
    status === 'ok' ? 'Engine OK' : status === 'degraded' ? 'Engine degraded' : label(status);
}

function setBanner(title, text, tone = 'bad') {
  const banner = document.getElementById('banner');
  document.getElementById('banner-title').textContent = title;
  document.getElementById('banner-text').textContent = text;
  banner.dataset.kind = tone;
  banner.hidden = false;
}

function hideBanner() {
  document.getElementById('banner').hidden = true;
}

function setFooter(health) {
  const version = document.getElementById('footer-version');
  const contract = document.getElementById('footer-contract');
  if (version) version.textContent = (health && health.engine_version) || '—';
  if (contract) contract.textContent = (health && health.contract_version) || '—';
}

/* ---------------------------------------------------------------------- *
 * Tier vocabulary
 * ---------------------------------------------------------------------- */

// Contract 3.0 removed GET /confidence_tiers (interfaces.md §9, "Removed at
// Z1") and has no replacement route: confidence is a vector now.  The legacy
// tier labels are the panel's static ``TIER_ORDER``/``tierInfo`` vocabulary,
// so this resolves without a request and the callers keep their shape.
async function loadTiers() {
  if (!state.tiers) state.tiers = { tiers: [], calibrated: false };
  return state.tiers;
}

const tierDescription = (tier) => {
  const entry = state.tierMap.get(String(tier));
  return entry && entry.description ? entry.description : '';
};

/* Clipboard with a visible fallback.  A browser may refuse the async
 * clipboard (permissions, insecure context, a sandboxed ingress frame), so a
 * copy never fails silently: the text lands in a selectable <textarea> panel
 * with a plain "Copy failed — select and copy below" toast. */
function _showCopyFallback(text, label) {
  const existing = document.querySelectorAll ? document.querySelectorAll('.copy-fallback') : [];
  for (const old of existing || []) {
    try { old.remove(); } catch { /* nothing to clean up */ }
  }
  const area = el('textarea', {
    class: 'copy-fallback-text',
    readonly: true,
    rows: '10',
    spellcheck: false,
    'aria-label': 'Text to copy',
    value: text,
  }, text);
  const node = el('div', { class: 'copy-fallback', role: 'region', 'aria-label': 'Copy fallback' }, [
    el('div', { class: 'copy-fallback-head' }, [
      el('strong', {}, 'Copy failed — select and copy below'),
      el('span', { class: 'stat-hint' }, label
        ? `${label} could not reach the clipboard. Select it here and copy manually.`
        : 'Select the text here and copy manually.'),
      el('button', {
        class: 'btn btn-sm btn-ghost', type: 'button',
        onclick: () => { try { node.remove(); } catch { /* already gone */ } },
      }, 'Close'),
    ]),
    area,
  ]);
  try {
    document.body.append(node);
    if (typeof area.focus === 'function') area.focus();
    if (typeof area.select === 'function') area.select();
  } catch {
    // A reduced DOM has nowhere to show the panel; the toast still explains.
  }
  return node;
}

async function copyWithFallback(text, opts = {}) {
  const value = String(text === null || text === undefined ? '' : text);
  const label = opts.label || 'Text';
  const clipboard = typeof navigator !== 'undefined' && navigator ? navigator.clipboard : null;
  let ok = false;
  if (clipboard && typeof clipboard.writeText === 'function') {
    try {
      await clipboard.writeText(value);
      ok = true;
    } catch {
      ok = false;
    }
  }
  if (ok) {
    try {
      notify(opts.successTitle || `${label} copied`, opts.sub || `${label} is on the clipboard.`);
    } catch {
      // No toast host in a reduced DOM.
    }
    return true;
  }
  _showCopyFallback(value, opts.fallbackLabel || label);
  try {
    notify('Copy failed — select and copy below',
      opts.failedSub || `${label} could not reach the clipboard.`, 'warn');
  } catch {
    // No toast host in a reduced DOM.
  }
  return false;
}

/* ---------------------------------------------------------------------- *
 * Router
 * ---------------------------------------------------------------------- */

function parseHash() {
  const raw = (location.hash || '#/overview').replace(/^#\/?/, '');
  const q = raw.indexOf('?');
  const pathPart = q >= 0 ? raw.slice(0, q) : raw;
  const queryPart = q >= 0 ? raw.slice(q + 1) : '';
  const [section, arg, arg2, arg3] = pathPart.split('/');
  if (section === 'device' && arg) return { view: 'device', deviceId: decodeURIComponent(arg) };
  // ``#/discover`` has no view of its own: Discover lives on Topology, so the
  // link lands there instead of falling through to the Overview heading.
  if (section === 'discover') return { view: 'topology', deviceId: null };
  const known = ['overview', 'devices', 'events', 'topology', 'quality', 'diagnostics', 'matrix', 'debug', 'help'];
  if (!known.includes(section)) return { view: 'overview', deviceId: null };
  const route = { view: section, deviceId: null };
  // dev.32 H1: a Help link may name a glossary entry to open at:
  //   #/help?topic=excessive_noise   (a plain code, never a raw engine id)
  // The Help view scrolls the matching entry into view.  Plain #/help keeps
  // its pinned shape exactly (no `topic` key).
  if (section === 'help' && queryPart) {
    for (const pair of queryPart.split('&')) {
      const eq = pair.indexOf('=');
      if (eq < 0) continue;
      const key = decodeURIComponent(pair.slice(0, eq).replace(/\+/g, ' ')).toLowerCase();
      if (key !== 'topic' && key !== 'q') continue;
      const value = decodeURIComponent(pair.slice(eq + 1).replace(/\+/g, ' ')).trim();
      if (value) {
        route.topic = value;
        break;
      }
    }
  }
  // A Debug deep link may name one event group to trace:
  //   #/debug?group=<groupId>
  // The group id is the operator's handle on a stored record (the same audit
  // id Debug already shows), so it is parsed verbatim and only carried when
  // present; a plain #/debug keeps its pinned shape exactly (no `group` key).
  if (section === 'debug' && queryPart) {
    for (const pair of queryPart.split('&')) {
      const eq = pair.indexOf('=');
      if (eq < 0) continue;
      const key = decodeURIComponent(pair.slice(0, eq).replace(/\+/g, ' ')).toLowerCase();
      if (key !== 'group') continue;
      const value = decodeURIComponent(pair.slice(eq + 1).replace(/\+/g, ' ')).trim();
      if (value) {
        route.group = value;
        break;
      }
    }
  }
  // P1-10: deep links into Matrix keep their query and drill sub-route:
  //   #/matrix?filter=Plug
  //   #/matrix/readers/<readerId>
  //   #/matrix/rows/<rowId>
  //   #/matrix/cells/<rowId>/<readerId>
  // The plain #/matrix route keeps its pinned shape exactly.
  if (section === 'matrix') {
    if (queryPart) {
      for (const pair of queryPart.split('&')) {
        const eq = pair.indexOf('=');
        const key = decodeURIComponent((eq >= 0 ? pair.slice(0, eq) : pair).replace(/\+/g, ' '));
        if (key !== 'filter' || eq < 0) continue;
        const value = decodeURIComponent(pair.slice(eq + 1).replace(/\+/g, ' '));
        if (value) route.filter = value;
      }
    }
    if (arg === 'readers' && arg2) {
      route.drill = { kind: 'reader', readerId: decodeURIComponent(arg2) };
    } else if (arg === 'rows' && arg2) {
      route.drill = { kind: 'row', rowId: decodeURIComponent(arg2) };
    } else if (arg === 'cells' && arg2 && arg3) {
      route.drill = {
        kind: 'cell',
        rowId: decodeURIComponent(arg2),
        readerId: decodeURIComponent(arg3),
      };
    }
  }
  return route;
}

// Diagnostics and Debug live behind the "Advanced" nav disclosure; Matrix is
// a primary tab like Overview and Devices.  Keep Advanced open while the
// active route is one of its views, and close it again when the user
// navigates back to a primary tab.  A click on <summary> still toggles the
// native <details> state.
const ADVANCED_VIEWS = new Set(['diagnostics', 'debug']);

function syncAdvancedNav(view) {
  const details = document.querySelector('details.nav-advanced');
  if (!details) return;
  if (ADVANCED_VIEWS.has(view)) details.open = true;
  else details.open = false;
}

// dev.32 H1: every route change starts at the top of the new view; hash
// routes never share a scroll position.  Called from applyRoute only, never
// from render()/the refresh button or the poll tick (a data refresh must not
// jump the page).
function resetScrollTop() {
  try {
    if (typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
      window.scrollTo(0, 0);
    }
  } catch {
    // A reduced DOM has no scroll surface.
  }
}

// Keep a data refresh (the Refresh button, the banner Retry, a poll tick)
// from changing the scroll position.  render() briefly replaces the view with
// a short skeleton; when the document shrinks the browser clamps scrollY to 0
// and does not restore it when the real content paints again.  While
// ``keepScroll`` is set, render() records the offset before clearing the root
// and re-applies it after the view has painted.
let _scrollRestore = null;

function rememberScroll() {
  try {
    if (typeof window !== 'undefined' && typeof window.scrollY === 'number') {
      _scrollRestore = window.scrollY || 0;
    }
  } catch {
    _scrollRestore = null;
  }
}

function restoreScroll() {
  const y = _scrollRestore;
  _scrollRestore = null;
  if (!y || typeof window === 'undefined' || typeof window.scrollTo !== 'function') return;
  try {
    window.scrollTo(0, y);
  } catch {
    // A reduced DOM has no scroll surface.
  }
}

function applyRoute() {
  const route = parseHash();
  // Cancel any in-flight discovery poll: its cached generation no longer
  // matches, so it will not issue another status GET after this navigation.
  slots.discoveryGeneration += 1;
  state.view = route.view;
  state.deviceId = route.deviceId;
  // A #/debug?group=... deep link selects that group once; plain #/debug
  // clears the override so the Debug view's own selection (a clicked group)
  // stays authoritative.
  state.debugGroup = route.view === 'debug' && typeof route.group === 'string'
    ? route.group
    : null;
  // Route-driven Matrix state: a filter query and a one-shot drill request.
  // Editing the filter in the box does not touch the hash, so this only runs
  // on navigation (or a deep link arriving).
  if (route.view === 'matrix') {
    state.matrix.filter = typeof route.filter === 'string' ? route.filter : '';
    state.matrix.drill = route.drill || null;
  } else {
    state.matrix.drill = null;
  }
  syncAdvancedNav(state.view);
  for (const link of document.querySelectorAll('[data-nav]')) {
    const target = link.getAttribute('data-nav');
    const active =
      target === state.view || (target === 'devices' && state.view === 'device');
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.title =
    state.view === 'device'
      ? 'Device · WattMosaic'
      : `${titleCase(state.view)} · WattMosaic`;
  // A topical Help link is the one exception: the Help view scrolls the
  // matching glossary entry into view itself (and falls back to the top for
  // an absent or unknown topic).
  if (!(route.view === 'help' && route.topic)) resetScrollTop();
  render();
}

/* ---------------------------------------------------------------------- *
 * Data fetchers
 * ---------------------------------------------------------------------- */

async function fetchOverview(signal) {
  const [health, status, snapshot, devices, residuals] = await Promise.all([
    get('/health', signal),
    get('/status', signal).catch(() => null),
    get('/snapshot', signal).catch(() => null),
    get('/devices', signal).catch(() => []),
    // Additive derived data: an engine that predates this route still shows
    // the overview, just without the new cards.  (The legacy flat mapping
    // route was removed in 3.0; the Matrix tab reads /matrix.)
    get('/residuals', signal).catch(() => null),
  ]);
  return { health, status, snapshot, devices, residuals };
}

// The 8s live poll only feeds updateOverviewLive(), which reads health,
// status, snapshot and devices.  /residuals is expensive and its result was
// discarded on every tick, so the timer never fetches it.
async function fetchOverviewLive(signal) {
  const [health, status, snapshot, devices] = await Promise.all([
    get('/health', signal),
    get('/status', signal).catch(() => null),
    get('/snapshot', signal).catch(() => null),
    get('/devices', signal).catch(() => []),
  ]);
  return { health, status, snapshot, devices };
}

// Which subjects the engine has told the panel have a learned model, read
// from the two no-404 signals a detail view already loads: /diagnostics
// (models.devices keys + models.subjects) and /status
// (learning.promotion_readiness.subjects with has_active_model: true).
// Returns a Set of listed subject ids when at least one signal is available,
// or null when neither signal loaded (old engine / both requests failed):
// null means "unknown", so the caller falls back to asking /models/{id}.
function modelListedSubjects(diagnostics, status) {
  let available = false;
  const listed = new Set();
  if (diagnostics && typeof diagnostics === 'object') {
    const models = diagnostics.models;
    if (models && typeof models === 'object') {
      const devices = models.devices;
      const subjects = models.subjects;
      const hasDevices = Boolean(devices && typeof devices === 'object' && !Array.isArray(devices));
      const hasSubjects = Array.isArray(subjects);
      if (hasDevices || hasSubjects) {
        available = true;
        if (hasDevices) {
          for (const [key, value] of Object.entries(devices)) {
            if (key && value !== null && value !== undefined && value !== false) listed.add(String(key));
          }
        }
        if (hasSubjects) {
          for (const entry of subjects) {
            if (entry === null || entry === undefined) continue;
            if (typeof entry === 'string' || typeof entry === 'number') listed.add(String(entry));
            else if (typeof entry === 'object') {
              const id = entry.subject_id ?? entry.device_id ?? entry.subject ?? null;
              if (id !== null && id !== undefined) listed.add(String(id));
            }
          }
        }
      }
    }
  }
  if (status && typeof status === 'object') {
    const learning = status.learning;
    const promo = learning && typeof learning === 'object' ? learning.promotion_readiness : null;
    if (promo && typeof promo === 'object' && Array.isArray(promo.subjects)) {
      available = true;
      for (const entry of promo.subjects) {
        if (!entry || typeof entry !== 'object') continue;
        const id = entry.subject_id ?? entry.device_id ?? entry.subject ?? null;
        if (id !== null && id !== undefined && entry.has_active_model === true) listed.add(String(id));
      }
    }
  }
  return available ? listed : null;
}

// Device detail looks up a legacy/v3 estimate from the /devices collection
// the snapshot publishes, instead of probing /devices/{id}.  A learned model
// lives on /models/{id}, which is only asked when the engine has listed this
// subject as having a model (diagnostics / status signals, passed in
// ``signals``) or when neither signal is available (old engine / offline), in
// which case the old fallback applies: ask /models/{id} and treat 404 as an
// honest "no model published", any other failure as unavailable.  When a
// signal loaded and does not list the subject, /models is not requested at
// all; the result is an honest absent model ({status: 404, source:
// 'not-listed'}).  List views never call /models.  A genuine failure on the
// list still propagates; an abort always propagates.
async function fetchDevice(deviceId, signal, signals) {
  const id = String(deviceId || '');
  const preloaded = signals && typeof signals === 'object' && Array.isArray(signals.list)
    ? signals.list : null;
  const list = preloaded || await get('/devices', signal);
  const items = Array.isArray(list)
    ? list
    : (list && Array.isArray(list.devices) ? list.devices : []);
  const pick = (wanted) => items.find((item) => item && typeof item === 'object'
    && String(item.subject_id ?? item.device_id ?? '') === wanted) || null;
  let resolvedId = id;
  let device = pick(id);
  if (!device) {
    // A raw plug endpoint id resolves to the load it measures so a pasted
    // #/device/plug_<hex> URL lands on the known pd_from_ha_<hex>/plug_<hex>
    // device instead of "Device not found".
    const m = /^(?:plug|pd_from_ha)_([0-9a-f]{8,})$/i.exec(id);
    if (m) {
      const hex = m[1].toLowerCase();
      for (const cand of [`pd_from_ha_${hex}`, `plug_${hex}`]) {
        const found = pick(cand);
        if (found) {
          device = found;
          resolvedId = String(found.subject_id ?? found.device_id ?? cand);
          break;
        }
      }
    }
  }
  let models = null;
  let modelsError = null;
  const signalsObj = signals && typeof signals === 'object' ? signals : null;
  const listing = signalsObj
    ? modelListedSubjects(signalsObj.diagnostics, signalsObj.status)
    : null;
  if (listing && !listing.has(resolvedId) && !listing.has(id)) {
    return {
      device,
      models: null,
      modelsError: { status: 404, source: 'not-listed' },
      resolvedId,
    };
  }
  try {
    models = await get(`/models/${encodeURIComponent(resolvedId)}`, signal);
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    modelsError = { status: err && err.status ? err.status : 0, code: err && err.code ? err.code : 'error' };
  }
  return { device, models, modelsError, resolvedId };
}

/* ---------------------------------------------------------------------- *
 * Rendering
 * ---------------------------------------------------------------------- */

// ``opts.keepScroll`` is set by data refreshes (Refresh, Retry): the route did
// not change, so the page must not jump when the skeleton replaces the view.
// Route changes go through applyRoute() -> resetScrollTop() instead.
async function render(opts = {}) {
  const root = viewRoot();
  if (!root) return;
  // A refresh keeps the reader's place; every other repaint (a filter, a
  // toggle, a route change) starts the skeleton from the top of the view.
  if (opts && opts.keepScroll) rememberScroll();
  else _scrollRestore = null;

  if (state.abort) state.abort.abort();
  state.abort = new AbortController();
  const signal = state.abort.signal;

  root.setAttribute('aria-busy', 'true');
  // The view container is a polite live region so route changes and value
  // ticks are announced.  A hierarchy of a hundred nodes is not a status
  // message: silence the region on the topology tab and let the explicit
  // role="status" summary announce the result instead.
  root.setAttribute('aria-live', state.view === 'topology' ? 'off' : 'polite');

  try {
    if (state.view === 'topology') {
      // The topology view paints its own page head and skeleton synchronously
      // inside renderTopology, before its first await.  It must not sit
      // behind the tier-vocabulary fetch (a cold start used to clear the view
      // and then leave it blank until the slowest request came back).
      await slots.renderTopology(root, signal);
    } else {
      clear(root);
      root.append(loadingCards(4));
      await loadTiers();
      if (signal.aborted) return;
      // The skeleton is provisional: every view builds its own page head, so
      // it must be removed before the first view node is appended.  Leaving
      // it in place used to push a stale row of empty cards above the real
      // content.
      clear(root);
      switch (state.view) {
        case 'devices':
          await slots.renderDevices(root, signal);
          break;
        case 'events':
          await slots.renderEvents(root, signal);
          break;
        case 'device':
          await slots.renderDevice(root, signal);
          break;
        case 'quality':
          await slots.renderQuality(root, signal);
          break;
        case 'diagnostics':
          await slots.renderDiagnostics(root, signal);
          break;
        case 'matrix':
          await slots.renderMatrix(root, signal);
          break;
        case 'debug':
          await slots.renderDebug(root, signal);
          break;
        case 'help':
          await slots.renderHelp(root, signal);
          break;
        default:
          await slots.renderOverview(root, signal);
      }
    }
    state.lastError = null;
    hideBanner();
    // A view that just rendered from the engine proves it is reachable.  On a
    // cold load straight onto a non-overview view there is no poll, so a single
    // failed boot probe (engine still starting) left "Engine unreachable" up
    // for good; re-probe once instead.
    if (document.getElementById('conn')?.dataset.state === 'offline') pollTick();
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    state.lastError = err;
    setConnection(null, err);
    clear(root);
    root.append(errorState('Could not load this view', err, () => render({ keepScroll: true })));
  } finally {
    root.removeAttribute('aria-busy');
    if (state.view !== 'topology') root.setAttribute('aria-live', 'polite');
    restoreScroll();
  }
}

/* ---------------------------------------------------------------------- *
 * Polling
 * ---------------------------------------------------------------------- */

async function pollTick() {
  if (document.hidden) return;
  try {
    if (state.view === 'overview') {
      // Refresh only the values the live updater reads.  The poll used to
      // call fetchOverview(), which also fetched /residuals and /mapping and
      // then discarded both; the lightweight fetch skips those expensive
      // endpoints on every 8s tick.
      const { health, status, snapshot, devices } = await fetchOverviewLive();
      state.lastHealth = health;
      setConnection(health);
      setFooter(health);
      hideBanner();
      state.lastSnapshot = snapshot;
      state.lastDevices = devices;
      updateOverviewLive(health, status, snapshot, devices);
    } else {
      // Non-overview views still probe /health on the timer so the ingress
      // session stays alive and a 401 is noticed promptly.
      const health = await get('/health');
      state.lastHealth = health;
      setConnection(health);
      setFooter(health);
      hideBanner();
    }
  } catch (err) {
    setConnection(null, err);
    if (state.view === 'overview') {
      setBanner('Engine unreachable', describeError(err), 'bad');
    }
  }
}

// Absolute UTC wall time (23:09 UTC) so a cached-timestamp hint is traceable
// and timezone-independent.
const utcTime = (iso) => {
  if (!iso) return '';
  const date = new Date(String(iso));
  if (Number.isNaN(date.getTime())) return '';
  const hh = String(date.getUTCHours()).padStart(2, '0');
  const mm = String(date.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} UTC`;
};

// dev.37: the one rule for the Overview "Main power" tile, shared by
// view-overview.js's overviewStats() (first paint) and updateOverviewLive()
// (the 8 s poll).  While Home Assistant is disconnected the engine cannot
// ingest new samples, so the cached snapshot value is last-known, never live:
// keep the number, but say so and name the snapshot time.  With HA connected
// (or unknown) the tile keeps its original hint.  Returns
// { label, value, unit, hint, tone }.
function mainPowerStat(main, { haDown = false, snapshot = null } = {}) {
  const value = main === null || main === undefined || !Number.isFinite(Number(main))
    ? '—' : num(main, 0);
  if (!haDown) {
    return {
      label: 'Main power',
      value,
      unit: main === null || main === undefined ? null : 'W',
      hint: 'Sum of confirmed main CTs',
      tone: 'accent',
    };
  }
  const snap = snapshot || {};
  const at = snap.observed_at || snap.computed_at || snap.timestamp || null;
  const stamp = utcTime(at);
  if (!stamp) {
    // No timestamp to age the cached value: never print it unqualified.
    return {
      label: 'Main power',
      value: '—',
      unit: null,
      hint: 'Not live — Home Assistant is disconnected and the cached snapshot has no timestamp.',
      tone: 'warn',
    };
  }
  return {
    label: 'Main power',
    value,
    unit: main === null || main === undefined ? null : 'W',
    hint: `Not live — last known snapshot at ${stamp} (${ago(at)}); Home Assistant is disconnected.`,
    tone: 'warn',
  };
}

const _plainObject = (value) => (value && typeof value === 'object' ? value : null);

// Whether Home Assistant is connected, with the most direct evidence winning.
// ``health.ha_connected:false`` is authoritative even when a stale ``/status``
// still says true; the diagnostics report is the next best fact, and
// ``/status`` is only a fallback when health is silent.  Returns true, false
// or null (unknown) so an absent field never becomes a claim.  Lives in core
// so reasons.js, the Overview first paint and the 8 s live poll share one rule.
function haConnected(health, status, diagnostics) {
  const h = health && typeof health === 'object' ? health : null;
  if (h && typeof h.ha_connected === 'boolean') {
    const state = String(_plainObject(h.details)?.ha_state || '').toLowerCase();
    if (h.ha_connected === false) return false;
    if (state && state !== 'connected' && state !== 'running' && state !== 'ok') return false;
    return true;
  }
  const hState = String(h?.ha_state || _plainObject(h?.details)?.ha_state || '').toLowerCase();
  if (hState) return hState === 'connected' || hState === 'running' || hState === 'ok';
  const diag = _plainObject(diagnostics);
  const diagHa = _plainObject(diag?.home_assistant);
  if (diagHa && typeof diagHa.connected === 'boolean') return diagHa.connected;
  const st = _plainObject(status);
  if (st && typeof st.ha_connected === 'boolean') return st.ha_connected;
  return null;
}

// dev.33 I1: the one rule for the Overview residual tile, shared by
// view-overview.js's overviewStats() (first paint) and updateOverviewLive()
// (the 8 s poll).  Returns { label, value, unit, hint, tone }:
//   * legacy (main_power_w / unknown_residual_w / accounted_fraction): keep
//     the old "Unknown residual" tile with raw unknown_residual_w digits;
//   * published unknown_w: the "Unknown loads" figure with the decimal rule
//     (0 dec >=100 W, 1 dec >=10 W, 2 dec <10 W) and a hint naming the
//     measured residual and its share of the mains;
//   * null/absent unknown_w: not "—" while residual_w is finite — lead with
//     the Measured residual value in W and the plain no-model hint;
//   * both null: an em dash with NO unit and the plain hint.
// A null unknown_w is never zero (HB §18) and never "not yet known" on the tile.
function residualStat(recon) {
  const r = recon || {};
  const legacy = r.main_power_w !== undefined || r.unknown_residual_w !== undefined
    || r.accounted_fraction !== undefined;
  if (legacy) {
    const value = num(r.unknown_residual_w, 0);
    return {
      label: 'Unknown residual',
      value,
      unit: 'W',
      hint: 'Never redistributed',
      tone: 'warn',
    };
  }
  const absent = (v) => v === null || v === undefined || v === '';
  const main = absent(r.main_w) ? null : Number(r.main_w);
  const unknown = absent(r.unknown_w) || !Number.isFinite(Number(r.unknown_w)) ? null : Number(r.unknown_w);
  const residual = absent(r.residual_w) ? null : Number(r.residual_w);
  const residualKnown = residual !== null && Number.isFinite(residual);
  const residualShare = main !== null && Number.isFinite(main) && main > 0 && residualKnown
    ? residual / main
    : null;
  const share = residualShare !== null && residual !== 0
    ? ` (${percent(residualShare, 1)} of mains)` : '';
  const unknownText = (value) => {
    if (value === null) return num(null, 0);
    const n = Number(value);
    if (!Number.isFinite(n)) return num(null, 0);
    const abs = Math.abs(n);
    const d = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
    return num(n, d);
  };
  if (unknown !== null) {
    const hint = residualKnown && residual !== 0
      ? `Estimated unmodelled load — not the whole gap: Measured residual ${watts(residual)}${share} is not yet attributed to any device.`
      : 'Estimated unmodelled load — never redistributed to a device.';
    return {
      label: 'Unknown loads',
      value: unknownText(unknown),
      unit: 'W',
      hint,
      tone: 'warn',
    };
  }
  if (residualKnown) {
    return {
      label: 'Measured residual',
      value: num(residual, 0),
      unit: 'W',
      hint: `Not yet attributed to any device; no numeric unknown load is published right now, so it is not split into unknown loads${share}.`,
      tone: 'warn',
    };
  }
  return {
    label: 'Measured residual',
    value: '—',
    unit: null,
    hint: 'Not yet attributed to any device; no numeric unknown load is published right now.',
    tone: 'warn',
  };
}

function updateOverviewLive(health, status, snapshot, devices) {
  // A live update must never re-run the whole view: only values change.
  const root = viewRoot();
  if (!root || state.view !== 'overview') return;
  const recon = (snapshot && snapshot.reconciliation) || {};
  const legacy = recon.main_power_w !== undefined || recon.unknown_residual_w !== undefined
    || recon.accounted_fraction !== undefined;

  // Contract 4.x ReconciliationV3: main_w, identified_w, group_w, unknown_w,
  // residual_w.  "Accounted for" is derived from (identified + group) / main,
  // never copied from a legacy field.  The legacy flat names (pre-4.x
  // engines) stay behind this one branch.
  let main = null;
  let accounted = null;
  // dev.33 I1: the residual tile obeys the same rule as overviewStats (one
  // shared helper) so the 8 s poll never blanks the tile to "—" when
  // unknown_w is null.  Legacy shapes keep raw unknown_residual_w digits.
  const tile = residualStat(recon);
  const mainTile = mainPowerStat(
    (legacy ? recon.main_power_w : recon.main_w) === undefined
      ? null : (legacy ? recon.main_power_w : recon.main_w),
    { haDown: haConnected(health, status, null) === false, snapshot }
  );
  let unknownText = tile.value;
  if (legacy) {
    main = recon.main_power_w === null || recon.main_power_w === undefined ? null : Number(recon.main_power_w);
    accounted = recon.accounted_fraction === undefined || recon.accounted_fraction === null
      ? null : recon.accounted_fraction;
    unknownText = tile.value;
  } else {
    main = recon.main_w === null || recon.main_w === undefined ? null : Number(recon.main_w);
    const identified = recon.identified_w === null || recon.identified_w === undefined ? null : Number(recon.identified_w);
    const group = recon.group_w === null || recon.group_w === undefined ? null : Number(recon.group_w);
    if (main !== null && Number.isFinite(main) && main > 0) {
      const parts = [identified, group].filter((v) => v !== null && Number.isFinite(v));
      if (parts.length) accounted = parts.reduce((a, v) => a + v, 0) / main;
    }
  }

  const total = root.querySelector('.hero-total .watts');
  if (total) total.textContent = main === null ? '—' : num(main, 0);

  const statValues = root.querySelectorAll('.stat .stat-value');
  const stats = root.querySelectorAll('.stat');
  if (stats.length >= 5) {
    const set = (index, value) => {
      const node = statValues[index];
      if (!node) return;
      const unit = node.querySelector('.unit');
      node.textContent = value;
      if (unit) node.append(unit);
    };
    // Keep the Main power tile's value, unit, hint and tone in step with the
    // shared rule (dev.37: HA-down last-known marker survives the poll).
    set(0, mainTile.value);
    if (statValues[0] && typeof statValues[0].querySelector === 'function') {
      const unit0 = statValues[0].querySelector('.unit');
      if (unit0) {
        unit0.textContent = mainTile.unit || '';
        if (mainTile.unit) {
          const attached = Array.from(statValues[0].children || []).includes(unit0);
          if (!attached) statValues[0].append(unit0);
        } else {
          unit0.remove();
        }
      }
    }
    const stat0 = stats[0];
    if (stat0 && typeof stat0.querySelector === 'function') {
      const hint0 = stat0.querySelector('.stat-hint');
      if (hint0) hint0.textContent = mainTile.hint;
      if (stat0.dataset) stat0.dataset.tone = mainTile.tone || '';
    }
    set(1, accountedText(accounted, legacy));
    // Keep the Accounted-for hint in step with the value (the "<1%" hint must
    // never sit beside "0%" and vice versa).
    const stat1 = stats[1];
    if (stat1 && typeof stat1.querySelector === 'function') {
      const hint1 = stat1.querySelector('.stat-hint');
      if (hint1) {
        hint1.textContent = accounted === null || accounted === undefined
          ? 'Attributed to a device'
          : (accounted > 0 && accounted < 0.005 && !legacy
              ? 'Under 0.5% of main power is attributed to a device yet'
              : 'Attributed to a device');
      }
    }
    set(2, unknownText);
    // Keep the tile's label, unit text and hint in step with the value.
    const unit = statValues[2] && typeof statValues[2].querySelector === 'function'
      ? statValues[2].querySelector('.unit') : null;
    if (unit) {
      unit.textContent = tile.unit || '';
      if (tile.unit) {
        const attached = Array.from(statValues[2].children || []).includes(unit);
        if (!attached) statValues[2].append(unit);
      } else {
        unit.remove();
      }
    }
    const stat = stats[2];
    if (stat && typeof stat.querySelector === 'function') {
      const labelNode = stat.querySelector('.stat-label');
      if (labelNode) labelNode.textContent = tile.label;
      const hintNode = stat.querySelector('.stat-hint');
      if (hintNode) hintNode.textContent = tile.hint;
    }
    set(3, label(health.status));
    // Quality on the overview is the snapshot's own system_quality score.
    // The legacy /status.quality fallback is only for a pre-4.x engine that
    // published no snapshot.
    const quality = snapshot && (snapshot.system_quality || snapshot.quality);
    const score = (quality && quality.overall_score !== undefined && quality.overall_score !== null)
      ? Number(quality.overall_score)
      : (!snapshot
        ? ((status && status.quality && status.quality.overall_score) ?? undefined)
        : null);
    set(4, score === null || score === undefined ? '—' : percent(score, 0));
  }
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(pollTick, 8000);
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

export {
  BASE,
  API_PREFIX,
  INGRESS,
  ADVANCED_VIEWS,
  syncAdvancedNav,
  clearSessionReloadMark,
  reloadForSession,
  ApiError,
  api,
  get,
  post,
  el,
  frag,
  clear,
  num,
  watts,
  kWh,
  percent,
  accountedText,
  duration,
  clock,
  ago,
  titleCase,
  rawCaptureText,
  STRINGS,
  label,
  toneFor,
  sourceTone,
  SOURCE_SWATCH,
  badge,
  statusBadge,
  TIER_ORDER,
  tierInfo,
  tierBadge,
  statCard,
  card,
  kv,
  notice,
  emptyState,
  errorState,
  loadingCards,
  describeError,
  toasts,
  notify,
  copyWithFallback,
  DISCOVER_WINDOWS,
  DISCOVER_DEFAULT_HOURS,
  DISCOVER_LONG_HOURS,
  discoverWindow,
  discoverWindowName,
  discoverWindowLabel,
  discoverLongRun,
  state,
  viewRoot,
  setConnection,
  haConnected,
  mainPowerStat,
  residualStat,
  setBanner,
  hideBanner,
  setFooter,
  loadTiers,
  tierDescription,
  parseHash,
  resetScrollTop,
  applyRoute,
  fetchOverview,
  fetchOverviewLive,
  fetchDevice,
  render,
  pollTick,
  updateOverviewLive,
  startPolling,
  stopPolling
};
