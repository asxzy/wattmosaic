/* ==========================================================================
   WattMosaic Engine panel — view-debug.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   Diagnostic trace view (#/debug).  Everything shown here comes from stored
   engine rows through read-only routes: GET /events, GET /events/{group_id},
   GET /samples, GET /runtime-metrics and GET /health.  The panel never
   computes power: a point value, delta or bound is either shown verbatim or
   rendered as an em dash when the engine reports it as absent (null).
   ========================================================================== */

import { badge, card, clear, clock, copyWithFallback, describeError, el, emptyState, get, kv, label, notice, notify, num, rawCaptureText, render, state, statusBadge, watts } from './core.js';
import { buildLabelMaps, displayLabel, labelCounts, shortId } from './labels.js';
import { renderStatusBanner, statusBanner } from './reasons.js';

//: Selected event group id.  Module-level so a manual refresh (render()) keeps
//: the group the operator is tracing; it is cleared only when that group is
//: no longer in the engine's event list.
let debugSelection = null;

const _list = (value) => (Array.isArray(value) ? value : []);

// Human labels for the trace: devices and readers resolve through the shared
// maps (/matrix rows + /endpoints display names) so the trace names the load
// and circuit the owner recognises.  Without maps the raw id is kept, and the
// Matrix Raw IDs switch drops the label again for an operator grepping logs.
let _debugLabelCounts = null;
const _debugRawIds = () => Boolean(state.matrix && state.matrix.debug && state.matrix.showRawIds);
// dev.33 I2: a raw engine id that slipped past the label maps (an evidence id
// stored as a reader member's subject_id, an unlabelled dev_auto_/plug_ id)
// must never reach visible text while Raw IDs is off.  These are plain
// placeholders; the raw token stays behind Raw IDs on.
const _DEBUG_RAW_TOKEN = /refoss_|plug_?[0-9a-f]{6}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d/;
function _debugPlainFallback(kind) {
  const k = String(kind || '').toLowerCase();
  if (k === 'reader' || k === 'reader_residual' || k === 'endpoint') return 'Reader evidence';
  if (k === 'device') return 'Unlabelled load';
  if (k === 'group') return 'Group';
  return 'Evidence';
}
function _debugLabel(kind, id, model) {
  const raw = id === null || id === undefined || id === '' ? '—' : String(id);
  const labels = model && model.labels;
  if (raw === '—' || _debugRawIds()) return raw;
  if (!labels) return _DEBUG_RAW_TOKEN.test(raw) ? _debugPlainFallback(kind) : raw;
  if (!_debugLabelCounts || _debugLabelCounts._maps !== labels) {
    _debugLabelCounts = { _maps: labels, counts: labels.counts || labelCounts(labels) };
  }
  const text = displayLabel(kind, raw, labels, { duplicates: _debugLabelCounts.counts });
  const resolved = text || raw;
  if (_DEBUG_RAW_TOKEN.test(resolved)) return _debugPlainFallback(kind);
  return resolved;
}
const _debugDevice = (id, model) => _debugLabel('device', id, model);
const _debugReader = (id, model) => _debugLabel('reader', id, model);
// A recorded group member's subject: device rows keep the device label; a
// reader member's subject_id is an evidence id, not a device id, so resolve
// the member's reader_id through the shared reader labels and show that plain
// reader name (or "Reader evidence" when no label map resolves it).  The
// stored subject id stays hidden in a .raw-id span until Raw IDs is on.
function _debugMemberSubject(member, model) {
  const m = _obj(member);
  const kind = String(m.subject_kind || '').toLowerCase();
  const id = m.subject_id;
  const raw = id === null || id === undefined || id === '' ? '' : String(id);
  let plain;
  if (kind === 'reader' || kind === 'reader_residual' || kind === 'endpoint') {
    const readerId = m.reader_id;
    const hasReader = readerId !== null && readerId !== undefined && readerId !== '';
    plain = _debugReader(hasReader ? readerId : id, model);
  } else if (kind === 'device' || kind === '') plain = _debugDevice(id, model);
  else plain = _debugLabel(kind, id, model);
  if (!raw) return plain;
  const rawOn = _debugRawOn();
  if (rawOn) return raw;
  if (plain === raw) return plain;
  return el('span', {}, [
    plain,
    ' ',
    el('span', { class: 'raw-id raw-inline', hidden: true }, raw),
  ]);
}
function _debugLabelList(ids, kind, model) {
  const items = _list(ids).map((id) => _debugLabel(kind, id, model));
  return items.length ? items.join(', ') : '—';
}
const _obj = (value) => (value && typeof value === 'object' ? value : {});
const _text = (value, fallback = '—') =>
  value === null || value === undefined || value === '' ? fallback : String(value);
const _watts = (value) =>
  value === null || value === undefined || value === '' ? '—' : watts(value);
// Dev.65: when two distinct watt values round to the same printed string
// (1,629.6 and 1,630.2 both read "1,630 W"), print more decimals until they
// differ.  Distinct-rounded values keep their original formatting.
const _wattsDistinct = (a, b) => {
  const fa = Number(a);
  const fb = Number(b);
  if (!Number.isFinite(fa) || !Number.isFinite(fb)) return [_watts(a), _watts(b)];
  const base = (v) => {
    const abs = Math.abs(v);
    return abs >= 100 ? 0 : (abs >= 10 ? 1 : 2);
  };
  const d0 = Math.max(base(fa), base(fb));
  const [ra, rb] = [_watts(fa), _watts(fb)];
  if (ra !== rb) return [ra, rb];
  for (let d = d0 + 1; d <= 6; d += 1) {
    const sa = num(fa, d);
    const sb = num(fb, d);
    if (sa !== sb) return [`${sa} W`, `${sb} W`];
  }
  return [ra, rb];
};
const _numOrDash = (value, digits = 0) =>
  value === null || value === undefined || value === '' ? '—' : num(value, digits);
const _seconds = (value) =>
  value === null || value === undefined || value === '' ? '—' : `${num(value, 1)} s`;
const _boundsText = (bounds) => {
  const b = _obj(bounds);
  return `${_watts(b.lower_w)} – ${_watts(b.upper_w)}`;
};
const _instant = (value) => {
  if (value === null || value === undefined || value === '') return '—';
  return el('span', { title: String(value) }, clock(value));
};
// Raw stored ids (group, record, result, evidence, event, version) are audit
// detail: they stay in the DOM and title but are hidden until the shared Raw
// IDs switch is on; when off a plain placeholder stands in their place.
const _debugRawOn = () => Boolean(state && state.matrix && state.matrix.showRawIds);
const _rawText = (value, fallback = '—') => {
  if (value === null || value === undefined || value === '') return fallback;
  const raw = String(value);
  const on = _debugRawOn();
  // dev.31: the title carries the raw id only with Raw IDs on.
  return el('span', { title: on ? raw : undefined }, [
    on ? null : `${fallback} `,
    el('span', { class: 'raw-id raw-inline', hidden: !on }, raw),
  ]);
};
// Debug is the audit surface: record, result and sub-event ids are the
// operator's handle on a stored row, so they stay visible and copyable even
// with Raw IDs off.  No hidden raw-id span, no raw title/aria/data-*.
const _debugIdText = (value, fallback = '—') => {
  if (value === null || value === undefined || value === '') return fallback;
  return String(value);
};
// The plain version label for a topology/mapping/model-set id: numeric
// versions show "v1446" / "v302" / "v5"; an opaque id falls back to its short
// audit form (never the full raw id or raw prefix) while Raw IDs is off.
function _versionPlainLabel(raw) {
  const value = String(raw === null || raw === undefined ? '' : raw).trim();
  if (!value) return '';
  const m = /^v(\d+)$/i.exec(value) || /-(\d+)$/.exec(value);
  if (m) return `v${m[1]}`;
  return shortId(value) || '';
}

// A plain-labelled version/model-set value with the raw id kept hidden in the
// DOM and carried in the title only when Raw IDs is on.
function _plainVersionText(value, fallback = '—') {
  if (value === null || value === undefined || String(value) === '') return fallback;
  const raw = String(value);
  const on = _debugRawOn();
  const plain = _versionPlainLabel(raw) || fallback;
  return el('span', { title: on ? raw : undefined }, [
    on ? null : `${plain} `,
    el('span', { class: 'raw-id raw-inline', hidden: !on }, raw),
  ]);
}

// A plain group label: "Group N" by its position in the event list (matching
// the event-groups table), falling back to a short audit form.  The full raw
// group id stays hidden in the DOM and is the title only with Raw IDs on.
function _groupLabel(model, groupId) {
  const id = groupId === null || groupId === undefined ? '' : String(groupId);
  if (!id) return '—';
  const events = _list(model && model.events);
  const idx = events.findIndex((row) => String(_obj(row).group_id || '') === id);
  return idx >= 0 ? `Group ${idx + 1}` : (shortId(id) || 'Group');
}

function _plainGroupText(groupId, model, fallback = '—') {
  if (groupId === null || groupId === undefined || String(groupId) === '') return fallback;
  const raw = String(groupId);
  const on = _debugRawOn();
  const plain = _groupLabel(model, raw);
  return el('span', { title: on ? raw : undefined }, [
    on ? null : `${plain} `,
    el('span', { class: 'raw-id raw-inline', hidden: !on }, raw),
  ]);
}

const _refText = (ref) => {
  const r = _obj(ref);
  if (!r.kind && !r.id) return '—';
  if (r.id === null || r.id === undefined || r.id === '') return _text(r.kind);
  const id = String(r.id);
  const on = _debugRawOn();
  return el('span', { title: on ? `${_text(r.kind)}:${id}` : _text(r.kind) }, [
    _text(r.kind),
    el('span', { class: `raw-inline${on ? '' : ' raw-id'}`, hidden: !on }, `:${id}`),
  ]);
};

// Evidence refs are DOM nodes (their raw-id spans hide or show with Raw IDs),
// so join them as children, never by stringifying the node list.
const _refsCell = (refs) => {
  const list = _list(refs).map(_refText);
  if (!list.length) return '—';
  const out = [];
  list.forEach((node, index) => {
    if (index) out.push(', ');
    out.push(node);
  });
  return out;
};
// Quality flags are engine vocabulary an operator greps the logs for, so the
// debug view shows the stored ids verbatim instead of a friendly label.
const _flags = (flags) => {
  const items = _list(flags);
  if (!items.length) return '—';
  return el(
    'span',
    { style: 'display:inline-flex;gap:4px;flex-wrap:wrap' },
    items.map((flag) => badge(_text(flag), 'mute'))
  );
};

