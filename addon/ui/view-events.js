/* ==========================================================================
   WattMosaic Engine panel — view-events.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   Events (#/events): one flat, filterable list of every stored event group
   (the newest 200 groups returned by GET /events) with a status breakdown and
   a plain text search.  Every row links to the Debug trace for that group.
   Filter state is module-local so navigating away and back never loses a
   stale query or filter; a #/events?status=&q= deep link seeds it once.
   ========================================================================== */

import {
  badge,
  card,
  el,
  emptyState,
  get,
  label,
  render,
  state,
  statusBadge,
} from './core.js';
import { renderStatusBanner, statusBanner } from './reasons.js';

//: Statuses the summary card always shows, in lifecycle order.  "matching"
//: is a transient internal state that an older engine may still report; it is
//: shown only when returned so the five live states stay the fixed set.
const EVENT_STATUSES = ['unresolved', 'confirmed', 'detected', 'provisional', 'revised'];
const ALL_STATUSES = [...EVENT_STATUSES, 'matching'];

//: How many rows paint directly.  All 200 returned groups stay filterable;
//: the remainder sits behind a native disclosure so the page stays short.
const ROW_LIMIT = 50;

//: Filter state is per-tab and survives a render(); reset on a full reload.
const _eventsView = { status: 'all', q: '' };

const _list = (value) => (Array.isArray(value) ? value : []);
const _rawOn = () => Boolean(state && state.matrix && state.matrix.showRawIds);

// dev.48: the panel prints explicit UTC stamps (YYYY-MM-DD HH:MM:SS UTC) so a
// row's time is comparable with engine logs and another operator's screen.
const _utcStamp = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} `
    + `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
};

const _eventStatus = (row) => String((row && row.status) || 'unknown').toLowerCase();