/* Pure readers used by the renderer and by the panel tests. */

// The capture state the page renders: the `/samples` payload is authoritative
// (it is what the sample list below it actually returned), and `/health` is the
// fallback when that route failed.  Text comes from the shared
// ``rawCaptureText`` in core.js so this view and Diagnostics agree.
function debugCaptureState(samples, health) {
  const fromSamples = _obj(samples).raw_capture;
  if (fromSamples && typeof fromSamples === 'object') {
    return {
      known: true,
      days: fromSamples.days ?? null,
      enabled: Boolean(fromSamples.enabled),
    };
  }
  const details = _obj(_obj(health).details);
  const fromHealth = details.raw_capture;
  if (fromHealth && typeof fromHealth === 'object') {
    return {
      known: true,
      days: fromHealth.days ?? null,
      enabled: Boolean(fromHealth.enabled),
    };
  }
  return { known: false, days: null, enabled: false };
}

// ``debugCaptureState`` keeps ``known`` so the view can tell "capture is off"
// from "nothing reported the setting"; the shared helper renders the state
// itself, and an unknown state has no ``enabled`` flag to describe.
function debugRawCaptureText(state) {
  const capture = _obj(state);
  if (!capture.known) return '—';
  return rawCaptureText(capture);
}

// Pick the reader/window to query for raw samples: the first stored evidence
// row is the authoritative window, falling back to the latest group's closed
// interval when no evidence row is stored.
function debugSampleFocus(detail) {
  const d = _obj(detail);
  for (const row of _list(d.event_evidence)) {
    const evidence = _obj(row);
    if (evidence.reader_id && evidence.window_start && evidence.window_end) {
      return {
        readerId: String(evidence.reader_id),
        since: String(evidence.window_start),
        until: String(evidence.window_end),
      };
    }
  }
  const latest = _obj(d.latest_group);
  const delta = _list(latest.reader_deltas).find((item) => _obj(item).reader_id);
  if (delta && latest.opened_at && latest.closed_at) {
    return {
      readerId: String(delta.reader_id),
      since: String(latest.opened_at),
      until: String(latest.closed_at),
    };
  }
  return { readerId: null, since: null, until: null };
}

// The group to trace: the operator's selection (even when it is older than the
// newest-200 list — the caller fetches its detail explicitly) otherwise the
// newest group.  Pure so the choice is testable without a DOM.
function debugChosenGroup(events, selected) {
  const ids = _list(events).map((row) => _obj(row).group_id).filter(Boolean);
  if (selected && ids.length) return String(selected);
  return ids[0] || null;
}

function debugTraceModel({ events, detail, samples, runtime, health, labels } = {}) {
  const d = _obj(detail);
  const latest = _obj(d.latest_group);
  const samplePayload = _obj(samples);
  const sampleRows = _list(samplePayload.samples);
  const capture = debugCaptureState(samples, health);
  return {
    events: _list(events),
    detail: detail || null,
    hasDetail: Boolean(detail && d.group_id),
    groupId: _text(d.group_id, ''),
    groupRevision: d.group_revision ?? latest.revision ?? null,
    status: d.status ?? latest.status ?? null,
    versions: _obj(d.versions || latest.versions),
    latest,
    subEvents: _list(latest.sub_events),
    readerDeltas: _list(latest.reader_deltas),
    revisions: _list(d.revisions),
    records: _list(d.records),
    // dev.51: additive attribution summary from /events/{group_id}; also on
    // each record's result.  Older payloads omit it and keep the DOM-derived
    // fallback in _debugAttributionBlock.
    confirmedBasis: _confirmedBasis(d, _list(d.records)),
    // dev.52: additive read-layer flag; also read per evidence row when present.
    windowEndClamped: d.window_end_clamped === true || latest.window_end_clamped === true,
    confirmationState: d.confirmation_state ?? null,
    evidence: _list(d.event_evidence),
    haEvents: _list(d.ha_events),
    members: _list(d.members),
    samples: sampleRows,
    sampleMeta: {
      count: samplePayload.count ?? sampleRows.length,
      reader_id: samplePayload.reader_id ?? null,
      since: samplePayload.since ?? null,
      until: samplePayload.until ?? null,
      limit: samplePayload.limit ?? null,
    },
    capture,
    runtime: _obj(runtime),
    health: _obj(health),
    labels: labels || null,
  };
}

/* Paged builders.
 *
 * Dense traces (a busy HA automation fanning one group out, a long reader
 * history) used to render every row at once and bury the section headings.
 * Each list now starts with ten rows and offers "Show 10 more"; the rows are
 * built once and only moved into the table body, so revealing more never
 * refetches or recomputes anything.
 */

const DEBUG_PAGE_SIZE = 10;

function _pagedRegion(key, items, renderItem, opts = {}) {
  const all = items.map(renderItem);
  let shown = Math.min(DEBUG_PAGE_SIZE, all.length);
  const body = el('div', { class: 'debug-paged-body' });
  const more = el('div', { class: 'debug-paged-more' });
  // Dev.61: an optional pager disclosure line updates with the visible slice;
  // callers that do not pass ``status`` keep the exact previous DOM.  Dev.62:
  // the line is created lazily and removed while the status text is empty, so
  // a group with ten or fewer records has no empty count node in the DOM.
  const hasStatus = typeof opts.status === 'function';
  let status = null;
  const region = el('div', { class: 'debug-paged', dataset: { debugPage: key } }, [body, more]);
  const paint = () => {
    clear(body);
    for (const item of all.slice(0, shown)) body.append(item);
    clear(more);
    if (all.length > shown) {
      more.append(el('button', {
        class: 'btn btn-sm',
        type: 'button',
        onclick: () => {
          shown = Math.min(all.length, shown + DEBUG_PAGE_SIZE);
          paint();
        },
      }, `Show ${DEBUG_PAGE_SIZE} more`));
    }
    if (hasStatus) {
      const text = opts.status(shown, all.length) || '';
      if (text) {
        if (!status) {
          status = el('p', { class: 'stat-hint debug-records-count' });
          region.append(status);
        }
        status.textContent = text;
      } else if (status) {
        status.remove();
        status = null;
      }
    }
  };
  paint();
  return region;
}

function _dataTable(headers, rows) {
  return el('div', { class: 'table-wrap' }, [
    el('table', { class: 'data' }, [
      el('thead', {}, el('tr', {}, headers.map((header) =>
        el('th', { class: header.num ? 'num' : null }, header.label)))),
      el('tbody', {}, rows),
    ]),
  ]);
}

function _pagedTable(key, headers, rows) {
  let shown = Math.min(DEBUG_PAGE_SIZE, rows.length);
  const tbody = el('tbody');
  const table = el('div', { class: 'table-wrap' }, [
    el('table', { class: 'data' }, [
      el('thead', {}, el('tr', {}, headers.map((header) =>
        el('th', { class: header.num ? 'num' : null }, header.label)))),
      tbody,
    ]),
  ]);
  const more = el('div', { class: 'debug-paged-more' });
  const region = el('div', { class: 'debug-paged', dataset: { debugPage: key } }, [table, more]);
  const paint = () => {
    clear(tbody);
    for (const row of rows.slice(0, shown)) tbody.append(row);
    clear(more);
    if (rows.length > shown) {
      more.append(el('button', {
        class: 'btn btn-sm',
        type: 'button',
        onclick: () => {
          shown = Math.min(rows.length, shown + DEBUG_PAGE_SIZE);
          paint();
        },
      }, `Show ${DEBUG_PAGE_SIZE} more`));
    }
  };
  paint();
  return region;
}

function _heading(text) {
  return el('h3', { style: 'margin:16px 0 8px' }, text);
}

/* Cards for the trace chain. */

function debugEventGroupsCard(model) {
  if (!model.events.length) {
    return card('Event groups', [
      emptyState(
        'No event groups to trace',
        'The engine has not recorded any event groups yet. A Home Assistant state change or a reader step appears here once it has been grouped and stored.'
      ),
    ]);
  }
  const rawOn = _debugRawOn();
  const rows = model.events.map((row, index) => {
    const group = _obj(row);
    const id = _text(group.group_id, '');
    const selected = id !== '' && id === model.groupId;
    // Dev.46 finding 8: the list row and the loaded trace detail can disagree
    // (the group list was read before the detail, or the detail lags the
    // list).  Never silently prefer one: show both statuses and say which is
    // newer, keeping the stored list status and the detail status separate.
    const listStatus = String(group.status || 'unknown');
    const detailStatusRaw = selected && model.hasDetail && model.status !== null
      && model.status !== undefined ? String(model.status) : null;
    const detailStatus = detailStatusRaw ? String(detailStatusRaw) : null;
    const statusChanged = selected && detailStatus !== null
      && detailStatus.toLowerCase() !== listStatus.toLowerCase();
    const statusCell = statusChanged
      ? el('td', {}, [
          statusBadge(listStatus),
          ' → ',
          statusBadge(detailStatus),
          ' ',
          el('span', { class: 'stat-hint debug-status-detail' },
            detailStatus !== null && listStatus !== detailStatus
              ? `detail status (${detailStatus}) differs from the list status (${listStatus})`
              : ''),
        ])
      : el('td', {}, statusBadge(listStatus));
    return el('tr', {}, [
      el('td', { class: selected ? 'debug-group-cell' : null }, [
        el('button', {
          class: 'btn btn-sm btn-ghost',
          type: 'button',
          onclick: () => {
            debugSelection = group.group_id || null;
            render();
          },
        }, [
          rawOn ? null : `Group ${index + 1} `,
          el('span', { class: 'raw-id raw-inline', title: rawOn ? _text(group.group_id) : undefined, hidden: !rawOn }, _text(group.group_id)),
        ]),
        // A real space node keeps the row's text from reading
        // "grp-…Selected"; the CSS rule adds the visual gap.
        selected ? ' ' : null,
        selected ? badge('Selected', 'accent') : null,
      ]),
      el('td', { class: 'num' }, _text(group.revision)),
      statusCell,
      el('td', {}, _instant(group.opened_at)),
      el('td', {}, group.closed_at ? _instant(group.closed_at) : '—'),
      el('td', { class: 'num' }, String(_list(group.sub_events).length)),
      el('td', { class: 'num' }, String(_list(group.reader_deltas).length)),
    ]);
  });
  return card(
    'Event groups',
    [
      _pagedTable(
        'event-groups',
        [
          { label: 'Group' },
          { label: 'Rev', num: true },
          { label: 'Status' },
          { label: 'Opened' },
          { label: 'Closed' },
          { label: 'Sub-events', num: true },
          { label: 'Reader deltas', num: true },
        ],
        rows
      ),
    ],
    { flush: true, foot: 'Newest first. Select a group to trace its stored evidence and records.' }
  );
}

// The newest stored interpretation record: max interpretation_revision, not
// array order (records are append-only but a group's rows may arrive unsorted
// after a revision replay).  Absent when no record was stored.
function _debugLatestRecord(records) {
  let best = null;
  let bestRev = -Infinity;
  for (const row of _list(records)) {
    const rec = _obj(row);
    const rev = Number(rec.interpretation_revision);
    const rank = Number.isFinite(rev) ? rev : -Infinity;
    if (!best || rank >= bestRev) {
      best = rec;
      bestRev = rank;
    }
  }
  return best;
}

// Shared unknown-scope row classification (dev.58 items 1-2).  A row is
// numeric when it carries a finite delta_w OR a finite point_w; an all-null
// row is a placeholder only.  A delta-only numeric row is a published delta
// with no point estimate, never a "no numeric estimate" case.
function _debugUnknownStats(unknowns) {
  const rows = _list(unknowns).map((row) => _obj(row));
  const finite = (v) => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
  let pointNumeric = 0;
  let deltaOnly = 0;
  let numeric = 0;
  for (const u of rows) {
    const hasPoint = finite(u.point_w);
    const hasDelta = finite(u.delta_w);
    if (hasPoint || hasDelta) {
      numeric += 1;
      if (hasPoint) pointNumeric += 1;
      else deltaOnly += 1;
    }
  }
  const placeholders = rows.length - numeric;
  return {
    total: rows.length,
    numeric,
    pointNumeric,
    deltaOnly,
    placeholders,
    deltaOnlyAll: numeric > 0 && pointNumeric === 0,
  };
}

// The shared wording clause for unknown-scope rows, no leading punctuation.
// `includeDeltaQualifier` distinguishes the top Attribution block's
// "delta(s) published (no point estimate)" from the compact per-record
// clause, but both use the same counts and the same "delta" vs "estimate"
// decision.
function _debugUnknownClause(stats) {
  if (!stats || !stats.numeric) return '';
  const noun = stats.numeric === 1 ? '' : 's';
  const numText = stats.deltaOnlyAll
    ? `${stats.numeric} unknown-scope delta${noun} published (no point estimate)`
    : `${stats.numeric} unknown-scope estimate${noun} published`;
  if (stats.placeholders > 0) {
    return `${numText}, ${stats.placeholders} placeholder${stats.placeholders === 1 ? '' : 's'} only`;
  }
  return numText;
}

// Compare the live group revision with what was actually interpreted.  A
// group can advance a revision (an unresolved revision, or a later event) with
// no matching record yet; saying "the latest stored revision is the live group
// state" there was false.  Normal traces where the newest record matches the
// live revision keep the plain immutable-revisions sentence.
function _debugRevisionState(model) {
  const liveRev = Number(model.groupRevision);
  const hasLive = model.groupRevision !== null && model.groupRevision !== undefined
    && Number.isFinite(liveRev);
  const stored = _debugLatestRecord(model.records);
  const storedRev = stored ? Number(stored.interpretation_revision) : NaN;
  const storedStatusRaw = stored && stored.result && stored.result.status
    ? String(stored.result.status) : null;
  const storedStatus = storedStatusRaw ? label(storedStatusRaw) : null;
  // dev.49: the revision a record was computed FOR is the result's
  // event_group_revision; the record counter (interpretation_revision) can be
  // ahead of it.  Fall back to the counter only when the result omits it.
  const egrRaw = stored && stored.result ? stored.result.event_group_revision : null;
  const storedEgr = egrRaw !== undefined && egrRaw !== null ? Number(egrRaw) : NaN;
  const computedFor = Number.isFinite(storedEgr) ? storedEgr
    : (Number.isFinite(storedRev) ? storedRev : NaN);
  const hasStored = stored !== null && Number.isFinite(computedFor);
  // dev.58 item 3: the rendered newest interpretation record must also agree
  // with the header (live group revision) and with the Stored revisions
  // table.  A record revision missing from the table (grp-1a68 shape) or a
  // record revision differing from the header (grp-d780 / grp-e37d shapes)
  // must not be papered over with an unqualified "live" foot.
  const tableRevs = _list(model.revisions).map((row) => Number(_obj(row).revision))
    .filter((n) => Number.isFinite(n));
  const storedRevFinite = Number.isFinite(storedRev);
  const recordNotInTable = storedRevFinite
    && (tableRevs.length === 0 ? true : !tableRevs.includes(storedRev));
  // The record counter can legitimately run ahead of the live group revision
  // (dev.49 matching case: interp 5 computed for group rev 3 while live is 3).
  // A record revision BEHIND the live/header revision with no drift (grp-d780:
  // header 11, newest record 10 computed for 11) is the contradiction.
  const recordBehindHeader = hasLive && storedRevFinite && storedRev < liveRev;
  const drift = hasLive && (!hasStored || computedFor !== liveRev);
  const consistencyNote = hasStored && !drift && (recordNotInTable || recordBehindHeader)
    ? (recordBehindHeader && recordNotInTable
      ? `The newest interpretation record is revision ${storedRev}${storedStatus ? ` (${storedStatus})` : ''}; it is not in the stored revisions table and the latest group revision is ${liveRev}.`
      : (recordNotInTable
        ? `The newest interpretation record is revision ${storedRev}${storedStatus ? ` (${storedStatus})` : ''}; it is not in the stored revisions table${hasLive ? ` (live group revision ${liveRev})` : ''}.`
        : `The newest interpretation record is revision ${storedRev}${storedStatus ? ` (${storedStatus})` : ''}; the latest group revision is ${liveRev}.`))
    : null;
  const baseNote = hasLive && !hasStored
    ? `No interpretation is stored for any revision yet (live group revision is ${liveRev}).`
    : (hasLive && hasStored && computedFor < liveRev
      ? `No interpretation stored for group revision ${liveRev} yet (latest stored record: revision ${storedRev}, computed for group revision ${computedFor}${storedStatus ? `, ${storedStatus}` : ''}).`
      : (hasLive && hasStored && computedFor > liveRev
        ? `The newest stored record was computed for group revision ${computedFor}${storedStatus ? ` (${storedStatus})` : ''} — the current live group revision is ${liveRev}.`
        : null));
  const note = [baseNote, consistencyNote].filter(Boolean).join(' ') || null;
  const consistent = !recordNotInTable && !recordBehindHeader;
  const foot = (drift || !consistent)
    ? 'Revisions are immutable; a stored record can lag the live group revision until inference writes the next interpretation.'
    : 'Revisions are immutable; the latest stored record is for the live group revision.';
  // dev.49: the group can advance status (promotion) without a new record;
  // say so beside the Stored revisions heading without rewriting the rows.
  const currentStatusRaw = model.status !== null && model.status !== undefined
    ? String(model.status) : null;
  const currentStatusLabel = currentStatusRaw ? label(currentStatusRaw) : null;
  const statusNote = hasStored && storedStatusRaw && currentStatusRaw
    && storedStatusRaw.toLowerCase() !== currentStatusRaw.toLowerCase()
    ? `The newest stored record wrote status ${storedStatus}; the group is now ${currentStatusLabel}.`
    : null;
  return { drift, note, foot, statusNote };
}

function _debugRevisionFoot(model) {
  return _debugRevisionState(model).foot;
}

// The additive ``confirmed_basis`` summary (detail top level, or the newest
// record's result): {readers, step_w, candidate_devices, reason}.  Returns
// null when the payload predates dev.51.
function _confirmedBasis(detail, records) {
  const d = _obj(detail);
  const top = d.confirmed_basis;
  if (top && typeof top === 'object' && !Array.isArray(top)) return top;
  const newest = _debugLatestRecord(records);
  const result = _obj(newest && newest.result);
  const fromRecord = result.confirmed_basis;
  return fromRecord && typeof fromRecord === 'object' && !Array.isArray(fromRecord)
    ? fromRecord : null;
}

const _BASIS_REASON_TEXT = {
  no_mapped_candidate: 'no mapped candidate device matched this step',
  ambiguous_candidate: 'the candidate device match is ambiguous',
  no_numeric_estimate: 'candidate devices were evaluated but none produced a numeric estimate',
};

const _basisReasonText = (reason) => {
  const code = String(reason || '').trim();
  if (!code) return null;
  return _BASIS_REASON_TEXT[code] || code.replace(/_/g, ' ');
};