const _eventCounts = (rows) => {
  const counts = new Map();
  for (const name of ALL_STATUSES) counts.set(name, 0);
  for (const row of rows) {
    const key = _eventStatus(row);
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return counts;
};

const _textOf = (row) => {
  const group = row && typeof row === 'object' ? row : {};
  const parts = [String(group.group_id || '')];
  for (const sub of _list(group.sub_events)) {
    const s = sub && typeof sub === 'object' ? sub : {};
    parts.push(String(s.sub_event_id || ''), String(s.kind || ''));
    const ref = s.ref && typeof s.ref === 'object' ? s.ref : {};
    parts.push(String(ref.kind || ''), String(ref.id || ''));
    parts.push(String(s.observed_at || ''));
  }
  for (const delta of _list(group.reader_deltas)) {
    const d = delta && typeof delta === 'object' ? delta : {};
    parts.push(String(d.reader_id || ''), String(d.delta_w ?? ''), String(d.completeness || ''));
    const ref = d.evidence_ref && typeof d.evidence_ref === 'object' ? d.evidence_ref : {};
    parts.push(String(ref.kind || ''), String(ref.id || ''));
  }
  for (const reason of _list(group.grouping_reasons)) parts.push(String(reason || ''));
  return parts.join(' ').toLowerCase();
};

const _timeValue = (value) => {
  if (!value) return null;
  const t = Date.parse(String(value));
  return Number.isFinite(t) ? t : null;
};

// Newest first by opened_at; an unparseable or absent opened_at sorts last
// while keeping the API's own order for ties.
function _newestFirst(rows) {
  return rows
    .map((row, index) => ({ row, index, time: _timeValue(row && row.opened_at) }))
    .sort((a, b) => {
      if (a.time !== null && b.time !== null && a.time !== b.time) return b.time - a.time;
      if (a.time !== null && b.time === null) return -1;
      if (a.time === null && b.time !== null) return 1;
      return a.index - b.index;
    })
    .map((entry) => entry.row);
}

// A raw group id is the operator's audit handle on a row, but the visible
// label is the row number.  The raw id stays in the DOM hidden behind the
// shared Raw IDs switch, and in the title only once Raw IDs is on.
function _groupCell(row, index) {
  const raw = row && row.group_id !== undefined && row.group_id !== null
    ? String(row.group_id) : '';
  const rawOn = _rawOn();
  return el('td', {}, [
    el('span', { title: rawOn ? raw : undefined }, [
      `Group ${index + 1} `,
      el('span', { class: 'raw-id raw-inline', hidden: !rawOn }, raw),
    ]),
  ]);
}

// dev.51 item 8: the engine marks a primed-only group with the grouping reason
// ``primed_only_evidence`` (new groups are already UNRESOLVED; legacy stored
// CONFIRMED primed-only rows are presented as UNRESOLVED by /events).  Keep
// the additive fallbacks for payloads from an intermediate build.  When
// matched, the row must not read as plain Confirmed.
function _primedOnly(row) {
  const g = row && typeof row === 'object' ? row : {};
  if (_list(g.grouping_reasons).map(String).includes('primed_only_evidence')) return true;
  if (g.primed_only === true || g.primed === true) return true;
  if (g.confirmation_basis === 'primed_only' || g.evidence_state === 'primed') return true;
  return false;
}

// dev.52 item 8 / dev.53 P1: a stored Confirmed group whose basis includes
// unfinalized evidence (or the additive confirmation_state says so) carries a
// warning beside Confirmed instead of reading as a clean confirmation.  Trust
// the engine's confirmation_state first: a reader row with no reading
// (completeness missing, delta null) is "no reading", not unfinalized evidence.
function _unfinalizedConfirmed(row) {
  const g = row && typeof row === 'object' ? row : {};
  if (_eventStatus(g) !== 'confirmed' || _primedOnly(g)) return false;
  const state = String(g.confirmation_state || '').toLowerCase();
  if (state === 'confirmed') return false;
  if (state === 'confirmed_unfinalized' || /unfinal/i.test(state)) return true;
  // Any other non-empty state is not a clean confirmation.
  if (state) return true;
  if (g.confirmed_basis && typeof g.confirmed_basis === 'object') {
    const basis = g.confirmed_basis;
    if (basis.finalized === false) return true;
    if (basis.finalized === true) return false;
    const readers = Array.isArray(basis.readers) ? basis.readers : [];
    return readers.some((r) => {
      if (!r || typeof r !== 'object') return true;
      if (r.finalized === true) return false;
      const missing = String(r.completeness || '').toLowerCase() === 'missing'
        || r.delta_w === null || r.delta_w === undefined
        || !Number.isFinite(Number(r.delta_w));
      return !missing;
    });
  }
  const readers = Array.isArray(g.reader_deltas) ? g.reader_deltas : [];
  return readers.some((r) => {
    if (!r || typeof r !== 'object') return false;
    if (String(r.completeness || '').toLowerCase() === 'missing') return false;
    if (r.delta_w === null || r.delta_w === undefined || !Number.isFinite(Number(r.delta_w))) return false;
    return r.finalized !== true;
  });
}

function _rowKey(row) {
  return row && row.group_id !== undefined && row.group_id !== null
    ? String(row.group_id) : '';
}

function _filteredGroups(rows, filter) {
  const status = filter.status === 'all' ? 'all' : String(filter.status || 'all').toLowerCase();
  const query = String(filter.q || '').trim().toLowerCase();
  return rows.filter((row) => {
    if (status !== 'all' && _eventStatus(row) !== status) return false;
    if (query && !_textOf(row).includes(query)) return false;
    return true;
  });
}

function _filterChip(labelText, active, onclick) {
  return el('button', {
    type: 'button',
    class: `btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}`,
    dataset: { eventFilter: labelText },
    'aria-pressed': active ? 'true' : 'false',
    onclick,
  }, labelText);
}

function eventsPageHead() {
  return el('div', { class: 'page-head' }, [
    el('div', {}, [
      el('h1', {}, 'Events'),
      el('p', { class: 'lede' },
        'Every stored event group, newest first: one Home Assistant state change or reader step, grouped and inferred together. Select a row to open its full trace in Debug.'),
    ]),
  ]);
}

function eventsSummaryCard(rows, filter) {
  const counts = _eventCounts(rows);
  const setStatus = (status) => {
    _eventsView.status = status;
    render({ keepScroll: true });
  };
  const tiles = EVENT_STATUSES.map((status) => {
    const n = counts.get(status) || 0;
    // dev.53 P10: the Confirmed tile splits out confirmed groups whose basis
    // includes unfinalized evidence so the count is not read as all clean.
    const unfinalized = status === 'confirmed'
      ? rows.filter((row) => _unfinalizedConfirmed(row)).length : 0;
    return el('button', {
      type: 'button',
      class: `stat card events-count-tile${filter.status === status ? ' is-active' : ''}`,
      dataset: { tone: n ? null : 'mute', eventStatus: status, active: filter.status === status ? 'true' : null },
      'aria-pressed': filter.status === status ? 'true' : 'false',
      onclick: () => setStatus(status),
    }, [
      el('div', { class: 'stat-label' }, status.charAt(0).toUpperCase() + status.slice(1)),
      el('div', { class: 'stat-value' }, String(n)),
      unfinalized
        ? el('div', { class: 'stat-hint events-unfinalized-count' },
          `${unfinalized} unfinalized`)
        : null,
    ]);
  });
  const matching = counts.get('matching') || 0;
  if (matching) {
    tiles.push(el('button', {
      type: 'button',
      class: `stat card events-count-tile${filter.status === 'matching' ? ' is-active' : ''}`,
      dataset: { eventStatus: 'matching' },
      'aria-pressed': filter.status === 'matching' ? 'true' : 'false',
      onclick: () => setStatus('matching'),
    }, [
      el('div', { class: 'stat-label' }, 'Matching'),
      el('div', { class: 'stat-value' }, String(matching)),
    ]));
  }
  tiles.push(el('button', {
    type: 'button',
    class: `stat card events-count-tile events-count-all${filter.status === 'all' ? ' is-active' : ''}`,
    dataset: { eventStatus: 'all' },
    'aria-pressed': filter.status === 'all' ? 'true' : 'false',
    onclick: () => setStatus('all'),
  }, [
    el('div', { class: 'stat-label' }, 'All'),
    el('div', { class: 'stat-value' }, String(rows.length)),
  ]));
  return card('Event groups by status', [
    el('div', { class: 'events-count-grid' }, tiles),
    el('p', { class: 'stat-hint' },
      `Counts cover the ${rows.length} newest event group${rows.length === 1 ? '' : 's'} the engine returned. Select a status to filter the list below.`),
  ]);
}

function eventsTableCard(rows, filter, coverageNote = null) {
  const filtered = _filteredGroups(rows, filter);
  const ordered = _newestFirst(filtered);
  const head = el('thead', {}, el('tr', {}, [
    el('th', {}, 'Group'),
    el('th', { class: 'num' }, 'Rev'),
    el('th', {}, 'Status'),
    el('th', {}, 'Opened'),
    el('th', {}, 'Closed'),
    el('th', { class: 'num' }, 'Sub-events'),
    el('th', { class: 'num' }, 'Reader deltas'),
    el('th', {}, 'Trace'),
  ]));
  const rowEls = (list, offset) => list.map((row, index) => {
    const group = row && typeof row === 'object' ? row : {};
    const rawId = _rowKey(row);
    const opened = group.opened_at ? el('span', { title: String(group.opened_at) }, _utcStamp(group.opened_at)) : '—';
    const closed = group.closed_at ? el('span', { title: String(group.closed_at) }, _utcStamp(group.closed_at)) : '—';
    const trace = rawId
      ? el('a', {
          href: `#/debug?group=${encodeURIComponent(rawId)}`,
          title: _rawOn() ? rawId : 'Open trace',
        }, 'Open trace')
      : '—';
    return el('tr', { dataset: { groupId: _rawOn() ? rawId : null } }, [
      _groupCell(group, offset + index),
      el('td', { class: 'num' }, group.revision === null || group.revision === undefined ? '—' : String(group.revision)),
      el('td', {}, _primedOnly(group)
        ? (_eventStatus(group) === 'unresolved'
          ? el('span', {}, [
              statusBadge(group.status || 'unknown'),
              ' ',
              el('span', { class: 'stat-hint events-primed-note' },
                'primed evidence only — not confirmed'),
            ])
          : el('span', {}, [
              badge('Not confirmed', 'warn', { dot: true }),
              ' ',
              el('span', { class: 'stat-hint events-primed-note' },
                `primed evidence only — stored status ${label(group.status || 'unknown')}`),
            ]))
        : (_unfinalizedConfirmed(group)
          ? el('span', {}, [
              statusBadge(group.status || 'unknown'),
              ' ',
              el('span', { class: 'stat-hint events-unfinalized-note' },
                'Confirmed on unfinalized evidence'),
            ])
          : statusBadge(group.status || 'unknown'))),
      el('td', {}, opened),
      el('td', {}, closed),
      el('td', { class: 'num' }, String(_list(group.sub_events).length)),
      el('td', { class: 'num' }, String(_list(group.reader_deltas).length)),
      el('td', {}, trace),
    ]);
  });
  const table = (list, offset) => el('div', { class: 'table-wrap' }, [
    el('table', { class: 'data events-table' }, [
      head,
      el('tbody', {}, rowEls(list, offset)),
    ]),
  ]);
  const shown = ordered.slice(0, ROW_LIMIT);
  const rest = ordered.slice(ROW_LIMIT);
  const body = [];
  const activeStatus = filter.status !== 'all' ? filter.status : null;
  const activeQuery = String(filter.q || '').trim();
  if (activeStatus || activeQuery) {
    body.push(el('p', { class: 'stat-hint events-filter-note' },
      `Showing ${filtered.length} of ${rows.length} event group${rows.length === 1 ? '' : 's'}`
      + `${activeStatus ? ` with status ${activeStatus}` : ''}${activeQuery ? ` matching “${activeQuery}”` : ''}.`));
  }
  if (!filtered.length) {
    body.push(emptyState(
      rows.length ? 'No event groups match this filter' : 'No event groups recorded yet',
      rows.length
        ? 'Clear the status filter or search text to see every stored event group.'
        : 'No event groups recorded yet — a Home Assistant state change or reader step appears here once it is grouped and stored.'
    ));
  } else {
    body.push(table(shown, 0));
    if (rest.length) {
      body.push(el('p', { class: 'stat-hint events-more-note' },
        `Showing latest ${ROW_LIMIT} of ${filtered.length} matching event group${filtered.length === 1 ? '' : 's'}${filtered.length < rows.length ? ` (${rows.length} stored in total)` : ''}.`));
      body.push(el('details', { class: 'events-older' }, [
        el('summary', {}, `Show ${rest.length} older event group${rest.length === 1 ? '' : 's'}`),
        table(rest, ROW_LIMIT),
      ]));
    }
  }
  // dev.60 item 8 + dev.61: one coverage note, below the table (and the older
  // groups disclosure when present), or as the last line when the filter
  // leaves no rows — it describes how rows are read, not the filter result.
  if (coverageNote) body.push(el('p', { class: 'stat-hint events-coverage-note' }, coverageNote));
  return card('Event groups', body, { flush: false });
}

function eventsFilterCard(filter) {
  const input = el('input', {
    type: 'search',
    class: 'input',
    id: 'events-search',
    placeholder: 'Search group id, sub-event or reader',
    value: filter.q || '',
    'aria-label': 'Search event groups',
  });
  input.addEventListener('input', () => {
    _eventsView.q = String(input.value || '');
    render({ keepScroll: true });
  });
  const chips = ['all', ...EVENT_STATUSES].map((status) => _filterChip(
    status === 'all' ? 'All' : status,
    filter.status === status,
    () => {
      _eventsView.status = status;
      render({ keepScroll: true });
    }
  ));
  return card('Filter', [
    el('div', { class: 'events-filter-row' }, [
      input,
      el('div', { class: 'events-filter-chips' }, chips),
    ]),
  ]);
}

// Seed the filter from a #/events?status=&q= deep link once per navigation.
// The hash is remembered so clicking a filter tile or typing in the search box
// (which re-renders without changing the hash) is never overridden by it.
let _adoptedHash = null;
function _adoptHashFilter() {
  try {
    const hash = String((typeof location !== 'undefined' && location.hash) || '');
    if (hash === _adoptedHash) return;
    _adoptedHash = hash;
    const raw = hash.replace(/^#\/?/, '');
    const qIndex = raw.indexOf('?');
    if (qIndex < 0 || !raw.startsWith('events')) return;
    for (const pair of raw.slice(qIndex + 1).split('&')) {
      const eq = pair.indexOf('=');
      if (eq < 0) continue;
      const key = decodeURIComponent(pair.slice(0, eq).replace(/\+/g, ' ')).toLowerCase();
      const value = decodeURIComponent(pair.slice(eq + 1).replace(/\+/g, ' ')).trim();
      if (!value) continue;
      if (key === 'status') {
        const status = value.toLowerCase();
        if (status === 'all' || ALL_STATUSES.includes(status)) _eventsView.status = status;
      } else if (key === 'q') {
        _eventsView.q = value;
      }
    }
  } catch {
    // A malformed deep link leaves the filter untouched.
  }
}

// dev.60 item 8: the list is read once and each row carries the stored list
// status; the newest detail (/events/{group}) can differ for a group that
// closed after the list was taken.  One sentence says so — no per-row detail
// fetch and no mismatch count.
const EVENTS_COVERAGE_NOTE = (
  'Each row shows the stored list status at the time the list was read; '
  + 'open the trace to see the newest detail status, which can differ for a '
  + 'group that closed after the list was taken.'
);

async function renderEvents(root, signal) {
  _adoptHashFilter();
  const [eventsRaw, matrix, endpoints, health, status] = await Promise.all([
    get('/events', signal),
    get('/matrix', signal).catch(() => null),
    get('/endpoints', signal).catch(() => null),
    // dev.60 item 3: shared HA-not-connected status banner on /events too.
    get('/health', signal).catch(() => null),
    get('/status', signal).catch(() => null),
  ]);
  if (signal.aborted) return;
  if (matrix) state.lastMatrix = matrix;
  if (endpoints) state.lastEndpoints = endpoints;
  const rows = Array.isArray(eventsRaw) ? eventsRaw : [];
  // Keep the active status valid when the engine returned no group of it.
  if (_eventsView.status !== 'all' && !ALL_STATUSES.includes(_eventsView.status)) {
    _eventsView.status = 'all';
  }
  const filter = { status: _eventsView.status, q: _eventsView.q };
  root.append(eventsPageHead());
  const banner = renderStatusBanner(statusBanner(health, status, null, null, null));
  if (banner) root.append(banner);
  root.append(eventsSummaryCard(rows, filter));
  root.append(eventsFilterCard(filter));
  root.append(eventsTableCard(rows, filter, EVENTS_COVERAGE_NOTE));
}

export {
  renderEvents,
  EVENT_STATUSES,
  _eventsView,
};