// dev.51 item 8: a group whose stored evidence is primed-only (no finalized
// row, no Home Assistant events) is not confirmed even when the stored status
// says so.  The engine marks the group with the grouping reason
// ``primed_only_evidence`` (new groups are UNRESOLVED; legacy stored CONFIRMED
// rows are presented as UNRESOLVED).  Read purely from the stored rows.
function _debugConfirmationState(model) {
  const evidence = model.evidence;
  const ha = model.haEvents;
  const flagsOf = (row) => _list(_obj(row).quality_flags).map(String);
  const finalizedRows = evidence.filter((row) => _obj(row).finalized === true);
  const reasonPrimed = _list(model.latest && model.latest.grouping_reasons)
    .map(String).includes('primed_only_evidence');
  const evidencePrimed = evidence.length > 0 && ha.length === 0
    && finalizedRows.length === 0
    && evidence.every((row) => flagsOf(row).includes('primed'));
  const primedOnly = reasonPrimed || evidencePrimed;
  const storedStatus = String(model.status || 'unknown');
  const confirmed = storedStatus.toLowerCase() === 'confirmed' && !primedOnly;
  // dev.52 item 8 / dev.53 P1: a confirmed group whose basis includes
  // unfinalized rows (confirmed_basis.readers[].finalized false,
  // confirmed_basis.finalized false, or the additive confirmation_state) must
  // say so beside Confirmed.  Trust confirmation_state first; a reader row
  // with no reading (completeness missing, delta null) is "no reading", not
  // unfinalized evidence.
  const basis = model.confirmedBasis && typeof model.confirmedBasis === 'object'
    ? model.confirmedBasis : null;
  const basisReaders = basis && Array.isArray(basis.readers) ? basis.readers : [];
  const basisUnfinalized = Boolean(basis) && (
    basis.finalized === false
    || (basis.finalized !== true && basisReaders.some((row) => {
      const r = _obj(row);
      if (r.finalized === true) return false;
      const missing = String(r.completeness || '').toLowerCase() === 'missing'
        || r.delta_w === null || r.delta_w === undefined || !Number.isFinite(Number(r.delta_w));
      return !missing;
    })));
  const stateRaw = String(model.confirmationState || '').toLowerCase();
  let stateUnfinalized = false;
  if (stateRaw === 'confirmed') stateUnfinalized = false;
  else if (stateRaw === 'confirmed_unfinalized' || /unfinal/.test(stateRaw)) stateUnfinalized = true;
  else if (stateRaw) stateUnfinalized = true;
  else stateUnfinalized = basisUnfinalized;
  const unfinalized = !primedOnly && storedStatus.toLowerCase() === 'confirmed'
    && stateUnfinalized;
  // dev.54 F3: a primed-only group's evidence may itself be finalized (its
  // window closed); the primed seed is still not a measured switch.  Track
  // whether every primed row is finalized so the copy never claims "no
  // finalized evidence" beside a row labelled Finalized.  Also record what
  // the newest stored record wrote, which can differ from the read-layer
  // status (the engine re-presents legacy stored CONFIRMED primed groups as
  // UNRESOLVED without rewriting the stored record).
  const primedRows = evidence.filter((row) => flagsOf(row).includes('primed'));
  const primedRowList = primedRows.length ? primedRows : evidence;
  const primedUnfinalized = primedRowList.some((row) => _obj(row).finalized !== true);
  const newest = _debugLatestRecord(model.records);
  const storedRecordStatusRaw = newest && newest.result && newest.result.status
    ? String(newest.result.status) : null;
  const storedRecordStatus = storedRecordStatusRaw ? label(storedRecordStatusRaw) : null;
  const storedRecordDiffers = Boolean(storedRecordStatusRaw)
    && storedRecordStatusRaw.toLowerCase() !== String(storedStatus).toLowerCase();
  return {
    primedOnly, reasonPrimed, evidencePrimed, confirmed, storedStatus, evidence,
    finalizedRows, unfinalized, primedUnfinalized, storedRecordStatus, storedRecordDiffers,
  };
}

const _preciseW = (value) => (value === null || value === undefined || value === ''
  || !Number.isFinite(Number(value)) ? '—' : `${Number(value).toFixed(2)} W`);

// dev.52 item 8: window_end must never render past the group's closed_at.
// Read the additive read-layer flag when the engine sends it, and otherwise
// clamp an older payload's stored window_end that runs past closed_at.
function _debugWindowBounds(model, row) {
  const ev = _obj(row);
  const raw = ev.window_end ?? null;
  const closed = _obj(model && model.latest).closed_at ?? null;
  const rawMs = raw ? Date.parse(String(raw)) : NaN;
  const closedMs = closed ? Date.parse(String(closed)) : NaN;
  // dev.53 P2: only the row's own additive flag clamps a row; the group-level
  // flag must not spread to every evidence row.  Older payloads without the
  // per-row flag fall back to a stored window_end past closed_at.
  const perRow = ev.window_end_clamped;
  const over = Number.isFinite(rawMs) && Number.isFinite(closedMs) && rawMs > closedMs;
  const clamped = perRow === true
    ? true
    : (perRow === false ? false : (over && Boolean(closed)));
  const end = clamped && Number.isFinite(closedMs) ? closed : raw;
  return { start: ev.window_start ?? null, end, rawEnd: raw, clamped, closed };
}

function _windowEndNode(model, row) {
  const w = _debugWindowBounds(model, row);
  if (!w.end) return '—';
  const node = _instant(w.end);
  if (!w.clamped) return node;
  return el('span', { class: 'debug-window-clamped' }, [
    node,
    ' ',
    el('span', { class: 'stat-hint', title: w.rawEnd ? `Stored window_end ${String(w.rawEnd)} clamped to closed_at ${String(w.closed)}` : undefined },
      '(window_end clamped to closed_at)'),
  ]);
}

function _evidenceForDelta(delta, model) {
  const ref = _obj(_obj(delta).evidence_ref);
  const byId = ref.id ? model.evidence.find((row) => _obj(row).evidence_id === ref.id) : null;
  if (byId) return byId;
  const readerId = delta && delta.reader_id ? String(delta.reader_id) : null;
  if (!readerId) return null;
  const sameReader = model.evidence.filter((row) => String(_obj(row).reader_id || '') === readerId);
  if (!sameReader.length) return null;
  return sameReader.find((row) => _obj(row).finalized === true) || sameReader[sameReader.length - 1];
}

function _debugAttributionBlock(model, confirmation) {
  const latest = model.latest;
  const record = _debugLatestRecord(model.records);
  const result = _obj(record && record.result);
  const basis = model.confirmedBasis && typeof model.confirmedBasis === 'object'
    ? model.confirmedBasis : null;

  // Prefer the engine's additive confirmed_basis (dev.51): readers with their
  // finalized flag and evidence ref, the summed step_w, candidate devices
  // considered and the reason no numeric estimate was produced.  Fall back to
  // the rows in the detail when the payload predates it.
  let stepped;
  if (basis && Array.isArray(basis.readers)) {
    stepped = basis.readers.map((row) => {
      const r = _obj(row);
      const value = r.delta_w !== null && r.delta_w !== undefined ? Number(r.delta_w) : null;
      const sigma = r.sigma_w !== null && r.sigma_w !== undefined ? Number(r.sigma_w) : null;
      return {
        reader: _debugReader(r.reader_id, model),
        value,
        sigma,
        finalized: r.finalized === true,
        evidenceRef: r.evidence_ref || null,
      };
    }).filter((row) => row.value !== null && Number.isFinite(row.value));
  } else {
    const deltas = model.readerDeltas;
    stepped = deltas.map((row) => {
      const delta = _obj(row);
      const ev = _evidenceForDelta(delta, model);
      const evObj = _obj(ev);
      const value = delta.delta_w !== null && delta.delta_w !== undefined
        ? Number(delta.delta_w)
        : (evObj.delta_w !== null && evObj.delta_w !== undefined ? Number(evObj.delta_w) : null);
      const sigma = delta.sigma_w !== null && delta.sigma_w !== undefined ? Number(delta.sigma_w)
        : (evObj.sigma_w !== null && evObj.sigma_w !== undefined ? Number(evObj.sigma_w) : null);
      const finalized = evObj.finalized === true;
      const reader = _debugReader(delta.reader_id, model);
      return { reader, value, sigma, finalized };
    }).filter((row) => row.value !== null && Number.isFinite(row.value));
  }

  const deviceEstimates = _list(result.device_estimates);
  const groupEstimates = _list(result.group_estimates);
  // dev.53 P3: a placeholder row (point_w null / status unknown) is not a
  // published attribution, so count only numeric estimates.
  const numericOf = (rows) => rows.filter((row) => {
    const e = _obj(row);
    const pt = e.point_w;
    if (pt === null || pt === undefined || !Number.isFinite(Number(pt))) return false;
    return String(e.status || '').toLowerCase() !== 'unknown';
  });
  const numericDevices = numericOf(deviceEstimates);
  const numericGroups = numericOf(groupEstimates);
  const candidates = _list(result.candidates).map((row) => _obj(row));
  const deviceCandidates = basis && Array.isArray(basis.candidate_devices)
    ? basis.candidate_devices.map((row) => _obj(row))
    : candidates.filter((c) => String(c.subject_kind || '').toLowerCase() === 'device');
  const unknownCandidates = candidates.filter((c) => String(c.subject_kind || '').toLowerCase() === 'unknown_scope');

  const lines = [];
  if (stepped.length) {
    // dev.52 item 2: clean plain strings, no comma artifacts; sigma n/a when
    // absent; reader labels resolved through the shared label maps.
    const parts = stepped.map((row) => {
      const sigmaText = row.sigma !== null && Number.isFinite(row.sigma)
        ? _preciseW(row.sigma) : 'n/a';
      const finalText = row.finalized ? 'finalized evidence' : 'evidence not finalized';
      return `${row.reader} ${_preciseW(row.value)} (σ ${sigmaText}, ${finalText})`;
    });
    lines.push(el('p', { class: 'stat-hint debug-attribution-readers' },
      `Confirmed on reader deltas: ${parts.join('; ')}.`));
    const stepW = basis ? basis.step_w : null;
    if (stepW !== null && stepW !== undefined && Number.isFinite(Number(stepW))) {
      lines.push(el('p', { class: 'stat-hint debug-attribution-step' },
        `Summed step: ${_preciseW(stepW)}.`));
    }
  } else {
    lines.push(el('p', { class: 'stat-hint debug-attribution-readers' },
      'No reader delta was published for this group, so no step is attributed.'));
  }

  if (numericDevices.length || numericGroups.length) {
    const devUnknownStats = _debugUnknownStats(result.unknown_estimates);
    const devUnknownClause = devUnknownStats.numeric || devUnknownStats.total
      ? `; ${_debugUnknownClause(devUnknownStats) || `${devUnknownStats.total} unknown-scope placeholder${devUnknownStats.total === 1 ? '' : 's'} only`}`
      : '';
    lines.push(el('p', { class: 'stat-hint debug-attribution-candidates' },
      `Attributed to ${numericDevices.length} device estimate${numericDevices.length === 1 ? '' : 's'}`
      + `${numericGroups.length ? ` and ${numericGroups.length} group estimate${numericGroups.length === 1 ? '' : 's'}` : ''}`
      + `${deviceCandidates.length ? ` from ${deviceCandidates.length} candidate device${deviceCandidates.length === 1 ? '' : 's'}` : ''}${devUnknownClause}.`));
  } else if (deviceEstimates.length || groupEstimates.length) {
    // Placeholder-only rows: name the candidates, never claim attribution.
    const placeholders = deviceEstimates.length + groupEstimates.length;
    const named = deviceCandidates.length
      ? deviceCandidates.map((c) => _debugDevice(c.subject_id, model)).join(', ')
      : '';
    const reasonText = basis ? _basisReasonText(basis.reason) : null;
    const unknownStats = _debugUnknownStats(result.unknown_estimates);
    const unknownClause = _debugUnknownClause(unknownStats);
    if (unknownStats.numeric) {
      lines.push(el('p', { class: 'stat-hint debug-attribution-candidates' },
        `${unknownClause}; no device-level estimate was produced (${placeholders} device placeholder${placeholders === 1 ? '' : 's'} only${reasonText ? `: ${reasonText}` : ''}; no watts were invented for a device).`));
    } else {
      // dev.60 item 7: name both sets of placeholders, each with its own
      // count and wording, so the unknown rows are never folded into the
      // device count.
      const unknownPlaceholderClause = unknownStats.total
        ? `; ${unknownStats.total} unknown-scope placeholder${unknownStats.total === 1 ? '' : 's'} only`
        : '';
      lines.push(el('p', { class: 'stat-hint debug-attribution-candidates' },
        `${deviceCandidates.length || deviceEstimates.length} candidate device${(deviceCandidates.length || deviceEstimates.length) === 1 ? '' : 's'} named`
        + `${named ? ` (${named})` : ''}; no numeric estimate published (${placeholders} device placeholder${placeholders === 1 ? '' : 's'} only${unknownPlaceholderClause}${reasonText ? `: ${reasonText}` : ''}; no watts were invented).`));
    }
  } else if (basis) {
    const reasonText = _basisReasonText(basis.reason);
    const named = deviceCandidates.length
      ? ` Candidate device${deviceCandidates.length === 1 ? '' : 's'} considered: ${deviceCandidates.map((c) => _debugDevice(c.subject_id, model)).join(', ')}.`
      : '';
    const unknownStats = _debugUnknownStats(result.unknown_estimates);
    const unknownClause = _debugUnknownClause(unknownStats);
    const placeholderClause = !unknownStats.numeric && unknownStats.total
      ? `; ${unknownStats.total} unknown-scope placeholder${unknownStats.total === 1 ? '' : 's'} only (no numeric estimate published)`
      : '';
    const why = reasonText
      ? (unknownStats.numeric
        ? `No device-level estimate was produced: ${reasonText}; ${unknownClause}; no watts were invented for a device.${named}`
        : `No device estimate was produced: ${reasonText}; no watts were invented${placeholderClause}.${named}`)
      : `No device estimate was produced in this revision${unknownStats.numeric ? `; ${unknownClause}` : placeholderClause}${named || '.'}`;
    lines.push(el('p', { class: 'stat-hint debug-attribution-candidates' }, why));
  } else {
    const why = deviceCandidates.length
      ? `Candidate devices were evaluated (${deviceCandidates.map((c) => _debugDevice(c.subject_id, model)).join(', ')}) but none produced a device estimate in this revision (${_text(record && record.reason, 'no reason recorded')}).`
      : (unknownCandidates.length
        ? (() => {
          const unknownStats = _debugUnknownStats(result.unknown_estimates);
          const unknownClause = _debugUnknownClause(unknownStats);
          const detailText = unknownStats.total === 0 ? ''
            : (unknownStats.numeric
              ? `; ${unknownClause}`
              : ` (${unknownStats.total} unknown placeholder${unknownStats.total === 1 ? '' : 's'} only)`);
          if (unknownStats.numeric) {
            return `No mapped candidate device matched: only ${unknownCandidates.length} unknown-scope candidate${unknownCandidates.length === 1 ? '' : 's'} were evaluated, so no device-level estimate was produced${detailText}; no watts were invented for a device.`;
          }
          return `No mapped candidate device matched: only ${unknownCandidates.length} unknown-scope candidate${unknownCandidates.length === 1 ? '' : 's'} were evaluated, so no device estimate was produced and the step is published as unknown load${detailText}.`;
        })()
        : `No candidate device was recorded for this revision, so no device estimate was produced.`);
    lines.push(el('p', { class: 'stat-hint debug-attribution-candidates' }, why));
  }

  // dev.52 item 8: window_end is never displayed past the group's closed_at.
  const clampedRows = model.evidence.filter((row) => _debugWindowBounds(model, row).clamped);
  if (clampedRows.length) {
    const first = _debugWindowBounds(model, clampedRows[0]);
    lines.push(el('p', { class: 'stat-hint debug-attribution-window-note' },
      `${clampedRows.length} evidence window${clampedRows.length === 1 ? ' ends' : 's end'} after the group closed (window_end later than closed_at); shown clamped to closed_at ${clock(first.closed)} (${_text(first.closed)}).`));
  }
  return el('div', { class: 'debug-attribution' }, [
    _heading('Attribution'),
    ...lines,
  ]);
}

function debugSelectedEventCard(model) {
  if (!model.hasDetail) {
    return null;
  }
  const latest = model.latest;
  const versions = model.versions;
  const revisionState = _debugRevisionState(model);
  const confirmation = _debugConfirmationState(model);
  // dev.54 F3: name the read-layer status, and the stored record only when it
  // differs (legacy stored CONFIRMED primed groups read UNRESOLVED).  The
  // wording "stored record:" keeps the old "stored confirmed" mislabel out.
  const primedStatus = confirmation.storedRecordDiffers
    ? `primed evidence only — read-layer status ${label(confirmation.storedStatus)} (stored record: ${confirmation.storedRecordStatus})`
    : `primed evidence only — read-layer status ${label(confirmation.storedStatus)}`;
  const statusCell = confirmation.primedOnly
    ? el('span', {}, [
        badge('Not confirmed', 'warn', { dot: true }),
        ' ',
        el('span', { class: 'stat-hint debug-primed-status' }, primedStatus),
      ])
    : (confirmation.unfinalized
      ? el('span', { class: 'debug-status-unfinalized' }, [
          statusBadge(model.status || 'unknown'),
          ' ',
          badge('Confirmed on unfinalized evidence', 'warn', { dot: true }),
        ])
      : statusBadge(model.status || 'unknown'));
  const body = [
    kv([
      ['Group id', _plainGroupText(model.groupId, model)],
      ['Latest group revision', _text(model.groupRevision)],
      ['Status', statusCell],
      ['Opened', _instant(latest.opened_at)],
      ['Closed', latest.closed_at ? _instant(latest.closed_at) : '—'],
      ['Grouping reasons', _list(latest.grouping_reasons).length
        ? _list(latest.grouping_reasons).join(', ')
        : '—'],
      ['Topology version', _plainVersionText(versions.topology_version_id)],
      ['Mapping version', _plainVersionText(versions.mapping_version_id)],
      ['Model set', _plainVersionText(versions.model_set_id)],
    ]),
  ];
  if (confirmation.primedOnly) {
    const primedWindow = confirmation.primedUnfinalized
      ? 'its evidence window is not finalized yet'
      : 'its evidence window is finalized, but a primed seed is not a measured switch';
    // dev.55 item 3: the no-HA clause is count-aware; a primed group can hold
    // Home Assistant events (the HA events table right below lists them).
    const haCount = _list(model.haEvents).length;
    const haClause = haCount === 0
      ? 'and it has no Home Assistant events'
      : `despite ${haCount} Home Assistant event${haCount === 1 ? '' : 's'}`;
    body.push(el('p', { class: 'stat-hint debug-primed-note' },
      `Primed evidence only — this group's evidence is a primed seed, not a measured switch (${primedWindow}), ${haClause}, so it is not confirmed.`));
  } else if (confirmation.confirmed) {
    if (confirmation.unfinalized) {
      body.push(el('p', { class: 'stat-hint debug-unfinalized-note' },
        'Confirmed on unfinalized evidence — the stored status is Confirmed, but its confirmed basis includes evidence that is not finalized; treat it as unconfirmed until the evidence finalizes.'));
    }
    body.push(_debugAttributionBlock(model, confirmation));
  }
  // dev.53 P2: the attribution block already carries the clamp note for a
  // confirmed group; show this one only when that block is not rendered so a
  // group never prints the same clamp note twice.
  const clampedWindows = model.evidence.filter((row) => _debugWindowBounds(model, row).clamped);
  if (clampedWindows.length && !(confirmation.confirmed && !confirmation.primedOnly)) {
    const first = _debugWindowBounds(model, clampedWindows[0]);
    body.push(el('p', { class: 'stat-hint debug-window-clamped-note' },
      `${clampedWindows.length} evidence window_end is later than the group closed_at; shown clamped to closed_at ${clock(first.closed)} (${_text(first.closed)}).`));
  }
  if (revisionState.note) {
    body.push(el('p', { class: 'stat-hint revision-drift-note' }, revisionState.note));
  }

  body.push(_heading('Stored revisions'));
  if (revisionState.statusNote) {
    body.push(el('p', { class: 'stat-hint revision-status-note' }, revisionState.statusNote));
  }
  if (!model.revisions.length) {
    body.push(el('p', { class: 'stat-hint' }, 'No stored revision rows were returned for this group.'));
  } else {
    body.push(_pagedTable(
      'revisions',
      [
        { label: 'Revision' },
        { label: 'Status' },
        { label: 'Opened' },
        { label: 'Closed' },
        { label: 'Sub-events', num: true },
        { label: 'Reader deltas', num: true },
        { label: 'Grouping reasons' },
      ],
      model.revisions.map((row) => {
        const rev = _obj(row);
        return el('tr', {}, [
          el('td', { class: 'num' }, _text(rev.revision)),
          el('td', {}, statusBadge(rev.status || 'unknown')),
          el('td', {}, _instant(rev.opened_at)),
          el('td', {}, rev.closed_at ? _instant(rev.closed_at) : '—'),
          el('td', { class: 'num' }, String(_list(rev.sub_events).length)),
          el('td', { class: 'num' }, String(_list(rev.reader_deltas).length)),
          el('td', {}, _list(rev.grouping_reasons).length
            ? _list(rev.grouping_reasons).join(', ')
            : '—'),
        ]);
      })
    ));
  }

  body.push(_heading('Sub-events'));
  if (!model.subEvents.length) {
    body.push(el('p', { class: 'stat-hint' }, 'This group has no recorded sub-events yet.'));
  } else {
    body.push(_pagedTable(
      'sub-events',
      [
        { label: 'Kind' },
        { label: 'Reference' },
        { label: 'Observed' },
        { label: 'Uncertainty' },
        { label: 'Sub-event id' },
      ],
      model.subEvents.map((row) => {
        const sub = _obj(row);
        return el('tr', {}, [
          el('td', {}, label(sub.kind || 'unknown')),
          el('td', {}, _refText(sub.ref)),
          el('td', {}, _instant(sub.observed_at)),
          el('td', { class: 'num' }, _seconds(sub.timestamp_uncertainty_s)),
          el('td', {}, _debugIdText(sub.sub_event_id)),
        ]);
      })
    ));
  }

  body.push(_heading('Reader deltas'));
  if (!model.readerDeltas.length) {
    body.push(el('p', { class: 'stat-hint' }, 'No reader delta was recorded for this group.'));
  } else {
    body.push(_pagedTable(
      'reader-deltas',
      [
        { label: 'Reader' },
        { label: 'Delta', num: true },
        { label: 'Sigma', num: true },
        { label: 'Completeness' },
        { label: 'Evidence' },
        { label: 'Stored evidence detail' },
      ],
      model.readerDeltas.map((row) => {
        const delta = _obj(row);
        const completeness = String(delta.completeness || 'unknown');
        const tone = completeness === 'complete' ? 'ok' : completeness === 'missing' ? 'bad' : 'warn';
        // dev.51 item 8: the finalized evidence row carries the delta even
        // when the latest group row says missing; show it here, not only the
        // completeness word.
        const ev = _obj(_evidenceForDelta(delta, model));
        const hasEv = ev.evidence_id !== undefined || ev.delta_w !== undefined
          || ev.reader_id !== undefined;
        let detail = '—';
        if (hasEv) {
          const finalized = ev.finalized === true;
          const flags = _list(ev.quality_flags);
          // dev.52 item 1: never interpolate the _instant() DOM node into a
          // template string (it rendered as "[object HTMLSpanElement]").
          const bounds = _debugWindowBounds(model, ev);
          detail = el('span', {}, [
            finalized ? badge('Finalized', 'ok', { dot: true }) : badge('Not finalized', 'warn', { dot: true }),
            ` ${_preciseW(ev.delta_w)}`,
            ' · ',
            _instant(ev.window_start),
            ' → ',
            bounds.end ? _instant(bounds.end) : '—',
            bounds.clamped ? ' (window_end clamped to closed_at)' : '',
            flags.length ? ` · ${flags.join(', ')}` : '',
          ]);
        }
        return el('tr', {}, [
          el('td', {}, _debugReader(delta.reader_id, model)),
          el('td', { class: 'num' }, _watts(delta.delta_w)),
          el('td', { class: 'num' }, _watts(delta.sigma_w)),
          el('td', {}, badge(label(completeness), tone)),
          el('td', {}, _refText(delta.evidence_ref)),
          el('td', {}, detail),
        ]);
      })
    ));
  }

  body.push(_heading('Recorded group members'));
  if (!model.members.length) {
    body.push(el('p', { class: 'stat-hint' }, 'No group member rows were recorded for the latest revision.'));
  } else {
    body.push(_pagedTable(
      'members',
      [
        { label: 'Kind' },
        { label: 'Subject' },
        { label: 'Reader' },
        { label: 'Delta', num: true },
        { label: 'Sigma', num: true },
      ],
      model.members.map((row) => {
        const member = _obj(row);
        return el('tr', {}, [
          el('td', {}, label(member.subject_kind || 'unknown')),
          el('td', {}, _debugMemberSubject(member, model)),
          el('td', {}, _debugReader(member.reader_id, model)),
          el('td', { class: 'num' }, _watts(member.delta_w)),
          el('td', { class: 'num' }, _watts(member.sigma_w)),
        ]);
      })
    ));
  }

  return card('Selected event', body, {
    actions: [
      el('button', {
        class: 'btn btn-sm',
        type: 'button',
        title: 'Copy the traced group id to the clipboard',
        onclick: () => { copyDebugGroupId(model.groupId); },
      }, 'Copy group id'),
    ],
    foot: _debugRevisionFoot(model),
  });
}

async function copyDebugGroupId(groupId) {
  const text = _text(groupId, '');
  if (!text) return false;
  return copyWithFallback(text, {
    label: 'Group id',
    successTitle: 'Copied group id',
    sub: text,
    fallbackLabel: 'Group id',
  });
}

function _debugNotify(title, sub, tone) {
  try {
    notify(title, sub, tone);
  } catch {
    // A reduced DOM (or a page without the toast host) has nothing to show.
  }
}

function debugHaEventsCard(model) {
  if (!model.haEvents.length) {
    return card('Home Assistant events', [
      el('p', { class: 'stat-hint' }, 'No Home Assistant events are linked to this group.'),
    ]);
  }
  const rows = model.haEvents.map((row) => {
    const ha = _obj(row);
    const from = _text(ha.from_state);
    const to = _text(ha.to_state);
    const transition = from === '—' && to === '—' ? '—' : `${from} → ${to}`;
    return el('tr', {}, [
      el('td', {}, _text(ha.entity_id)),
      el('td', {}, transition),
      el('td', {}, _instant(ha.observed_at)),
      el('td', {}, _instant(ha.received_at)),
      el('td', {}, _rawText(ha.context_id)),
      el('td', {}, ha.linked
        ? badge('Linked', 'ok', { dot: true })
        : badge('Unlinked', 'warn', { dot: true })),
      el('td', {}, _rawText(ha.event_id)),
    ]);
  });
  return card(
    'Home Assistant events',
    [
      _pagedTable(
        'ha-events',
        [
          { label: 'Entity' },
          { label: 'Transition' },
          { label: 'Observed' },
          { label: 'Received' },
          { label: 'Context' },
          { label: 'Link' },
          { label: 'Event id' },
        ],
        rows
      ),
    ],
    { flush: true, foot: 'Stored from ha_events_v3; binding is a matching output, not an input.' }
  );
}

function _evidenceSamples(evidence) {
  const samples = _list(evidence.samples);
  if (!samples.length) {
    return el('p', { class: 'stat-hint' }, 'No samples were retained for this evidence window.');
  }
  const shown = samples.slice(0, 200);
  const rows = shown.map((sample) => {
    const pair = Array.isArray(sample) ? sample : [];
    return el('tr', {}, [
      el('td', {}, _instant(pair[0])),
      el('td', { class: 'num' }, _watts(pair[1])),
    ]);
  });
  const body = [
    _dataTable([{ label: 'Observed' }, { label: 'Value', num: true }], rows),
  ];
  if (samples.length > shown.length) {
    body.push(el('p', { class: 'stat-hint' },
      `Showing the first ${shown.length} of ${samples.length} retained samples.`));
  }
  return el('details', { class: 'panel', style: 'margin-top:10px' }, [
    el('summary', {}, `Retained samples (${samples.length})`),
    el('div', { class: 'panel-body' }, body),
  ]);
}

function debugEvidenceCard(model) {
  const body = [];
  if (!model.evidence.length) {
    body.push(el('p', { class: 'stat-hint' },
      'No reader evidence window is stored for this group yet.'));
  } else {
    body.push(_pagedRegion('evidence', model.evidence, (row, index) => {
      const evidence = _obj(row);
      return el('div', {
        style: index ? 'margin-top:16px;padding-top:16px;border-top:1px solid var(--line)' : '',
      }, [
        el('div', { style: 'display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px' }, [
          el('strong', { style: 'font-family:var(--mono)' }, _rawText(evidence.evidence_id)),
          el('span', { class: 'stat-hint' }, `Reader ${_debugReader(evidence.reader_id, model)}`),
          evidence.finalized
            ? badge('Final', 'ok', { dot: true })
            : badge('Provisional', 'warn', { dot: true }),
        ]),
        kv([
          ['Window', el('span', {}, [
            _instant(evidence.window_start),
            ' → ',
            _windowEndNode(model, evidence),
          ])],
          ['Measurement event', _rawText(evidence.measurement_event_id)],
          ['Baseline', _watts(evidence.baseline_w)],
          ['Sigma', _watts(evidence.sigma_w)],
          ['Delta', _watts(evidence.delta_w)],
          ['Quality flags', _flags(evidence.quality_flags)],
          ['Topology version', _plainVersionText(evidence.topology_version_id)],
          ['Samples', `${_list(evidence.samples).length} retained`],
        ]),
        _evidenceSamples(evidence),
      ]);
    }));
  }
  return card('Reader evidence windows', body, {
    foot: 'Immutable evidence rows from event_evidence; window bounds, baseline, sigma and delta are shown as stored.',
  });
}

function _deviceEstimatesTable(estimates, model = null) {
  return _dataTable(
    [
      { label: 'Device' },
      { label: 'Point', num: true },
      { label: 'Bounds' },
      { label: 'Status' },
      { label: 'Identifiability' },
      { label: 'Group' },
      { label: 'Method' },
      { label: 'Source readers' },
      { label: 'Evidence refs' },
      { label: 'Provisional' },
      { label: 'Reason' },
    ],
    estimates.map((row) => {
      const est = _obj(row);
      const readers = _list(est.source_reader_ids);
      const refs = _list(est.evidence_refs);
      const estReason = String(est.unavailable_reason || '');
      const isScene = est.is_scene_estimate === true || estReason === 'multi_light_scene';
      const reason = isScene
        ? 'Several lights or devices changed together in one scene — the measured step cannot be assigned to this one load alone.'
        : estReason === 'negative_estimate'
        ? 'Negative stored reading — shown as unknown'
        : (estReason === 'off_transition_identified'
          ? (est.decrease_w !== null && est.decrease_w !== undefined
            && Number.isFinite(Number(est.decrease_w))
            ? `Identified OFF — ${watts(Number(est.decrease_w))} decrease`
            : 'Identified OFF')
          : '—');
      return el('tr', {}, [
        el('td', { title: _debugRawOn() ? _text(est.subject_id) : undefined }, `${_text(est.subject_kind)}:${_debugDevice(est.subject_id, model)}`),
        el('td', { class: 'num' }, _watts(est.point_w)),
        el('td', {}, _boundsText(est.bounds)),
        el('td', {}, statusBadge(est.status || 'unknown')),
        el('td', {}, statusBadge(est.identifiability || 'unknown')),
        el('td', {}, _plainGroupText(est.group_id, model)),
        el('td', {}, label(est.method || 'unknown')),
        el('td', {}, _debugLabelList(readers, 'reader', model)),
        el('td', {}, _refsCell(refs)),
        el('td', {}, est.provisional ? badge('Provisional', 'warn') : 'No'),
        el('td', {}, reason),
      ]);
    })
  );
}

function _groupEstimatesTable(estimates, model = null) {
  return _dataTable(
    [
      { label: 'Group' },
      { label: 'Members' },
      { label: 'Point', num: true },
      { label: 'Bounds' },
      { label: 'Identifiability' },
      { label: 'Source readers' },
      { label: 'Evidence refs' },
    ],
    estimates.map((row) => {
      const est = _obj(row);
      const members = _list(est.member_ids);
      const readers = _list(est.source_reader_ids);
      const refs = _list(est.evidence_refs);
      return el('tr', {}, [
        el('td', {}, _plainGroupText(est.group_id, model)),
        el('td', {}, _debugLabelList(members, 'device', model)),
        el('td', { class: 'num' }, _watts(est.point_w)),
        el('td', {}, _boundsText(est.bounds)),
        el('td', {}, statusBadge(est.identifiability || 'unknown')),
        el('td', {}, _debugLabelList(readers, 'reader', model)),
        el('td', {}, _refsCell(refs)),
      ]);
    })
  );
}

// Dev.63 item 205: a numeric unknown row whose published delta is the solver's
// split of the scope's own measured reader step (basis solver_split, or a
// finite own_reader_delta_w that differs from delta_w) discloses both numbers
// side by side and says in plain words what the unknown figure is.  Rows that
// match their own step, have no own reader delta, or come from a legacy record
// without the additive fields render exactly as before.
const _UNKNOWN_OWN_STEP_TOL_W = 1e-6;
function _unknownRowSplit(est) {
  const finite = (v) => v !== null && v !== undefined && v !== ''
    && typeof v !== 'boolean' && Number.isFinite(Number(v));
  const hasOwn = finite(est.own_reader_delta_w);
  const hasDelta = finite(est.delta_w);
  if (!hasOwn || !hasDelta) return null;
  const own = Number(est.own_reader_delta_w);
  const delta = Number(est.delta_w);
  const basis = est.basis === null || est.basis === undefined ? '' : String(est.basis);
  const differs = Math.abs(own - delta) > _UNKNOWN_OWN_STEP_TOL_W;
  if (basis === 'solver_split' || (differs && basis !== 'own_step')) {
    return { own, delta };
  }
  return null;
}

function _unknownEstimatesTable(estimates, model = null) {
  return _dataTable(
    [
      { label: 'Scope reader' },
      { label: 'Delta', num: true },
      { label: 'Point', num: true },
      { label: 'Sigma', num: true },
      { label: 'Profile' },
    ],
    estimates.flatMap((row) => {
      const est = _obj(row);
      const main = el('tr', {}, [
        el('td', {}, _debugReader(est.scope_reader_id, model)),
        el('td', { class: 'num' }, _watts(est.delta_w)),
        el('td', { class: 'num' }, _watts(est.point_w)),
        el('td', { class: 'num' }, _watts(est.sigma_w)),
        el('td', {}, _rawText(est.profile_id)),
      ]);
      const split = _unknownRowSplit(est);
      if (!split) return [main];
      const [ownText, deltaText] = _wattsDistinct(split.own, split.delta);
      const disclosure = `Reader measured step ${ownText}; solver unknown delta ${deltaText} — `
        + 'the unknown figure is the part of the reader’s step not explained by modelled loads '
        + '(solver split), not a second measurement.';
      return [
        main,
        el('tr', { class: 'debug-unknown-basis-row' }, [
          el('td', { colspan: '5' }, [
            el('span', {
              class: 'stat-hint debug-unknown-basis',
              title: disclosure,
            }, disclosure),
          ]),
        ]),
      ];
    })
  );
}

function _recordBlock(record, index, model = null) {
  const rec = _obj(record);
  const result = _obj(rec.result);
  const devices = _list(result.device_estimates);
  const groups = _list(result.group_estimates);
  const unknowns = _list(result.unknown_estimates);
  const versions = _obj(result.versions);
  const residualEntries = Object.entries(_obj(result.residual_w_by_reader));
  const residualText = residualEntries.length
    ? residualEntries.map(([reader, value]) => `${_debugReader(reader, model)}: ${_watts(value)}`).join(', ')
    : '—';
  const body = [
    el('div', { style: 'display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px' }, [
      el('strong', {}, `Revision ${_text(rec.interpretation_revision)}`),
      statusBadge(result.status || 'unknown'),
      badge(label(rec.reason || 'unknown'), 'mute'),
    ]),
    kv([
      ['Record id', _debugIdText(rec.record_id)],
      ['Previous record', _debugIdText(rec.previous_record_id)],
      ['Reason', label(rec.reason || 'unknown')],
      ['Created', _instant(rec.created_at)],
      ['Computed', _instant(result.computed_at)],
      ['Result id', _debugIdText(result.result_id)],
      ['Topology version', _plainVersionText(versions.topology_version_id)],
      ['Mapping version', _plainVersionText(versions.mapping_version_id)],
      ['Model set', _plainVersionText(versions.model_set_id)],
      ['Residual by reader', residualText],
    ]),
  ];

  body.push(_heading('Device estimates'));
  if (!devices.length) {
    const candidates = _list(result.candidates).map((row) => _obj(row));
    const deviceCandidates = candidates.filter((c) => String(c.subject_kind || '').toLowerCase() === 'device');
    const unknownCandidates = candidates.filter((c) => String(c.subject_kind || '').toLowerCase() === 'unknown_scope');
    const recBasis = result.confirmed_basis && typeof result.confirmed_basis === 'object'
      && !Array.isArray(result.confirmed_basis) ? result.confirmed_basis : null;
    const recMatches = _obj(result.matches);
    const matchState = (c) => {
      const key = c && (c.candidate_id ?? c.id);
      const direct = c && c.match ? String(c.match).toLowerCase() : '';
      const byMap = key !== undefined && key !== null ? String(recMatches[key] || '').toLowerCase() : '';
      return direct || byMap;
    };
    const deviceStates = deviceCandidates.map(matchState);
    // dev.54 F8: an earlier revision without confirmed_basis can still say a
    // device candidate matched `ambiguous`.  Never claim "no mapped candidate
    // matched" when the record itself says the candidate match was ambiguous.
    const ambiguousDevices = deviceStates.filter((s) => s === 'ambiguous').length;
    const basisReason = recBasis ? _basisReasonText(recBasis.reason) : null;
    // dev.55 item 4 + dev.58 item 2: numeric = finite delta_w OR point_w;
    // all-null rows are placeholders only.  Shared helper with Attribution.
    const unknownStats = _debugUnknownStats(unknowns);
    const unknownNumeric = unknownStats.numeric;
    const unknownRows = unknownStats.total;
    let unknownClause = '';
    if (unknownNumeric) {
      unknownClause = `; ${_debugUnknownClause(unknownStats)}`;
    } else if (unknownRows) {
      unknownClause = `; ${unknownRows} unknown-scope placeholder${unknownRows === 1 ? '' : 's'} only (no numeric estimate published)`;
    } else if (unknownCandidates.length) {
      unknownClause = `; ${unknownCandidates.length} unknown-scope candidate${unknownCandidates.length === 1 ? '' : 's'} evaluated, no numeric estimate published`;
    }
    let why;
    if (basisReason) {
      why = ` ${basisReason[0].toUpperCase()}${basisReason.slice(1)}`
        + `${unknownClause}.`;
    } else if (ambiguousDevices) {
      why = ` ${ambiguousDevices === deviceCandidates.length && ambiguousDevices > 0
        ? `Candidate device match is ambiguous (${deviceCandidates.map((c) => _debugDevice(c.subject_id, model)).join(', ')})`
        : `Candidate device match is mixed — ${ambiguousDevices} of ${deviceCandidates.length} candidate device${deviceCandidates.length === 1 ? '' : 's'} matched ambiguous`}`
        + `${unknownClause}.`;
    } else if (unknownNumeric || unknownRows) {
      why = ` No mapped candidate device matched this step${unknownClause}.`;
    } else if (unknownCandidates.length) {
      why = ` No mapped candidate device matched this step${unknownClause}.`;
    } else if (candidates.length) {
      why = ` ${candidates.length} candidate${candidates.length === 1 ? '' : 's'} ${candidates.length === 1 ? 'was' : 'were'} evaluated (${deviceCandidates.length} device${deviceCandidates.length === 1 ? '' : 's'}) with no device estimate.`;
    } else {
      why = '';
    }
    body.push(el('p', { class: 'stat-hint debug-record-attribution' },
      `No device estimate was produced in this revision.${why}`));
  } else {
    body.push(_deviceEstimatesTable(devices, model));
    // dev.60 item 6: a revision with numeric device estimates can still carry
    // unknown-scope rows; name them after the device table rather than hiding
    // them below the fold in the unknown estimates table.
    const tableUnknownStats = _debugUnknownStats(unknowns);
    if (tableUnknownStats.numeric || tableUnknownStats.total) {
      const tableUnknownClause = tableUnknownStats.numeric
        ? _debugUnknownClause(tableUnknownStats)
        : `${tableUnknownStats.total} unknown-scope placeholder${tableUnknownStats.total === 1 ? '' : 's'} only (no numeric estimate published)`;
      body.push(el('p', { class: 'stat-hint debug-record-unknown-note' }, tableUnknownClause));
    }
  }

  body.push(_heading('Group estimates'));
  if (!groups.length) {
    body.push(el('p', { class: 'stat-hint' }, 'No group estimate was produced in this revision.'));
  } else {
    body.push(_groupEstimatesTable(groups, model));
  }

  if (unknowns.length) {
    body.push(_heading('Unknown estimates'));
    body.push(_unknownEstimatesTable(unknowns, model));
  }

  return el('div', {
    style: index ? 'margin-top:18px;padding-top:18px;border-top:1px solid var(--line)' : '',
  }, body);
}

function debugRecordsCard(model) {
  if (!model.records.length) {
    return card('Interpretation records', [
      el('p', { class: 'stat-hint' },
        'No inference record has been stored for this group yet. The group may still be awaiting inference.'),
    ], {
      foot: 'Records are append-only revisions; an absent estimate point renders as —, never as 0 W.',
    });
  }
  return card(
    'Interpretation records',
    [
      _pagedRegion('records', model.records, (record, index) => _recordBlock(record, index, model), {
        // Dev.61: the page shows the oldest ten records, so say how many newer
        // revisions sit behind the button and confirm once all are shown.
        status: (shown, total) => {
          if (total <= DEBUG_PAGE_SIZE) return '';
          const newer = total - shown;
          if (newer > 0) {
            return `Showing the oldest ${shown} of ${total} interpretation records; ${newer} newer revision${newer === 1 ? '' : 's'} ${newer === 1 ? 'is' : 'are'} behind Show ${DEBUG_PAGE_SIZE} more.`;
          }
          return `Showing all ${total} interpretation records.`;
        },
      }),
    ],
    {
      foot: 'Oldest interpretation revision first. Each record carries the estimates produced for that revision.',
    }
  );
}

function _rawSamplesTable(samples, model = null) {
  return _pagedTable(
    'raw-samples',
    [
      { label: 'Observed' },
      { label: 'Reader' },
      { label: 'Active power', num: true },
      { label: 'Current (A)', num: true },
      { label: 'Voltage (V)', num: true },
      { label: 'Phase' },
      { label: 'Type' },
      { label: 'Quality flags' },
      { label: 'Sequence', num: true },
    ],
    samples.map((row) => {
      const sample = _obj(row);
      const flags = _list(sample.quality_flags);
      return el('tr', {}, [
        el('td', {}, _instant(sample.observed_at)),
        el('td', {}, _debugReader(sample.reader_id, model)),
        el('td', { class: 'num' }, _watts(sample.active_power_w)),
        el('td', { class: 'num' }, _numOrDash(sample.current_rms_a, 2)),
        el('td', { class: 'num' }, _numOrDash(sample.voltage_rms_v, 1)),
        el('td', {}, _text(sample.phase)),
        el('td', {}, label(sample.measurement_type || 'unknown')),
        el('td', {}, flags.length ? flags.map((flag) => label(flag)).join(', ') : '—'),
        el('td', { class: 'num' }, _text(sample.sequence)),
      ]);
    })
  );
}

function debugRawSamplesCard(model) {
  const meta = model.sampleMeta;
  const capture = model.capture;
  const body = [
    kv([
      ['Raw CT capture', debugRawCaptureText(capture)],
      ['Capture days', capture.known ? _text(capture.days) : '—'],
      ['Reader', meta.reader_id ? _debugReader(meta.reader_id, model) : 'All readers'],
      ['Window', meta.since || meta.until
        ? el('span', {}, [
            meta.since ? _instant(meta.since) : '—',
            ' → ',
            meta.until ? _instant(meta.until) : '—',
          ])
        : 'All stored samples'],
      ['Limit', _text(meta.limit)],
      ['Stored rows', _text(meta.count)],
    ]),
  ];

  if (!model.samples.length) {
    if (capture.known && !capture.enabled) {
      body.push(el('div', { style: 'margin-top:12px' }, [
        notice(
          'Raw CT capture is off (history comes from the Home Assistant recorder)',
          'No raw reader samples are stored while capture is off. Enable raw CT capture to retain samples for replay.',
          'info'
        ),
      ]));
    } else if (capture.known && capture.enabled) {
      body.push(el('p', { class: 'stat-hint', style: 'margin-top:12px' },
        'No raw reader samples are stored in this window. New readings are retained while capture is on.'));
    } else {
      body.push(el('p', { class: 'stat-hint', style: 'margin-top:12px' },
        'No raw reader samples are stored in this window.'));
    }
  } else {
    body.push(el('div', { style: 'margin-top:12px' }, [_rawSamplesTable(model.samples, model)]));
  }

  return card('Raw reader samples', body, {
    foot: 'Stored ct_samples rows, oldest first. Absent values render as —; the panel does not interpolate or compute power.',
  });
}

function debugRuntimeCard(model) {
  const health = model.health;
  const runtime = model.runtime;
  const eventQueue = _obj(runtime.event_queue);
  const persistQueue = _obj(runtime.persist_queue);
  const lag = _obj(runtime.loop_lag_s);
  const lagEntries = Object.entries(lag);
  const lagText = lagEntries.length
    ? lagEntries.map(([name, value]) => `${name}: ${_numOrDash(value, 3)} s`).join(', ')
    : '—';
  return card('Runtime context', [
    kv([
      ['Engine status', health.status ? statusBadge(health.status) : '—'],
      ['Engine version', _text(health.engine_version)],
      ['Contract', _text(health.contract_version)],
      ['Raw CT capture', debugRawCaptureText(model.capture)],
      ['Loop lag', lagText],
      ['Event queue depth', _numOrDash(eventQueue.depth)],
      ['Persist queue depth', _numOrDash(persistQueue.depth)],
      ['Groups dropped', _numOrDash(runtime.groups_dropped)],
      ['Groups superseded', _numOrDash(runtime.groups_superseded)],
      ['Infer group calls', _numOrDash(runtime.infer_group_calls)],
    ]),
  ], {
    foot: 'Read from GET /runtime-metrics and GET /health; nothing is recomputed in the panel.',
  });
}

/* Layout. */

function debugChainCard(model) {
  const stage = (name, count, detail) =>
    el('li', {}, [
      el('span', { class: 'marker' }, '→'),
      el('div', {}, [
        el('strong', {}, name),
        el('div', { class: 'stat-hint' }, detail),
      ]),
      el('span', { class: 'chip' }, count),
    ]);
  const deviceEstimates = model.records.reduce(
    (total, record) => total + _list(_obj(_obj(record).result).device_estimates).length,
    0
  );
  const groupEstimates = model.records.reduce(
    (total, record) => total + _list(_obj(_obj(record).result).group_estimates).length,
    0
  );
  const stages = [
    ['Home Assistant events', model.haEvents.length,
      'State changes the group holds, from ha_events_v3.'],
    ['Sub-events', model.subEvents.length,
      'Atomic changes with their own timestamp and uncertainty.'],
    ['Reader evidence windows', model.evidence.length,
      'Immutable event_evidence rows: window bounds, baseline, sigma, delta.'],
    ['Interpretation records', model.records.length,
      'Append-only EventInferenceRecord revisions, oldest first.'],
    ['Device estimates', deviceEstimates,
      'Per-device point value, bounds and identifiability in those records.'],
    ['Group estimates', groupEstimates,
      'Group sums for members that cannot be told apart.'],
    ['Raw reader samples', model.samples.length,
      'Stored ct_samples rows for the traced window.'],
  ].filter(([, count]) => count > 0);
  const chainBody = stages.length
    ? el('ul', { class: 'explain' }, stages.map(([name, count, detail]) =>
        stage(name, String(count), detail)))
    : [el('p', { class: 'stat-hint' },
        'No stored rows along the trace chain yet. Select an event group or enable raw CT capture to populate it.')];
  return card('Trace chain', chainBody, {
    foot: model.hasDetail
      ? el('span', {}, [
        'Traced group ',
        _plainGroupText(model.groupId, model, 'selected above'),
        `, revision ${_text(model.groupRevision)}. Every count is a stored row; nothing is computed here.`,
      ])
      : 'Select an event group below to trace it through the chain.',
  });
}

function debugPageHead() {
  return el('div', { class: 'page-head' }, [
    el('div', {}, [
      el('h1', {}, 'Debug trace'),
      el('p', { class: 'lede' },
        'Follow one event from its Home Assistant state changes through reader evidence windows and interpretation records to the resulting device and group estimates. Everything on this page is read from stored engine rows.'),
    ]),
  ]);
}

async function renderDebug(root, signal) {
  const [eventsRaw, runtime, health, matrix, endpoints, snapshot] = await Promise.all([
    get('/events', signal),
    get('/runtime-metrics', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    get('/matrix', signal).catch(() => null),
    get('/endpoints', signal).catch(() => null),
    // Shared snapshot count so this banner agrees with every other tab.
    get('/snapshot', signal).catch(() => null),
  ]);
  if (signal.aborted) return;

  const events = Array.isArray(eventsRaw) ? eventsRaw : [];
  // A #/debug?group=<id> deep link picks that group once (when it exists in
  // the list); a plain #/debug keeps the operator's click selection and
  // otherwise falls back to the newest group.
  const linked = typeof state.debugGroup === 'string' && state.debugGroup
    ? state.debugGroup
    : null;
  const inList = !linked || events.some((row) => String(_obj(row).group_id || '') === linked);
  let chosen = debugChosenGroup(events, linked || debugSelection);
  debugSelection = chosen;

  let detail = null;
  if (chosen) {
    try {
      detail = await get(`/events/${encodeURIComponent(chosen)}`, signal);
    } catch {
      // The group can be pruned between the list read and the detail read; an
      // empty trace is the honest answer, not an error page.
      detail = null;
    }
    if (signal.aborted) return;
  }

  const focus = debugSampleFocus(detail);
  let samples = null;
  if (focus.readerId && focus.since && focus.until) {
    try {
      samples = await get(
        `/samples?reader_id=${encodeURIComponent(focus.readerId)}&since=${encodeURIComponent(focus.since)}&until=${encodeURIComponent(focus.until)}&limit=200`,
        signal
      );
    } catch {
      samples = null;
    }
  } else {
    try {
      samples = await get('/samples?limit=200', signal);
    } catch {
      samples = null;
    }
  }
  if (signal.aborted) return;

  const labels = (matrix || endpoints) ? buildLabelMaps(matrix, endpoints) : null;
  const model = debugTraceModel({ events, detail, samples, runtime, health, labels });
  root.append(debugPageHead());
  const banner = renderStatusBanner(statusBanner(health, null, snapshot, null, null));
  if (banner) root.append(banner);
  if (!inList) {
    root.append(model.hasDetail
      ? notice('Group outside the latest 200 events',
          'This group is not in the latest 200 events; showing its detail.')
      : notice('Group not found',
          `Group ${linked} is not in the latest 200 events and its detail could not be loaded.`));
  }
  root.append(debugChainCard(model));
  root.append(debugEventGroupsCard(model));
  if (model.hasDetail) {
    const selected = debugSelectedEventCard(model);
    if (selected) root.append(selected);
    root.append(debugHaEventsCard(model));
    root.append(debugEvidenceCard(model));
    root.append(debugRecordsCard(model));
  }
  root.append(debugRawSamplesCard(model));
  root.append(debugRuntimeCard(model));
}

export {
  renderDebug,
  debugTraceModel,
  debugCaptureState,
  debugRawCaptureText,
  debugSampleFocus,
  debugChosenGroup,
};
